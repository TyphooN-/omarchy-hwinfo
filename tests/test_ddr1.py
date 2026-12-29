"""DDR1 controller fixtures only. No host PCI config space, services or CPU data."""
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import collector


K8 = [0x13833545, 0xb31, 0x10040c00, 0x067c0707]
CPU = "processor : 0\nvendor_id : AuthenticAMD\ncpu family : 15\nmodel : 47\n"


class DDR1Test(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.sysfs = self.root / "sys"
        self.cache = self.root / "run/memory.json"
        self.cache.parent.mkdir()
        self.info = self.root / "proc/cpuinfo"
        self.info.parent.mkdir()

    def device(self, addr, vendor, device, words):
        target = self.sysfs / "bus/pci/devices" / addr
        target.mkdir(parents=True, exist_ok=True)
        (target / "vendor").write_text(f"0x{vendor:04x}\n")
        (target / "device").write_text(f"0x{device:04x}\n")
        data = bytearray(0x88 if vendor == 0x1022 else 0x78)
        struct.pack_into("<HH", data, 0, vendor, device)
        data.extend(struct.pack(f"<{len(words)}I", *words))
        path = target / "config"
        path.write_bytes(data)
        return path

    def read(self, *kinds):
        return collector.controller_memory(self.sysfs, self.cache, 200_000, [{"type": k} for k in kinds])

    def test_k8_direct_nodes_with_half_cl_and_non_cycle_settings(self):
        self.info.write_text(CPU)
        for addr in ("0000:00:18.2", "0000:00:1f.2", "0000:00:17.2", "0000:01:18.2", "0000:00:19.1", "0001:00:19.2"):
            self.device(addr, 0x1022, 0x1102, K8)
        expected = {"source": "amd_k8", "type": "DDR1", "status": "", "undecoded": 0, "grade": None, "scrambling": None,
                    "sets": [{"channels": ["00:18.2", "00:1f.2"], "chips": {}, "below": {},
                              "timings": {"CL": 2.5, "tRCD": 3, "tRP": 3, "tRAS": 8, "tRC": 11, "tRFC": 14, "tRRD": 3,
                                          "tWR": 3, "tWTR": 2, "tRWT": 4, "tCWL": 1, "CR": 2, "IdleLimit": 32},
                              "modes": {"Idle": "dynamic", "MemClk": "200 MHz", "Tref": "7.8 us @ 200 MHz",
                                        "AsyncLat": "7 ns", "RdPreamble": "5.5 ns"}}]}
        with patch.object(os, "pread", wraps=os.pread) as pread:
            self.assertEqual(collector.memory_inventory(self.sysfs, None)["memory"]["controller"], expected)
        self.assertEqual([call.args[1:] for call in pread.call_args_list], [(4, n) for n in (0, 0x88, 0x8c, 0x90, 0x94)] * 2)
        self.assertEqual(self.read("DDR", "DDR1"), expected)
        for kind in ("DDR2", "LPDDR5", "DDR4", "SDRAM"):
            self.assertFalse(self.read("DDR", kind)["sets"])
        self.device("0000:00:1f.2", 0x1022, 0x1102, [0x13833541, *K8[1:]])
        self.assertEqual([s["timings"]["CL"] for s in self.read()["sets"]], [2.5, 2])

    def test_protected_k8_record_bound_to_cpuid_slot_and_timestamp(self):
        self.info.write_text(CPU)
        path = self.device("0000:00:18.2", 0x1022, 0x1102, K8)
        path.write_bytes(path.read_bytes()[:64])
        row = {"slot": 24, "registers": K8}
        doc = {"version": 1, "sampled_ms": 50_000, "k8": [row]}
        self.cache.write_text(json.dumps(doc))
        self.assertEqual(self.read("DDR")["status"], "")
        self.assertEqual(self.read("DDR1")["sets"][0]["timings"]["CL"], 2.5)
        for text in ("", CPU.replace("47", "64"), CPU.replace("47", "0"), CPU.replace("15", "16"),
                     CPU.replace("AuthenticAMD", "GenuineIntel"), CPU + "\n" + CPU.replace("47", "65")):
            self.info.write_text(text)
            with patch.object(os, "pread", wraps=os.pread) as pread:
                self.assertFalse(self.read()["sets"], text)
                pread.assert_not_called()
        self.info.write_text(CPU)
        for bad in ({"sampled_ms": 49_999}, {"sampled_ms": 200_001}, {"version": 2}, {"channels": []},
                    {"k8": [row, row]}, {"k8": [row, {**row, "slot": 25}]}, {"k8": [{**row, "slot": True}]},
                    {"k8": [{**row, "registers": K8[:3]}]}, {"k8": [{**row, "registers": [K8[0], False, *K8[2:]]}]}):
            self.cache.write_text(json.dumps({**doc, **bad}))
            self.assertFalse(self.read()["sets"], bad)
        self.cache.write_text(json.dumps(doc))
        self.device("0000:00:18.2", 0x1022, 0x1102, [0x13833542, *K8[1:]])
        self.assertEqual(self.read()["sets"][0]["timings"]["CL"], 3)
        for i, bad in ((0, 0), (0, 0x13833543), (0, 0x138335f5), (0, 0x13873545), (1, 0xb61), (1, 0xf31),
                       (1, 0x200b31), (2, 0), (2, K8[2] | 0x2000), (2, K8[2] | 0x100), (3, 0), (3, 0x06100707),
                       (3, 0xffffffff)):
            words = K8.copy()
            words[i] = bad
            self.device("0000:00:18.2", 0x1022, 0x1102, words)
            self.assertFalse(self.read()["sets"], words)

    def test_intel_845_distinct_layouts_and_active_ddr_only(self):
        drc = 0x20000171
        for device, drt, timings, modes in (
                (0x1a30, 0x20204, {"CL": 2.5, "tRCD": 2, "tRP": 3, "tRAS": 6}, {"Idle": "8 cycles", "Tref": "15.6 us"}),
                (0x2560, 0x20646, {"CL": 1.5, "tRCD": 3, "tRP": 2, "tRAS": 5},
                 {"Idle": "64 cycles", "Tref": "7.8 us", "tRASmax": "120 us"})):
            config = self.device("0000:00:00.0", 0x8086, device, [drt, drc])
            with patch.object(os, "pread", wraps=os.pread) as pread:
                self.assertEqual(self.read("DDR"), {"status": "", "source": "intel_845", "type": "DDR1", "grade": None,
                    "scrambling": None, "undecoded": 0, "sets": [{"channels": ["00:00.0"], "chips": {}, "below": {},
                                                               "timings": timings, "modes": modes}]})
            self.assertEqual([call.args[1:] for call in pread.call_args_list], [(4, 0), (4, 0x78), (4, 0x7c)])
            self.assertFalse(self.read("DDR3")["sets"])
            for bad in (drc ^ (1 << 29), drc ^ 0x10, drc ^ 1, drc ^ 0x100, 0xffffffff):
                self.device("0000:00:00.0", 0x8086, device, [drt, bad])
                self.assertFalse(self.read()["sets"])
            for bad in (0x60, 0x620, 0x70000, 0xffffffff):
                self.device("0000:00:00.0", 0x8086, device, [bad, drc])
                self.assertFalse(self.read()["sets"])
            self.device("0000:00:00.0", 0x8086, device, [drt])
            self.assertFalse(self.read()["sets"])
            self.device("0000:00:00.0", 0x8086, device, [drt, drc])
            config.write_bytes(b"\x22\x10" + config.read_bytes()[2:])
            with patch.object(os, "pread", wraps=os.pread) as pread:
                self.assertFalse(self.read()["sets"])
                self.assertEqual([call.args[1:] for call in pread.call_args_list], [(4, 0)])
        config = self.device("0000:00:00.0", 0x8086, 0x1a30, [0x20204, drc])
        config.rename(self.root / "other")
        config.symlink_to(self.root / "other")
        self.assertFalse(self.read()["sets"])
        config.unlink()
        self.device("0000:00:00.0", 0x8086, 0x2570, [0x20204, drc])  # 865: not a config-space layout.
        with patch.object(os, "pread", wraps=os.pread) as pread:
            self.assertFalse(self.read()["sets"])
            pread.assert_not_called()

    def test_legacy_firmware_types_block_unrelated_providers(self):
        for kind in ("DDR", "DDR1"):
            self.assertFalse(collector.memory_type_matches("DDR3", [{"type": kind}]))


if __name__ == "__main__":
    unittest.main()
