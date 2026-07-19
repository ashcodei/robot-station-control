# Robot Station Control

Standalone web control panel for the NextRobot AutoWok station, Lingzu dual
arms, two LinkerHands, and the Omron station PLC. One Python process serves the
browser UI and JSON API on port `8090`.

> **Hardware safety:** this application can move real machinery. Keep the work
> area clear, verify emergency-stop operation, and commission one subsystem at
> a time. Do not expose this unauthenticated server to an untrusted network.

## Included subsystems

- Lingzu dual-arm connection, enable/disable, homing, recorded poses, and live
  joint/torque feedback
- Left and right LinkerHand connection, commands, and position feedback
- NextRobot cloud wok controls and seasoning commands
- Omron FINS/UDP station PLC controls in English:
  - robot lift and traverse axes
  - left and right refrigerator-door axes
  - hold-to-jog, speed, homing, current position, enable, and alarm state
  - rotation motor, service hatches, pump, fan, purifier, valve, garbage
    disposal, and wastewater processor
  - initialization, fault reset, liquid levels, heartbeat, and alarms
  - complete 497-register revised-workbook transcription in Advanced I/O

The PLC's eight unnamed position slots remain only in Advanced I/O. The vendor
spreadsheet does not define their purpose, units, limits, or safe values, so
they are not normal operator controls.

The revised sheet labels 64 reserved, 4-byte servo slots as `Reserved REAL`
while its data-type column says `BOOL`. The code treats those word-addressed
slots as `REAL`, consistent with their label and size; they remain hidden unless
reserved Advanced I/O is explicitly shown and unlocked. Confirm this vendor
sheet inconsistency before using those reserved addresses.

## Repository layout

```text
web_control_two_hands.py          HTTP server and API handlers
web_control_two_hands_ui.html     Browser control panel
web_control_api_docs.html         API reference served at /api-docs
hardware/plc_station.py           FINS/UDP client and register map
hardware/dual_arm/                Arm and LinkerHand controllers
config/hardware_config.json       Non-secret hardware configuration
config/wok_credentials.example.json
data/dual_arm_steps/              Recorded movement data
libs/                             Bundled vendor SDKs
scripts/setup_linux.sh            Linux bootstrap helper
tests/                            PLC protocol and browser checks
```

Runtime logs, virtual environments, caches, local wok credentials, and editor
files are ignored by Git.

## Requirements

- Linux x86-64 robot workstation
- Python 3 with `venv`
- Node.js only for the optional browser syntax test
- Network access to the arm, PLC, and NextRobot cloud API
- SocketCAN interface for the LinkerHands
- Packages in `requirements.txt`

## Fresh Linux installation

```bash
git clone https://github.com/ashcodei/robot-station-control.git
cd robot-station-control
bash scripts/setup_linux.sh
```

The setup script repairs the bundled `liblbot_api.so` link when Git or ZIP
extraction has materialized it as a 20-byte text placeholder, creates `.venv`,
and installs the requirements. It does not configure networking or start the
application.

### Configure SocketCAN

Bring up the hand CAN interface before starting the server:

```bash
sudo ip link set can0 down 2>/dev/null || true
sudo ip link set can0 up type can bitrate 1000000
ip -details link show can0
```

The bundled LinkerHand SDK reads its SocketCAN sudo password from
`libs/linkerhand-python-sdk-main/LinkerHand/config/setting.yaml`. Review that
workstation-specific value before deployment.

## Hardware configuration

Edit `config/hardware_config.json` for the workstation:

```json
{
  "dual_arm": {
    "ip": "192.168.10.21",
    "port": 8080,
    "speed_factor": 0.3
  },
  "linker_hand": {
    "can_interface": "can0",
    "baudrate": 1000000,
    "left_hand_id": 1,
    "right_hand_id": 2
  },
  "plc_station": {
    "protocol": "FINS_UDP",
    "host": "192.168.250.10",
    "port": 9600,
    "destination_node": 10,
    "source_node": 0,
    "timeout": 1.0,
    "real_word_order": "little",
    "heartbeat_enabled": true,
    "heartbeat_interval": 1.0
  }
}
```

`source_node: 0` derives the FINS source node from the last octet of the local
address used to reach the PLC. Confirm the source node, float word order, pulse
behavior, units, ranges, and interlocks with the PLC vendor before commissioning.

The workstation needs a working route to `192.168.250.10`. A disconnected
Ethernet link or route through Wi-Fi produces `TimeoutError: timed out`:

```bash
ip -br address
ip route get 192.168.250.10
ping -c 2 192.168.250.10
```

## Wok credentials

Real credentials must not be committed:

```bash
cp config/wok_credentials.example.json config/wok_credentials.json
```

Fill the ignored local file, or use environment variables:

```bash
export WOK_API_HOST=https://api.nextrobot.com
export WOK_CLIENT_ID=...
export WOK_CLIENT_SECRET=...
export WOK_RESTAURANT_ID=...
export WOK_MACHINE_SN=...
```

## Start and stop

```bash
.venv/bin/python web_control_two_hands.py
```

Open `http://<workstation-ip>:8090` or
`http://<workstation-ip>:8090/api-docs`.

For a background session:

```bash
nohup .venv/bin/python web_control_two_hands.py \
  >/tmp/robot-station-control.log 2>&1 &
```

Check and stop:

```bash
ss -ltnp | grep ':8090 '
curl http://127.0.0.1:8090/api/status
pkill -f web_control_two_hands.py
```

Do not run another application that owns the same arm or CAN hardware.

## PLC startup behavior

Starting the server does not command PLC outputs. The UI initially performs
status reads. **Connect PLC** starts the host heartbeat write to `D1802`; it
does not initialize or move equipment.

- Jog commands are written only while a jog button is held.
- Home, initialization, and auxiliary commands require confirmation.
- Auxiliary commands are currently 150 ms pulses; confirm this with the vendor.
- Advanced I/O writes are locked in the browser by default.
- Existing PLC output or sequence state is not reset when the app opens.

For initial commissioning, keep drives disabled or the emergency stop engaged,
verify read-only feedback, and test one command at a time.

## PLC API

The full reference is at `/api-docs`.

```text
GET  /api/plc/map
GET  /api/plc/status
POST /api/plc/connect
POST /api/plc/servo/speed
POST /api/plc/servo/jog
POST /api/plc/servo/home
POST /api/plc/aux
POST /api/plc/master
POST /api/plc/write
POST /api/plc/pulse
```

Advanced writes are restricted to the workbook-derived host-to-PLC allowlist.

## Tests

```bash
.venv/bin/python -m unittest discover -s tests -v
node tests/check_ui.mjs
.venv/bin/python -m py_compile web_control_two_hands.py hardware/plc_station.py
git diff --check
```

PLC unit tests use a local fake UDP server and do not move hardware.

## Preparing a GitHub update

Before committing:

```bash
git status --short
git diff --check
git diff --stat
git check-ignore -v config/wok_credentials.json
git grep -n -i -E 'password[[:space:]]*[:=]|client_secret[[:space:]]*[:=]'
```

Review every match: placeholder field names are expected; real secrets are not.
Then create a branch, commit, and push:

```bash
git switch -c codex/station-plc-controls
git add README.md .gitattributes scripts tests hardware/plc_station.py \
  config/hardware_config.json web_control_two_hands.py \
  web_control_two_hands_ui.html web_control_api_docs.html \
  libs/linkerhand-python-sdk-main/LinkerHand/config/setting.yaml
git status --short
git commit -m "Add English station PLC controls"
git push -u origin codex/station-plc-controls
```

Open a pull request and merge it after review and hardware commissioning.
