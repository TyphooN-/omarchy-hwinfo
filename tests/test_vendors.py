"""Hardware fixtures: no host devices, vendor tools or elevated access."""
import tempfile
import unittest
from pathlib import Path

from collector import Collector


class Vendors(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sys = Path(tmp.name) / "sys"

    def put(self, path, **files):
        directory = self.sys / path
        directory.mkdir(parents=True, exist_ok=True)
        for key, value in files.items():
            (directory / key).write_text(str(value))
        return directory

    def pci(self, slot, vendor="0x10de", code="0x030200", **files):
        return self.put("bus/pci/devices/" + slot, vendor=vendor, device="0x2684", **{"class": code}, **files)

    def read(self, query=None):
        c = Collector(self.sys)
        if query:
            c.nvidia_query = query
        snapshot = c.snapshot()
        self.assertFalse(snapshot["truncated"])
        return {g["id"]: g for g in snapshot["groups"]}

    def test_headless_nvidia_without_hwmon_or_tools(self):
        self.pci("0000:01:00.0")
        self.pci("0000:01:00.1", code="0x040300")
        groups = self.read()
        self.assertEqual(list(groups), ["gpu:0000:01:00.0"])
        gpu, = groups.values()
        self.assertIn("NVIDIA", gpu["label"])
        self.assertEqual(gpu["kind"], "gpu")
        self.assertTrue(all(r["status"] == "unavailable" and r["value"] is None for r in gpu["sensors"]))

    def test_drm_and_pci_without_hwmon(self):
        igpu = self.pci("0000:00:02.0", "0x8086", "0x030000")
        card = self.put("class/drm/card1", gt_act_freq_mhz=950)
        (card / "device").symlink_to(igpu)
        self.pci("0000:0a:00.0", "0x1002", "0x038000", gpu_busy_percent=93, mem_busy_percent=0,
                 mem_info_vram_total=400, mem_info_vram_used=100)
        self.pci("0000:0b:00.0", "0x8086", "0x030000")
        self.put("bus/pci/devices/0000:0b:00.0/tile0/gt0/freq0", act_freq=1700, cur_freq=2100)
        groups = self.read()
        self.assertEqual(len(groups), 3)
        for slot, expected in [("00:02.0", [950]), ("0a:00.0", [0, 25, 93]), ("0b:00.0", [1700])]:
            rows = groups["gpu:0000:" + slot]["sensors"]
            self.assertEqual(sorted(r["value"] for r in rows), expected)

    def test_thermal_fallback_and_motherboard_labels(self):
        self.put("class/dmi/id", board_vendor="Default string", board_name="To be filled by O.E.M.",
                 sys_vendor="Lenovo", product_name="ThinkPad")
        self.put("class/thermal/thermal_zone0", type="cpu-thermal", temp=48000)
        self.put("class/thermal/thermal_zone1", type="wifi", temp=44000)
        self.put("class/hwmon/hwmon0", name="it8688", in1_label="CPU VCORE", in1_input=1010,
                 fan1_label="CPU fan", fan1_input=810, in2_input=640, in3_label="DDR5 VDD", in3_input=1100)
        groups = self.read().values()
        board, = [g for g in groups if g["kind"] == "board"]
        self.assertEqual(board["label"], "Lenovo ThinkPad")
        self.assertEqual({r["label"] for r in board["sensors"]}, {"CPU fan", "in2"})
        self.assertEqual(sorted((g["kind"], r["value"]) for g in groups if g != board for r in g["sensors"]),
                         [("cpu", 1.01), ("cpu", 48), ("memory", 1.1)])
        self.put("class/hwmon/hwmon1", name="peci_cputemp", temp1_input=51000)
        self.assertEqual([r["value"] for g in self.read().values() if g["kind"] == "cpu"
                          for r in g["sensors"] if r["kind"] == "temperature"], [51])

    def test_server_graphics_identifies_matrox_without_claiming_sensors(self):
        slot = "0000:0a:00.0"
        (self.pci(slot, "0x102b", "0x030000") / "device").write_text("0x0534")
        gpu = self.read()["gpu:" + slot]
        self.assertEqual(gpu["label"], "Matrox G200eR2")
        self.assertEqual([(r["kind"], r["value"]) for r in gpu["sensors"]], [("availability", None)])

    def test_nvidia_extra_draw_is_optional_and_bound_to_pci_domain(self):
        c = Collector(self.sys)
        primary = ("00000000:42:00.0, NVIDIA GTX, N/A, 120, 29, 7, 0, 200, 405, 30, 40, 4096\n"
                   "00000001:42:00.0, NVIDIA GTX, 0, 120, 31, 7, 0, 200, 405, 30, 40, 4096\n")
        c.nvidia_query = lambda: primary
        c.nvidia_power_query = lambda: "0001:42:00.0, 40, 30\n0000:42:00.0, 12.25, 10.5\n"

        def draw():
            one, two = c.snapshot()["groups"]
            self.assertEqual(next(r["value"] for r in two["sensors"] if r["label"] == "GPU power"), 0)
            return {r["label"]: r for r in one["sensors"]}

        rows = draw()
        self.assertEqual(rows["GPU power"]["source"], "nvidia-smi/power.draw.instant")
        self.assertEqual(rows["Total GPU Power Draw"]["value"], 12.25)
        self.assertEqual(rows["GPU power limit"]["value"], 120)
        c.nvidia_power_query = lambda: "00000000:42:00.0, N/A, 10.5"
        rows = draw()
        self.assertEqual(rows["GPU power"]["method"], "driver_avg")
        self.assertEqual(rows["Total GPU Power Draw"]["value"], 10.5)
        c.nvidia_power_query = lambda: "0000:42:00.0, 1, 2\n" * 2
        self.assertIsNone(draw()["Total GPU Power Draw"]["value"])
        c.nvidia_power_query = lambda: self.fail("retry too soon")
        self.assertIsNone(draw()["GPU power"]["value"])
        c.next_power_probe = 0
        c.nvidia_query = lambda: primary.replace("N/A", "23")
        c.nvidia_power_query = lambda: self.fail("already has power")
        self.assertEqual(draw()["GPU power"]["value"], 23)

    def test_nvidia_pci_identity_units_and_no_double_counting(self):
        d = self.pci("0000:0a:00.0")
        self.pci("0001:0a:00.0")
        hw = self.put("class/hwmon/hwmon1", name="nvidia", power1_input=12500000, temp1_input=49000)
        (hw / "device").symlink_to(d)
        csv = ("00000001:0A:00.0, NVIDIA RTX A, 60.25, 200, 61, 93, 12, 1600, 8600, 45, 100, 400\n"
               "00000000:0A:00.0, NVIDIA RTX A, 50, N/A, 57, 0, [Not Supported], 200, 240, N/A, 5, 0\n")
        g = self.read(lambda: csv)
        self.assertEqual(len(g), 2)
        one, two = g.values()
        self.assertEqual(one["label"], "NVIDIA RTX A")
        self.assertEqual([r["value"] for r in one["sensors"] if r["kind"] == "temperature"], [49])
        self.assertEqual(sorted(r["value"] for r in one["sensors"] if r["kind"] == "power"), [12.5, 72.75])
        rows = {r["label"]: r for r in two["sensors"]}
        self.assertEqual((rows["GPU power limit"]["kind"], rows["GPU power limit"]["value"]), ("limit", 200))
        self.assertEqual((rows["GPU fan speed"]["kind"], rows["GPU fan speed"]["value"]), ("percent", 45))
        self.assertEqual(rows["VRAM used"]["value"], 25)
        self.assertEqual(rows["GPU utilization"]["value"], 93)
        self.assertEqual(rows["Memory clock"]["value"], 8600)
        self.assertEqual(rows["GPU power"]["source"], "nvidia-smi/power.draw")
        partial = self.read(lambda: csv.replace("60.25", "N/A"))
        total, = [r for r in partial[one["id"]]["sensors"] if r["method"] == "sum"]
        self.assertIsNone(total["value"])

    def test_smi_only_malformed_conflicting_and_sleeping(self):
        line = "0000:01:00.0, NVIDIA A, 0, N/A, 40, 101, NaN, -1, 0, N/A, 500, 20\n"
        gpu, = self.read(lambda: line).values()
        self.assertEqual({r["label"]: r["value"] for r in gpu["sensors"]},
                         {"GPU power": 0, "GPU temperature": 40, "Total GPU Power Draw": 0})
        for bad in (line * 2, line.replace("0000:", "01000000:"), "0000:01:00.0, bad"):
            self.assertFalse(self.read(lambda: bad))
        self.pci("0000:01:00.0", "0x8086")
        intel, = self.read(lambda: line).values()
        self.assertIn("Intel", intel["label"])
        self.pci("0000:01:00.0")
        self.put("bus/pci/devices/0000:01:00.0/power", runtime_status="suspended")
        sleeping, = self.read(lambda: self.fail("would wake GPU")).values()
        self.assertTrue(all(r["status"] == "sleeping" for r in sleeping["sensors"]))

    def test_identity_without_sensors_is_not_a_wattage(self):
        self.put("class/dmi/id", board_vendor="ASRock", board_name="X870")
        self.pci("0000:03:00.0", "0x1a03", "0x030000")
        c = Collector(self.sys)
        c.cpu = "AMD EPYC"
        groups = c.snapshot()["groups"]
        self.assertEqual([g["kind"] for g in groups], ["cpu", "gpu", "board"])
        self.assertTrue(all(r["kind"] == "availability" and r["value"] is None
                            for g in groups for r in g["sensors"]))

    def test_counter_only_gpu_and_cpu_direct_precedence(self):
        gpu = self.put("class/hwmon/hwmon0", name="xe_gt0", energy1_input=1000000)
        self.put("class/hwmon/hwmon1", name="amd_energy", energy1_input=1500000, energy1_label="Esocket0")
        clock = iter([0, 1, 2, 3])
        c = Collector(self.sys, clock=lambda: now)
        now = next(clock)
        self.assertTrue(all(r["status"] == "warming" for g in c.snapshot()["groups"] for r in g["sensors"]))
        now = next(clock)
        (gpu / "energy1_input").write_text("14700000")
        cpu, card = c.snapshot()["groups"]
        self.assertEqual(cpu["sensors"][0]["value"], 0)
        self.assertEqual([(r["method"], r["value"]) for r in card["sensors"]], [("counter", 13.7), ("sum", 13.7)])
        now = next(clock)
        (gpu / "energy1_input").write_text("30000")
        self.assertTrue(all(r["value"] is None for r in c.snapshot()["groups"][1]["sensors"]))
        now = next(clock)
        (gpu / "power1_average").write_text("1000000")
        self.assertEqual([r["value"] for r in c.snapshot()["groups"][1]["sensors"]], [1, 1])

    def test_named_devices_and_thermal_zones(self):
        for chip in ("k8temp", "k10temp", "zenpower", "sbtsi", "coretemp", "via-cputemp", "cpu-thermal"):
            with self.subTest(chip=chip):
                self.put("class/hwmon/hwmon0", name=chip, temp1_input=52500)
                self.assertEqual(next(iter(self.read().values()))["kind"], "cpu")
        for chip in ("asus_wmi_sensors", "asrock", "gigabyte_wmi", "msi_ec", "nct6687", "dell_smm",
                     "thinkpad", "hp_wmi_sensors", "f71882fg", "w83795", "it8628", "supermicro", "acpitz"):
            with self.subTest(chip=chip):
                self.put("class/hwmon/hwmon0", name=chip, temp1_input=37500)
                self.assertEqual(next(iter(self.read().values()))["kind"], "board")
        self.put("class/thermal/thermal_zone0", type="acpitz", temp=37500)
        self.put("class/thermal/thermal_zone1", type="x86_pkg_temp", temp=49000)
        self.assertEqual(sorted(g["kind"] for g in self.read().values()), ["board", "cpu"])

    def test_reported_frequency_fallback_only_without_policies(self):
        c = Collector(self.sys)
        c.cpuinfo = self.put("proc") / "cpuinfo"
        c.cpuinfo.write_text("processor : 2\ncpu MHz : 2099.125\n\nprocessor : 5\ncpu MHz : nan\n")
        row, = c.snapshot()["groups"][0]["sensors"]
        self.assertEqual((row["label"], row["value"]), ("CPU 2 reported frequency", 2099.125))
        self.put("devices/system/cpu/cpufreq/policy2", affected_cpus="2", scaling_cur_freq=2000000)
        row, = c.snapshot()["groups"][0]["sensors"]
        self.assertEqual(row["value"], 2000)

    def test_nouveau_and_intel_gt_hwmon_are_not_new_cards(self):
        for i, (chip, vendor) in enumerate([("nouveau", "0x10de"), ("i915_gt0", "0x8086"), ("xe", "0x8086")]):
            dev = self.pci(f"0000:0{i}:00.0", vendor)
            hw = self.put(f"class/hwmon/hwmon{i}", name=chip, temp1_input=41000)
            (hw / "device").symlink_to(dev)
        groups = self.read()
        self.assertEqual([g["kind"] for g in groups.values()], ["gpu"] * 3)
        self.assertEqual([r["value"] for g in groups.values() for r in g["sensors"]], [41] * 3)

    def test_platform_gpu_devfreq_is_not_a_pci_device_or_memory_bus(self):
        for device in ("fde60000.gpu", "dmc"):
            parent = self.put(f"devices/platform/{device}")
            freq = self.put(f"class/devfreq/{device}", cur_freq=650000000)
            (freq / "device").symlink_to(parent)
        gpu, = self.read().values()
        self.assertEqual(gpu["kind"], "gpu")
        self.assertEqual(gpu["sensors"][0]["value"], 650)
        hw = self.put("class/hwmon/hwmon0", name="panfrost", temp1_input=42000)
        (hw / "device").symlink_to(self.sys / "devices/platform/fde60000.gpu")
        gpu, = self.read().values()
        self.assertEqual([r["value"] for r in gpu["sensors"]], [42, 650])

    def test_partial_nvidia_response_cannot_undercount(self):
        self.pci("0000:01:00.0")
        self.pci("0000:02:00.0")
        groups = self.read(lambda: "0000:01:00.0, NVIDIA A, 50, N/A, 40, 35, 25, 440, 1600, 0, 100, 200\n")
        total, = [r for g in groups.values() for r in g["sensors"] if r["method"] == "sum"]
        self.assertIsNone(total["value"])
