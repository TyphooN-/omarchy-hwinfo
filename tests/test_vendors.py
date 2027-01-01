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

    def test_cpu_packages_deduplicate_smt_and_keep_socket_and_cache_geometry(self):
        self.put("devices/system/cpu", online="0-3,8", present="0-3,8-9")
        self.put("../proc", cpuinfo=("processor : 0\nvendor_id : GenuineIntel\nmodel name : Xeon\ncpu family : 6\n"
                                    "model : 79\nstepping : 1\nmicrocode : 0xb000040\nflags : sse2 avx avx2 junk\n\n"
                                    "processor : 8\nvendor_id : AuthenticAMD\nmodel name : Ryzen\nmodel : 97\n"))
        for n in (0, 1, 2, 3, 8):
            root = f"devices/system/cpu/cpu{n}"
            self.put(root + "/topology", physical_package_id=n // 8, die_id=0, core_id=n // 2)
            for i, kind in enumerate(("Data", "Instruction")):
                self.put(root + f"/cache/index{i}", type=kind, level=1, size="32K", ways_of_associativity=8,
                         coherency_line_size=64, shared_cpu_list=f"{n & ~1}-{n | 1}")
            self.put(root + "/cache/index3", type="Unified", level=3, size="16M", shared_cpu_list="8" if n == 8 else "0-3")
            self.put(root + "/cache/index4", type="Unified", level=2, size="2M", shared_cpu_list="0-3,8")
            self.put(root + "/cache/index5", type="Unified", level=2, size="-1K", shared_cpu_list=str(n))
        first, second = Collector(self.sys).snapshot().get("cpuPackages", []) or [None, None]
        self.assertIsNotNone(first)
        self.assertEqual((first["name"], first["family"], first["model"], first["stepping"], first["microcode"]),
                         ("Xeon", 6, 79, 1, "0xb000040"))
        self.assertEqual(first["features"], ["SSE2", "AVX", "AVX2"])
        self.assertEqual((first["socket"], first["cores"], first["threads"], first["dies"]), (0, 2, 4, 1))
        self.assertEqual(first["caches"], [dict(level=1, type=k, count=2, sizeKiB=32, ways=8, lineBytes=64,
                                                 sharedThreads=2) for k in ("Data", "Instruction")] + [
            dict(level=3, type="Unified", count=1, sizeKiB=16384, ways=None, lineBytes=None, sharedThreads=4)])
        self.assertEqual((second["socket"], second["name"], second["threads"], second["family"]), (1, "Ryzen", 1, None))
        self.assertEqual(second["caches"][0]["sharedThreads"], 1)
        self.assertEqual(second["caches"][2]["count"], 1)

    def test_platform_cpu_identity(self):
        self.put("devices/system/cpu", present="0")
        self.put("devices/system/cpu/cpu0/topology", physical_package_id=0, die_id=0, core_id=0)
        self.put("class/hwmon/hwmon0", name="coretemp", temp1_input=43000)
        for vendor, family, model, brand in [
                ("GenuineIntel", 6, 15, "Intel Core 2 Duo E6600"),
                ("AuthenticAMD", 15, 67, "AMD Athlon 64 X2"),
                ("GenuineIntel", 6, 62, "Intel(R) Xeon(R) CPU E5-2697 v2 @ 2.70GHz"),
                ("AuthenticAMD", 23, 113, "AMD Ryzen 7 3700X"),
                ("AuthenticAMD", 25, 97, "AMD Ryzen 9 7950X"),
                ("GenuineIntel", 6, 183, "13th Gen Intel(R) Core(TM) i9-13900K")]:
            with self.subTest(brand=brand):
                self.put("../proc", cpuinfo=f"processor : 0\nvendor_id : {vendor}\ncpu family : {family}\n"
                         f"model : {model}\nmodel name : {brand}\nstepping : 4\n")
                cpu, = self.read().values()
                self.assertEqual(cpu["sensors"][0]["value"], 43)
                self.assertEqual(cpu["label"], f"{brand} · {vendor} family {family} model {model} stepping 4")
                if model == 62:
                    self.assertEqual(cpu["sensors"][1]["source"], "TSC ÷ 27")

    def test_platform_cpu_missing_brand_and_incomplete_records(self):
        self.put("../proc", cpuinfo="vendor_id: AuthenticAMD\ncpu family: 26\nmodel: 68\nstepping: bad\n")
        self.assertEqual([g["label"] for g in self.read().values()], ["AMD CPU · AuthenticAMD family 26 model 68"])
        self.put("../proc", cpuinfo="vendor_id: GenuineIntel\ncpu family: 6\nmodel name: Xeon\n\nmodel: 62\n")
        self.assertEqual(self.read()["cpu:identity"]["label"], "Xeon")

    def test_platform_cpu_power_only_keeps_socket_and_model(self):
        self.put("../proc", cpuinfo="vendor_id: GenuineIntel\ncpu family: 6\nmodel: 62\nmodel name: Xeon E5\n")
        self.put("class/powercap/intel-rapl:0", name="package-0", power_uw=40000000)
        pkg, = self.read().values()
        self.assertEqual(pkg["label"], "CPU package 0 · Xeon E5 · GenuineIntel family 6 model 62")

    def test_platform_board_chipset_and_host(self):
        self.put("class/dmi/id", sys_vendor="Dell Inc.", product_name="PowerEdge R720")
        for slot, code, device in [("00.0", "0x060000", "0x0e00"), ("1f.0", "0x060100", "0x1d41"),
                                   ("1f.3", "0x0c0500", "0x1d22")]:
            (self.pci("0000:00:" + slot, "0x8086", code) / "device").write_text(device)
        board = self.read()["board:identity"]
        self.assertEqual(board["label"], "Dell Inc. PowerEdge R720 · Intel C600/X79 LPC [8086:1d41]")
        self.assertIn("Xeon E5 v2", board["detail"])
        self.assertIn("[8086:0e00]", board["detail"])
        self.assertIn("SMBus [8086:1d22]", board["detail"])
        self.assertIsNone(board["sensors"][0]["value"])

    def test_platform_board_local_database_and_limits(self):
        self.put("class/dmi/id", board_vendor="ASRock", board_name="X870 " + "A" * 120)
        self.put("class/hwmon/hwmon0", name="it8688", fan1_input=810)
        (self.pci("0000:00:00.0", "0x1022", "0x060000") / "device").write_text("0x14d8")
        (self.pci("0000:00:14.3", "0x1022", "0x060100") / "device").write_text("0x790e")
        self.put("../usr/share/hwdata", **{"pci.ids": "1002  ATI\n\t790e  Wrong vendor\n1022  AMD\n"
                 "\t14d8  Raphael/Granite Ridge Root Complex\n\t790e  FCH LPC Bridge\n\t\t790e 0001  Wrong board\n"})
        board, = self.read().values()
        self.assertTrue(board["label"].startswith("ASRock X870 "))
        self.assertTrue(board["label"].endswith(" · AMD FCH LPC Bridge [1022:790e]"))
        self.assertLessEqual(len(board["label"]), 120)
        self.assertEqual(board["detail"], "it8688 · AMD Raphael/Granite Ridge Root Complex [1022:14d8]")
        self.assertEqual(board["sensors"][0]["value"], 810)

    def test_platform_board_no_dmi_fallback(self):
        self.pci("0000:00:01.0", "0x8086", "0x060400")
        invalid = self.pci("0000:00:02.0", "0x8086", "0x060100")
        (invalid / "device").write_text("0x8d47bad")
        self.assertFalse(self.read())
        for vendor, code, device, name in [
                ("8086", "060100", "27b8", "Intel ICH7 LPC"), ("1002", "060100", "439d", "AMD SB7x0/SB8x0/SB9x0 LPC"),
                ("8086", "060100", "8d47", "Intel C610/X99 LPC"), ("8086", "060100", "7a04", "Intel Z790 eSPI"),
                ("1022", "0c0500", "790b", "AMD FCH SMBus"), ("1022", "060000", "1480", "AMD Starship/Matisse Root Complex"),
                ("8086", "060000", "beef", "Intel host bridge")]:
            (self.pci("0000:00:00.0", "0x" + vendor, "0x" + code) / "device").write_text("0x" + device)
            self.assertEqual([g["label"] for g in self.read().values()], [f"{name} [{vendor}:{device}]"])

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
        for slot, expected in [("00:02.0", [950]), ("0a:00.0", [0, 100 / 2**20, 25, 93]), ("0b:00.0", [1700])]:
            rows = groups["gpu:0000:" + slot]["sensors"]
            self.assertEqual(sorted(r["value"] for r in rows), expected)

    def test_gpu_memory_amounts_and_active_dpm_levels(self):
        device = self.pci("0000:03:00.0", "0x1002", "0x030000", mem_info_vram_total=8388608,
                          mem_info_vram_used=1572864, mem_info_gtt_total=4194304, mem_info_gtt_used=0,
                          mem_info_vis_vram_total=1024, mem_info_vis_vram_used=1025,
                          pp_dpm_socclk="0: 480Mhz *\n1: 1200Mhz", pp_dpm_fclk="0: 500Mhz *\n1: 666Mhz *",
                          pp_dpm_vclk="0: 0MHz *", pp_dpm_dclk="0: 4Mhz")
        rows = self.read()["gpu:0000:03:00.0"]["sensors"]
        self.assertEqual({r["label"]: (r["kind"], r["value"]) for r in rows}, {
            "VRAM used": ("percent", 18.75), "VRAM allocated": ("mib", 1.5), "GTT allocated": ("mib", 0),
            "SoC clock (DPM)": ("clock", 480), "Video clock (DPM)": ("clock", 0)})
        (device / "power").mkdir()
        (device / "power/runtime_status").write_text("suspended")
        self.assertTrue(all(r["value"] is None for r in self.read()["gpu:0000:03:00.0"]["sensors"]))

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
            summary, one, two = c.snapshot()["groups"]
            self.assertEqual(summary["kind"], "gpu_summary")
            self.assertEqual(next(r["value"] for r in two["sensors"] if r["label"] == "GPU power"), 0)
            return {r["label"]: r for r in summary["sensors"] + one["sensors"]}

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

    def test_gpu_inventory_reuses_the_first_resolved_pci_sample(self):
        self.pci("0001:0a:00.0")
        self.pci("0000:0a:00.0", "0x1002", "0x030000", revision="0xc1")
        c = Collector(self.sys)
        c.amd_names[("0x2684", "0xc1")] = "Test Radeon"
        c.nvidia_query = lambda: ("00000001:0A:00.0, NVIDIA RTX A, 60.25, 200, 61, 93, 12, 1600, 8600, 45, 100, 400\n"
                                  "00000000:0A:00.0, NVIDIA RTX A, 50, N/A, 57, 0, 3, 200, 240, N/A, 5, 1024\n")
        info = c.snapshot()["hardware"]
        self.assertIn(["Product", "Test Radeon"], info[0]["fields"])
        self.assertNotIn("VRAM", dict(info[0]["fields"]))
        self.assertIn(["Product", "NVIDIA RTX A"], info[1]["fields"])
        self.assertIn(["VRAM", "400 MiB"], info[1]["fields"])
        c.nvidia_query = None
        self.assertEqual(c.snapshot()["hardware"], info)

    def test_nvidia_pci_identity_units_and_no_double_counting(self):
        d = self.pci("0000:0a:00.0")
        self.pci("0001:0a:00.0")
        hw = self.put("class/hwmon/hwmon1", name="nvidia", power1_input=12500000, temp1_input=49000)
        (hw / "device").symlink_to(d)
        csv = ("00000001:0A:00.0, NVIDIA RTX A, 60.25, 200, 61, 93, 12, 1600, 8600, 45, 100, 400\n"
               "00000000:0A:00.0, NVIDIA RTX A, 50, N/A, 57, 0, [Not Supported], 200, 240, N/A, 5, 0\n")
        g = self.read(lambda: csv)
        summary, one, two = g.values()
        self.assertEqual(summary["id"], "graphics:power")
        self.assertEqual([r["value"] for r in summary["sensors"]], [72.75])
        self.assertEqual(one["label"], "NVIDIA RTX A")
        self.assertEqual([r["value"] for r in one["sensors"] if r["kind"] == "temperature"], [49])
        self.assertEqual([r["value"] for r in one["sensors"] if r["kind"] == "power"], [12.5])
        rows = {r["label"]: r for r in two["sensors"]}
        self.assertEqual((rows["GPU power limit"]["kind"], rows["GPU power limit"]["value"]), ("limit", 200))
        self.assertEqual((rows["GPU fan speed"]["kind"], rows["GPU fan speed"]["value"]), ("percent", 45))
        self.assertEqual(rows["VRAM used"]["value"], 25)
        self.assertEqual(rows["VRAM allocated"]["value"], 100)
        self.assertNotIn("VRAM allocated", {r["label"] for r in one["sensors"]})
        self.assertEqual(rows["GPU utilization"]["value"], 93)
        self.assertEqual(rows["Memory clock"]["value"], 8600)
        self.assertEqual(rows["GPU power"]["source"], "nvidia-smi/power.draw")
        partial = self.read(lambda: csv.replace("60.25", "N/A"))
        total, = [r for r in partial[summary["id"]]["sensors"] if r["method"] == "sum"]
        self.assertIsNone(total["value"])

    def test_smi_only_malformed_conflicting_and_sleeping(self):
        line = "0000:01:00.0, NVIDIA A, 0, N/A, 40, 101, NaN, -1, 0, N/A, 500, 20\n"
        summary, gpu = self.read(lambda: line).values()
        self.assertEqual({r["label"]: r["value"] for r in summary["sensors"]}, {"Total GPU Power Draw": 0})
        self.assertEqual({r["label"]: r["value"] for r in gpu["sensors"]}, {"GPU power": 0, "GPU temperature": 40})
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
        cpu, summary, card = c.snapshot()["groups"]
        self.assertEqual(cpu["sensors"][0]["value"], 0)
        self.assertEqual([(r["method"], r["value"]) for r in card["sensors"]], [("counter", 13.7)])
        self.assertEqual([(r["method"], r["value"]) for r in summary["sensors"]], [("sum", 13.7)])
        now = next(clock)
        (gpu / "energy1_input").write_text("30000")
        self.assertEqual([r["value"] for g in c.snapshot()["groups"][1:] for r in g["sensors"]], [None, None])
        now = next(clock)
        (gpu / "power1_average").write_text("1000000")
        self.assertEqual([r["value"] for g in c.snapshot()["groups"][1:] for r in g["sensors"]], [1, 1])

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
