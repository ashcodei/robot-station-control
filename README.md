# NextRobot Two-Hands Web Control

This repo contains the standalone web control panel for the AutoWok/Lingzu setup that uses two LinkerHands instead of the older gripper path. It is packaged from the working `New_Design_GUI` code so it can be pushed to a fresh Git repository without carrying the full desktop GUI, virtual environment, logs, or private credentials.

The main entry point is:

```bash
web_control_two_hands.py
```

The browser UI, API docs, and JSON API are served by the same Python process.

## Dependency Boundary

This repo is self-contained for the project code used by the two-hands web server: the web entry point, UI, API docs, configuration templates, recorded steps, controller modules, and the bundled lbot/LinkerHand SDK folders are all included.

It is not a zero-dependency appliance image. A target machine still needs Python, the packages in `requirements.txt`, Linux CAN/socket support for the hands, network access to the arm controller, and internet/cloud access for the NextRobot wok API. The real wok credentials are intentionally not committed; create `config/wok_credentials.json` locally or use the `WOK_*` environment variables.

## What Is Included

```text
.
├── web_control_two_hands.py          # HTTP server, robot/wok API handlers
├── web_control_two_hands_ui.html     # Browser control panel
├── web_control_api_docs.html         # Hosted API reference page
├── app_core/                         # Logging and lightweight shared app helpers
├── config/                           # Hardware settings and examples
├── data/dual_arm_steps/              # Recorded dual-arm steps used by replay
├── hardware/base_hardware.py         # Shared controller base class
├── hardware/dual_arm/                # Arm, hand, pose, and replay support
└── libs/                             # Bundled lbot and LinkerHand SDKs
```

The repo intentionally does not include:

- `.venv/`
- `logs/`
- `__pycache__/`
- private `config/wok_credentials.json`
- the original PyQt application files
- the old gripper web-control entry point

## Starting The Server

On the robot PC:

```bash
cd /home/cvlab/NextRobot_AutoWok_TwoHands_WebControl
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python web_control_two_hands.py
```

On the current lab machine, the server is usually run with the existing project virtual environment instead:

```bash
cd /home/cvlab/NextRobot_AutoWok_TwoHands_WebControl
.venv/bin/python web_control_two_hands.py
```

Open the UI from a browser on the same LAN:

```text
http://192.168.1.154:8090
```

Open the API docs:

```text
http://192.168.1.154:8090/api-docs
```

For an SSH session that should keep running after the terminal exits:

```bash
cd /home/cvlab/NextRobot_AutoWok_TwoHands_WebControl
nohup .venv/bin/python web_control_two_hands.py >/tmp/web_control_two_hands_run.log 2>&1 &
```

Check it:

```bash
ss -ltnp | grep ':8090 '
curl http://127.0.0.1:8090/api/execution/status
```

Stop it:

```bash
pkill -f web_control_two_hands.py
```

## Configuration

Hardware settings live in:

```text
config/hardware_config.json
```

The important values for this web control are:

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
  }
}
```

Wok cloud credentials should be kept out of Git. Create this file locally on the robot PC:

```text
config/wok_credentials.json
```

Use the example as a template:

```text
config/wok_credentials.example.json
```

The server also accepts environment variables:

```bash
export WOK_API_HOST=https://api.nextrobot.com
export WOK_CLIENT_ID=...
export WOK_CLIENT_SECRET=...
export WOK_RESTAURANT_ID=...
export WOK_MACHINE_SN=...
```

## Arms

The dual arms are handled by `hardware/dual_arm/dual_arm_controller.py`. That controller wraps the bundled lbot SDK in:

```text
libs/api_lk73_v1.0.1/Python
```

When the browser calls `POST /api/arm/connect`, the server opens a connection to the controller IP in `hardware_config.json`. Once connected, the lbot state monitor callback continuously updates the latest joint state for both arms. The web UI and API read from that live state cache.

Useful telemetry endpoints:

```text
GET /api/status
GET /api/arm/joints
```

Joint values are reported in radians. Each arm has seven joints:

```json
{
  "left": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
  "right": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
}
```

Recorded step playback uses `smooth_replay(...)`, which streams joint targets through `joint_follow`. The dedicated test-pose path uses blocking moves pose by pose, which is easier to watch during bring-up.

Every movement started by the web server is tracked:

```text
GET /api/execution/status
```

Clients should poll that endpoint and wait until `execution.running` becomes `false`. The final state is one of `completed`, `stopped`, or `failed`.

## Hands

The two hands are handled by `hardware/dual_arm/linker_hand_controller.py`, using the bundled LinkerHand SDK:

```text
libs/linkerhand-python-sdk-main
```

Both hands use the CAN interface configured in `hardware_config.json`, currently `can0`.

Connect one or both hands:

```text
POST /api/hand/connect
```

Examples:

```json
{"side": "left"}
{"side": "right"}
{}
```

Set all six fingers on one hand:

```text
POST /api/hand/set
```

Examples:

```json
{"side": "left", "value": 255}
{"side": "right", "value": 0}
```

For the LinkerHands, `255` is open and `0` is closed. Recorded left-hand and right-hand positions are applied during step replay. Recorded gripper fields from older pose files are ignored by this server.

## Wok

The web control talks to the wok through the NextRobot cloud API. It does not use the local Modbus RTU wok controller from the larger desktop application.

The flow is:

1. Load credentials from `config/wok_credentials.json` or `WOK_*` environment variables.
2. Log in to the NextRobot API and cache the bearer token in memory.
3. Select the configured machine serial number, or the first robot returned by the account.
4. Probe the machine with `GET ROBOT STATUS`.
5. Load seasonings for the selected robot type.

The general command endpoint is:

```text
POST /api/wok/action
```

Examples:

```json
{"action": "GET ROBOT STATUS", "payload": null}
{"action": "START HEATING", "payload": {"temperature": 210}}
{"action": "ROTATE WOK", "payload": {"speed": 1500, "direction": "clockwise"}}
{"action": "TILT WOK", "payload": {"angle": 45}}
{"action": "DISPENSE SEASONING", "payload": {"seasonings": [{"id": 1, "weight": 10}]}}
```

If the cloud returns a command id, poll:

```text
POST /api/wok/command
```

with:

```json
{"id": "command-id"}
```

## Recorded Steps

Recorded dual-arm steps are loaded from:

```text
data/dual_arm_steps/dual_arm_poses.json
```

The web UI asks for the step list with:

```text
GET /api/arm/steps
```

Run a step:

```text
POST /api/arm/run_step
```

Example:

```json
{
  "name": "test_pose_1",
  "speed": 1.5,
  "effort_limit": 3.5
}
```

The replay code converts each recorded pose into left/right joint waypoints, streams the arm motion, and applies hand commands at the waypoints.

## API Reference

Run the server and open:

```text
http://192.168.1.154:8090/api-docs
```

That page includes payloads, response examples, and small client snippets.

## Before Pushing

Check that no private files were added:

```bash
git status --short
git check-ignore -v config/wok_credentials.json
```

The credentials file should be ignored. Commit the example credentials file, not the real one.

## Safety

This server has no authentication layer. Keep it on a trusted lab network.

Do not run multiple hardware owners at once. If the PyQt GUI is connected to the same arms or CAN interface, stop it before starting this server.

Movement endpoints operate real hardware. Keep the workspace clear before calling initialization, zero, test pose, or recorded step replay.
