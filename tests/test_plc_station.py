import socket
import struct
import threading
import unittest

from hardware.plc_station import (
    AXES,
    FinsUdpClient,
    REGISTER_BY_ADDRESS,
    REGISTER_CATALOG,
    StationPlcController,
    parse_address,
)


class FakeFinsServer:
    def __init__(self):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.requests = []
        self.running = True
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def close(self):
        self.running = False
        self.socket.close()
        self.thread.join(timeout=1)

    def _serve(self):
        while self.running:
            try:
                request, peer = self.socket.recvfrom(4096)
            except OSError:
                return
            self.requests.append(request)
            command = request[10:12]
            area = request[12]
            count = int.from_bytes(request[16:18], "big")
            data = b""
            if command == b"\x01\x01":
                if area == 0x02:
                    data = b"\x01" * count
                else:
                    data = b"".join(struct.pack(">H", 42 + i) for i in range(count))
            header = bytes((0xC0,)) + request[1:10]
            self.socket.sendto(header + command + b"\x00\x00" + data, peer)


class RegisterMapTests(unittest.TestCase):
    def test_address_parser(self):
        self.assertEqual(parse_address("D1037.2"), (1037, 2))
        self.assertEqual(parse_address("d7006"), (7006, None))
        with self.assertRaises(ValueError):
            parse_address("CIO10.0")

    def test_complete_catalog_contains_workbook_boundaries(self):
        self.assertEqual(len(REGISTER_CATALOG), 497)
        self.assertIn("D1000.0", REGISTER_BY_ADDRESS)
        self.assertIn("D1637", REGISTER_BY_ADDRESS)
        self.assertIn("D1811", REGISTER_BY_ADDRESS)
        self.assertIn("D2823.15", REGISTER_BY_ADDRESS)
        self.assertEqual(REGISTER_BY_ADDRESS["D2816.0"].name, "EIP communication fault")

    def test_revised_servo_offsets_and_lift_jog_order(self):
        self.assertEqual(AXES["robot_lift"]["status_base"], 2000)
        self.assertEqual(AXES["robot_traverse"]["command_base"], 1200)
        self.assertEqual(REGISTER_BY_ADDRESS["D1017"].name, "Manual speed")
        self.assertEqual(REGISTER_BY_ADDRESS["D1021.0"].name, "Jog up")
        self.assertEqual(REGISTER_BY_ADDRESS["D1021.1"].name, "Jog down")


class FinsProtocolTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeFinsServer()
        self.client = FinsUdpClient("127.0.0.1", self.server.port, 10, 1, timeout=0.5)

    def tearDown(self):
        self.server.close()

    def test_read_int_builds_dm_word_request(self):
        self.assertEqual(self.client.read_int("D2806"), 42)
        request = self.server.requests[-1]
        self.assertEqual(request[10:13], b"\x01\x01\x82")
        self.assertEqual(int.from_bytes(request[13:15], "big"), 2806)
        self.assertEqual(request[15], 0)

    def test_write_bool_builds_dm_bit_request(self):
        self.client.write_bool("D1801.3", True)
        request = self.server.requests[-1]
        self.assertEqual(request[10:13], b"\x01\x02\x02")
        self.assertEqual(int.from_bytes(request[13:15], "big"), 1801)
        self.assertEqual(request[15], 3)
        self.assertEqual(request[18], 1)

    def test_controller_blocks_unknown_writes(self):
        controller = StationPlcController({"host": "127.0.0.1", "port": self.server.port,
                                           "destination_node": 10, "source_node": 1,
                                           "heartbeat_enabled": False})
        controller.write("D1801.2", "BOOL", True)
        with self.assertRaises(ValueError):
            controller.write("D9999", "INT", 1)

    def test_status_uses_revised_feedback_blocks(self):
        controller = StationPlcController({"host": "127.0.0.1", "port": self.server.port,
                                           "destination_node": 10, "source_node": 1,
                                           "heartbeat_enabled": False})
        status = controller.status()
        self.assertTrue(status["connected"])
        requested_words = {
            int.from_bytes(request[13:15], "big") for request in self.server.requests
        }
        self.assertTrue({2000, 2200, 2400, 2600, 2800, 2802, 2804, 2806, 2816}
                        <= requested_words)


if __name__ == "__main__":
    unittest.main()
