# Heart Rate on Command

Bluetooth LE (BLE) heart rate monitor for command line.

Scans for nearby BLE devices, lets you pick one, then subscribes to Heart Rate Measurement notifications and prints:
- current HR (BPM)
- max HR observed so far
- elapsed time
- estimated calories (requires profile)

The script is designed to be compatible with a wide range of OS and heart rate monitoring device combinations. So far it has been tested on Linux and Mac with Garmin HRM200.

## Example Output

```
💚   58 BPM
💛   71 BPM
🕚  0:06:59
🍎   11 Cal
```

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Usage

Provide your profile either in compact form:
```bash
python3 monitor.py --profile 28m78
```

…or with explicit flags:
```bash
python3 monitor.py --age 28 --sex m --weight 78
```

Include unnamed devices in the scan list:
```bash
python3 monitor.py -u --profile 28m78
```

## Notes

- Make sure Bluetooth is enabled and the terminal/Python has permission to use Bluetooth.
- If HR notifications stop for ~10s, the script exits with an error message.
