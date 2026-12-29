"""Native memory-controller reader tests. No PCI device, service or privilege is touched."""
import json
import os
import shlex
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TIMING_REGISTERS = (0x200, 0x204, 0x208, 0x20C, 0x214, 0x218, 0x220, 0x22C, 0x23C, 0x298, 0x2A0)
SECRET = 0x5EC2E7ED


class MemoryReaderTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.work = Path(scratch.name)
        self.out = self.work / "output"
        self.out.mkdir()

    def compile(self, source):
        self.assertTrue((ROOT / "packaging/memory-reader.c").is_file(), "native memory reader is missing")
        binary = self.work / "reader"
        result = subprocess.run([*shlex.split(os.environ.get("CC", "cc")), "-std=c17", "-Wall", "-Wextra", "-Werror",
                                 "-O2", str(ROOT / source), "-o", str(binary)],
                                text=True, capture_output=True, timeout=15, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return binary

    def config(self, name, device, registers=None, *, vendor=0x8086, size=4096):
        # Whatever the reader has no reason to look at holds the same marker.
        data = bytearray(struct.pack("<I", SECRET) * 1024)
        struct.pack_into("<HH", data, 0, vendor, device)
        for offset, value in (registers or {}).items():
            struct.pack_into("<I", data, offset, value)
        path = self.work / name
        path.write_bytes(data[:size])
        return path

    def read(self, binary, *files, **env):
        result = subprocess.run([binary, self.out, *(f"{bus}={path}" for bus, path in files)],
                                text=True, capture_output=True, timeout=5, check=False, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([p.name for p in self.out.iterdir()], ["memory.json"])
        self.assertEqual((self.out / "memory.json").stat().st_mode & 0o777, 0o644)
        text = (self.out / "memory.json").read_text()
        self.assertNotIn(str(SECRET), text)
        trace = {}
        for line in result.stdout.splitlines():
            fd, offset, size = (int(field, 0) for field in line.split())
            self.assertEqual(size, 4)
            trace.setdefault(fd - 3, []).append(offset)
        return json.loads(text), trace

    def test_ddr1_only_pre_f_amd_nodes_can_supply_k8_words(self):
        binary = self.compile("tests/memory_fixture.c")
        words = {0x88: 0x13833545, 0x8c: 0xb31, 0x90: 0x10040c00, 0x94: 0x067c0707}
        k8 = self.config("node", 0x1102, words, vendor=0x1022)
        record, trace = self.read(binary, ("k8-18", k8), ("k8-1f", k8), ("k8-17", k8), ("k8-20", k8),
                                  ("+k8-19", k8), ("ff", k8), ("k8-1a", self.config("intel", 0x1102)),
                                  ("k8-1b", self.config("other", 0x1103, vendor=0x1022)),
                                  ("k8-1c", self.config("short", 0x1102, words, vendor=0x1022, size=64)),
                                  ("k8-1d", self.config("wrong", 0x6fb0)), FIXTURE_CPUID="20ff2")
        self.assertEqual(set(record), {"version", "sampled_ms", "k8"})
        self.assertEqual(record["version"], 1)
        self.assertGreater(record["sampled_ms"], 0)
        self.assertEqual(record["k8"], [{"slot": i, "registers": list(words.values())} for i in (24, 31)])
        self.assertEqual(trace, {0: [0, *words], 1: [0, *words], 5: [0], 6: [0], 7: [0], 8: [0, 0x88], 9: [0]})
        for env in ({}, {"FIXTURE_CPUID": "40f12"}, {"FIXTURE_CPUID": "100f42"}, {"FIXTURE_CPUID": "6f2"},
                    {"FIXTURE_CPUID": "20ff2", "FIXTURE_FOREIGN_CPU": "1"}):
            record, trace = self.read(binary, ("k8-18", k8), **env)
            self.assertNotIn("k8", record)
            self.assertFalse(trace)

    def test_reads_only_named_registers_of_known_channels(self):
        binary = self.compile("tests/memory_fixture.c")
        first = {offset: 0x01010101 * i for i, offset in enumerate(TIMING_REGISTERS, 1)}
        second = {offset: value ^ 0xF0000000 for offset, value in first.items()}
        slots = {0x80: 0x5104, 0x84: 0x4104, 0x88: 0}
        record, trace = self.read(
            binary,
            ("ff", self.config("ff-14.0", 0x6FB0, first)),
            ("ff", self.config("ff-17.1", 0x6FD1, second)),
            ("ff", self.config("ff-14.2", 0x6FB2, {0x1E0: 0xFFFFFFF7})),
            ("7f", self.config("7f-17.3", 0x6FD3, {0x1E0: 0xABCDEF08})),
            ("ff", self.config("ff-15.0", 0x2FB4)),  # Xeon E5 v3: this layout is not verified there.
            ("ff", self.config("ff-15.1", 0x6FB5, vendor=0x1022)),
            ("ff", self.config("ff-16.3", 0x6F6B, slots)),
        )
        self.assertEqual(set(record), {"version", "sampled_ms", "channels", "modules", "scrambling"})
        self.assertEqual(record["version"], 1)
        self.assertGreater(record["sampled_ms"], 0)
        self.assertEqual(record["channels"], [
            {"bus": 255, "device": "6fb0", "registers": list(first.values())},
            {"bus": 255, "device": "6fd1", "registers": list(second.values())},
        ])
        self.assertEqual(record["modules"], [{"bus": 255, "device": "6f6b", "registers": list(slots.values())}])
        self.assertEqual(record["scrambling"], [7, 0])
        timing = [0, *TIMING_REGISTERS]
        self.assertEqual(trace, {0: timing, 1: timing, 2: [0, 0x1E0], 3: [0, 0x1E0], 4: [0], 5: [0],
                                 6: [0, *slots]})

    def test_xeon_ddr3_reads_only_documented_channel_words_and_presence(self):
        binary = self.compile("tests/memory_fixture.c")
        common = {0x200: 0xc1d329, 0x204: 0x8a945355, 0x208: 0x578ff8d1, 0x20c: 0x6532126a,
                  0x210: 0x983f, 0x214: 0x5a568a28, 0x218: 0x61007200}
        regs = {**common, 0x220: 0x4080, 0x23c: 0xfa70008, 0x240: 0x25, 0x244: 4}
        slots = {0x80: 0x4000, 0x84: 0, 0x88: 0}
        result, trace = self.read(binary,
            ("7f", self.config("ivb", 0x0eb0, regs)), ("7f", self.config("tad", 0x0eaa, slots)),
            ("ff", self.config("ivb2", 0x0ef5, common)), ("ff", self.config("tad2", 0x0e6d, slots)),
            ("3f", self.config("snb", 0x3cb4, regs)), ("3f", self.config("tad3", 0x3cac, slots)),
            ("7f", self.config("err", 0x0eb2)), ("ff", self.config("short", 0x0eb1, size=64)),
            ("ff", self.config("other", 0x0ef1, vendor=0x1022)), ("ff", self.config("ha1", 0x0ef0, common)),
            ("ff", self.config("err1", 0x0ef2)), ("7f", self.config("partial", 0x0eb4, regs, size=0x246)))
        self.assertEqual(trace, {0: [0, *regs], 1: [0, *slots], 2: [0, *common], 3: [0, *slots],
                                 4: [0, *regs], 5: [0, *slots], 6: [0], 7: [0, 0x200], 8: [0],
                                 9: [0, *common], 10: [0], 11: [0, *regs]})
        self.assertEqual(result["channels"], [{"bus": b, "device": d, "registers": list(words.values())}
                                               for b, d, words in [(127, "0eb0", regs), (255, "0ef5", common),
                                                                   (63, "3cb4", regs), (255, "0ef0", common)]])
        self.assertEqual(result["modules"], [{"bus": b, "device": d, "registers": list(slots.values())}
                                              for b, d in [(127, "0eaa"), (255, "0e6d"), (63, "3cac")]])
        self.assertEqual(result["scrambling"], [])

    def test_truncated_space_and_unexpected_descriptors_are_not_readings(self):
        binary = self.compile("tests/memory_fixture.c")
        whole = self.config("whole", 0x6FB0, dict.fromkeys(TIMING_REGISTERS, 1))
        # Linux shows only this much of a file that was opened without the privilege.
        short = self.config("short", 0x6FB1, size=64)
        slots = self.config("slots", 0x6FAA, size=64)
        record, trace = self.read(binary, ("ff", short), ("+ff", whole), ("FF", whole), ("f", whole),
                                  ("", whole), ("fff", whole), ("ff", slots))
        self.assertEqual((record["channels"], record["modules"], record["scrambling"]), ([], [], []))
        self.assertEqual(trace, {0: [0, 0x200], 6: [0, 0x80]})

    def test_entry_point_accepts_no_options_or_foreign_descriptors(self):
        binary = self.compile("packaging/memory-reader.c")
        for args, env, status in ((["/dev/null"], {}, 2), ([], {}, 1),
                                  ([], {"LISTEN_PID": "1", "LISTEN_FDS": "1", "LISTEN_FDNAMES": "ff"}, 1),
                                  ([], {"LISTEN_PID": "x", "LISTEN_FDS": "1"}, 1)):
            with self.subTest(args=args, env=env):
                result = subprocess.run([binary, *args], env=env, text=True, capture_output=True, timeout=5, check=False)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
