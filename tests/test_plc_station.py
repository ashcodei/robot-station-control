import socket
import struct
import threading
import unittest

from hardware.plc_station import (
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
        self.assertEqual(len(REGISTER_CATALOG), 785)
        self.assertIn("D1000.0", REGISTER_BY_ADDRESS)
        self.assertIn("D2569", REGISTER_BY_ADDRESS)
        self.assertIn("D3019", REGISTER_BY_ADDRESS)
        self.assertIn("D7031.15", REGISTER_BY_ADDRESS)
        self.assertEqual(REGISTER_BY_ADDRESS["D7024.0"].name, "EIP communication fault")


class FinsProtocolTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeFinsServer()
        self.client = FinsUdpClient("127.0.0.1", self.server.port, 10, 1, timeout=0.5)

    def tearDown(self):
        self.server.close()

    def test_read_int_builds_dm_word_request(self):
        self.assertEqual(self.client.read_int("D7006"), 42)
        request = self.server.requests[-1]
        self.assertEqual(request[10:13], b"\x01\x01\x82")
        self.assertEqual(int.from_bytes(request[13:15], "big"), 7006)
        self.assertEqual(request[15], 0)

    def test_write_bool_builds_dm_bit_request(self):
        self.client.write_bool("D3001.3", True)
        request = self.server.requests[-1]
        self.assertEqual(request[10:13], b"\x01\x02\x02")
        self.assertEqual(int.from_bytes(request[13:15], "big"), 3001)
        self.assertEqual(request[15], 3)
        self.assertEqual(request[18], 1)

    def test_controller_blocks_unknown_writes(self):
        controller = StationPlcController({"host": "127.0.0.1", "port": self.server.port,
                                           "destination_node": 10, "source_node": 1,
                                           "heartbeat_enabled": False})
        controller.write("D3001.2", "BOOL", True)
        with self.assertRaises(ValueError):
            controller.write("D9999", "INT", 1)


if __name__ == "__main__":
    unittest.main()
