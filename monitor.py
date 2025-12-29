import asyncio
from bleak import BleakClient, BleakScanner, BLEDevice
from shutil import get_terminal_size
import struct
import sys
import time
import argparse
import re
from dataclasses import dataclass


# Treat "no HR notifications" for this long as disconnected
NOTIFICATION_TIMEOUT_S = 10.0


# Standard Bluetooth GATT UUIDs for Heart Rate Service
HEART_RATE_SERVICE_UUID = "0000180d-0000-1000-8000-00805f9b34fb"
HEART_RATE_MEASUREMENT_UUID = "00002a37-0000-1000-8000-00805f9b34fb"


class HRCliError(Exception):
    pass


@dataclass(frozen=True)
class UserProfile:
    age: int
    sex: str  # "m" or "f"
    weight_kg: float


def parse_profile(value: str) -> UserProfile:
    """
    Parse compact profile format: "{age}{m|f}{weightInKg}"
    Examples: "28m78", "42f62.5"
    """
    m = re.match(
        r"^(?P<age>\d{1,3})(?P<sex>[mMfF])(?P<weight>\d+(?:\.\d+)?)$", value.strip()
    )
    if not m:
        raise argparse.ArgumentTypeError(
            'Invalid --profile. Expected format "{age}{m|f}{weightInKg}", e.g. "28m78" or "42f62.5".'
        )

    age = int(m.group("age"))
    sex = m.group("sex").lower()
    weight = float(m.group("weight"))

    if not (1 <= age <= 120):
        raise argparse.ArgumentTypeError("--age must be between 1 and 120.")
    if sex not in ("m", "f"):
        raise argparse.ArgumentTypeError("--sex must be 'm' or 'f'.")
    if not (20 <= weight <= 400):
        raise argparse.ArgumentTypeError("Weight must be between 20 and 400 kg.")

    return UserProfile(age=age, sex=sex, weight_kg=weight)


def parse_args(argv=None) -> tuple[argparse.Namespace, UserProfile]:
    parser = argparse.ArgumentParser(
        description="Bluetooth Heart Rate CLI (shows HR, max HR, elapsed time, estimated calories)."
    )
    parser.add_argument(
        "-p",
        "--profile",
        type=parse_profile,
        help='Compact profile "{age}{m|f}{weightInKg}", e.g. -p 28m78" or "42f62.5',
    )
    parser.add_argument("-a", "--age", type=int, help="Age in years (1-120).")
    parser.add_argument(
        "-s",
        "--sex",
        choices=["m", "f", "M", "F"],
        help="Sex: m or f (used for calorie estimate).",
    )
    parser.add_argument(
        "-w",
        "--weight",
        type=float,
        metavar="KG",
        help="Weight in kilograms (kg), 20-400.",
    )
    parser.add_argument(
        "-u",
        "--unnamed",
        action="store_true",
        help="Include devices without names in the selection list.",
    )

    args = parser.parse_args(argv)

    if args.profile is not None:
        return args, args.profile

    # Otherwise require the explicit flags (friendlier default)
    missing = [name for name in ("age", "sex", "weight") if getattr(args, name) is None]
    if missing:
        parser.error(
            "Missing required profile information. Use either --profile 35m86 OR all of --age/--sex/--weight."
        )

    age = args.age
    sex = args.sex.lower()
    weight = args.weight

    if not (1 <= age <= 120):
        parser.error("--age must be between 1 and 120.")
    if not (20 <= weight <= 400):
        parser.error("--weight must be between 20 and 400 kg.")

    return args, UserProfile(age=age, sex=sex, weight_kg=weight)


class State:
    def __init__(self, start_time, screen_dimensions):
        self.hr = self.max_hr = None
        self.start_time = self.current_time = start_time
        self.dimensions_changed = True
        self.screen_dimensions = screen_dimensions
        self.calories = 0
        self.last_notification_time: float | None = None

    def get_duration(self):
        return self.current_time - self.start_time

    def notification_handler(self, sender, data):
        # Parse heart rate measurement (Bluetooth SIG spec)
        # https://www.bluetooth.com/specifications/specs/html/?src=HRS_v1.0/out/en/index-en.html

        if not data or len(data) < 2:
            return

        flags = data[0]
        offset = 1

        # Heart Rate Value: Bit 0 of flags determines format
        if flags & 0x01:  # 16-bit UINT16 (little-endian)
            if len(data) < offset + 2:
                return
            self.hr = struct.unpack_from("<H", data, offset)[0]
            offset += 2
        else:  # 8-bit UINT8
            self.hr = data[offset]
            offset += 1

        if self.max_hr is None or self.hr > self.max_hr:
            self.max_hr = self.hr

        self.last_notification_time = time.time()


def _advertises_hr_service(device: BLEDevice) -> bool:
    """
    Best-effort: many devices won't advertise 0x180D, and some platforms don't expose UUIDs.
    Returns True only when we can see HEART_RATE_SERVICE_UUID in the advertisement metadata.
    """

    md = getattr(device, "metadata", None) or {}

    uuids = md.get("uuids") or []
    uuids = [u.lower() for u in uuids if isinstance(u, str)]
    return HEART_RATE_SERVICE_UUID.lower() in uuids


async def select_device(include_unnamed: bool = False) -> str:
    """Scan for Bluetooth devices and allow the user to select one."""
    print("Scanning for Bluetooth devices...")

    devices = await BleakScanner.discover()

    if not devices:
        raise HRCliError("No devices were found.")

    if not include_unnamed:
        print("  (excluding unnamed devices; use -u/--unnamed to include them)")
        devices = [d for d in devices if (d.name or "").strip()]

    if not devices:
        raise HRCliError(
            "No named devices were found. Re-run with -u/--unnamed to include unnamed devices."
        )

    # Prefer devices that advertise the Heart Rate Service UUID (best-effort).
    devices = sorted(
        devices,
        key=lambda d: (
            0 if _advertises_hr_service(d) else 1,  # HR service first
            0 if (d.name or "").strip() else 1,  # named before unnamed
            (d.name or "").lower(),  # stable-ish ordering
            (d.address or ""),  # stable-ish ordering
        ),
    )

    print("Available devices:")
    for i, device in enumerate(devices):
        name = device.name or "<unknown>"
        print(f"{i}: {name} ({device.address})")

    selection = -1
    while selection < 0 or selection >= len(devices):
        try:
            selection = int(input(f"Enter 0-{len(devices) - 1}: "))
        except ValueError:
            pass
    return devices[selection].address


def format_time(seconds):
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}"


def display(state: State):
    if state.dimensions_changed:
        sys.stdout.write("\033[2J\033[H")  # Clear screen
        sys.stdout.flush()
    else:
        sys.stdout.write("\033[5A")  # Move cursor up 5 lines

    print()

    heart_rate = f"{state.hr:3d}" if state.hr is not None else "---"
    print(f"💚  {heart_rate} BPM")

    max_hr = f"{state.max_hr:3d}" if state.max_hr is not None else "---"
    print(f"💛  {max_hr} BPM")

    elapsed = int(state.get_duration())
    time_formatted = format_time(elapsed)
    print(f"🕚{time_formatted.rjust(9)}")

    calories = int(state.calories)
    print(f"🍎{calories:5d} Cal")


def calories_per_minute(hr: int, profile: UserProfile) -> float:
    # For Men:
    # Calories/Minute = (-55.0969 + (0.6309 × HR) + (0.1988 × W) + (0.2017 × A)) / 4.184
    # For Women:
    # Calories/Minute = (-20.4022 + (0.4472 × HR) – (0.1263 × W) + (0.074 × A)) / 4.184
    w = profile.weight_kg
    a = profile.age
    if profile.sex == "m":
        return (-55.0969 + (0.6309 * hr) + (0.1988 * w) + (0.2017 * a)) / 4.184
    return (-20.4022 + (0.4472 * hr) - (0.1263 * w) + (0.074 * a)) / 4.184


async def start_loop(client: BleakClient, profile: UserProfile):
    start_time = last_calorie_time = time.time()
    state = State(start_time, get_terminal_size())
    await client.start_notify(HEART_RATE_MEASUREMENT_UUID, state.notification_handler)

    while True:
        current_time = time.time()
        state.current_time = current_time

        if state.last_notification_time is None:
            if current_time - start_time > NOTIFICATION_TIMEOUT_S:
                raise HRCliError(
                    f"No heart rate notifications received for {NOTIFICATION_TIMEOUT_S:.0f}s (device/Bluetooth likely unavailable)."
                )
        else:
            if current_time - state.last_notification_time > NOTIFICATION_TIMEOUT_S:
                raise HRCliError(
                    f"Heart rate notifications stopped for {NOTIFICATION_TIMEOUT_S:.0f}s (device/Bluetooth likely disconnected)."
                )

        if state.hr is not None:
            minutes_elapsed = (current_time - last_calorie_time) / 60.0
            state.calories += calories_per_minute(state.hr, profile) * minutes_elapsed
            last_calorie_time = current_time

        dimensions = get_terminal_size()
        if dimensions != state.screen_dimensions:
            state.dimensions_changed = True
            state.screen_dimensions = dimensions

        display(state)
        state.dimensions_changed = False
        duration = state.get_duration()
        await asyncio.sleep(max(0.01, 1.0 - (duration % 1.0)))


async def main(profile: UserProfile, include_unnamed: bool):
    try:
        address = await select_device(include_unnamed)

        print(f"Connecting to {address}...")

        async with BleakClient(address) as client:
            if not client.is_connected:
                raise HRCliError(f"Failed to connect to {address}")
            await start_loop(client, profile)
    except HRCliError as e:
        print(e)


if __name__ == "__main__":
    _args, _profile = parse_args()
    try:
        asyncio.run(main(_profile, _args.unnamed))
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("\nStopping...")
