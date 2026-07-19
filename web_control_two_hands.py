"""
Unified web control panel for the NextRobot Wok + Lingzu Dual Arm.
NextRobot 炒锅 + 灵心双臂 统一网页控制台。

Dependency-free: Python stdlib http.server backend (no Flask/NiceGUI/requests).
- Dual arm / two hands: drives the local controllers directly.
- Wok: talks to the NextRobot cloud API over urllib.

Run (with the project venv so the lbot SDK + controllers import):
    .venv/bin/python web_control.py
Then open  http://<this-pc-ip>:8090  from any device on the same network.

NOTE: this OWNS the dual-arm hardware (arm/CAN/serial). Do NOT run it at the
same time as the PyQt app (lingzu_main.py) — only one process can hold the arm.
"""
from __future__ import annotations

import json
import os
import signal
import ssl
import threading
import time
import urllib.request
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app_core.logger import get_logger
from hardware.dual_arm.dual_arm_controller import DualArmController, ArmSide
from hardware.dual_arm.linker_hand_controller import LinkerHandController, HandSide
from hardware.dual_arm.poses import DualArmPoseManager
from hardware.dual_arm.recorded_pose import RecordedPose
from hardware.plc_station import AXES, AUXILIARY, StationPlcController

logger = get_logger("web_control")

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 8090

try:
    with open(os.path.join(HERE, "config", "hardware_config.json"), encoding="utf-8") as f:
        _hardware_config = json.load(f)
except Exception:
    _hardware_config = {}

# ──────────────────────────────────────────────────────────────────────────
# Hardware singletons (this process owns the hardware while running)
# ──────────────────────────────────────────────────────────────────────────
ARM = DualArmController()
HAND = LinkerHandController()
POSES = DualArmPoseManager()
PLC = StationPlcController(_hardware_config.get("plc_station", {}))

_exec_stop = threading.Event()      # aborts a running pose-step execution
_exec_thread: threading.Thread | None = None
_last_hand_cmd: dict = {}
_exec_lock = threading.Lock()
_exec_state = {
    "id": 0,
    "name": None,
    "running": False,
    "completed": False,
    "stopped": False,
    "failed": False,
    "error": None,
    "started_at": None,
    "finished_at": None,
    "poses": 0,
}


# ──────────────────────────────────────────────────────────────────────────
# Wok cloud client (urllib; mirrors nextrobot_client without the requests dep)
# ──────────────────────────────────────────────────────────────────────────
def _load_wok_config():
    """Wok cloud credentials from config/wok_credentials.json or WOK_* env vars."""
    cfg = {"api_host": "https://api.nextrobot.com", "client_id": "",
           "client_secret": "", "restaurant_id": "", "machine_sn": ""}
    try:
        with open(os.path.join(HERE, "config", "wok_credentials.json"), encoding="utf-8") as f:
            cfg.update({k: v for k, v in json.load(f).items() if v})
    except Exception:
        pass
    for key, env in (("api_host", "WOK_API_HOST"), ("client_id", "WOK_CLIENT_ID"),
                     ("client_secret", "WOK_CLIENT_SECRET"),
                     ("restaurant_id", "WOK_RESTAURANT_ID"), ("machine_sn", "WOK_MACHINE_SN")):
        if os.environ.get(env):
            cfg[key] = os.environ[env]
    return cfg


class WokClient:
    def __init__(self, language: str = "en", timeout: float = 30.0):
        cfg = _load_wok_config()
        self.api_host = cfg["api_host"].rstrip("/")
        self.client_id = cfg["client_id"]
        self.client_secret = cfg["client_secret"]
        self.restaurant_id = cfg["restaurant_id"]
        self.machine_sn = cfg.get("machine_sn", "")   # optional preferred machine
        self.language = language
        self.timeout = timeout
        self._token: str | None = None
        self._ctx = ssl.create_default_context()

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.restaurant_id)

    def _req(self, method, path, body=None, params=None, auth=True):
        url = self.api_host + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Content-Type": "application/json", "Language": self.language,
                   "Accept": "application/json",
                   "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                                 "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}
        if auth:
            headers["Authorization"] = f"Bearer {self.get_token()}"
            headers["NextRobot-Restaurant-External-ID"] = self.restaurant_id
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=self.timeout, context=self._ctx) as resp:
            raw = resp.read().decode("utf-8", "ignore")
        return json.loads(raw) if raw else {}

    def get_token(self) -> str:
        if self._token:
            return self._token
        data = self._req("POST", "/integration/v1/authentication/login", auth=False, body={
            "clientId": self.client_id, "clientSecret": self.client_secret,
            "userAccessType": "NEXTROBOT_MACHINE_CLIENT",
        })
        tok = self._extract_token(data)
        if not tok:
            raise RuntimeError(f"No token in login response: {data}")
        self._token = tok
        return tok

    @staticmethod
    def _extract_token(d):
        if not isinstance(d, dict):
            return None
        for k in ("token", "accessToken", "access_token"):
            if isinstance(d.get(k), str):
                return d[k]
        return WokClient._extract_token(d.get("data")) if isinstance(d.get("data"), dict) else None

    def get_robots(self):
        return self._req("GET", "/integration/v1/humanoid/robots")

    def get_seasonings(self, robot_type="robby"):
        return self._req("GET", "/integration/v1/humanoid/seasonings", params={"robotType": robot_type})

    def get_command_status(self, cid):
        return self._req("GET", f"/integration/v1/humanoid/commands/{cid}")

    def send_command(self, sn, action_name, payload=None):
        body = {"sn": sn, "actionName": action_name}
        if payload is not None:
            body["payload"] = payload
        return self._req("POST", "/integration/v1/humanoid/commands", body=body)


WOK = WokClient()
WOK_ROBOT: dict = {}     # the connected robot (sn, name, robotType …)
WOK_SEASONINGS: list = []


# ──────────────────────────────────────────────────────────────────────────
# Dual-arm pose-step replay (smooth) — mirrors the GUI's smooth pipeline
# ──────────────────────────────────────────────────────────────────────────
def _pose_to_waypoint(p):
    if getattr(p, "pose_type", "") == "hand_only":
        return {"left": None, "right": None}
    if p.arm == "both":
        return {"left": list(p.joints) if p.joints else None,
                "right": list(p.right_joints) if p.right_joints else None}
    if p.arm == "left":
        return {"left": list(p.joints) if p.joints else None, "right": None}
    return {"left": None, "right": list(p.joints) if p.joints else None}


def _apply_pose_end_effectors(p):
    try:
        if HAND and HAND.is_ready():
            if p.arm == "both":
                if p.hand_positions:
                    HAND.set_finger_positions(HandSide.LEFT, [float(x) for x in p.hand_positions])
                if p.right_hand_positions:
                    HAND.set_finger_positions(HandSide.RIGHT, [float(x) for x in p.right_hand_positions])
            elif p.arm == "left" and p.hand_positions:
                HAND.set_finger_positions(HandSide.LEFT, [float(x) for x in p.hand_positions])
            elif p.arm == "right" and p.hand_positions:
                HAND.set_finger_positions(HandSide.RIGHT, [float(x) for x in p.hand_positions])
    except Exception as e:
        logger.debug("apply end-effectors failed: %s", e)


def _wait_end_effectors_settled(pose, hand_timeout=0.8):
    """Wait for hands to reach target — only when their command changed
    (so unchanged poses don't stall), capped by a short timeout, interruptible by stop."""
    # Hand fingers (per side)
    if HAND and HAND.is_ready():
        targets = []
        if pose.arm == "both":
            if pose.hand_positions:
                targets.append(("left", [float(x) for x in pose.hand_positions]))
            if pose.right_hand_positions:
                targets.append(("right", [float(x) for x in pose.right_hand_positions]))
        elif pose.arm == "left":
            if pose.hand_positions:
                targets.append(("left", [float(x) for x in pose.hand_positions]))
        else:
            if pose.hand_positions:
                targets.append(("right", [float(x) for x in pose.hand_positions]))
        for side, tgt in targets:
            if _last_hand_cmd.get(side) == tgt:
                continue
            _last_hand_cmd[side] = list(tgt)
            deadline = time.monotonic() + hand_timeout
            while not _exec_stop.is_set() and time.monotonic() < deadline:
                try:
                    real = HAND.get_finger_positions_real(side)
                except Exception:
                    break
                if real and all(abs(a - b) <= 15 for a, b in zip(real, tgt)):
                    break
                _exec_stop.wait(0.05)


def run_step_smooth(poses, speed, effort_limit):
    global _last_hand_cmd
    _last_hand_cmd = {}
    waypoints = [_pose_to_waypoint(p) for p in poses]

    def on_wp(idx):
        _apply_pose_end_effectors(poses[idx])
        # Wait for the hands to finish before the arm moves on.
        _wait_end_effectors_settled(poses[idx])

    prev = ARM._speed_factor
    ARM._speed_factor = speed
    try:
        ARM.smooth_replay(waypoints, speed_factor=speed, stop_event=_exec_stop,
                          on_waypoint=on_wp, effort_limit=effort_limit, hold_timeout=10.0)
    finally:
        ARM._speed_factor = prev


def run_step_blocking(poses, speed, delay):
    """Non-smooth replay: blocking move to each pose, pausing `delay` s between poses."""
    for i, p in enumerate(poses):
        if _exec_stop.is_set():
            return
        _apply_pose_end_effectors(p)
        if getattr(p, "pose_type", "") != "hand_only":
            try:
                if p.arm == "both" and p.joints and p.right_joints:
                    ARM.move_both_arms(list(p.joints), list(p.right_joints), speed=speed)
                elif p.arm == "left" and p.joints:
                    ARM.move_left_joints(list(p.joints), speed=speed)
                elif p.arm == "right" and p.joints:
                    ARM.move_right_joints(list(p.joints), speed=speed)
            except Exception as e:
                logger.error("blocking move failed: %s", e)
        if i < len(poses) - 1 and delay > 0:
            _exec_stop.wait(delay)


def _find_step(name):
    for s in POSES._steps:
        if (s.name or "").strip().lower() == (name or "").strip().lower():
            return s
    return None


def _load_initial_pose():
    """Load the dedicated startup poses from config/initial_pose.json (protected copy)."""
    path = os.path.join(HERE, "config", "initial_pose.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return [RecordedPose.from_dict(p) for p in data.get("poses", [])] or None
    except Exception as e:
        logger.warning("Failed to load initial pose: %s", e)
        return None


def _run_init_sequence(effort_limit=3.5):
    """Enable both arms -> ease to zero -> run the initial pose (smooth)."""
    try:
        logger.info("Web init: enabling both arms")
        ARM.enable_arm(ArmSide.LEFT, True)
        ARM.enable_arm(ArmSide.RIGHT, True)
        if _exec_stop.wait(1.5):
            return
        logger.info("Web init: easing to zero")
        ARM.smooth_replay([{"left": [0.0] * 7, "right": [0.0] * 7}],
                          speed_factor=0.5, stop_event=_exec_stop,
                          effort_limit=effort_limit, hold_timeout=10.0)
        if _exec_stop.is_set():
            return
        poses = _load_initial_pose()
        if not poses:
            logger.warning("Web init: no initial pose available; done after zero")
            return
        logger.info("Web init: running initial pose (%d poses) at speed 1.5", len(poses))
        run_step_smooth(poses, 1.5, effort_limit)
        logger.info("Web init: sequence complete")
    except Exception as e:
        logger.exception("Web init sequence failed: %s", e)


# ──────────────────────────────────────────────────────────────────────────
# API endpoint handlers — each returns a JSON-able dict
# ──────────────────────────────────────────────────────────────────────────
def _arm_busy() -> bool:
    return _exec_thread is not None and _exec_thread.is_alive()


def _now():
    return time.time()


def _execution_snapshot():
    with _exec_lock:
        snap = dict(_exec_state)
    snap["running"] = _arm_busy()
    return snap


def _start_execution(name, target, args=(), poses=0):
    global _exec_thread
    with _exec_lock:
        _exec_state.update({
            "id": int(_exec_state["id"]) + 1,
            "name": name,
            "running": True,
            "completed": False,
            "stopped": False,
            "failed": False,
            "error": None,
            "started_at": _now(),
            "finished_at": None,
            "poses": int(poses or 0),
        })
        exec_id = _exec_state["id"]

    def _runner():
        try:
            target(*args)
            failed = False
            err = None
        except Exception as e:
            logger.exception("execution %s failed: %s", name, e)
            failed = True
            err = str(e)
        with _exec_lock:
            if _exec_state["id"] == exec_id:
                stopped = bool(_exec_stop.is_set()) and not failed
                _exec_state.update({
                    "running": False,
                    "completed": not failed and not stopped,
                    "stopped": stopped,
                    "failed": failed,
                    "error": err,
                    "finished_at": _now(),
                })

    _exec_thread = threading.Thread(target=_runner, daemon=True)
    _exec_thread.start()
    return exec_id


def _read_arm_joints():
    def safe(fn, default=None):
        try:
            return fn()
        except Exception:
            return default
    try:
        ARM._update_positions()
    except Exception:
        pass
    left = safe(getattr(ARM, "get_left_joints", lambda: None), None)
    right = safe(getattr(ARM, "get_right_joints", lambda: None), None)
    if left is None:
        left = list(getattr(ARM, "_left_joints", []) or [])
    if right is None:
        right = list(getattr(ARM, "_right_joints", []) or [])
    return {
        "left": [round(float(x), 4) for x in left],
        "right": [round(float(x), 4) for x in right],
        "timestamp": _now(),
        "source": "lbot_state_monitor",
    }


def _read_hand_status():
    def hand(side):
        connected = False
        positions = None
        try:
            connected = bool(HAND.is_hand_connected(side))
        except Exception:
            connected = False
        try:
            positions = HAND.get_finger_positions_real(side)
        except Exception:
            positions = None
        if positions is None:
            attr = "_left_finger_positions" if side == "left" else "_right_finger_positions"
            positions = list(getattr(HAND, attr, []) or [])
        return {
            "connected": connected,
            "positions": [round(float(x), 1) for x in positions],
        }
    return {"left": hand("left"), "right": hand("right")}


def api_arm_joints(_):
    return {"ok": True, "joints": _read_arm_joints(), "execution": _execution_snapshot()}


def api_execution_status(_):
    return {"ok": True, "execution": _execution_snapshot()}


def api_status(_):
    """Aggregate live status of all components."""
    def safe(fn, default=None):
        try:
            return fn()
        except Exception:
            return default
    joints = _read_arm_joints()
    hands = _read_hand_status()
    return {
        "arm": {
            "connected": bool(safe(ARM.is_ready, False)),
            "ip": getattr(ARM, "_ip", ""),
            "left_enabled": bool(getattr(ARM, "_left_enabled", False)),
            "right_enabled": bool(getattr(ARM, "_right_enabled", False)),
            "moving": bool(getattr(ARM, "_is_moving", False)) or _arm_busy(),
            "left_joints": joints["left"],
            "right_joints": joints["right"],
            "joint_timestamp": joints["timestamp"],
            "torque": round((safe(ARM.get_effort_status, {}) or {}).get("max", 0.0), 2),
        },
        "hand": {
            "left": hands["left"]["connected"],
            "right": hands["right"]["connected"],
            "left_positions": hands["left"]["positions"],
            "right_positions": hands["right"]["positions"],
        },
        "wok": {
            "connected": bool(WOK_ROBOT),
            "name": WOK_ROBOT.get("name") if WOK_ROBOT else None,
            "sn": WOK_ROBOT.get("sn") if WOK_ROBOT else None,
        },
        "executing": _arm_busy(),
        "execution": _execution_snapshot(),
    }


def api_arm_connect(_):
    def _connect_all():
        try:
            ARM.connect()
        except Exception as e:
            logger.warning("arm connect failed: %s", e)
        # Best-effort: also bring up both hands on the same action.
        try:
            HAND.connect()
        except Exception as e:
            logger.debug("hand connect failed: %s", e)
    threading.Thread(target=_connect_all, daemon=True).start()
    return {"ok": True, "msg": "connecting"}


def api_arm_disconnect(_):
    ARM.disconnect()
    return {"ok": True}


def api_arm_enable(body):
    side = ArmSide.LEFT if body.get("side") == "left" else ArmSide.RIGHT
    enable = bool(body.get("enable", True))
    ok = ARM.enable_arm(side, enable)
    return {"ok": bool(ok)}


def api_arm_zero(_):
    if not ARM.is_ready():
        return {"ok": False, "msg": "arm not connected"}
    if _arm_busy():
        return {"ok": False, "msg": "busy"}
    _exec_stop.clear()
    exec_id = _start_execution(
        "zero",
        lambda: ARM.smooth_replay(
            [{"left": [0.0] * 7, "right": [0.0] * 7}], speed_factor=0.5,
            stop_event=_exec_stop),
        poses=1)
    return {"ok": True, "execution_id": exec_id}


def api_test_pose(_):
    """Run 'test_pose_1' with the same smooth replay settings as the initial pose."""
    if not ARM.is_ready():
        return {"ok": False, "msg": "arm not connected"}
    if _arm_busy():
        return {"ok": False, "msg": "busy"}
    step = _find_step("test_pose_1")
    if not step or not step.poses:
        return {"ok": False, "msg": "test_pose_1 step not found"}
    _exec_stop.clear()
    exec_id = _start_execution(
        "test_pose_1",
        run_step_smooth,
        args=(list(step.poses), 1.5, 3.5),
        poses=len(step.poses))
    return {"ok": True, "poses": len(step.poses), "execution_id": exec_id}


def api_arm_init(_):
    if not ARM.is_ready():
        return {"ok": False, "msg": "arm not connected"}
    if _arm_busy():
        return {"ok": False, "msg": "busy"}
    _exec_stop.clear()
    exec_id = _start_execution("initialize", _run_init_sequence)
    return {"ok": True, "execution_id": exec_id}


def api_arm_stop(_):
    _exec_stop.set()
    with _exec_lock:
        if _exec_state["running"]:
            _exec_state.update({"stopped": True, "completed": False})
    return {"ok": True}


def api_steps(_):
    return {"steps": POSES.list_steps()}


def api_run_step(body):
    if not ARM.is_ready():
        return {"ok": False, "msg": "arm not connected"}
    if _arm_busy():
        return {"ok": False, "msg": "busy"}
    step = _find_step(body.get("name", ""))
    if not step or not step.poses:
        return {"ok": False, "msg": "step not found / empty"}
    speed = float(body.get("speed", 0.5))
    effort_limit = body.get("effort_limit") or None
    if effort_limit:
        effort_limit = float(effort_limit)
    _exec_stop.clear()
    exec_id = _start_execution(
        body.get("name", ""),
        run_step_smooth,
        args=(list(step.poses), speed, effort_limit),
        poses=len(step.poses))
    return {"ok": True, "poses": len(step.poses), "execution_id": exec_id}


def api_hand_connect(body):
    side = body.get("side")
    if side in ("left", "right"):
        ok = HAND.connect_hand(side)
    else:
        ok = HAND.connect()
    return {"ok": bool(ok)}


def api_hand_set(body):
    """Set all fingers of a side to one value (0=closed .. 255=open)."""
    side = HandSide.LEFT if body.get("side") == "left" else HandSide.RIGHT
    val = int(body.get("value", 255))
    ok = HAND.set_finger_positions(side, [float(val)] * 6)
    return {"ok": bool(ok)}


# ---- Wok endpoints ----
def _wok_find(o, keys):
    """Recursively find the first value for any of `keys` in a nested dict/list."""
    if isinstance(o, dict):
        for k in keys:
            if o.get(k) is not None:
                return o[k]
        for v in o.values():
            r = _wok_find(v, keys)
            if r is not None:
                return r
    elif isinstance(o, list):
        for v in o:
            r = _wok_find(v, keys)
            if r is not None:
                return r
    return None


def _wok_probe(sn, tries=6, delay=0.6):
    """Return the machine's robotStatus if it responds (powered on & online), else None."""
    try:
        resp = WOK.send_command(sn, "GET ROBOT STATUS", None)
    except Exception:
        return None
    rs = _wok_find(resp, ["robotStatus"])
    if rs:
        return rs
    cid = _wok_find(resp, ["commandId", "command_id", "id"])
    if cid is None:
        return None
    for _ in range(tries):
        time.sleep(delay)
        try:
            r = WOK.get_command_status(cid)
        except Exception:
            return None
        rs = _wok_find(r, ["robotStatus"])
        if rs:
            return rs
    return None


def api_wok_connect(body):
    global WOK_ROBOT, WOK_SEASONINGS, WOK
    WOK.language = body.get("language", "en")
    if not WOK.configured:
        return {"ok": False, "msg": "Wok credentials not set — open Wok Setup and enter them", "needs_setup": True}
    try:
        WOK.get_token()
        robots = WOK.get_robots()
    except Exception as e:
        return {"ok": False, "msg": "Cloud login failed — check credentials and internet (%s)" % e}
    rlist = robots.get("robots", []) if isinstance(robots, dict) else []
    sn = str(body.get("sn") or WOK.machine_sn or "").strip()
    if sn:
        candidate = next((r for r in rlist if str(r.get("sn")) == sn), None) or {
            "sn": sn, "name": sn,
            "robotType": (rlist[0].get("robotType", "robby") if rlist else "robby")}
    elif rlist:
        candidate = rlist[0]
    else:
        return {"ok": False, "msg": "No woks registered to this account"}
    # Only report connected if the machine actually responds (powered on & online).
    rs = _wok_probe(candidate.get("sn"))
    if rs is None:
        WOK_ROBOT = {}
        return {"ok": False, "msg": "Wok not responding — make sure it is powered on and online"}
    WOK_ROBOT = candidate
    try:
        s = WOK.get_seasonings(WOK_ROBOT.get("robotType", "robby"))
        WOK_SEASONINGS = s.get("seasonings", []) if isinstance(s, dict) else []
    except Exception:
        WOK_SEASONINGS = []
    return {"ok": True, "robot": WOK_ROBOT, "seasonings": WOK_SEASONINGS, "status": rs}


def _read_wok_file():
    try:
        with open(os.path.join(HERE, "config", "wok_credentials.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def api_wok_config_get(_):
    cfg = _load_wok_config()
    return {"api_host": cfg["api_host"], "client_id": cfg["client_id"],
            "restaurant_id": cfg["restaurant_id"], "machine_sn": cfg.get("machine_sn", ""),
            "has_secret": bool(cfg["client_secret"])}


def api_wok_config_save(body):
    global WOK
    cur = _read_wok_file()
    out = {
        "api_host": (body.get("api_host") or cur.get("api_host") or "https://api.nextrobot.com").strip(),
        "client_id": (body.get("client_id") or "").strip(),
        "client_secret": ((body.get("client_secret") or "").strip() or cur.get("client_secret", "")),
        "restaurant_id": (body.get("restaurant_id") or "").strip(),
        "machine_sn": (body.get("machine_sn") or "").strip(),
    }
    path = os.path.join(HERE, "config", "wok_credentials.json")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(out, fh, indent=2, ensure_ascii=False)
    except Exception as e:
        return {"ok": False, "msg": str(e)}
    WOK = WokClient(language=WOK.language)
    return {"ok": True, "configured": WOK.configured}


def api_wok_seasonings(_):
    return {"seasonings": WOK_SEASONINGS}


def api_wok_action(body):
    if not WOK_ROBOT:
        return {"ok": False, "msg": "wok not connected"}
    resp = WOK.send_command(WOK_ROBOT.get("sn"), body["action"], body.get("payload"))
    return {"ok": True, "resp": resp}


def api_wok_command(body):
    cid = body.get("id")
    return {"resp": WOK.get_command_status(cid)}


def api_plc_map(_):
    return {"ok": True, **PLC.map_payload()}


def api_plc_connect(_):
    heartbeat = PLC.connect()
    return {"ok": True, "msg": "PLC connected", "plc_heartbeat": heartbeat}


def api_plc_status(_):
    return {"ok": True, **PLC.status()}


def api_plc_write(body):
    PLC.write(str(body["address"]), str(body["type"]), body.get("value"))
    return {"ok": True}


def api_plc_pulse(body):
    PLC.pulse(str(body["address"]), float(body.get("duration", 0.15)))
    return {"ok": True}


def api_plc_servo_move(body):
    target = body.get("target")
    PLC.move_servo(str(body["axis"]), int(body["position"]), None if target in (None, "") else float(target))
    return {"ok": True}


def api_plc_servo_speed(body):
    axis = AXES[str(body["axis"])]
    speed_type = str(body.get("speed_type", "manual"))
    if speed_type not in ("manual", "automatic"):
        raise ValueError("Servo speed type must be manual or automatic")
    offset = 17 if speed_type == "manual" else 19
    PLC.write(f"D{axis['command_base'] + offset}", "REAL", float(body["value"]))
    return {"ok": True}


def api_plc_servo_jog(body):
    axis = AXES[str(body["axis"])]
    direction = str(body["direction"])
    if direction not in ("negative", "positive"):
        raise ValueError("Servo jog direction must be negative or positive")
    bit = axis[f"{direction}_bit"]
    PLC.write(f"D{axis['command_base'] + 21}.{bit}", "BOOL", bool(body.get("active")))
    return {"ok": True}


def api_plc_servo_home(body):
    axis = AXES[str(body["axis"])]
    PLC.pulse(f"D{axis['command_base'] + 21}.2")
    return {"ok": True}


def api_plc_aux(body):
    item = AUXILIARY[str(body["device"])]
    action = int(body["action"])
    if action not in (0, 1):
        raise ValueError("Auxiliary action must be 0 or 1")
    PLC.pulse(item[3 + action])
    return {"ok": True}


def api_plc_master(body):
    action = str(body["action"])
    address = {"initialize": "D1801.2", "clear_faults": "D1801.3"}.get(action)
    if not address:
        raise ValueError("Unknown station master action")
    PLC.pulse(address)
    return {"ok": True}


ROUTES = {
    "/api/status": api_status,
    "/api/arm/connect": api_arm_connect,
    "/api/arm/disconnect": api_arm_disconnect,
    "/api/arm/enable": api_arm_enable,
    "/api/arm/zero": api_arm_zero,
    "/api/arm/init": api_arm_init,
    "/api/arm/test_pose": api_test_pose,
    "/api/arm/stop": api_arm_stop,
    "/api/arm/steps": api_steps,
    "/api/arm/joints": api_arm_joints,
    "/api/arm/run_step": api_run_step,
    "/api/execution/status": api_execution_status,
    "/api/hand/connect": api_hand_connect,
    "/api/hand/set": api_hand_set,
    "/api/wok/connect": api_wok_connect,
    "/api/wok/config_get": api_wok_config_get,
    "/api/wok/config_save": api_wok_config_save,
    "/api/wok/seasonings": api_wok_seasonings,
    "/api/wok/action": api_wok_action,
    "/api/wok/command": api_wok_command,
    "/api/plc/map": api_plc_map,
    "/api/plc/connect": api_plc_connect,
    "/api/plc/status": api_plc_status,
    "/api/plc/write": api_plc_write,
    "/api/plc/pulse": api_plc_pulse,
    "/api/plc/servo/move": api_plc_servo_move,
    "/api/plc/servo/speed": api_plc_servo_speed,
    "/api/plc/servo/jog": api_plc_servo_jog,
    "/api/plc/servo/home": api_plc_servo_home,
    "/api/plc/aux": api_plc_aux,
    "/api/plc/master": api_plc_master,
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def _send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, filename="web_control_two_hands_ui.html"):
        path = os.path.join(HERE, filename)
        try:
            with open(path, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            self._send_json({"error": str(e)}, 500)

    def do_GET(self):
        route = self.path.split("?")[0]
        if route in ("/", "/index.html"):
            return self._send_html("web_control_two_hands_ui.html")
        if route in ("/api-docs", "/docs", "/api"):
            return self._send_html("web_control_api_docs.html")
        if route in ("/vercel", "/vercel.html"):
            return self._send_html("web_control_vercel.html")
        fn = ROUTES.get(route)
        if fn:
            try:
                return self._send_json(fn({}))
            except Exception as e:
                logger.exception("GET %s failed", route)
                return self._send_json({"ok": False, "error": str(e)}, 500)
        self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        route = self.path.split("?")[0]
        fn = ROUTES.get(route)
        if not fn:
            return self._send_json({"error": "not found"}, 404)
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length).decode() or "{}") if length else {}
            return self._send_json(fn(body))
        except Exception as e:
            logger.exception("POST %s failed", route)
            return self._send_json({"ok": False, "error": str(e)}, 500)


def _graceful_shutdown():
    """On Ctrl+C: ease the arms to zero (contact limit on, hold+resume), then disable."""
    PLC.stop()
    for axis in AXES.values():
        for bit in (0, 1):
            try:
                PLC.write(f"D{axis['command_base'] + 21}.{bit}", "BOOL", False)
            except Exception:
                pass
    try:
        if not (ARM and ARM.is_ready()):
            return
        # Stop any running step and let it yield before we take over.
        _exec_stop.set()
        if _exec_thread and _exec_thread.is_alive():
            _exec_thread.join(timeout=3.0)
        _exec_stop.clear()
        logger.info("Shutdown: easing arms to zero (contact limit on)…")
        ARM.smooth_replay([{"left": [0.0] * 7, "right": [0.0] * 7}],
                          speed_factor=0.4, stop_event=_exec_stop,
                          effort_limit=3.5, hold_timeout=None)
        ARM.enable_arm(ArmSide.LEFT, False)
        ARM.enable_arm(ArmSide.RIGHT, False)
        logger.info("Shutdown: arms disabled.")
    except Exception as e:
        logger.warning("Graceful shutdown error: %s", e)


def main():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    logger.info("Web control panel on http://0.0.0.0:%d  (open from any device on the LAN)", PORT)
    print(f"\n  Web control panel:  http://localhost:{PORT}\n")

    # First Ctrl+C: gracefully ease arms to zero (contact-aware) and disable, then quit.
    # Second Ctrl+C: force-stop immediately.
    sigint = {"n": 0}

    def _sigint(signum, frame):
        sigint["n"] += 1
        if sigint["n"] == 1:
            print("\n  Ctrl+C: easing arms to zero & disabling… "
                  "(press Ctrl+C again to force-stop)")

            def _go():
                _graceful_shutdown()
                server.shutdown()
            threading.Thread(target=_go, daemon=True).start()
        else:
            print("\n  Force stop.")
            _exec_stop.set()      # abort the in-progress graceful move
            os._exit(130)
    signal.signal(signal.SIGINT, _sigint)

    try:
        server.serve_forever()
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
