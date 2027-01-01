"""Memory module details: firmware inventory through udev and SPD timing profiles."""
import binascii
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARGV = "info --query=property --path=/sys/class/dmi/id"

# Properties as `udevadm info --query=property` prints them for systemd's dmi_memory_id.
FIRMWARE = {
    0: {"LOCATOR": "DIMM_A1", "BANK_LOCATOR": "NODE 1", "SIZE": 17179869184, "TYPE": "DDR4",
        "FORM_FACTOR": "DIMM", "RANK": 2, "SPEED_MTS": 3466, "CONFIGURED_SPEED_MTS": 2495,
        "CONFIGURED_VOLTAGE": "0.003", "MANUFACTURER": "Undefined", "PART_NUMBER": "F4-3600C16-16GTZNC",
        "SERIAL_NUMBER": "SERIAL-SECRET", "ASSET_TAG": "ASSET-SECRET"},
    1: {"PRESENT": 0, "LOCATOR": "DIMM_A2"},
    2: {"LOCATOR": "DIMM_B1", "BANK_LOCATOR": "NODE 1", "SIZE": 8589934592, "TYPE": "DDR4",
        "FORM_FACTOR": "DIMM", "RANK": 1, "SPEED_MTS": 3200, "CONFIGURED_SPEED_MTS": 3200,
        "CONFIGURED_VOLTAGE": "1.35", "MANUFACTURER": "04CD", "PART_NUMBER": "  Example-8G  "},
    3: {"LOCATOR": "ChannelA-DIMM0", "SIZE": 34359738368, "TYPE": "DDR5", "FORM_FACTOR": "SODIMM",
        "MANUFACTURER": "Samsung", "PART_NUMBER": "M425R4GA3BB0-CQKOD", "SPEED_MTS": 5600,
        "CONFIGURED_SPEED_MTS": 5600, "CONFIGURED_VOLTAGE": "1.1"},
    4: {"LOCATOR": "DIMM_C1", "SIZE": 0, "MANUFACTURER": "Kingston"},
}


def properties(devices=FIRMWARE):
    lines = ["MEMORY_ARRAY_NUM_DEVICES=%d" % len(devices)]
    for index, fields in devices.items():
        lines += [f"MEMORY_DEVICE_{index}_{key}={value}" for key, value in fields.items()]
    return "\n".join(lines) + "\n"


def crc(data, start, end, at):
    struct.pack_into("<H", data, at, binascii.crc_hqx(bytes(data[start:end]), 0))


def spd_ddr1():
    data = bytearray(256)
    data[:3] = bytes((128, 8, 7))
    data[8:10] = bytes((4, 0x60))  # SSTL 2.5 V, 6 ns at CL 2.5
    data[18], data[23], data[25] = 0x0e, 0x75, 0xa0  # CL 2 at 7.5 ns and 1.5 at 10 ns
    data[27:31] = bytes((60, 41, 61, 40))  # tRP 15, tRRD 10.25, tRCD 15.25, tRAS 40 ns
    data[41:43] = bytes((60, 75))
    data[62] = 0x10
    data[63] = sum(data[:63]) & 255
    data[64:66] = b"\x7f\x98"  # literal JEP106 continuation and Kingston code
    data[73:91] = b"EX-DDR1".ljust(18)
    return data


def spd_ddr4():
    data = bytearray(512)
    data[:4] = b"\x23\x11\x0c\x02"      # 384 bytes used, DDR4 UDIMM
    data[18:20] = bytes((5, 10))         # tCKmin 0.625 ns, tCKmax 1.25 ns
    data[21] = 0x80                      # CAS latency 22 supported
    data[24:29] = bytes((110, 110, 110, 1, 0))  # tAA/tRCD/tRP 13.75 ns, tRAS 32 ns
    data[320:322] = bytes((0x80, 0x2C))  # JEP106 bank 1, Micron
    data[325:329] = b"\xde\xad\xbe\xef"  # serial: never exported
    data[329:349] = b"EX-3200-SPD".ljust(20)
    data[384:388] = b"\x0c\x4a\x01\x20"  # XMP 2.0, profile 1 enabled
    data[393] = 0xa3                     # 1.35 V
    data[396] = 5                        # tCK 0.625 ns
    data[401:406] = bytes((80, 90, 90, 0, 180))  # 16-18-18-36
    crc(data, 0, 126, 126)
    crc(data, 128, 254, 254)
    return data


def spd_ddr5():
    data = bytearray(1024)
    data[:4] = b"\x30\x10\x12\x02"      # DDR5 UDIMM
    struct.pack_into("<H", data, 20, 416)   # tCKAVGmin 416 ps
    data[24:29] = bytes((0x7a, 0x0d, 0, 0, 0))  # CL 22..42, includes 40
    struct.pack_into("<HHHH", data, 30, 16000, 16000, 16000, 32000)
    data[512:514] = bytes((0x80, 0xCE))  # JEP106 bank 1, Samsung
    data[517:521] = b"\x01\x02\x03\x04"  # serial: never exported
    data[521:551] = b"M425R4GA3BB0-CQKOD".ljust(30)
    crc(data, 0, 510, 510)
    return data


# Timings as they stand in the registers of one channel: register, shift, bits, value.
CHANNEL = {
    "CL": (0x200, 9, 5, 16), "tRCD": (0x200, 0, 5, 18), "tRP": (0x200, 27, 5, 17), "tRAS": (0x200, 19, 6, 38),
    "tCWL": (0x200, 14, 5, 14), "tRFC": (0x214, 15, 10, 437), "tREFI": (0x214, 0, 15, 9742),
    "CR": (0x204, 30, 2, 0), "tWR": (0x204, 24, 5, 20), "tRTP": (0x204, 4, 4, 10), "tWTR": (0x204, 12, 4, 4),
    "tWTR_L": (0x2a0, 8, 8, 11), "tRRD": (0x204, 0, 3, 4), "tRRD_L": (0x2a0, 0, 8, 7), "tFAW": (0x204, 16, 6, 16),
    "tCCD_L": (0x2a0, 16, 8, 3), "tCCD_WR_L": (0x2a0, 24, 8, 4), "tRDRDDR": (0x208, 0, 3, 1),
    "tRDRDDD": (0x208, 3, 3, 2), "tWRWRDR": (0x208, 6, 3, 3), "tWRWRDD": (0x208, 9, 3, 4),
    "tWRRDDR": (0x208, 18, 3, 5), "tRDWRSR": (0x298, 10, 5, 12), "tRDWRDR": (0x298, 0, 5, 13),
    "tRDWRDD": (0x298, 5, 5, 14), "tCKE": (0x204, 8, 4, 7), "tXP": (0x20c, 5, 3, 6), "tXPDLL": (0x20c, 0, 5, 15),
    "tPRPDEN": (0x204, 22, 2, 2), "tMOD": (0x218, 27, 5, 24), "tMRD": (0x23c, 0, 4, 8), "tZQoper": (0x218, 16, 10, 512),
    "tZQCS": (0x220, 8, 8, 128), "tXSDLL": (0x218, 0, 12, 768),
}
REGISTERS = (0x200, 0x204, 0x208, 0x20c, 0x214, 0x218, 0x220, 0x22c, 0x23c, 0x298, 0x2a0)
MODE_16_20_10 = 0b101 << 9 | 0b011 << 4 | 1 << 2  # Mode register 0 for CL 16, tWR 20 and tRTP 10.
# What the same registers mean. Command rate 1 is stored as 0, and two fields count from 4.
TIMINGS = {name: field[3] for name, field in CHANNEL.items()} | {"CR": 1, "tCCD_L": 7, "tCCD_WR_L": 8}


def channel(device, *, bus=255, mode=MODE_16_20_10, **changed):
    words = dict.fromkeys(REGISTERS, 0)
    for name, (register, shift, _, value) in CHANNEL.items():
        words[register] |= changed.get(name, value) << shift
    words[0x22c] = mode
    return {"bus": bus, "device": device, "registers": [words[r] for r in REGISTERS]}


def slots(device, *widths, bus=255):
    """The module registers of one channel. Bit 14 marks a used slot, and bits 8 and 9 tell the chip width."""
    code = {None: 0, 4: 0x4000, 8: 0x4100, 16: 0x4200, "reserved": 0x4300}
    return {"bus": bus, "device": device, "registers": ([code[w] for w in widths] + [0, 0, 0])[:3]}


class ActiveTimingsTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.sysfs = Path(scratch.name) / "sys"
        self.cache = Path(scratch.name) / "run/memory.json"
        self.cache.parent.mkdir()
        self.modules = [{"type": "DDR4", "configuredMts": 2497}, {"type": "DDR4", "configuredMts": 2495}]

    def device(self, name="0000:ff:14.0", device="0x6fb0", vendor="0x8086"):
        path = self.sysfs / "bus/pci/devices" / name
        path.mkdir(parents=True)
        (path / "vendor").write_text(vendor + "\n")
        (path / "device").write_text(device + "\n")

    def read(self, *channels, stamp=70_000, modules=(), scrambling=(7, 7, 7, 7), **extra):
        from collector import controller_memory

        self.cache.write_text(json.dumps({"version": 1, "sampled_ms": stamp, "channels": channels,
                                          "modules": modules, "scrambling": scrambling, **extra}))
        return controller_memory(self.sysfs, self.cache, 100_000, self.modules)

    def test_xeon_ddr3_population_sockets_and_layout(self):
        self.modules = [{"type": "DDR3", "configuredMts": 1333}]
        def row(bus, device):
            return {"bus": bus, "device": device, "registers": [0xc1d329, 0x8a945355, 0x568a28]}
        for bus, dev in [("7f", "10"), ("ff", "10")]:
            self.device(f"0000:{bus}:{dev}.0", "0x0eb0")
            self.device(f"0000:{bus}:0f.2", "0x0eaa")
        self.device("0000:ff:1e.0", "0x0ef0")
        self.device("0000:ff:1d.2", "0x0e6a")
        a, b, c = row(127, "0eb0"), row(255, "0eb0"), row(255, "0ef0")
        dimms = [slots("0eaa", 4, bus=127), slots("0eaa", 4), slots("0e6a", 4)]
        def sample(*rows):
            return self.read(*rows, modules=dimms, scrambling=())
        report = sample(a, b, c)
        self.assertEqual(report["status"], "")
        self.assertEqual((report["source"], report["type"]), ("xeon_ddr3", "DDR3"))
        active, = report["sets"]
        self.assertEqual(active["channels"], ["7f A", "ff A", "ff C"])
        self.assertEqual(active["timings"], {"CL": 9, "tRCD": 9, "tRP": 9, "tRAS": 24, "tCWL": 7,
                     "CR": 2, "tWR": 10, "tRTP": 5, "tWTR": 5, "tRRD": 5, "tFAW": 20, "tCKE": 3,
                     "tRFC": 173, "tREFI": 5200, "tPRPDEN": 2, "tWRRDSR": 16})
        self.assertEqual((active["chips"], active["below"], report["grade"], report["scrambling"]), ({}, {}, None, None))
        # A two-HA part can expose all four functions per controller.
        # An empty upper channel must not relabel the second pair E/F.
        self.device("0000:ff:10.4", "0x0eb4")
        self.device("0000:ff:0f.4", "0x0eac")
        dimms.append(slots("0eac"))
        self.assertEqual(sample(a, b, c, row(255, "0eb4"))["sets"][0]["channels"], ["7f A", "ff A", "ff C"])
        dimms[2] = slots("0e6a")
        self.assertEqual(sample(a, b, c)["sets"][0]["channels"], ["7f A", "ff A"])
        for words in ([0, 0, 0], [0xffffffff]*3, [0xc1d329, 0x4a145355, 0x569450]):
            self.assertEqual(sample({**b, "registers": words})["status"], "undecoded")
        for bad in (channel("6fb0"), row(255, "3cb0"), row(63, "0eb0"), {**b, "registers": [1, 2]}):
            self.assertEqual(sample(bad)["status"], "sampler_unavailable")
        self.assertFalse(self.read(b, scrambling=())["sets"])
        self.assertFalse(self.read(b, modules=dimms)["sets"])

    def test_xeon_ddr3_extended_dclks_by_generation_and_function(self):
        # Synthetic TCDBP through TCMRS. Stale RD→WR fields deliberately disagree.
        raw = [0xc1d329, 0x8a945355, 0x578ff8d1, 0x6532126a, 0x983f, 0x5a568a28,
               0x61007200, 0x4080, 0xfa70008, 0x25, 4]
        expected = {"CL": 9, "tRCD": 9, "tRP": 9, "tRAS": 24, "CR": 2, "tCWL": 9,
                    "tRFC": 173, "tREFI": 5200, "tWR": 10, "tRTP": 5, "tWTR": 5, "tRRD": 5,
                    "tFAW": 20, "tCKE": 3, "tPRPDEN": 2, "tCCD": 6, "tRDRDDR": 6, "tRDRDDD": 7,
                    "tWRWRDR": 8, "tWRWRDD": 9, "tWRRDSR": 16, "tWRRDDR": 15, "tWRRDDD": 8,
                    "tXP": 3, "tXPDLL": 10, "tCS_OE": 6, "tODT_OE": 5, "OREFNI": 63,
                    "tREFIx9": 46080, "tMOD": 12, "tZQoper": 256, "tXS": 180, "tXSDLL": 512}
        extra = {"tZQCS": 64, "tZQCSperiod": 85196800, "tSTAB": 4007, "tMRD_RDIMM": 8, "tCKOFF": 5, "tMRD": 4}
        for addr, dev in [("10.0", "0eb0"), ("0f.2", "0eaa"), ("1e.0", "0ef0"), ("1d.2", "0e6a")]:
            self.device("0000:ff:" + addr, "0x" + dev)

        def sample(words, dev="0eb0", slot="0eaa"):
            return self.read({"bus": 255, "device": dev, "registers": words}, modules=[slots(slot, 4)], scrambling=())

        self.assertEqual(sample(raw)["status"], "")
        self.assertEqual(sample(raw)["sets"][0]["timings"], expected | extra)
        self.assertEqual(sample(raw[:7], "0ef0", "0e6a")["sets"][0]["timings"], expected)
        self.assertEqual(sample(raw, "0ef0", "0e6a")["status"], "sampler_unavailable")
        self.assertEqual(sample(raw, slot="0eab")["status"], "sampler_unavailable")
        for bad in (raw[:-1], raw[:7], channel("6fb0")["registers"]):
            self.assertEqual(sample(bad)["status"], "sampler_unavailable")
        for index, value in [(2, 0xffffffff), (0, 0xc1e529), (3, 0xffffffff)]:
            self.assertEqual(sample(raw[:index] + [value] + raw[index+1:])["status"], "undecoded")
        self.sysfs = self.sysfs.parent / "sandy"
        self.device("0000:ff:10.4", "0x3cb4")
        self.device("0000:ff:0f.2", "0x3caa")
        raw[3], raw[5] = 0x6532176a, 0x5a569450
        del expected["tPRPDEN"]
        expected.update(tCWL=6, tWRRDDR=7, tRDWRSR=11, tRDWRDR=9, tRDWRDD=10)
        active, = sample(raw, "3cb4", "3caa")["sets"]
        self.assertEqual(active["channels"], ["A"])
        self.assertEqual(active["timings"], expected | extra)

    def test_ddr4_rejects_foreign_snapshot(self):
        self.device()
        self.device("0000:ff:13.2", "0x6faa")
        self.assertEqual(self.read(channel("6fb0"), modules=[slots("6faa", 8)])["status"], "")
        for rows, dimms in [([channel("6fb0", bus=127)], []), ([channel("6fd0")], []),
                            ([channel("6fb0")], [slots("6fab", 8)])]:
            self.assertEqual(self.read(*rows, modules=dimms)["status"], "sampler_unavailable")

    def ddr4_devices(self):
        for bus in ("7f", "ff"):
            for dev, prefix, functions, ids in [("14", "6fb", "01", "01"), ("15", "6fb", "01", "45"),
                                                ("17", "6fd", "01", "01"), ("18", "6fd", "01", "45"),
                                                ("13", "6fa", "2345", "abcd"),
                                                ("16", "6f6", "2345", "abcd")]:
                for fn, suffix in zip(functions, ids):
                    self.device(f"0000:{bus}:{dev}.{fn}", "0x" + prefix + suffix)

    def test_matching_channels_share_one_set_of_decoded_timings(self):
        self.ddr4_devices()
        result = self.read(*map(channel, ("6fb0", "6fb1", "6fd0", "6fd1")),
                           modules=[slots(device, 8, 8) for device in ("6faa", "6fab", "6f6a", "6f6b")])
        self.assertEqual({k: result[k] for k in ("status", "undecoded", "grade", "scrambling")},
                         {"status": "", "undecoded": 0, "grade": 2400, "scrambling": True})
        active, = result["sets"]
        self.assertEqual(active["channels"], ["A", "B", "C", "D"])
        self.assertEqual(active["timings"], TIMINGS)
        self.assertEqual(active["chips"], {"tWR": 20, "tRTP": 10})
        # At 2497 MT/s, 3.3 ns are 4.1 clocks and 21 ns are 26.2 clocks.
        self.assertEqual(active["below"], {"tRRD": 5, "tFAW": 27})

    def test_different_channels_and_sockets_stay_apart(self):
        self.ddr4_devices()
        result = self.read(channel("6fb0"), channel("6fb4", tRDWRDD=15), scrambling=(7, 0))
        self.assertEqual([s["channels"] for s in result["sets"]], [["A"], ["C"]])
        self.assertEqual([s["timings"]["tRDWRDD"] for s in result["sets"]], [14, 15])
        self.assertIsNone(result["scrambling"])
        result = self.read(channel("6fb0", bus=127), channel("6fb0"), channel("6fd1"), scrambling=(0,))
        self.assertEqual([s["channels"] for s in result["sets"]], [["7f A", "ff A", "ff D"]])
        self.assertIs(result["scrambling"], False)
        # Four channels on each controller: no letter may stand for two of them.
        result = self.read(*map(channel, ("6fb0", "6fb1", "6fb4", "6fb5", "6fd0", "6fd5")))
        self.assertEqual([s["channels"] for s in result["sets"]], [["A", "B", "C", "D", "E", "H"]])

    def test_chip_width_of_each_channel_decides_its_activation_minimums(self):
        self.ddr4_devices()
        self.modules = [{"type": "DDR4", "configuredMts": 2400}]
        x16 = {"tRRD": 7, "tRRD_L": 8, "tFAW": 36}
        for widths, expected in [
            ((4, 4), {}),  # Usual in servers, where a tFAW of 16 clocks is allowed.
            ((8, None), {"tFAW": 26}), ((None, 16), x16), ((8, 16, None), x16),
            # No false alarm if the width is not known.
            ((), {}), ((None, None, None), {}), ((8, "reserved"), {}),
        ]:
            with self.subTest(widths=widths):
                result = self.read(channel("6fd1"), modules=[slots("6f6b", *widths)] if widths else [])
                self.assertEqual(result["sets"][0]["below"], expected)
        # Equal timings, but each channel is judged by its own modules.
        result = self.read(channel("6fb0"), channel("6fb1"), channel("6fd0"),
                           modules=[slots("6faa", 4), slots("6fab", 8), slots("6f6a", 4)])
        self.assertEqual([(s["channels"], s["below"]) for s in result["sets"]],
                         [(["A", "C"], {}), (["B"], {"tFAW": 26})])

    def test_registers_that_contradict_each_other_are_not_timings(self):
        self.ddr4_devices()
        broken = [channel("6fb0", CL=15), channel("6fb1", tREFI=999), channel("6fd0", tRFC=99),
                  {**channel("6fd1"), "registers": [0xffffffff] * 11}]
        result = self.read(*broken, channel("6fb4", CL=17, mode=0b101 << 9 | 0b110 << 4 | 1 << 2))
        self.assertEqual((result["status"], result["undecoded"]), ("", 4))
        self.assertEqual([s["timings"]["CL"] for s in result["sets"]], [17])
        result = self.read(*broken)
        self.assertEqual((result["status"], result["sets"], result["undecoded"]), ("undecoded", [], 4))

    def test_missing_records_say_why(self):
        from collector import controller_memory

        self.device("0000:ff:14.0", "0x2fb0")
        self.device("0000:00:14.0", "0x6fb0", vendor="0x1022")
        nothing = {"undecoded": 0, "sets": [], "grade": None, "scrambling": None}
        self.assertEqual(self.read(channel("6fb0")), {"status": "unsupported", **nothing})
        self.device("0000:7f:14.0")
        self.cache.unlink()
        for path in (self.cache, None):
            self.assertEqual(controller_memory(self.sysfs, path, 100_000, self.modules),
                             {"status": "sampler_unavailable", **nothing})
        good = channel("6fb0")
        for channels, options in [
            ([good], {"stamp": -50_001}), ([good], {"stamp": 100_001}), ([good, good], {}), ([good], {"extra": 1}),
            ([good], {"scrambling": [8]}), ([good], {"scrambling": 7}), ([{**good, "device": "6fb2"}], {}),
            ([{**good, "bus": 256}], {}), ([{**good, "registers": good["registers"][1:]}], {}),
            ([{**good, "registers": [*good["registers"][1:], 1 << 32]}], {}),
            ([{**good, "registers": [*good["registers"][1:], True]}], {}), ([{**good, "seed": 1}], {}),
            ([good], {"modules": {}}), ([good], {"modules": [slots("6faa", 8)] * 2}),
            ([good], {"modules": [slots("6fb0", 8)]}), ([good], {"modules": [{**slots("6faa"), "registers": [0]}]}),
        ]:
            with self.subTest(channels=channels, options=options):
                self.assertEqual(self.read(*channels, **options)["status"], "sampler_unavailable")

    def test_ddr4_minimums_follow_the_configured_speed_grade(self):
        from collector import below_minimum

        fast = TIMINGS | {"tRRD": 4, "tRRD_L": 4, "tCCD_L": 4, "tCCD_WR_L": 4, "tWR": 10, "tFAW": 20}
        for rate, grade, expected in [
            (1600, 1600, {"tRRD_L": 5, "tCCD_L": 5, "tCCD_WR_L": 5, "tWR": 12}),
            (2133, 2133, {"tRRD_L": 6, "tCCD_L": 6, "tCCD_WR_L": 6, "tWR": 16, "tFAW": 23}),
            (2399, 2400, {"tRRD_L": 6, "tCCD_L": 6, "tCCD_WR_L": 6, "tWR": 18, "tFAW": 26}),
            # An overclocked 2400 grade keeps the 2400 times: 3.3 ns are 4.1 clocks here.
            (2497, 2400, {"tRRD": 5, "tRRD_L": 7, "tCCD_L": 7, "tCCD_WR_L": 7, "tWR": 20, "tFAW": 27}),
            (3200, 3200, {"tRRD_L": 8, "tCCD_L": 8, "tCCD_WR_L": 8, "tWR": 24, "tFAW": 34, "tWTR_L": 12, "tRTP": 12, "tCKE": 8}),
        ]:
            with self.subTest(rate=rate):
                self.assertEqual(below_minimum(fast, rate, 8), (grade, expected))
        self.modules[1]["type"] = "DDR3"
        self.device()
        result = self.read(channel("6fb0"))
        self.assertEqual((result["grade"], result["sets"][0]["below"]), (None, {}))


class MemoryInventoryTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name)
        self.sysfs = self.path / "sys"
        self.sysfs.mkdir()
        self.udevadm = self.fake_udevadm(properties())

    def fake_udevadm(self, text, status=0):
        fixture = self.path / "udev.properties"
        fixture.write_text(text)
        tool = self.path / "udevadm"
        tool.write_text(f'#!/bin/sh\n[ "$*" = "{ARGV}" ] || exit 3\ncat "{fixture}"\nexit {status}\n')
        tool.chmod(0o755)
        return tool

    def memory(self, udevadm=None):
        tool = udevadm or self.udevadm
        run = subprocess.run([sys.executable, "-IB", str(ROOT / "collector.py"), "--memory",
                              "--sysfs", str(self.sysfs), "--udevadm", str(tool)],
                             capture_output=True, text=True, timeout=8, check=False)
        self.assertEqual((run.returncode, run.stderr), (0, ""))
        self.assertEqual(run.stdout.count("\n"), 1)
        self.assertNotIn("SECRET", run.stdout)
        payload = json.loads(run.stdout)
        self.assertEqual(payload["version"], 1)
        return payload["memory"]

    def add_spd(self, address, data, driver="ee1004", name=None):
        device = self.sysfs / f"devices/pci0000:00/0000:00:1f.3/i2c-{address.split('-')[0]}/{address}"
        device.mkdir(parents=True)
        (device / "name").write_text((name or driver) + "\n")
        leaf = device / "eeprom"
        if isinstance(data, Path):
            leaf.symlink_to(data)
        else:
            leaf.write_bytes(bytes(data))
        alias = self.sysfs / "bus/i2c/drivers" / driver / address
        alias.parent.mkdir(parents=True, exist_ok=True)
        alias.symlink_to(device, target_is_directory=True)

    def test_firmware_inventory_keeps_populated_slots_without_serials(self):
        memory = self.memory()
        self.assertTrue(memory["firmware"])
        rows = [(m["slot"], m["bank"], m["sizeMiB"], m["type"], m["form"], m["ranks"], m["maxMts"],
                 m["configuredMts"], m["configuredMv"], m["manufacturer"], m["manufacturerSource"], m["part"])
                for m in memory["modules"]]
        self.assertEqual(rows, [
            ("DIMM_A1", "NODE 1", 16384, "DDR4", "DIMM", 2, 3466, 2495, None, "G.Skill", "part_number",
             "F4-3600C16-16GTZNC"),
            ("DIMM_B1", "NODE 1", 8192, "DDR4", "DIMM", 1, 3200, 3200, 1350, "G.Skill", "firmware", "Example-8G"),
            ("ChannelA-DIMM0", "", 32768, "DDR5", "SODIMM", None, 5600, 5600, 1100, "Samsung", "firmware",
             "M425R4GA3BB0-CQKOD"),
        ])
        self.assertEqual((memory["spd"], memory["spdUnreadable"]), ([], 0))

    def test_unknown_vendor_formats_are_not_guessed(self):
        devices = {0: {**FIRMWARE[0], "PART_NUMBER": "ABC-123", "MANUFACTURER": "0000"},
                   1: {**FIRMWARE[2], "MANUFACTURER": "04CC"}}  # even parity: invalid JEP106 byte
        memory = self.memory(self.fake_udevadm(properties(devices)))
        self.assertEqual([(m["manufacturer"], m["manufacturerSource"]) for m in memory["modules"]],
                         [("", ""), ("", "")])

    def test_udevadm_failure_or_oversized_output_is_an_empty_inventory(self):
        for text, status in ((properties(), 1), (properties() + "X" * 70_000, 0)):
            with self.subTest(status=status, bytes=len(text)):
                result = self.memory(self.fake_udevadm(text, status))
                controller = result.pop("controller")
                self.assertEqual((controller["status"], controller["sets"]), ("unsupported", []))
                self.assertEqual(result, {"firmware": False, "modules": [], "spd": [], "spdUnreadable": 0})

    def test_ddr1_spd_clock_points_and_firmware_labels(self):
        data = spd_ddr1()
        self.add_spd("1-0050", data, "eeprom")
        self.add_spd("1-0051", data, "at24", "spd")
        self.add_spd("1-0052", data, "at24", "24c02")
        data[30] ^= 1
        self.add_spd("1-0053", data, "eeprom")
        self.add_spd("1-0054", data[:128], "at24", "spd")
        props = properties({i: {"SIZE": 512 << 20, "TYPE": kind, "CONFIGURED_SPEED_MTS": 333,
                               "CONFIGURED_VOLTAGE": "2.5"} for i, kind in enumerate(("DDR", "DDR1"))})
        memory = self.memory(self.fake_udevadm(props))
        self.assertEqual([(m["type"], m["configuredMts"], m["configuredMv"]) for m in memory["modules"]],
                         [("DDR", 333, 2500), ("DDR1", 333, 2500)])
        self.assertEqual(memory["controller"]["sets"], [])
        self.assertEqual(memory["spdUnreadable"], 2)
        rows = [{"kind": "jedec", "number": 0, "rate": rate, "cycles": cycles, "mv": 2500,
                 "secondary": {"tRC": rc, "tRFC": rfc, "tRRD": 2}} for rate, cycles, rc, rfc in (
                     (333, [2.5, 3, 3, 7], 10, 13), (267, [2, 3, 2, 6], 8, 10), (200, [1.5, 2, 2, 4], 6, 8))]
        self.assertEqual(memory["spd"], [{"address": address, "type": "DDR1", "manufacturer": "Kingston",
                                         "part": "EX-DDR1", "profiles": rows} for address in ("1-0050", "1-0051")])
        self.assertIs(type(memory["spd"][0]["profiles"][1]["cycles"][0]), int)

    def test_ddr1_spd_reserved_values_and_sparse_cas(self):
        def save(address, changes):
            d = spd_ddr1()
            for pos, value in changes.items():
                d[pos] = value
            d[63] = sum(d[:63]) & 255
            self.add_spd(address, d, "eeprom")

        save("1-0050", {18: 0x0a, 62: 0, 65: 0x18})  # no CL 2, rev 0 has no tRC/tRFC, bad ID parity
        save("1-0051", {23: 0x7a, 41: 255, 42: 255})  # no DDR2 fraction codes
        save("1-0052", {18: 0x60, 9: 0x50, 23: 0x67, 41: 254, 62: 0x11})
        save("1-0053", {18: 1, 9: 0xa0, 28: 3, 41: 0, 42: 0})
        save("1-0054", {25: 0xff})
        save("1-0055", {62: 0x20})  # unknown encoding even with a valid checksum
        save("1-0056", {9: 0x30, 18: 0x40})
        save("1-0057", {9: 0xf9, 18: 1})
        invalid = [(8, 5), (9, 0), (9, 0x5a), (9, 0x06), (18, 0), (18, 0x8e), (27, 3), (29, 0), (30, 0)]
        for bus, (pos, value) in enumerate(invalid, 2):
            save(f"{bus}-0050", {pos: value})
        memory = self.memory()
        self.assertEqual(memory["spdUnreadable"], 1)
        rows = {s["address"]: s["profiles"] for s in memory["spd"]}
        self.assertEqual(memory["spd"][0]["manufacturer"], "")
        for address in ("1-0050", "1-0051"):
            self.assertEqual([(p["cycles"][0], p["rate"]) for p in rows[address]], [(2.5, 333), (1.5, 200)])
        self.assertEqual(rows["1-0050"][0]["secondary"], {"tRRD": 2})
        self.assertEqual(rows["1-0051"][0]["secondary"], {"tRRD": 2, "tRFC": 43})
        self.assertEqual(rows["1-0052"][0]["secondary"], {"tRC": 51, "tRFC": 15, "tRRD": 3})
        self.assertEqual([(p["cycles"][0], p["rate"]) for p in rows["1-0052"]], [(4, 400), (3.5, 299)])
        self.assertEqual(rows["1-0053"], [{"kind": "jedec", "number": 0, "rate": 200,
                                           "cycles": [1, 2, 2, 4], "mv": 2500}])
        self.assertEqual([p["cycles"][0] for p in rows["1-0054"]], [2.5, 2])
        self.assertNotIn("1-0055", rows)
        self.assertEqual((rows["1-0056"][0]["rate"], rows["1-0057"][0]["rate"]), (667, 126))
        for bus in range(2, 2 + len(invalid)):
            self.assertEqual(rows[f"{bus}-0050"], [], invalid[bus - 2])

    def test_legacy_spd_requires_bound_driver_checksum_and_known_timebase(self):
        d2 = bytearray(256)
        d2[:3] = bytes([128, 8, 8])
        d2[8], d2[9], d2[18], d2[27], d2[29], d2[30] = 5, 0x30, 0x30, 60, 60, 45
        d2[63], d2[64] = sum(d2[:63]) & 255, 0xce
        d2[73:77] = b"EX-2"
        self.add_spd("2-0050", d2, "eeprom")
        d2[30] ^= 1
        self.add_spd("2-0051", d2, "at24", "spd")
        d3 = bytearray(256)
        d3[:3] = bytes([0x92, 0x11, 0x0b])
        d3[6], d3[9], d3[10], d3[11], d3[12] = 2, 0x11, 1, 8, 12
        d3[14], d3[16], d3[18], d3[20], d3[21], d3[22] = 32, 108, 108, 108, 1, 32
        d3[117:119], d3[128:132] = b"\x80\x2c", b"EX-3"
        def save(address, length):
            struct.pack_into("<H", d3, 126, binascii.crc_hqx(d3[:length], 0))
            self.add_spd(address, d3, "at24", "spd")
        save("3-0050", 117)
        d3[0], d3[11] = 0x12, 0
        save("3-0051", 126)
        d3[9] ^= 1
        self.add_spd("3-0052", d3, "at24", "spd")
        self.add_spd("3-0053", d3, "at24", "24c02")
        memory = self.memory()
        self.assertEqual(memory["spdUnreadable"], 2)
        by_type = {s["part"]: s for s in memory["spd"] if s["profiles"]}
        self.assertEqual(len(memory["spd"]), 3)
        for part, kind, maker, rate, cycles, mv in [
            ("EX-2", "DDR2", "Samsung", 667, [5, 5, 5, 15], 1800),
            ("EX-3", "DDR3", "Micron", 1333, [9, 9, 9, 24], 1350),
        ]:
            s = by_type[part]
            self.assertEqual((s["type"], s["manufacturer"]), (kind, maker))
            self.assertEqual(s["profiles"], [{"kind": "jedec", "number": 0, "rate": rate,
                                              "cycles": cycles, "mv": mv}])

    def test_legacy_spd_secondary_and_profile_specific_xmp_timebase(self):
        d = bytearray(256)
        d[:3] = bytes((128, 8, 8))
        d[8], d[9], d[18] = 5, 0x30, 0x30
        d[27:31] = bytes((60, 30, 60, 45))
        d[36:39] = bytes((60, 30, 30))
        d[40:43] = bytes((0x17, 60, 2))  # tRC 60.25 ns, tRFC 258.5 ns
        d[63] = sum(d[:63]) & 255
        self.add_spd("2-0050", d, "eeprom")
        d = bytearray(256)
        d[:3] = bytes((0x12, 0x11, 11))
        d[9:13] = bytes((0x11, 1, 8, 12))
        d[14:24] = bytes((32, 0, 108, 120, 108, 60, 108, 0x11, 32, 140))
        d[24:30] = bytes((0, 5, 60, 60, 0, 240))
        d[38] = 20
        d[176:185] = bytes((12, 74, 2, 0x13, 0, 0, 1, 8, 0x11))
        d[220:232] = bytes((0x2d, 10, 90, 32, 0, 80, 90, 100, 120, 16, 240, 74))
        d[234:241] = bytes((0, 5, 60, 60, 0, 200, 60))
        d[249] = 3  # XMP 1.3 fine tRCD above the cycle boundary
        crc(d, 0, 126, 126)
        self.add_spd("3-0050", d, "at24", "spd")
        d[184] = 0
        self.add_spd("3-0051", d, "at24", "spd")
        rows = {s["address"]: s["profiles"] for s in self.memory()["spd"]}
        self.assertEqual(rows["2-0050"][0].get("secondary"), {
            "tRC": 21, "tRFC": 87, "tRRD": 3, "tWR": 5, "tWTR": 3, "tRTP": 3})
        xmp, base = rows["3-0050"]
        self.assertEqual(rows["3-0051"], [base])
        self.assertEqual(base["secondary"], {"tRC": 34, "tRFC": 107, "tRRD": 5, "tWR": 10,
                                             "tWTR": 5, "tRTP": 5, "tFAW": 20})
        self.assertEqual(xmp, {"kind": "xmp", "number": 2, "rate": 1600, "cycles": [9, 11, 9, 24], "mv": 1650,
                               "secondary": {"tRC": 33, "tRFC": 128, "tCWL": 8, "tRRD": 6, "tWR": 12,
                                             "tWTR": 6, "tRTP": 6, "tFAW": 20}})

    def test_ddr4_spd_distinguishes_xmp_and_jedec_secondary(self):
        d = spd_ddr4()
        d[27], d[29] = 0x11, 110
        struct.pack_into("<3H", d, 30, 2800, 2080, 1280)
        d[36:46] = bytes((0, 168, 30, 40, 40, 0, 120, 0, 20, 60))
        d[119] = 2
        d[404], d[406] = 16, 14
        struct.pack_into("<3H", d, 407, 2400, 1600, 960)
        d[413:417] = bytes((0, 160, 30, 40))
        d[425] = 3
        crc(d, 0, 126, 126)
        self.add_spd("4-0050", d)
        d[17] = 1
        crc(d, 0, 126, 126)
        self.add_spd("4-0051", d)
        rows = {s["address"]: s["profiles"] for s in self.memory()["spd"]}
        self.assertEqual(rows["4-0051"], [])
        xmp, base = rows["4-0050"]
        self.assertEqual(xmp.get("secondary"), {"tRC": 54, "tRFC1": 480, "tRFC2": 320, "tRFC4": 192,
                                                "tFAW": 32, "tRRD_S": 6, "tRRD_L": 9})
        self.assertEqual(base.get("secondary"), {"tRC": 74, "tRFC1": 560, "tRFC2": 416, "tRFC4": 256,
                                                 "tFAW": 34, "tRRD_S": 7, "tRRD_L": 8, "tCCD_L": 8,
                                                 "tWR": 24, "tWTR_S": 4, "tWTR_L": 12})

    def test_expo_profiles_have_their_own_crc_and_clock(self):
        d = spd_ddr5()
        d[832:838] = b"EXPO\x10\x33"
        d[842] = 0x27
        struct.pack_into("<18H", d, 846, 333, 10000, 12000, 12000, 26000, 38000, 30000, 280, 160, 130,
                         5000, 5000, 10000, 9000, 12000, 9000, 3000, 8000)
        d[882:922] = d[842:882]
        struct.pack_into("<H", d, 886, 400)
        crc(d, 832, 958, 958)
        self.add_spd("5-0050", d, "spd5118")
        d[919] ^= 1
        self.add_spd("5-0051", d, "spd5118")
        d[836] = 0x20
        crc(d, 832, 958, 958)
        self.add_spd("5-0052", d, "spd5118")
        rows = {s["address"]: s["profiles"] for s in self.memory()["spd"]}
        self.assertEqual([p["kind"] for p in rows["5-0050"]], ["expo", "expo", "jedec"])
        first, second, base = rows["5-0050"]
        self.assertEqual(first, {"kind": "expo", "number": 1, "rate": 6000, "cycles": [30, 36, 36, 78], "mv": 1350,
                                 "secondary": {"tRC": 114, "tWR": 90, "tRFC1": 840, "tRFC2": 480, "tRFCsb": 390,
                                               "tRRD_L": 15, "tCCD_L": 15, "tCCD_L_WR": 30, "tCCD_L_WR2": 27,
                                               "tFAW": 36, "tCCD_L_WTR": 27, "tCCD_S_WTR": 9, "tRTP": 24}})
        self.assertEqual((second["number"], second["rate"], second["secondary"]["tRFC1"]), (2, 5000, 700))
        self.assertEqual(rows["5-0051"], [base])
        self.assertEqual(rows["5-0052"], [base])

    def test_ddr5_spd_minimum_clocks_refresh_units_and_xmp_crc(self):
        d = spd_ddr5()
        d[1] = 0x12
        struct.pack_into("<6H", d, 38, 48000, 30000, 295, 160, 130, 90)
        for i, ps, floor in [(70, 5000, 8), (82, 10666, 32), (91, 7500, 12), (94, 2500, 4)]:
            struct.pack_into("<HB", d, i, ps, floor)
        crc(d, 0, 510, 510)
        d[640:644] = bytes((12, 74, 0x30, 1))
        crc(d, 640, 702, 702)
        d[705] = 0x27
        struct.pack_into("<2H", d, 709, 333, 32)
        struct.pack_into("<10H", d, 717, 10000, 12000, 12000, 26000, 38000, 30000, 280, 160, 130, 5000)
        d[737] = 8
        struct.pack_into("<HB", d, 756, 10666, 36)
        d[764] = 2
        crc(d, 704, 766, 766)
        self.add_spd("5-0050", d, "spd5118")
        for address, index in [("5-0051", 645), ("5-0052", 720), ("5-0053", 70)]:
            bad = d.copy()
            bad[index] ^= 1
            self.add_spd(address, bad, "spd5118")
        d[1], d[4] = 0x11, 0x44
        crc(d, 0, 510, 510)
        self.add_spd("5-0054", d, "spd5118")
        memory = self.memory()
        self.assertEqual(memory["spdUnreadable"], 1)
        rows = {s["address"]: s["profiles"] for s in memory["spd"]}
        self.assertEqual(len(rows["5-0050"]), 2)
        xmp, base = rows["5-0050"]
        self.assertEqual(rows["5-0051"], [base])
        self.assertEqual(rows["5-0052"], [base])
        self.assertEqual(base["secondary"], {"tRC": 116, "tWR": 72, "tRFC1": 708, "tRFC2": 384, "tRFCsb": 312,
                                             "tRRD_L": 12, "tFAW": 32, "tRTP": 18, "tCCD_M": 6})
        self.assertEqual(xmp, {"kind": "xmp", "number": 1, "rate": 6000, "cycles": [30, 36, 36, 78], "mv": 1350,
                               "secondary": {"tRC": 114, "tWR": 90, "tRFC1": 840, "tRFC2": 480, "tRFCsb": 390,
                                             "tRRD_L": 15, "tFAW": 36, "CR": 2}})
        self.assertNotIn("tCCD_M", rows["5-0054"][1]["secondary"])
        self.assertEqual(rows["5-0054"][1]["secondary"]["tRFC1_dlr"], 216)

    def test_dram_fields_follow_the_spd_generation(self):
        d = bytearray(256)
        d[:5] = bytes((0x12, 0x11, 11, 2, 4))
        d[7:9] = bytes((1, 3))
        d[117:119] = d[148:150] = bytes((128, 173))
        d[128:146] = b"HMT451U6MFR8C-PB".ljust(18)
        d[150] = 66  # manufacturer-specific, not a stepping
        crc(d, 0, 126, 126)
        self.add_spd("2-0050", d, "at24", "spd")
        d = spd_ddr5()
        d[4], d[6], d[235] = 4, 32, 0x22
        d[512:514] = bytes((128, 173))
        d[521:551] = b"HMCG78AGBUA081N".ljust(30)
        d[552:555] = bytes((128, 173, 2))
        crc(d, 0, 510, 510)
        self.add_spd("3-0050", d, "spd5118")
        d[234] = 64
        crc(d, 0, 510, 510)
        self.add_spd("3-0051", d, "spd5118")
        rows = self.memory()["spd"]
        self.assertEqual([(s["type"], s.get("dram", {}).get("die")) for s in rows],
                         [("DDR3", "MFR"), ("DDR5", "A-die"), ("DDR5", "")])
        self.assertEqual([s["dram"]["stepping"] for s in rows], ["", "0x02", "0x02"])
        self.assertEqual([s["dram"]["densityMbit"] for s in rows], [4096, 16384, None])

    def test_ddr5_samsung_requires_matching_chip_and_density(self):
        d = spd_ddr5()
        d[4], d[6], d[235] = 4, 32, 0x22
        d[521:551] = b"M323R2GA3BB0-CQKOD".ljust(30)
        d[552:555] = bytes((128, 206, 255))
        for i, (density, maker) in enumerate(((4, 206), (5, 206), (4, 173))):
            d[4], d[553] = density, maker
            crc(d, 0, 510, 510)
            self.add_spd(f"3-005{i}", d, "spd5118")
        self.assertEqual([(s["dram"]["die"], s["dram"]["confidence"]) for s in self.memory()["spd"]],
                         [("B-die", "high"), ("", "unknown"), ("", "unknown")])

    def test_dram_xmp_at_3466_is_only_a_candidate(self):
        d = spd_ddr4()
        d[4], d[12], d[13] = 0x85, 1, 3
        d[320:322] = bytes((4, 205))
        d[329:349] = b"F4-3466C16-8GTZR".ljust(20)
        d[350:353] = bytes((128, 173, 255))
        d[431] = 256 - 48  # 577 ps
        d[401:406] = bytes((73, 83, 83, 0, 175))
        crc(d, 0, 126, 126)
        self.add_spd("4-0050", d)
        d[393] = 0x94  # 1.20 V instead of the tested bin
        self.add_spd("4-0051", d)
        rows = self.memory()["spd"]
        self.assertEqual(rows[0]["profiles"][0]["rate"], 3466)
        self.assertEqual(rows[0]["profiles"][0]["cycles"], [16, 18, 18, 38])
        self.assertEqual([s.get("dram", {}).get("die") for s in rows], ["CJR", ""])
        self.assertEqual(rows[0]["dram"]["confidence"], "probable")

    def test_dram_identity_is_not_module_maker_or_stepping_letter(self):
        d = spd_ddr4()
        d[4], d[12], d[13] = 0x85, 1, 3
        d[320:322] = b'\x80\xce'
        d[329:349] = b'M378A1K43BB2-CRC'.ljust(20)
        d[349:353] = bytes([0x43, 0x80, 0xce, 0])
        crc(d, 0, 126, 126)
        self.add_spd('1-0050', d)
        d[329:349] = b'M378A1K43CB2-CTD'.ljust(20)
        d[352] = 0xff
        self.add_spd('1-0051', d)
        d[351:353] = bytes([0xad, 0xb1])
        self.add_spd('1-0052', d)
        d[351] = 0x4e  # corrupted parity; the base CRC does not cover these bytes
        self.add_spd('1-0053', d)
        d[351], d[12] = 0xce, 9  # wrong rank count for this exact part
        crc(d, 0, 126, 126)
        self.add_spd('1-0054', d)
        d[12] = 0x41  # asymmetric
        crc(d, 0, 126, 126)
        self.add_spd('1-0055', d)
        spd = self.memory()['spd']
        self.assertEqual(len(spd), 6)
        self.assertEqual(spd[0].get("moduleRevision"), "0x43")
        self.assertTrue(all('dram' in s for s in spd))
        a, b, conflict, bad, rank, mixed = [s['dram'] for s in spd]
        self.assertEqual((a['manufacturer'], a['densityMbit'], a['organization'], a['stepping'],
                          a['die'], a['confidence']), ('Samsung', 8192, '1Rx8', '0x00', 'B-die', 'high'))
        self.assertIn('tRFC', a['note'])
        self.assertEqual((b['die'], b['stepping']), ('C-die', ''))
        self.assertEqual((conflict['manufacturer'], conflict['stepping']), ('SK hynix', '0xB1'))
        self.assertEqual(bad['manufacturer'], '')
        self.assertEqual(mixed['organization'], '')
        for item in (conflict, bad, rank, mixed):
            self.assertEqual((item['die'], item['confidence'], item['note']), ('', 'unknown', ''))

    def test_dram_inference_needs_the_exact_part_geometry_and_xmp(self):
        d = spd_ddr4()
        d[4], d[12], d[13] = 0x85, 1, 3
        d[320:322] = b'\x04\xcd'
        d[329:349] = b'F4-3200C14-8GTZR'.ljust(20)
        d[350:353] = b'\x80\xce\xff'
        crc(d, 0, 126, 126)
        self.add_spd('1-0050', d)
        d[401:406] = bytes([70, 70, 70, 0, 170])
        self.add_spd('1-0051', d)
        d[329:349] = b'F4-3200C14-8GTZR-X'.ljust(20)
        self.add_spd('1-0052', d)
        d[329:349] = b'F4-3600C16-16GTZNC'.ljust(20)
        d[350:353] = b'\x80\xad\x43'
        self.add_spd('1-0053', d)
        rows = self.memory()['spd']
        self.assertEqual([s.get('dram', {}).get('confidence') for s in rows],
                         ['unknown', 'probable', 'unknown', 'unknown'])
        self.assertEqual((rows[1]['manufacturer'], rows[1]['dram']['manufacturer'], rows[1]['dram']['die']),
                         ('G.Skill', 'Samsung', 'B-die'))
        self.assertIn('XMP', rows[1]['dram']['evidence'])

    def test_offline_dram_markings_do_not_match_substrings(self):
        for code, die, confidence in [('04213X8810B', 'B-die', 'high'), ('8810C', 'C-die', 'high'),
                                      ('8821C', 'CJR', 'high'), ('W942508BH-5', 'BH-5', 'confirmed'),
                                      ('d9gmh', 'D9GMH', 'confirmed'), ('H5CG48AGBDX018N', 'A-die', 'confirmed'),
                                      ('H5CGD8MGBDX021', 'M-die', 'confirmed'), ('D8BNJ', 'Rev. A', 'confirmed'),
                                      ('K4RAH086VB-BCQK', 'B-die', 'confirmed'), ('H5CGD8MGBD', '', 'unknown'),
                                      ('04213XD9GMH', '', 'unknown'), ('not8810B', '', 'unknown'),
                                      ('B', '', 'unknown')]:
            run = subprocess.run([sys.executable, '-IB', str(ROOT / 'collector.py'), '--dram-ic', code],
                                 capture_output=True, text=True, timeout=5)
            self.assertEqual((run.returncode, run.stderr), (0, ''))
            result = json.loads(run.stdout)
            self.assertEqual((result['die'], result['confidence']), (die, confidence))
            self.assertNotIn('not8810B', run.stdout)

    def test_dram_lookup_requires_one_standalone_code(self):
        for extra in (['--memory'], ['--dram-ic', '8810C']):
            run = subprocess.run([sys.executable, '-IB', str(ROOT / 'collector.py'), '--dram-ic', '8810B', *extra],
                                 capture_output=True, text=True, timeout=5)
            self.assertEqual((run.returncode, run.stdout), (2, ''))

    def test_bound_ddr4_spd_reports_jedec_and_xmp_profiles(self):
        self.add_spd("3-0050", spd_ddr4())
        bad = spd_ddr4()
        bad[24] ^= 1
        self.add_spd("3-0051", bad)
        self.add_spd("3-0052", spd_ddr4(), name="other")
        outside = self.path / "outside.bin"
        outside.write_bytes(bytes(spd_ddr4()))
        self.add_spd("3-0053", outside)
        self.add_spd("3-0054", b"")
        memory = self.memory()
        spd, = memory["spd"]
        self.assertEqual((spd["address"], spd["type"], spd["manufacturer"], spd["part"]),
                         ("3-0050", "DDR4", "Micron", "EX-3200-SPD"))
        self.assertEqual(spd["profiles"], [
            {"kind": "xmp", "number": 1, "rate": 3200, "cycles": [16, 18, 18, 36], "mv": 1350},
            {"kind": "jedec", "number": 0, "rate": 3200, "cycles": [22, 22, 22, 52], "mv": 1200},
        ])
        self.assertEqual(memory["spdUnreadable"], 3)
        self.assertNotIn("deadbeef", json.dumps(memory))

    def test_bound_ddr5_spd_uses_ddr5_rounding_and_supported_cas(self):
        self.add_spd("5-0051", spd_ddr5(), driver="spd5118")
        spd, = self.memory()["spd"]
        self.assertEqual((spd["type"], spd["manufacturer"], spd["part"]), ("DDR5", "Samsung", "M425R4GA3BB0-CQKOD"))
        self.assertEqual(spd["profiles"], [
            {"kind": "jedec", "number": 0, "rate": 4800, "cycles": [40, 39, 39, 77], "mv": 1100}])

    def test_rounded_ddr4_clock_does_not_invent_an_extra_timing_cycle(self):
        spd = spd_ddr4()
        spd[386] = 0  # No XMP, DDR4-2400 base timings.
        spd[18], spd[125] = 7, 214  # 875 ps minus 42 ps is the quantized 833 ps.
        spd[20:24] = bytes((0, 8, 0, 0))  # Only CL18 available.
        spd[24:27] = bytes((120, 120, 120))  # 15 ns = 18 cycles at 2400 MT/s.
        crc(spd, 0, 126, 126)
        self.add_spd("3-0050", spd)
        self.assertEqual(self.memory()["spd"][0]["profiles"], [
            {"kind": "jedec", "number": 0, "rate": 2400, "cycles": [18, 18, 18, 39], "mv": 1200}])

    def test_sensor_snapshots_do_not_read_memory_details(self):
        self.add_spd("3-0050", spd_ddr4())
        run = subprocess.run([sys.executable, "-IB", str(ROOT / "collector.py"), "--sysfs", str(self.sysfs),
                              "--udevadm", str(self.udevadm)], capture_output=True, text=True, timeout=8, check=False)
        self.assertEqual((run.returncode, run.stderr), (0, ""))
        self.assertNotIn("memory", json.loads(run.stdout))


if __name__ == "__main__":
    unittest.main()
