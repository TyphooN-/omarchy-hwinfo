"""Exercise the UMC reader against an in-process fake misc device, never the host."""
import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
READER = ROOT / "packaging/umc-reader.c"
FLAGS = ["-std=c17", "-Wall", "-Wextra", "-Werror", "-O2", "-static-pie"]


class UmcReaderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.work.cleanup)
        cls.binary = Path(cls.work.name) / "fixture"

    def build(self, source, target):
        self.assertTrue(READER.is_file(), "missing standalone UMC reader")
        cc = shlex.split(os.environ.get("CC", "cc"))
        subprocess.run([*cc, *FLAGS, source, "-o", target], timeout=20, check=True)

    def test_standalone_build(self):
        self.build(READER, Path(self.work.name) / "umc-reader")  # Never executed.

    def probe(self, regs, *, fault="", args=(), success=True):
        if not self.binary.exists():
            self.build(ROOT / "tests/umc_fixture.c", self.binary)
        data = "".join(f"{addr:x} {word:x}\n" for addr, word in regs.items())
        p = subprocess.run([self.binary, *args], env={"FAULT": fault}, text=True, input=data,
                           capture_output=True, timeout=3)
        self.assertEqual(p.returncode, 0 if success else 1, p.stderr)
        if not success:
            self.assertEqual(p.stdout, "")
        trace = [int(line, 16) for line in p.stderr.splitlines()]
        self.assertFalse(set(trace) - set(regs) - {0x50df0 + (i << 20) for i in range(12)})
        return json.loads(p.stdout) if success else None, trace

    def test_ddr4_p1(self):
        record, trace = self.probe(ddr4())
        self.assertEqual(record, {"version": 1, "type": "DDR4", "channels": [
            {"id": 0, "pstate": 1, "timings": {"CL": 16, "tRAS": 36, "tRCD_RD": 17,
             "tRCD_WR": 13, "tRP": 18, "tRC": 54, "CR": 2, "tREFI": 14040},
             "modes": {"GDM": "OFF"}, "refresh": [{"cs": 2, "tRFC1": 560, "tRFC2": 416, "tRFC4": 256}]}
        ]})
        self.assertLess(trace.index(0x50d6c), trace.index(0x50304))
        self.assertLess(trace.index(0x50368), len(trace) - 1 - trace[::-1].index(0x50d6c))

    def test_device_checks_before_ioctl(self):
        for fault in ("no_sysfs", "wrong_fs", "junk", "mismatch", "no_device", "regular", "swap", "root"):
            with self.subTest(fault=fault):
                self.assertEqual(self.probe(ddr4(), fault=fault, success=False)[1], [])
        self.assertEqual(self.probe(ddr4(), args=("0x50300",), success=False)[1], [])

    def test_unusable_channels_are_silent(self):
        for addr, value in ((0x50df0, 1 << 19), (0x50008, 0), (0x50008, 0xffffffff),
                            (0x50100, 5), (0x50d6c, 4), (0x50d6c, 0xffffffff), (0x50300, 0),
                            (0x50300, 0x7f), (0x50304, 0xffffffff), (0x50308, 42), (0x50304, 0x122200)):
            with self.subTest(addr=addr, value=value):
                self.probe({**ddr4(), addr: value}, success=False)
        for fault in ("bad_status", "failed_ioctl", "changing_ps", "changing_clock", "changing_kind", "changing_cs"):
            with self.subTest(fault=fault):
                self.assertIn(0x50304, self.probe(ddr4(), fault=fault, success=False)[1])

    def test_ddr5_sparse_ranks_and_turnarounds(self):
        regs = ddr5()
        record, trace = self.probe(regs)
        self.assertEqual(record, {"version": 1, "type": "DDR5", "channels": [{
            "id": 0, "pstate": 0, "modes": {"GDM": "ON"},
            "timings": {"CL": 36, "tRCD_RD": 34, "tRCD_WR": 34, "tRP": 34, "tRAS": 64, "CR": 1,
                        "tRC": 98, "tRRD_S": 8, "tRRD_L": 10, "tRRD_DLR": 5, "tRTP": 15,
                        "tFAW": 32, "tFAW_SLR": 9, "tFAW_DLR": 15, "tCWL": 34, "tWTR_S": 5,
                        "tWTR_L": 20, "tWR": 60, "tRCPage": 42, "tPPD": 0,
                        "tRDRDDD": 11, "tRDRDSD": 10, "tRDRDSC": 1, "tRDRDSC_DLR": 2,
                        "tRDRDSCL": 3, "tRDRDBAN": 0, "tWRWRDD": 9, "tWRWRSD": 8,
                        "tWRWRSC": 1, "tWRWRSC_DLR": 4, "tWRWRSCL": 13, "tWRWRBAN": 2,
                        "tWRRD": 0, "tRDWR": 17, "tWRRDSC_DLR": 7, "tREFI": 7777,
                        "tZQCS": 128, "tZQoper": 512, "tMRD": 8, "tMOD": 24, "tMRD_PDA": 10,
                        "tMOD_PDA": 25, "tXS": 514, "tDLL": 768, "tALERT_CRC": 1,
                        "tALERT_PARITY": 2, "tRANK_BUSY": 4, "tPD": 4, "tPOWERDOWN": 3, "tPRE_PD": 2,
                        "tSTAG": 641, "tSTAGsb": 301, "tXP": 7, "tCACSH": 2, "tCPDED": 5, "tCKE": 8,
                        "tRDDATA": 99, "tPHYWRL": 43, "tPHYRDL": 97, "tPHYWRD": 2, "tPARIN_LAT": 1,
                        "tWRMPR": 23, "tRDPRE": 2, "tWRPRE": 3, "tRDPOST": 0, "tWRPOST": 1},
            "refresh": [{"cs": 0, "tRFC1": 818, "tRFC2": 439, "tRFCsb": 379, "tREFSBRD": 60},
                        {"cs": 3, "tRFC1": 800}]}]})
        self.assertTrue(set(regs).issubset(trace))

    def test_lpddr_and_high_channel(self):
        for code, kind in ((2, "LPDDR4"), (3, "LPDDR5"), (6, "LPDDR5")):
            with self.subTest(code=code):
                regs = ddr4() if code == 2 else ddr5()
                regs[0x50100] = code
                regs[0x50d6c] = 0xf8 | 3
                regs = {0xb00000 + a + (0x300 if 0x50200 <= a < 0x50300 else
                                        0x200 if 0x50300 <= a < 0x50400 else 0): v for a, v in regs.items()}
                regs[0xb50508] = 0x12153c3f
                record, _ = self.probe(regs)
                self.assertEqual(record["type"], kind)
                ch, = record["channels"]
                self.assertEqual((ch["id"], ch["pstate"]), (11, 3))
                if code != 2:
                    self.assertEqual((ch["timings"]["tRCPB"], ch["timings"]["tRPPB"]), (60, 18))

    def test_two_channels_without_p0_fallback(self):
        regs = ddr5()
        regs.update({0x100000 + a: v for a, v in ddr5().items()})
        regs[0x150d6c] = 2
        regs[0x150400] = 0
        record, trace = self.probe(regs)
        self.assertNotIn(0x150200, trace)
        self.assertEqual([c["id"] for c in record["channels"]], [0])
        regs[0x150d6c] = 0
        regs[0x150200] = 0x00020bb8
        regs[0x150228] = 0x00001403
        record, _ = self.probe(regs)
        self.assertEqual([(c["id"], c["timings"]["CR"], c["timings"]["tRDWR"])
                          for c in record["channels"]], [(0, 1, 17), (1, 2, 20)])

    def test_omits_missing_fields(self):
        regs = {**ddr4(), 0x50368: 0, 0x50300: 0xa36, 0x5031c: 0, 0x50330: 0xffffffff}
        record, _ = self.probe(regs)
        ch, = record["channels"]
        self.assertEqual(ch["refresh"], [])
        self.assertEqual(ch["modes"], {"GDM": "ON"})
        self.assertNotIn("CR", ch["timings"])  # Reserved encoding.
        self.assertNotIn("tREFI", ch["timings"])
        self.assertEqual(ch["timings"].get("tPPD"), 0)

    def test_mixed_types(self):
        regs = ddr4()
        regs.update({0x100000 + a: v for a, v in ddr5().items()})
        self.probe(regs, success=False)


def ddr5():
    return {0x50df0: 0, 0x50000: 1, 0x50004: 0, 0x50008: 0, 0x5000c: 0xc01,
            0x50100: 0x80000701, 0x50d6c: 0, 0x50200: 0x000507d0, 0x50204: 0x22224024,
            0x50208: 0x00220062, 0x5020c: 0x0f050a08, 0x50210: 0x1e240020, 0x50214: 0x00140522,
            0x50218: 60, 0x5021c: 0x02a00000, 0x50220: 0x03210a0b, 0x50224: 0x8d410809,
            0x50228: 0x00071100, 0x5022c: 0x0e420080, 0x50230: 0x00c01e61, 0x50234: 0x190a1808,
            0x50238: 0x03000202, 0x5023c: 0x04000201, 0x50244: 0x04060004, 0x50250: 0x0281012d,
            0x50254: 0x08050207, 0x50258: 0x12612b63, 0x5028c: 0x17000000, 0x502a4: 0x1201,
            0x50260: 0x01b70332, 0x502c0: 0x003c017b, 0x5026c: 800, 0x502cc: 0xffffffff}


def ddr4():
    return {0x50df0: 0, 0x50000: 0, 0x50004: 0, 0x50008: 0x401, 0x5000c: 0,
            0x50100: 0, 0x50d6c: 1, 0x50300: 0x436, 0x50304: 0x0d112410,
            0x50308: 0x00120036, 0x50330: 14040, 0x50368: 0x400d0230,
            **{0x50300 + i: 0xffffffff for i in OPTIONAL}}


OPTIONAL = (0x0c, 0x10, 0x14, 0x18, 0x1c, 0x20, 0x24, 0x28, 0x2c, 0x34,
            0x38, 0x3c, 0x44, 0x50, 0x54, 0x58, 0x8c)


if __name__ == "__main__":
    unittest.main()
