"""Omron FINS/UDP controls for the B2 robot station PLC.

The register layout in this module is an English transcription of
``交互信息表.xlsx``.  It deliberately uses only the Python standard library so
the existing web-control deployment does not need another runtime package.
"""
from __future__ import annotations

import socket
import struct
import threading
import time
from dataclasses import dataclass
from typing import Any


AXES = {
    "robot_lift": {
        "name": "Robot Lift",
        "command_base": 1000,
        "status_base": 5000,
        "negative": "Down",
        "positive": "Up",
    },
    "robot_traverse": {
        "name": "Robot Traverse",
        "command_base": 1500,
        "status_base": 5500,
        "negative": "Left",
        "positive": "Right",
    },
    "refrigerator_left_door": {
        "name": "Refrigerator Left Door",
        "command_base": 2000,
        "status_base": 6000,
        "negative": "Left",
        "positive": "Right",
    },
    "refrigerator_right_door": {
        "name": "Refrigerator Right Door",
        "command_base": 2500,
        "status_base": 6500,
        "negative": "Left",
        "positive": "Right",
    },
}

AUXILIARY = {
    "robot_rotation": ("Robot Rotation", "Forward", "Reverse", "D3000.0", "D3000.1", "D7000.0", "D7000.1"),
    "service_hatch_inner": ("Inner Service Hatch", "Open", "Close", "D3000.2", "D3000.3", "D7000.2", "D7000.3"),
    "service_hatch_outer": ("Outer Service Hatch", "Open", "Close", "D3000.4", "D3000.5", "D7000.4", "D7000.5"),
    "water_pump": ("Water Pump", "On", "Off", "D3000.6", "D3000.7", "D7000.6", "D7000.7"),
    "fan": ("Fan", "On", "Off", "D3000.8", "D3000.9", "D7000.8", "D7000.9"),
    "purifier": ("Purifier", "On", "Off", "D3000.10", "D3000.11", "D7000.10", "D7000.11"),
    "directional_valve": ("Directional Valve", "Open", "Close", "D3000.12", "D3000.13", "D7000.12", "D7000.13"),
    "garbage_disposal": ("Garbage Disposal", "On", "Off", "D3000.14", "D3000.15", "D7000.14", "D7000.15"),
    "wastewater_processor": ("Wastewater Processor", "On", "Off", "D3001.0", "D3001.1", "D7001.0", "D7001.1"),
}

ALARMS = {
    "D7024.0": "EIP communication fault",
    "D7024.1": "User fault",
    "D7024.2": "PLC fault",
    "D7024.3": "I/O bus fault",
    "D7024.4": "Motion-control fault",
    "D7024.5": "EtherCAT fault",
    "D7025.0": "SV1 robot lift Z1 communication lost",
    "D7025.1": "SV2 robot lift Z2 communication lost",
    "D7025.2": "SV3 robot traverse X communication lost",
    "D7025.3": "SV4 refrigerator door A axis communication lost",
    "D7025.4": "SV5 refrigerator door B axis communication lost",
    "D7025.5": "Safety relay output fault",
    "D7025.6": "Robot lift negative limit fault",
    "D7025.7": "Robot lift positive limit fault",
    "D7025.8": "SV1 robot lift Z1 torque limit exceeded",
    "D7025.9": "SV2 robot lift Z2 torque limit exceeded",
    "D7025.10": "Host heartbeat fault",
    "D7026.0": "SV1 robot lift Z1 servo fault",
    "D7026.1": "SV2 robot lift Z2 servo fault",
    "D7026.2": "SV3 robot traverse X servo fault",
    "D7026.3": "SV4 refrigerator door A servo fault",
    "D7026.4": "SV5 refrigerator door B servo fault",
    "D7027.0": "SV1 robot lift Z1 negative limit",
    "D7027.1": "SV2 robot lift Z2 negative limit",
    "D7027.2": "SV3 robot traverse X negative limit",
    "D7027.3": "SV4 refrigerator door A negative limit",
    "D7027.4": "SV5 refrigerator door B negative limit",
    "D7028.0": "SV1 robot lift Z1 positive limit",
    "D7028.1": "SV2 robot lift Z2 positive limit",
    "D7028.2": "SV3 robot traverse X positive limit",
    "D7028.3": "SV4 refrigerator door A positive limit",
    "D7028.4": "SV5 refrigerator door B positive limit",
    "D7029.0": "SV1 robot lift Z1 not enabled",
    "D7029.1": "SV2 robot lift Z2 not enabled",
    "D7029.2": "SV3 robot traverse X not enabled",
    "D7029.3": "SV4 refrigerator door A not enabled",
    "D7029.4": "SV5 refrigerator door B not enabled",
    "D7030.0": "SV1 robot lift Z1 not homed",
    "D7030.1": "SV2 robot lift Z2 not homed",
    "D7030.2": "SV3 robot traverse X not homed",
    "D7030.3": "SV4 refrigerator door A not homed",
    "D7030.4": "SV5 refrigerator door B not homed",
}


def parse_address(address: str) -> tuple[int, int | None]:
    """Return a DM word and optional bit from an address such as D1037.2."""
    value = address.strip().upper()
    if not value.startswith("D"):
        raise ValueError(f"Only DM addresses are supported: {address}")
    parts = value[1:].split(".", 1)
    word = int(parts[0])
    bit = int(parts[1]) if len(parts) == 2 else None
    if not 0 <= word <= 32767 or bit is not None and not 0 <= bit <= 15:
        raise ValueError(f"Invalid DM address: {address}")
    return word, bit


@dataclass(frozen=True)
class Register:
    address: str
    name: str
    data_type: str
    direction: str
    group: str
    reserved: bool = False

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def build_register_catalog() -> list[Register]:
    registers: list[Register] = []
    for key, axis in AXES.items():
        group = axis["name"]
        cb, sb = axis["command_base"], axis["status_base"]
        for position in range(1, 17):
            bit = position - 1
            registers.extend((
                Register(f"D{cb}.{bit}", f"Position {position} trigger", "BOOL", "to_plc", group),
                Register(f"D{cb + 1 + bit * 2}", f"Position {position} target", "REAL", "to_plc", group),
                Register(f"D{sb}.{bit}", f"Position {position} reached", "BOOL", "from_plc", group),
                Register(f"D{sb + 1}.{bit}", f"Position {position} moving", "BOOL", "from_plc", group),
            ))
        registers.extend((
            Register(f"D{cb + 33}", "Manual speed", "REAL", "to_plc", group),
            Register(f"D{cb + 35}", "Automatic speed", "REAL", "to_plc", group),
            Register(f"D{cb + 37}.0", f"Jog {axis['negative'].lower()}", "BOOL", "to_plc", group),
            Register(f"D{cb + 37}.1", f"Jog {axis['positive'].lower()}", "BOOL", "to_plc", group),
            Register(f"D{cb + 37}.2", "Home trigger", "BOOL", "to_plc", group),
            Register(f"D{sb + 2}", "Current position", "REAL", "from_plc", group),
            Register(f"D{sb + 4}.0", "Homed", "BOOL", "from_plc", group),
            Register(f"D{sb + 4}.1", "Enabled", "BOOL", "from_plc", group),
            Register(f"D{sb + 4}.2", "Axis alarm", "BOOL", "from_plc", group),
        ))
        for bit in range(16):
            registers.extend((
                Register(f"D{cb + 38}.{bit}", f"Reserved command bit {bit}", "BOOL", "to_plc", group, True),
                Register(f"D{sb + 5}.{bit}", f"Reserved status bit {bit}", "BOOL", "from_plc", group, True),
            ))
        for index in range(16):
            registers.extend((
                Register(f"D{cb + 39 + index * 2}", f"Reserved command real {index + 1}", "REAL", "to_plc", group, True),
                Register(f"D{sb + 6 + index * 2}", f"Reserved status real {index + 1}", "REAL", "from_plc", group, True),
            ))

    for item in AUXILIARY.values():
        name, action_a, action_b, command_a, command_b, status_a, status_b = item
        registers.extend((
            Register(command_a, action_a, "BOOL", "to_plc", name),
            Register(command_b, action_b, "BOOL", "to_plc", name),
            Register(status_a, f"{action_a} reached", "BOOL", "from_plc", name),
            Register(status_b, f"{action_b} reached", "BOOL", "from_plc", name),
        ))
    registers.extend((
        Register("D3001.2", "Initialize station", "BOOL", "to_plc", "Station Master"),
        Register("D3001.3", "Clear faults", "BOOL", "to_plc", "Station Master"),
        Register("D3002", "Host heartbeat", "INT", "to_plc", "Station Master"),
        Register("D7001.2", "Initialization in progress", "BOOL", "from_plc", "Station Master"),
        Register("D7001.3", "Station fault active", "BOOL", "from_plc", "Station Master"),
        Register("D7001.4", "Initialization complete", "BOOL", "from_plc", "Station Master"),
        Register("D7002", "Liquid level 1 height", "REAL", "from_plc", "Station Master"),
        Register("D7004", "Liquid level 2 height", "REAL", "from_plc", "Station Master"),
        Register("D7006", "PLC heartbeat", "INT", "from_plc", "Station Master"),
    ))
    for bit in range(16):
        registers.append(Register(f"D3003.{bit}", f"Reserved master command bit {bit}", "BOOL", "to_plc", "Station Master", True))
        registers.append(Register(f"D7007.{bit}", f"Reserved master status bit {bit}", "BOOL", "from_plc", "Station Master", True))
    for word in range(3004, 3020):
        registers.append(Register(f"D{word}", f"Reserved master command integer D{word}", "INT", "to_plc", "Station Master", True))
    for word in range(7008, 7024):
        registers.append(Register(f"D{word}", f"Reserved master status integer D{word}", "INT", "from_plc", "Station Master", True))
    for word in range(7024, 7032):
        for bit in range(16):
            address = f"D{word}.{bit}"
            registers.append(Register(address, ALARMS.get(address, "Reserved alarm bit"), "BOOL", "from_plc", "Alarms", address not in ALARMS))
    return registers


REGISTER_CATALOG = build_register_catalog()
REGISTER_BY_ADDRESS = {register.address: register for register in REGISTER_CATALOG}


class FinsUdpClient:
    """Small, thread-safe FINS/UDP DM-memory client."""

    def __init__(self, host: str, port: int = 9600, destination_node: int = 10,
                 source_node: int = 0, timeout: float = 1.0,
                 real_word_order: str = "little"):
        self.host = host
        self.port = int(port)
        self.destination_node = int(destination_node)
        self.source_node = int(source_node)
        self.timeout = float(timeout)
        self.real_word_order = real_word_order
        self._sid = 0
        self._lock = threading.Lock()

    def _next_sid(self) -> int:
        self._sid = (self._sid + 1) & 0xFF
        return self._sid

    def _request(self, command: bytes) -> bytes:
        with self._lock:
            sid = self._next_sid()
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(self.timeout)
            try:
                sock.connect((self.host, self.port))
                source_node = self.source_node
                if not source_node:
                    source_node = int(sock.getsockname()[0].rsplit(".", 1)[-1])
                header = bytes((0x80, 0x00, 0x02, 0x00, self.destination_node,
                                0x00, 0x00, source_node, 0x00, sid))
                sock.send(header + command)
                response = sock.recv(4096)
            finally:
                sock.close()
        if len(response) < 14:
            raise ConnectionError("Short FINS response")
        if response[9] != sid:
            raise ConnectionError("FINS service ID mismatch")
        end_code = int.from_bytes(response[12:14], "big")
        if end_code:
            raise RuntimeError(f"FINS end code 0x{end_code:04X}")
        return response[14:]

    @staticmethod
    def _memory_command(code: bytes, address: str, count: int, payload: bytes = b"") -> bytes:
        word, bit = parse_address(address)
        area = 0x02 if bit is not None else 0x82
        return code + bytes((area,)) + word.to_bytes(2, "big") + bytes((bit or 0,)) + count.to_bytes(2, "big") + payload

    def read_bool(self, address: str) -> bool:
        data = self._request(self._memory_command(b"\x01\x01", address, 1))
        if not data:
            raise ConnectionError("FINS boolean read returned no data")
        return bool(data[0])

    def read_words(self, address: str, count: int = 1) -> list[int]:
        data = self._request(self._memory_command(b"\x01\x01", address, count))
        if len(data) < count * 2:
            raise ConnectionError("FINS word read returned too little data")
        return list(struct.unpack(f">{count}H", data[:count * 2]))

    def read_int(self, address: str) -> int:
        value = self.read_words(address, 1)[0]
        return value - 0x10000 if value & 0x8000 else value

    def read_real(self, address: str) -> float:
        words = self.read_words(address, 2)
        if self.real_word_order == "little":
            words.reverse()
        return struct.unpack(">f", struct.pack(">2H", *words))[0]

    def write_bool(self, address: str, value: bool) -> None:
        self._request(self._memory_command(b"\x01\x02", address, 1, bytes((1 if value else 0,))))

    def write_int(self, address: str, value: int) -> None:
        if not -32768 <= int(value) <= 65535:
            raise ValueError("INT must be between -32768 and 65535")
        payload = struct.pack(">H", int(value) & 0xFFFF)
        self._request(self._memory_command(b"\x01\x02", address, 1, payload))

    def write_real(self, address: str, value: float) -> None:
        words = list(struct.unpack(">2H", struct.pack(">f", float(value))))
        if self.real_word_order == "little":
            words.reverse()
        self._request(self._memory_command(b"\x01\x02", address, 2, struct.pack(">2H", *words)))


class StationPlcController:
    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.client = FinsUdpClient(
            config.get("host", "192.168.250.10"),
            config.get("port", 9600),
            config.get("destination_node", 10),
            config.get("source_node", 0),
            config.get("timeout", 1.0),
            config.get("real_word_order", "little"),
        )
        self.connected = False
        self.last_error: str | None = None
        self.last_seen: float | None = None
        self._heartbeat_stop = threading.Event()
        self._heartbeat_thread: threading.Thread | None = None

    def _success(self) -> None:
        self.connected = True
        self.last_error = None
        self.last_seen = time.time()

    def connect(self) -> int:
        try:
            heartbeat = self.client.read_int("D7006")
            self._success()
            self.start_heartbeat()
            return heartbeat
        except Exception as exc:
            self.connected = False
            self.last_error = str(exc)
            raise

    def start_heartbeat(self) -> None:
        if not self.config.get("heartbeat_enabled", True):
            return
        if self._heartbeat_thread and self._heartbeat_thread.is_alive():
            return
        self._heartbeat_stop.clear()

        def run() -> None:
            counter = 0
            while not self._heartbeat_stop.wait(float(self.config.get("heartbeat_interval", 1.0))):
                try:
                    counter = (counter + 1) & 0x7FFF
                    self.client.write_int("D3002", counter)
                    self._success()
                except Exception as exc:
                    self.connected = False
                    self.last_error = str(exc)

        self._heartbeat_thread = threading.Thread(target=run, daemon=True, name="plc-heartbeat")
        self._heartbeat_thread.start()

    def stop(self) -> None:
        self._heartbeat_stop.set()

    def pulse(self, address: str, duration: float = 0.15) -> None:
        self.write(address, "BOOL", True)
        time.sleep(max(0.02, min(float(duration), 2.0)))
        self.write(address, "BOOL", False)

    def write(self, address: str, data_type: str, value: Any) -> None:
        register = REGISTER_BY_ADDRESS.get(address.upper())
        if not register or register.direction != "to_plc":
            raise ValueError(f"Address is not writable from the host: {address}")
        if register.data_type != data_type.upper():
            raise ValueError(f"{address} is {register.data_type}, not {data_type}")
        if register.data_type == "BOOL":
            self.client.write_bool(register.address, bool(value))
        elif register.data_type == "REAL":
            self.client.write_real(register.address, float(value))
        else:
            self.client.write_int(register.address, int(value))
        self._success()

    def move_servo(self, axis_key: str, position: int, target: float | None = None) -> None:
        axis = AXES[axis_key]
        if not 1 <= int(position) <= 16:
            raise ValueError("Position must be 1 through 16")
        bit = int(position) - 1
        if target is not None:
            self.write(f"D{axis['command_base'] + 1 + bit * 2}", "REAL", target)
        self.pulse(f"D{axis['command_base']}.{bit}")

    def status(self) -> dict[str, Any]:
        try:
            axes = {}
            for key, axis in AXES.items():
                base = axis["status_base"]
                reached, moving = self.client.read_words(f"D{base}", 2)
                current = self.client.read_real(f"D{base + 2}")
                flags = self.client.read_words(f"D{base + 4}", 1)[0]
                axes[key] = {
                    "name": axis["name"],
                    "current_position": round(current, 4),
                    "homed": bool(flags & 1),
                    "enabled": bool(flags & 2),
                    "alarm": bool(flags & 4),
                    "reached": [bool(reached & (1 << bit)) for bit in range(16)],
                    "moving": [bool(moving & (1 << bit)) for bit in range(16)],
                }
            aux0, master = self.client.read_words("D7000", 2)
            auxiliary = {}
            for key, item in AUXILIARY.items():
                name, action_a, action_b, _, _, status_a, status_b = item
                wa, ba = parse_address(status_a)
                wb, bb = parse_address(status_b)
                word_a = aux0 if wa == 7000 else master
                word_b = aux0 if wb == 7000 else master
                auxiliary[key] = {
                    "name": name,
                    "actions": [action_a, action_b],
                    "states": [bool(word_a & (1 << ba)), bool(word_b & (1 << bb))],
                }
            level_1 = self.client.read_real("D7002")
            level_2 = self.client.read_real("D7004")
            plc_heartbeat = self.client.read_int("D7006")
            alarm_words = self.client.read_words("D7024", 8)
            active_alarms = [
                {"address": address, "name": name}
                for address, name in ALARMS.items()
                if alarm_words[parse_address(address)[0] - 7024] & (1 << parse_address(address)[1])
            ]
            self._success()
            return {
                "connected": True,
                "host": self.client.host,
                "port": self.client.port,
                "last_seen": self.last_seen,
                "axes": axes,
                "auxiliary": auxiliary,
                "master": {
                    "initializing": bool(master & (1 << 2)),
                    "fault": bool(master & (1 << 3)),
                    "initialized": bool(master & (1 << 4)),
                    "liquid_level_1": round(level_1, 4),
                    "liquid_level_2": round(level_2, 4),
                    "plc_heartbeat": plc_heartbeat,
                },
                "active_alarms": active_alarms,
            }
        except Exception as exc:
            self.connected = False
            self.last_error = str(exc)
            return {
                "connected": False,
                "host": self.client.host,
                "port": self.client.port,
                "error": self.last_error,
                "axes": {},
                "auxiliary": {},
                "master": {},
                "active_alarms": [],
            }

    def map_payload(self) -> dict[str, Any]:
        return {
            "protocol": "FINS/UDP",
            "host": self.client.host,
            "port": self.client.port,
            "destination_node": self.client.destination_node,
            "axes": AXES,
            "auxiliary": {
                key: {
                    "name": item[0], "actions": [item[1], item[2]],
                    "commands": [item[3], item[4]], "statuses": [item[5], item[6]],
                } for key, item in AUXILIARY.items()
            },
            "registers": [register.as_dict() for register in REGISTER_CATALOG],
        }
