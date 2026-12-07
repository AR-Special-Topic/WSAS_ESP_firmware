"""Verify the committed CX-3 contract against C++, Swift and the Central parser."""
import json
from pathlib import Path
import re
import struct
import sys
import unittest
from zlib import crc32

import ble_test_client as ble

ROOT = Path(__file__).resolve().parents[2]
IOS = ROOT.parent / "optiTAG"


class IntegrationContract(unittest.TestCase):
    def test_cross_repository_wire_ids(self):
        contract = ROOT / "protocol/ppfr_cx3.json"
        swift_contract = IOS / "optiTAG/Recognition/PPFR/ppfr_cx3.json"
        self.assertEqual(json.loads(contract.read_bytes()), json.loads(swift_contract.read_bytes()))
        cpp = (ROOT / "firmware/components/application_protocol/include/application_protocol.hpp").read_text(encoding="utf-8")
        swift = (IOS / "optiTAG/BLE/BLEProtocolv2.swift").read_text(encoding="utf-8")
        for path in (cpp, swift):
            values = [int(number) for _, number in re.findall(r"([Pp]pfr\w+)\s*=\s*(\d+)", path)
                      if 25 <= int(number) <= 36]
            self.assertEqual(values[:12], list(ble.MSG.values()))
        self.assertEqual(ble.HEADER.size, ble.CONTRACT["header_length"])

    def test_packet_roundtrip_crc(self):
        source = ble.packet("PAYLOAD_RECEIVED_ACK", 2048, b"abcd", event=123, face=0x10000)
        self.assertEqual(ble.decode(source), (32, 0, 2048, 123, 0, 0, 0x10000, b"abcd"))
        with self.assertRaises(ValueError):
            ble.decode(source[:-1] + b"e")

    def test_reassembly_reordering_duplicate_and_failure(self):
        content = b"abcdef"
        metadata = struct.pack("<IIBB", len(content), crc32(content), 1, 1)
        transfer = ble.FaceTransfer(metadata, 1)
        transfer.append(1, 2, b"def")
        transfer.append(1, 2, b"def")
        with self.assertRaises(ValueError):
            transfer.append(1, 2, b"xyz")
        with self.assertRaises(ValueError):
            transfer.finish(metadata)
        transfer.append(0, 2, b"abc")
        self.assertEqual(transfer.finish(metadata), content)
        with self.assertRaises(ValueError):
            ble.FaceTransfer(metadata, 2)


if __name__ == "__main__":
    unittest.main(argv=sys.argv)
