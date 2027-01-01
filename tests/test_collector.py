import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class SysfsTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.sysfs = Path(scratch.name)

    def put(self, path, **files):
        target = self.sysfs / path
        target.mkdir(parents=True, exist_ok=True)
        for key, value in files.items():
            if isinstance(value, bytes):
                (target / key).write_bytes(value)
            else:
                (target / key).write_text(str(value) + "\n", encoding="utf-8")
        return target

    def link(self, name, target):
        path = self.sysfs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target, target_is_directory=True)

    def ms7883(self, **files):
        self.put("class/dmi/id", board_vendor="MSI", board_name="X99A GODLIKE GAMING (MS-7883)",
                 board_version="1.0")
        driver = self.put("bus/platform/drivers/nct6775")
        chip = self.put("devices/platform/nct6775.2576/hwmon/hwmon4", name="nct6792", **files)
        self.link("devices/platform/nct6775.2576/driver", driver)
        self.link("class/hwmon/hwmon4", chip)
        return chip

    def cpu_topology(self, *packages):
        root = "devices/system/cpu"
        self.put(root, present="0" if len(packages) == 1 else f"0-{len(packages) - 1}")
        for index, package in enumerate(packages):
            self.put(f"{root}/cpu{index}/topology", physical_package_id=package)

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, "-IB", str(ROOT / "collector.py"), "--sysfs", str(self.sysfs), *args],
            capture_output=True, text=True, timeout=8, check=False,
        )

    def snapshot(self):
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def test_separates_power_voltage_current_and_limits_with_correct_units(self):
        chip = self.put("devices/pci/0000:03:00.0/hwmon/hwmon8", name="amdgpu", in0_input=824,
                        in0_label="vddgfx", power1_average=28_500_000, power1_input=29_500_000,
                        power1_cap=250_000_000, curr1_input=4200, temp1_input=39000,
                        fan1_input=0, freq1_input=875_000_000)
        self.link("class/hwmon/hwmon8", chip)
        self.link("class/hwmon/hwmon9", chip)  # redundant class alias
        summary, group = self.snapshot()["groups"]
        total, = summary["sensors"]
        self.assertEqual((total["id"], total["kind"], total["value"], total["method"]), ("total/gpu", "power", 29.5, "sum"))
        self.assertEqual((group["kind"], group["id"]), ("gpu", "gpu:0000:03:00.0"))
        sensors = {item["id"]: (item["kind"], item["value"], item["method"]) for item in group["sensors"]}
        self.assertEqual(sensors, {
            "power1_input": ("power", 29.5, "reading"),
            "power1_cap": ("limit", 250.0, "limit"),
            "in0_input": ("voltage", 0.824, "reading"),
            "curr1_input": ("current", 4.2, "reading"),
            "temp1_input": ("temperature", 39.0, "reading"),
            "fan1_input": ("fan", 0, "reading"),
            "freq1_input": ("clock", 875, "reading"),
        })

    def test_graphics_summary_precedes_cards_and_owns_only_the_total(self):
        for index, watts in enumerate((0, 12_500_000)):
            chip = self.put(f"devices/0000:0{index}:00.0/hwmon/hwmon{index}", name="amdgpu", power1_input=watts)
            self.link(f"class/hwmon/hwmon{index}", chip)
        groups = self.snapshot()["groups"]
        self.assertEqual([g["kind"] for g in groups], ["gpu_summary", "gpu", "gpu"])
        summary, one, two = groups
        self.assertEqual((summary["id"], summary["label"]), ("graphics:power", "Graphics Summary"))
        total, = summary["sensors"]
        self.assertEqual((total["id"], total["method"], total["source"], total["value"]),
                         ("total/gpu", "sum", "GPU × 2", 12.5))
        self.assertEqual([(s["id"], s["value"]) for g in (one, two) for s in g["sensors"]],
                         [("power1_input", 0), ("power1_input", 12.5)])

    def test_power_totals_select_one_package_and_one_sensor_per_gpu(self):
        self.cpu_topology(0)
        self.put("class/powercap/intel-rapl:0", name="package-0", power_uw=50_400_000,
                 constraint_0_power_limit_uw=150_000_000)
        self.put("class/powercap/intel-rapl:0:0", name="core", power_uw=39_000_000)
        self.put("class/hwmon/hwmon0", name="pmbus", power1_input=90_000_000)
        for index, slot, readings in [(1, "03", dict(power1_average=99_000_000, power1_input=5_250_000,
                                                   power1_cap=200_000_000, power2_input=2_000_000)),
                                      (2, "07", dict(power1_average=8_750_000)),
                                      (3, "03", dict(power1_average=5_000_000))]:
            chip = self.put(f"devices/0000:{slot}:00.0/hwmon/hwmon{index}", name="amdgpu", **readings)
            self.link(f"class/hwmon/hwmon{index}", chip)

        def totals():
            snapshot = self.snapshot()
            self.assertFalse(snapshot["truncated"])
            return sorted((r["label"], r["value"], r["method"]) for group in snapshot["groups"]
                          for r in group["sensors"] if r["label"].startswith("Total "))

        gpu, system = "Total GPU Power Draw", "Total System Power Draw"
        self.assertEqual(totals(), [(gpu, 14.0, "sum"), (system, 64.4, "package_gpu")])
        self.put("class/powercap/intel-rapl-mmio:0", name="package-0", power_uw=49_000_000)
        self.put("class/powercap/intel-rapl:1", name="package-1", power_uw=20_000_000)
        self.assertEqual(totals(), [(gpu, 14.0, "sum"), (system, 84.4, "package_gpu")])
        self.put("devices/0000:07:00.0/power", runtime_status="suspended")
        self.assertEqual(totals(), [(gpu, None, "sum"), (system, None, "package_gpu")])
        self.put("class/powercap/intel-rapl:2", name="psys", power_uw=111_500_000)
        self.assertEqual(totals(), [(gpu, None, "sum"), (system, 111.5, "reading")])

    def test_device_views_use_domain_ownership_not_the_powercap_parent(self):
        self.cpu_topology(0)
        self.put("class/powercap/intel-rapl:0", name="package-0", power_uw=40_000_000)
        self.put("class/powercap/intel-rapl:0:0", name="core", power_uw=29_000_000)
        self.put("class/powercap/intel-rapl:0:1", name="dram", power_uw=3_000_000,
                 constraint_0_power_limit_uw=6_000_000)
        self.put("class/powercap/intel-rapl:0:2", name="gpu", power_uw=4_000_000)
        self.put("class/hwmon/hwmon0", name="amdgpu", power1_input=30_000_000)

        def by_device():
            return {row["label"]: (group["kind"], row["value"]) for group in self.snapshot()["groups"]
                    for row in group["sensors"]}

        readings = by_device()
        self.assertEqual(readings["Package power"], ("cpu", 40))
        self.assertEqual(readings["CPU core domain power"], ("cpu", 29))
        self.assertEqual(readings["DRAM domain power"], ("memory", 3))
        self.assertEqual(readings["DRAM domain constraint_0 limit"], ("memory", 6))
        self.assertEqual(readings["Integrated GPU domain power"], ("gpu", 4))
        self.assertEqual(readings["Total GPU Power Draw"], ("gpu_summary", 30))
        self.assertEqual(readings["Total System Power Draw"], ("system", 70))
        self.put("class/powercap/intel-rapl:1", name="psys", power_uw=90_000_000)
        self.assertEqual(by_device()["Total System Power Draw"], ("system", 90))

    def test_known_chip_rails_stay_distinct_from_unverified_board_inputs(self):
        self.put("class/dmi/id", board_vendor="MSI", board_name="X99A GODLIKE GAMING (MS-7883)")
        self.put("class/hwmon/hwmon4", name="nct6792", in0_input=1216, in1_input=968, in2_input=3248,
                 in3_input=3264, in7_input=3376, in8_input=3280, in12_input="unavailable",
                 in4_input=0, cpu0_vid=1220)
        board, = self.snapshot()["groups"]
        self.assertEqual(board["kind"], "board")
        self.assertIn("MS-7883", board["label"])
        sensors = {row["id"]: row for row in board["sensors"]}
        for key, label in (("in2", "AVSB"), ("in3", "3VCC"), ("in7", "3VSB"), ("in8", "VBAT")):
            self.assertIn(label, sensors[key + "_input"]["label"])
            self.assertEqual(sensors[key + "_input"]["method"], "reading")
        self.assertEqual(sensors["in0_input"]["label"], "in0")
        self.assertEqual(sensors["in1_input"]["method"], "raw")
        self.assertEqual(sensors["in4_input"]["value"], 0)
        self.assertEqual(sensors["cpu0_vid"]["kind"], "vid")
        self.assertEqual(sensors["cpu0_vid"]["value"], 1.22)
        self.assertIsNone(sensors["in12_input"]["value"])
        self.assertEqual(sensors["in12_input"]["status"], "unavailable")

    def test_ms7883_maps_each_channel_from_linux_units_without_double_scaling(self):
        # Independent Windows/Linux guest baseline from the controlled sweep.
        expected = [
            ("VCCIN", 1200, 2, 2.400), ("+5V", 976, 5, 4.880),
            ("+3.3V (AVCC)", 3264, 1, 3.264), ("+3.3V (3VCC)", 3248, 1, 3.248),
            ("+12V", 984, 12, 11.808), ("CPU SA", 960, 1, 0.960),
            ("CPU VCCIO", 704, 1, 0.704), ("3VSB", 3376, 1, 3.376),
            ("VBAT", 3280, 1, 3.280), ("VTT", 712, 1, 0.712), ("Vcore", 728, 1, 0.728),
            ("Ring", 1032, 1, 1.032), ("DRAM CH_C/D", 688, 2, 1.376),
            ("DRAM CH_A/B", 696, 2, 1.392), ("VIN7", 1880, 1, 1.880),
        ]
        chip = self.ms7883(**{f"in{i}_input": row[1] for i, row in enumerate(expected)})
        self.link("class/hwmon/hwmon9", chip)  # same canonical device is not ambiguity
        groups = self.snapshot()["groups"]
        self.assertEqual([g["kind"] for g in groups], ["memory", "board"])
        rows = [(g["kind"], row) for g in groups for row in g["sensors"]]
        self.assertCountEqual([row["source"] for _, row in rows],
                              [f"nct6792/in{i}_input" for i in range(len(expected))])
        by_source = {row["source"]: (kind, row) for kind, row in rows}
        for i, reading in enumerate(expected):
            with self.subTest(channel=i):
                kind, row = by_source[f"nct6792/in{i}_input"]
                self.assertEqual(kind, "memory" if i in (12, 13) else "board")
                if kind == "board":
                    self.assertEqual(row["id"], f"in{i}_input")
                self.assertEqual((row["kind"], row["method"]), ("voltage", "hwinfo_profile"))
                self.assertEqual((row["label"], row["rawMv"], row["scale"], row["value"]), reading)

    def test_profiled_dram_rails_do_not_require_a_known_cpu_socket_or_a_numeric_read(self):
        self.cpu_topology(0, 1)
        chip = self.ms7883(in9_input=712, in12_input="unavailable", in13_input=0)
        groups = {g["kind"]: g for g in self.snapshot()["groups"]}
        self.assertIn("memory", groups)
        memory = groups["memory"]
        self.assertEqual(memory["label"], "Memory / DIMMs")
        self.assertEqual([(r["label"], r["value"], r["rawMv"], r["scale"], r["status"]) for r in memory["sensors"]], [
            ("DRAM CH_C/D", None, None, 2, "unavailable"), ("DRAM CH_A/B", 0.0, 0, 2, ""),
        ])
        self.assertEqual([r["label"] for r in groups["board"]["sensors"]], ["VTT"])
        (chip / "in12_input").write_text("688\n")
        recovered = next(g for g in self.snapshot()["groups"] if g["kind"] == "memory")
        self.assertEqual(recovered["id"], memory["id"])
        self.assertEqual([r["id"] for r in recovered["sensors"]], [r["id"] for r in memory["sensors"]])
        self.assertEqual(recovered["sensors"][0]["value"], 1.376)

    def test_board_memory_labels_route_without_guessing_unmapped_inputs_or_gpu_memory(self):
        self.put("class/hwmon/hwmon1", name="nct6793", in0_input=1200, in0_label="dRaM VDD",
                 in1_input=700, in1_label="VTT", in2_input=1200, in2_label="DRAMATIC rail",
                 in12_input=688, temp1_input=42000, temp1_label="DIMM_A1",
                 power1_input=3_000_000, power1_cap=5_000_000, power1_label="DDR5 power")
        self.put("class/hwmon/hwmon2", name="nct6791", in0_input=2500, in0_label="DDR5 VPP")
        self.put("class/hwmon/hwmon3", name="amdgpu", temp3_input=50000, in4_label="DRAM VDD", in4_input=900)

        kinds = {kind: [] for kind in ("memory", "gpu", "board")}
        for group in self.snapshot()["groups"]:
            kinds[group["kind"]].extend(group["sensors"])
        memory, gpu, board = (kinds[kind] for kind in ("memory", "gpu", "board"))
        self.assertCountEqual([(r["label"], r["kind"], r["value"], r["method"], r["source"]) for r in memory], [
            ("dRaM VDD", "voltage", 1.2, "reading", "nct6793/in0_input"),
            ("DDR5 VPP", "voltage", 2.5, "reading", "nct6791/in0_input"),
            ("DIMM_A1", "temperature", 42.0, "reading", "nct6793/temp1_input"),
            ("DDR5 power", "power", 3.0, "reading", "nct6793/power1_input"),
            ("DDR5 power limit", "limit", 5.0, "limit", "nct6793/power1_cap"),
        ])
        self.assertEqual(len({r["id"] for r in memory}), len(memory))
        self.assertCountEqual([r["label"] for r in board], ["VTT", "DRAMATIC rail", "in12"])
        self.assertCountEqual([r["label"] for r in gpu], ["GPU memory temperature", "DRAM VDD"])

    def test_dimm_hwmon_temperatures_keep_device_identity_across_hwmon_renumbering(self):
        devices = [("3-0050", "spd5118", 42000), ("3-0051", "spd5118", 38000), ("3-0018", "jc42", 31000)]
        paths = []
        for i, (address, chip, temp) in enumerate(devices):
            path = self.put(f"devices/pci/i2c-3/{address}/hwmon/hwmon{i}", name=chip, temp1_input=temp)
            self.link(f"class/hwmon/hwmon{i}", path)
            paths.append(path)
        self.link("class/hwmon/hwmon9", paths[0])  # neither duplicates nor becomes a slot number
        groups = self.snapshot()["groups"]
        self.assertEqual([(g["kind"], g["label"]) for g in groups], [("memory", "Memory / DIMMs")])
        memory, = groups
        self.assertCountEqual([(r["label"], r["kind"], r["value"], r["source"]) for r in memory["sensors"]], [
            (f"DIMM temp ({address})", "temperature", temp / 1000, f"{chip}/{address}/temp1_input")
            for address, chip, temp in devices
        ])
        self.assertEqual(len({r["id"] for r in memory["sensors"]}), len(devices))
        for i, path in enumerate(paths):
            (self.sysfs / f"class/hwmon/hwmon{i}").unlink()
            new_name = f"hwmon{i + 20}"
            self.link(f"class/hwmon/{new_name}", path.rename(path.with_name(new_name)))
        self.assertEqual(self.snapshot()["groups"], [memory])

    def test_ms7883_places_only_profiled_cpu_rails_beside_package_power(self):
        self.ms7883(in0_input=1216, in3_input=3264, in5_input=968, in6_input=704,
                     in10_input=984, in11_input=1032, in14_input=1880, cpu0_vid=800)
        self.put("class/powercap/intel-rapl:0", name="package-0", energy_uj=25_000_000)
        package, board = self.snapshot()["groups"]
        self.assertEqual(package["kind"], "cpu_power")
        self.assertEqual([(r["label"], r["value"], r["method"], r["source"]) for r in package["sensors"]], [
            ("Package power", None, "counter", "powercap/energy_uj"),
            ("VCCIN", 2.432, "hwinfo_profile", "nct6792/in0_input"),
            ("CPU SA", 0.968, "hwinfo_profile", "nct6792/in5_input"),
            ("CPU VCCIO", 0.704, "hwinfo_profile", "nct6792/in6_input"),
            ("Vcore", 0.984, "hwinfo_profile", "nct6792/in10_input"),
            ("Ring", 1.032, "hwinfo_profile", "nct6792/in11_input"),
        ])
        self.assertEqual([r["label"] for r in board["sensors"]], ["+3.3V (3VCC)", "VIN7", "CPU0_VID"])

    def test_ms7883_keeps_profile_on_board_when_cpu_packages_are_ambiguous(self):
        self.ms7883(in0_input=1216)
        self.put("class/powercap/intel-rapl:0", name="package-0", energy_uj=25_000_000)
        self.put("class/powercap/intel-rapl:1", name="package-1", energy_uj=26_000_000)
        package1, package2, board = self.snapshot()["groups"]
        self.assertEqual([r["kind"] for g in (package1, package2) for r in g["sensors"]], ["power", "power"])
        self.assertEqual(board["sensors"][0]["label"], "VCCIN")

    def test_one_cpu_device_contains_power_limits_profile_rails_and_core_temperatures(self):
        self.cpu_topology(3, 3)
        self.ms7883(in0_input=1216, in3_input=3264, in10_input=984)
        self.put("class/powercap/intel-rapl:0", name="package-3", power_uw=29_000_000,
                 constraint_0_name="long_term", constraint_0_power_limit_uw=150_000_000)
        self.put("class/hwmon/hwmon8", name="coretemp", temp1_label="Package id 0", temp1_input=34000,
                 temp2_label="Core 0", temp2_input=27000)
        self.put("class/hwmon/hwmon9", name="amdgpu", temp1_input=39000)

        groups = self.snapshot()["groups"]
        self.assertEqual([g["kind"] for g in groups], ["cpu", "gpu", "board"])
        cpu, gpu, board = groups
        self.assertEqual((cpu["kind"], cpu["id"], cpu["label"]), ("cpu", "cpu:package:3", "CPU package 3"))
        self.assertEqual([(r["label"], r["kind"], r["value"], r["source"]) for r in cpu["sensors"]], [
            ("Package power", "power", 29.0, "powercap/power_uw"),
            ("VCCIN", "voltage", 2.432, "nct6792/in0_input"),
            ("Vcore", "voltage", 0.984, "nct6792/in10_input"),
            ("Package long_term limit", "limit", 150.0, "powercap/constraint_0_power_limit_uw"),
            ("Package id 0", "temperature", 34.0, "coretemp/temp1_input"),
            ("Core 0", "temperature", 27.0, "coretemp/temp2_input"),
        ])
        self.assertEqual(([g["kind"] for g in (gpu, board)], [r["label"] for r in board["sensors"]]),
                         (["gpu", "board"], ["+3.3V (3VCC)"]))

    def test_single_cpu_group_survives_missing_package_power(self):
        self.cpu_topology(0)
        self.ms7883(in0_input=1216)
        self.put("class/hwmon/hwmon8", name="coretemp", temp2_label="Core 0", temp2_input=27000)
        rapl = self.put("class/powercap/intel-rapl:0", name="package-0", power_uw=29_000_000)
        before = self.snapshot()["groups"]
        (rapl / "name").unlink()
        after = self.snapshot()["groups"]
        self.assertEqual([len(before), len(after)], [1, 1])
        before, after = before[0], after[0]
        self.assertEqual(before["id"], after["id"])
        self.assertEqual([r for r in before["sensors"] if r["kind"] != "power"], after["sensors"])
        self.assertEqual([r["label"] for r in after["sensors"]], ["VCCIN", "Core 0"])

    def test_cpu_group_keeps_sensor_ids_distinct_across_hwmon_sources(self):
        self.cpu_topology(0, 0)
        for index, label in ((7, "Tctl"), (8, "Tdie")):
            self.put(f"class/hwmon/hwmon{index}", name="k10temp", temp1_label=label, temp1_input=35000)
        self.put("class/hwmon/hwmon9", name="sbrmi", power1_input=34000000)
        groups = self.snapshot()["groups"]
        self.assertEqual([g["kind"] for g in groups], ["cpu"])
        cpu, = groups
        rows = cpu["sensors"]
        self.assertEqual({(r["label"], r["kind"]) for r in rows},
                         {("power1", "power"), ("Tctl", "temperature"), ("Tdie", "temperature")})
        self.assertEqual(len({r["id"] for r in rows}), 3)

    def test_cpu_frequencies_follow_physical_cores_not_policy_numbers(self):
        self.cpu_topology(3, 3, 3)
        root = "devices/system/cpu"
        for cpu, core in enumerate((8, 2, 8)):
            self.put(f"{root}/cpu{cpu}/topology", die_id=4, core_id=core)
        self.put(f"{root}/cpufreq/policy0", affected_cpus="0", cpuinfo_cur_freq=3_456_000,
                 scaling_cur_freq=4_000_000)
        self.put(f"{root}/cpufreq/policy1", affected_cpus="1", cpuinfo_cur_freq=0,
                 scaling_cur_freq=2_789_000)
        self.put(f"{root}/cpufreq/policy2", affected_cpus="2", scaling_cur_freq=3_999_000)
        self.put("class/hwmon/hwmon8", name="coretemp", temp1_label="Package id 0", temp1_input=34_000,
                 temp2_label="Core 2", temp2_input=28_000, temp3_label="Core 8", temp3_input=38_000)

        group, = self.snapshot()["groups"]
        self.assertEqual(group["id"], "cpu:package:3")
        temps = {r["label"]: r["id"] for r in group["sensors"] if r["kind"] == "temperature"}
        rows = [r for r in group["sensors"] if r["kind"] == "cpu_clock"]
        self.assertEqual([(r["label"], r["value"], r["source"], r["coreTempId"]) for r in rows], [
            ("Core 2 frequency", 2789.0, "cpufreq/policy1/scaling_cur_freq", temps["Core 2"]),
            ("Core 8 frequency", 3456.0, "cpufreq/policy0/cpuinfo_cur_freq", temps["Core 8"]),
        ])
        self.assertFalse(any(r.get("sharedPolicy") for r in rows))

    def test_cpu_frequency_stays_visible_without_a_proven_temperature_match(self):
        self.cpu_topology(3, 3)
        root = "devices/system/cpu"
        for cpu, die in enumerate((4, 7)):
            self.put(f"{root}/cpu{cpu}/topology", die_id=die, core_id=0)
        self.put(f"{root}/cpufreq/policy0", affected_cpus="0 1", scaling_cur_freq=2_400_000)
        self.put(f"{root}/cpufreq/policy3", affected_cpus="", related_cpus="3", scaling_cur_freq=3_800_000)
        chip = self.put("class/hwmon/hwmon8", name="coretemp", temp2_label="Core 0", temp2_input=31_000)
        for has_temperature in (True, False):
            with self.subTest(has_temperature=has_temperature):
                if not has_temperature:
                    (chip / "temp2_input").unlink()
                clocks = [r for g in self.snapshot()["groups"] for r in g["sensors"] if r["kind"] == "cpu_clock"]
                self.assertEqual([r["value"] for r in clocks], [2400.0, 2400.0])
                self.assertEqual(len({r["id"] for r in clocks}), 2)
                self.assertTrue(all("coreTempId" not in r for r in clocks))
                self.assertEqual([r.get("sharedPolicy") for r in clocks], [True, True])

    def test_cpu_frequency_policy_covering_only_smt_threads_is_not_shared_between_cores(self):
        self.cpu_topology(0, 0)
        root = "devices/system/cpu"
        for cpu in (0, 1):
            self.put(f"{root}/cpu{cpu}/topology", die_id=0, core_id=8)
        self.put(f"{root}/cpufreq/policy11", affected_cpus="0 1", scaling_cur_freq=3_100_000)
        group, = self.snapshot()["groups"]
        clock, = group["sensors"]
        self.assertEqual((clock["label"], clock["value"], clock.get("sharedPolicy")),
                         ("Core 8 frequency", 3100, False))
        self.assertEqual(group["id"], "cpu:package:0")

    def test_policy_frequency_without_topology_never_uses_a_maximum_as_current(self):
        self.put("devices/system/cpu/cpufreq/policy7", affected_cpus="7", scaling_cur_freq="invalid",
                 scaling_max_freq=4_400_000)
        groups = self.snapshot()["groups"]
        self.assertEqual(len(groups), 1)
        group, = groups
        clock, = group["sensors"]
        self.assertEqual((clock["kind"], clock["value"], clock["status"]), ("cpu_clock", None, "unavailable"))
        self.assertNotIn("coreTempId", clock)

    def test_multi_socket_base_clock_is_not_a_third_processor(self):
        self.cpu_topology(0, 1)
        for i in range(2):
            self.put(f"devices/system/cpu/cpu{i}/topology", die_id=i, core_id=0)
            self.put(f"class/powercap/intel-rapl:{i}", name=f"package-{i}", power_uw=46_000_000)
        collector = self.rapl_fixture()
        collector.base_ratio = 27
        collector.cpu = "Test CPU @ 2.70GHz"
        groups = collector.snapshot()["groups"]
        clock, = [g for g in groups if any(r["id"] == "clock:base" for r in g["sensors"])]
        self.assertEqual(clock["label"], "CPU reference clock")
        self.assertEqual(sum(collector.cpu in g["label"] for g in groups), 2)

    def test_socket_local_pairing_requires_unambiguous_coretemp_devices(self):
        root = "devices/system/cpu"
        self.cpu_topology(0, 1)
        for i in range(2):
            self.put(f"{root}/cpu{i}/topology", die_id=i, core_id=8)
            self.put(f"{root}/cpufreq/policy{i}", affected_cpus=i, scaling_cur_freq=1_500_000 + i * 100_000)
            self.put(f"class/hwmon/hwmon{1-i}", name="coretemp", temp1_label=f"Package id {i}",
                     temp1_input=39_000, temp2_label="Core 8", temp2_input=34_000 + i * 1000)
            self.put(f"class/powercap/intel-rapl:{1-i}", name=f"package-{i}", power_uw=40_000_000 + i * 1_000_000)
            self.put(f"class/powercap/intel-rapl:{1-i}:1", name="dram", power_uw=4_000_000)
        groups = self.snapshot()["groups"]
        for i in range(2):
            package, = [g for g in groups if g["id"] == f"cpu:package:{i}"]
            self.assertIn(f"CPU package {i}", package["label"])
            rows = {r["label"]: r for r in package["sensors"]}
            self.assertEqual(rows["Package power"]["value"], 40 + i)
            self.assertEqual(rows["Core 8"]["value"], 34 + i)
            self.assertEqual(rows["Core 8 frequency"]["value"], 1500 + 100 * i)
            self.assertEqual(rows["Core 8 frequency"]["coreTempId"], rows["Core 8"]["id"])
            mem, = [g for g in groups if g["id"] == f"powercap:intel-rapl:{1-i}:1"]
            self.assertIn(f"CPU package {i}", mem["detail"])
        self.put("class/hwmon/hwmon0", temp1_label="Package id 0")
        self.assertFalse(any("coreTempId" in r for g in self.snapshot()["groups"] for r in g["sensors"]))

    def test_corsair_psu_rails_and_total_are_not_platform_or_wall_power(self):
        self.put("class/powercap/intel-rapl:0", name="package-0", power_uw=46_000_000)
        self.put("class/hwmon/hwmon0", name="amdgpu", power1_input=15_000_000)
        psu = "class/hwmon/hwmon1"
        self.put(psu, name="corsairpsu", power1_input=100_500_000, power1_label="power total",
                 power2_input=85_000_000, power2_label="power +12v", power3_input=0, power4_input=0,
                 power4_fault=1, in0_input=230000, in0_label="v_in", curr2_input=7100)
        groups = self.snapshot()["groups"]
        supply, = [g for g in groups if g["kind"] == "supply"]
        self.assertEqual(supply["label"], "Corsair PSU")
        self.assertEqual({r["label"]: r["value"] for r in supply["sensors"]}, {
            "PSU total power": 100.5, "+12 V power": 85, "+5 V power": 0, "+3.3 V power": None,
            "AC input voltage": 230, "+12 V current": 7.1})
        self.assertEqual([r["value"] for g in groups for r in g["sensors"] if r["id"] == "total/system"], [61])
        self.put(psu + "/power", runtime_status="suspended")
        self.assertFalse(any(r["value"] is not None for g in self.snapshot()["groups"]
                             if g["kind"] == "supply" for r in g["sensors"]))

    def test_acpi_meter_is_not_a_component_or_an_estimate(self):
        self.put("class/powercap/intel-rapl:0", name="package-0", power_uw=46_000_000)
        self.put("class/hwmon/hwmon0", name="amdgpu", power1_input=15_000_000)
        self.put("class/hwmon/hwmon1", name="power_meter", power1_is_battery=0,
                 power1_average=340_000_000, power1_cap=560_000_000)

        def system():
            return [(r["label"], r["value"], r["method"]) for g in self.snapshot()["groups"]
                    for r in g["sensors"] if g["kind"] == "system" and r["kind"] == "power"]
        self.assertEqual(system(), [("ACPI meter power", 340, "driver_avg")])
        self.put("class/hwmon/hwmon1", power1_is_battery=1)
        self.assertEqual(system(), [("Total System Power Draw", 61, "package_gpu")])
        self.put("class/hwmon/hwmon1", power1_is_battery=0)
        self.put("class/powercap/intel-rapl:1", name="psys", power_uw=98_000_000)
        self.assertCountEqual(system(), [("Total System Power Draw", 98, "reading"),
                                         ("ACPI meter power", 340, "driver_avg")])

    def test_cpu_group_refuses_unknown_multiple_or_conflicting_packages(self):
        self.cpu_topology(0, 1)
        other = self.sysfs / "devices/system/cpu/cpu1/topology/physical_package_id"
        rapl = self.put("class/powercap/intel-rapl:0", name="package-0", power_uw=29000000)
        self.put("class/hwmon/hwmon8", name="coretemp", temp1_label="Package id 0", temp1_input=35000)
        for package in (1, -1, 5):
            with self.subTest(package=package):
                other.write_text(str(package))
                if package == 5:
                    (self.sysfs / "devices/system/cpu/cpu0/topology/physical_package_id").write_text("5")
                groups = self.snapshot()["groups"]
                self.assertEqual([(g["kind"], [r["kind"] for r in g["sensors"]]) for g in groups],
                                 [("cpu_power", ["power"]), ("cpu", ["temperature"])])
        self.assertEqual((rapl / "name").read_text().strip(), "package-0")

    def test_ms7883_refuses_revision_chip_driver_and_ambiguous_instance_mismatches(self):
        chip = self.ms7883(in0_input=1216)
        for path, alternate in ((self.sysfs / "class/dmi/id/board_version", "2.0"),
                                (self.sysfs / "class/dmi/id/board_vendor", "Other"),
                                (self.sysfs / "class/dmi/id/board_name", "X99A GODLIKE GAMING"),
                                (chip / "name", "nct6793")):
            with self.subTest(path=path.name):
                before = path.read_bytes()
                path.write_text(alternate + "\n")
                board, = self.snapshot()["groups"]
                self.assertEqual((board["sensors"][0]["label"], board["sensors"][0]["method"]), ("in0", "raw"))
                path.write_bytes(before)
        other = self.put("devices/other/hwmon/hwmon7", name="nct6792", in0_input=900)
        self.link("class/hwmon/hwmon7", other)
        groups = self.snapshot()["groups"]
        self.assertEqual([r["method"] for g in groups for r in g["sensors"]], ["raw", "raw"])
        (self.sysfs / "class/hwmon/hwmon7").unlink()
        (self.sysfs / "devices/platform/nct6775.2576/driver").unlink()
        board, = self.snapshot()["groups"]
        self.assertEqual(board["sensors"][0]["method"], "raw")

    def test_ms7883_preserves_explicit_driver_labels_missing_reads_and_zero(self):
        self.ms7883(in0_input=1200, in0_label="Explicit kernel label", in1_input="unavailable",
                    in2_input=3264, in4_input=0, in5_input=961, in6_input=-8, in14_average=1880)
        board, = self.snapshot()["groups"]
        rows = {r["id"]: r for r in board["sensors"]}
        self.assertEqual((rows["in0_input"]["label"], rows["in0_input"]["value"], rows["in0_input"]["method"]),
                         ("Explicit kernel label", 1.2, "reading"))
        self.assertEqual((rows["in1_input"]["value"], rows["in1_input"].get("rawMv"), rows["in1_input"]["status"],
                          rows["in1_input"].get("scale")), (None, None, "unavailable", 5))
        self.assertEqual((rows["in4_input"]["value"], rows["in4_input"].get("rawMv")), (0, 0))
        self.assertEqual(rows["in5_input"]["method"], "raw")  # incompatible quantization
        self.assertEqual(rows["in6_input"]["method"], "raw")  # not an unsigned ADC sample
        self.assertEqual(rows["in14_average"]["method"], "raw")
        self.assertNotIn("in3_input", rows)

    def test_unreadable_instantaneous_uses_reported_average_without_faking_zero(self):
        self.put("class/hwmon/hwmon1", name="pmbus", power1_input="invalid", power1_average=400000,
                 power1_max=1_000_000, power1_label="pin", energy1_input=200_000)
        group, = self.snapshot()["groups"]
        sensor, = group["sensors"]
        self.assertEqual((sensor["id"], sensor["value"], sensor["method"]),
                         ("power1_average", 0.4, "driver_avg"))

    def test_pci_identity_keeps_two_identical_gpus_separate_and_ignores_hwmon_index(self):
        for index, slot in enumerate(("0000:03:00.0", "0001:03:00.0"), 1):
            chip = self.put(f"devices/{slot}/hwmon/hwmon{index}", name="amdgpu", power1_average=index)
            self.link(f"class/hwmon/hwmon{index}", chip)
        summary, *groups = self.snapshot()["groups"]
        self.assertEqual(summary["kind"], "gpu_summary")
        self.assertEqual({group["id"] for group in groups}, {"gpu:0000:03:00.0", "gpu:0001:03:00.0"})
        self.assertEqual({group["sensors"][0]["id"] for group in groups}, {"power1_average"})

    def test_navi21_firmware_vid_does_not_duplicate_measured_vddgfx(self):
        metrics = bytearray(120)
        struct.pack_into("<HBB", metrics, 0, 120, 1, 3)
        struct.pack_into("<HHH", metrics, 104, 825, 900, 1250)
        gpu = self.put("devices/0000:07:00.0", device="0x73a1", gpu_metrics=bytes(metrics))
        hwmon = self.put("devices/0000:07:00.0/hwmon/hwmon8", name="amdgpu", in0_input=872,
                         power1_average=7_200_000)
        self.link("class/hwmon/hwmon8", hwmon)
        def vids():
            _, card = self.snapshot()["groups"]
            return [(r["label"], r["value"], r["method"]) for r in card["sensors"] if r["kind"] == "vid"]

        vid = vids()
        self.assertEqual(vid, [("GPU memory VID", 1.25, "firmware"), ("GPU SoC VID", 0.825, "firmware")])
        struct.pack_into("<HHH", metrics, 104, 65535, 0, 1250)
        (gpu / "gpu_metrics").write_bytes(metrics)
        self.assertEqual(vids(), [("GPU memory VID", 1.25, "firmware")])
        (gpu / "gpu_metrics").write_bytes(metrics[:-1])
        self.assertEqual(vids(), [])

    def test_suspended_gpu_keeps_channels_but_does_not_read_live_values(self):
        self.put("devices/0000:07:00.0/power", runtime_status="suspended")
        hwmon = self.put("devices/0000:07:00.0/hwmon/hwmon8", name="amdgpu", in0_input=872,
                         power1_average=7_200_000, power1_cap=120_000_000)
        self.link("class/hwmon/hwmon8", hwmon)
        self.assertEqual([(r["value"], r["status"]) for g in self.snapshot()["groups"] for r in g["sensors"]],
                         [(None, "sleeping")] * 4)

    def test_empty_machine_returns_a_complete_empty_snapshot(self):
        self.assertEqual(self.snapshot(), {"version": 1, "groups": [], "truncated": False})

    def test_rapl_reports_zone_watts_from_energy_delta_without_adding_subdomains(self):
        from collector import Collector

        root = self.put("devices/virtual/powercap/intel-rapl/intel-rapl:0", name="package-0",
                        energy_uj=11_000_000, max_energy_range_uj=1_000_000_000,
                        constraint_0_name="long_term", constraint_0_power_limit_uw=120_000_000)
        child = self.put("devices/virtual/powercap/intel-rapl/intel-rapl:0/intel-rapl:0:0",
                         name="core", energy_uj=5_000_000, max_energy_range_uj=1_000_000_000)
        self.link("class/powercap/intel-rapl", root.parent)
        self.link("class/powercap/intel-rapl:0", root)
        self.link("class/powercap/intel-rapl:0:0", child)
        now = [20.0]
        collector = Collector(self.sysfs, clock=lambda: now[0])
        first, = collector.snapshot()["groups"]
        self.assertEqual({(r["kind"], r["value"], r["status"]) for r in first["sensors"]},
                         {("power", None, "warming"), ("limit", 120.0, "")})
        now[0] = 22.0
        (root / "energy_uj").write_text("31800000\n")
        (child / "energy_uj").write_text("11000000\n")
        second, = collector.snapshot()["groups"]
        self.assertEqual([(r["label"], r["value"], r["method"]) for r in second["sensors"]], [
            ("Package power", 10.4, "counter"), ("CPU core domain power", 3.0, "counter"),
            ("Package long_term limit", 120.0, "limit"),
        ])

    def test_rapl_counter_wrap_reset_and_long_gap_are_distinct(self):
        from collector import Collector

        zone = self.put("class/powercap/intel-rapl:0", name="package-0",
                        energy_uj=95_000_000, max_energy_range_uj=100_000_000)
        now = [20.0]
        collector = Collector(self.sysfs, clock=lambda: now[0])

        def row(at, energy):
            now[0] = at
            (zone / "energy_uj").write_text(str(energy))
            return collector.snapshot()["groups"][0]["sensors"][0]

        self.assertEqual(row(20, 95_000_000)["status"], "warming")
        self.assertEqual(row(22, 5_000_000)["value"], 5.0)
        self.assertEqual(row(24, 4_000_000)["status"], "warming")
        self.assertEqual(row(40, 10_000_000)["status"], "warming")
        self.assertEqual(row(42, 10_000_000)["value"], 0.0)

    def test_denied_energy_keeps_power_missing_while_exposing_readable_limit(self):
        from collector import Collector, read_int

        zone = self.put("class/powercap/intel-rapl:0", name="package-0", energy_uj=70_000_000,
                        constraint_0_power_limit_uw=95_000_000)
        with patch("collector.read_int", side_effect=lambda p: (None, "denied") if p == zone / "energy_uj" else read_int(p)):
            group, = Collector(self.sysfs).snapshot()["groups"]
        self.assertEqual([(r["value"], r["status"]) for r in group["sensors"]], [(None, "denied"), (95.0, "")])

    def rapl_zone(self, zone, name, **files):
        path = self.put(f"devices/virtual/powercap/{zone.split(':')[0]}/{zone}", name=name,
                        energy_uj=10_000_000, max_energy_range_uj=1_000_000_000, **files)
        self.link(f"class/powercap/{zone}", path)
        return path

    def rapl_fixture(self):
        from collector import Collector

        directory = self.put("run/omarchy-hwinfo")
        collector = Collector(self.sysfs)
        collector.rapl_cache = directory / "power.json"
        collector.boot_ms = lambda: 80_000
        return collector

    def test_rapl_service_matches_exact_package_zone_and_keeps_core_denied(self):
        from collector import read_int

        self.rapl_zone("intel-rapl:0", "package-0")
        self.rapl_zone("intel-rapl-mmio:0", "package-0")
        self.rapl_zone("intel-rapl:a", "package-1-die-2")
        self.rapl_zone("intel-rapl:0:0", "core")
        collector = self.rapl_fixture()
        collector.rapl_cache.write_text(json.dumps({"version": 1, "sampled_ms": 78_000, "zones": [
            {"zone": "intel-rapl:0", "name": "package-0", "watts": 28.5},
            {"zone": "intel-rapl-mmio:0", "name": "package-0", "watts": 30},
            {"zone": "intel-rapl:a", "name": "package-1-die-2", "watts": 0},
        ]}))
        with patch("collector.read_int", side_effect=lambda p: (None, "denied") if p.name == "energy_uj" else read_int(p)):
            groups = collector.snapshot()["groups"]
        rows = {r["id"]: (r["value"], r["method"], r["status"], r.get("sampleMs"))
                for group in groups for r in group["sensors"]}
        self.assertEqual(rows, {
            "intel-rapl:0/energy_uj": (28.5, "rapl_service", "", 78_000),
            "intel-rapl-mmio:0/energy_uj": (30, "rapl_service", "", 78_000),
            "intel-rapl:a/energy_uj": (0, "rapl_service", "", 78_000),
            "intel-rapl:0:0/energy_uj": (None, "counter", "denied", None),
        })
        self.assertIn("CPU package 1 · die 2", [group["label"] for group in groups])

    def test_service_domains_require_exact_parent_and_never_inflate_package(self):
        from collector import read_int

        parent = self.rapl_zone("intel-rapl:1", "package-0")
        child = parent.relative_to(self.sysfs)
        for i, name in enumerate(("core", "dram")):
            self.put(child / f"intel-rapl:1:{i}", name=name, energy_uj=1_000_000)
        collector = self.rapl_fixture()
        collector.rapl_cache.write_text(json.dumps({"version": 1, "sampled_ms": 78_000, "zones": [
            {"zone": "intel-rapl:1", "name": "package-0", "watts": 31.5}]}))
        domains = collector.rapl_cache.with_name("domains.json")
        record = {"version": 1, "sampled_ms": 78_000, "zones": [
            {"zone": "intel-rapl:1:0", "name": "package-0/core", "watts": 20.4},
            {"zone": "intel-rapl:1:1", "name": "package-0/dram", "watts": 4.2}]}

        def values():
            domains.write_text(json.dumps(record))
            with patch("collector.read_int", side_effect=lambda p: (None, "denied") if p.name == "energy_uj" else read_int(p)):
                return {r["label"]: r for g in collector.snapshot()["groups"] for r in g["sensors"]}
        valid = values()
        self.assertEqual(valid["Package power"]["value"], 31.5)
        self.assertEqual(valid["CPU core domain power"]["value"], 20.4)
        self.assertEqual(valid["DRAM domain power"]["value"], 4.2)
        self.assertEqual(valid["DRAM domain power"]["sampleMs"], 78_000)
        self.assertEqual(valid["DRAM domain power"]["method"], "rapl_service")
        record["zones"][0]["name"] = "package-1/core"
        self.assertIsNone(values()["CPU core domain power"]["value"])
        record["sampled_ms"] = 71_999
        self.assertIsNone(values()["DRAM domain power"]["value"])
        self.assertEqual(values()["Package power"]["value"], 31.5)
        direct = {r["label"]: r for g in collector.snapshot()["groups"] for r in g["sensors"]}
        self.assertEqual(direct["CPU core domain power"]["method"], "counter")

    def test_rapl_service_rejects_stale_future_wrong_or_untrusted_cache(self):
        from collector import read_int

        self.rapl_zone("intel-rapl:0", "package-0")
        collector = self.rapl_fixture()
        cache = collector.rapl_cache
        good = {"zone": "intel-rapl:0", "name": "package-0", "watts": 28}
        record = {"version": 1, "sampled_ms": 78_000, "zones": [good]}
        with patch("collector.read_int", side_effect=lambda p: (None, "denied") if p.name == "energy_uj" else read_int(p)):
            def no_current():
                row = collector.snapshot()["groups"][0]["sensors"][0]
                self.assertEqual((row["value"], row["method"], row["status"]),
                                 (None, "rapl_service", "sampler_unavailable"))
                self.assertNotIn("sampleMs", row)

            no_current()
            for invalid in [
                {**record, "sampled_ms": 71_999}, {**record, "sampled_ms": 80_001},
                {**record, "version": True}, {**record, "zones": [good, good]},
                {**record, "zones": [{**good, "name": "package-1"}]},
                {**record, "zones": [{**good, "watts": True}]},
                {**record, "zones": [{**good, "watts": "28.5"}]},
                {**record, "zones": [{**good, "watts": 28.51}]},
                {**record, "zones": [{**good, "watts": -0.1}]},
                {**record, "zones": [{**good, "watts": 10000.1}]},
                {**record, "zones": [{**good, "watts": float("nan")}]},
            ]:
                with self.subTest(cache=invalid):
                    cache.write_text(json.dumps(invalid))
                    no_current()
            cache.write_text(json.dumps(record) + " " * 16_384)
            no_current()
            cache.write_text('{"version":1,' + json.dumps(record)[1:])
            no_current()
            cache.write_text(json.dumps(record))
            cache.chmod(0o666)
            no_current()
            cache.chmod(0o644)
            target = cache.with_name("other.json")
            cache.rename(target)
            cache.symlink_to(target)
            no_current()

    def test_rapl_direct_paths_win_and_denied_instantaneous_can_use_service(self):
        from collector import read_int

        zone = self.rapl_zone("amd-rapl:1", "package-1", power_uw=31_400_000)
        collector = self.rapl_fixture()
        collector.rapl_cache.write_text(json.dumps({"version": 1, "sampled_ms": 78_000, "zones": [
            {"zone": "amd-rapl:1", "name": "package-1", "watts": 29},
        ]}))

        def row():
            group, = collector.snapshot()["groups"]
            power, = group["sensors"]
            return power["value"], power["method"], power["status"]

        self.assertEqual(row(), (31.4, "reading", ""))
        with patch("collector.read_int", side_effect=lambda p: (None, "denied") if p.name == "power_uw" else read_int(p)):
            self.assertEqual(row(), (None, "counter", "warming"))
        with patch("collector.read_int", side_effect=lambda p: (None, "denied") if p.name in {"energy_uj", "power_uw"} else read_int(p)):
            self.assertEqual(row(), (29, "rapl_service", ""))
        (zone / "power_uw").unlink()
        self.assertEqual(row(), (None, "counter", "warming"))

    def clock_rows(self, ratio, record, *, board=None, stamp=78_000):
        self.put("devices/system/cpu/cpu0/topology", die_id=0, core_id=0)
        collector = self.rapl_fixture()
        collector.base_ratio = ratio
        collector.board_id = board or collector.board_id
        cache = collector.rapl_cache.with_name("clocks.json")
        if record is None:
            cache.unlink(missing_ok=True)
        else:
            cache.write_text(json.dumps({"version": 1, "sampled_ms": stamp, **record}))
        groups = collector.snapshot()["groups"]
        self.assertEqual([g["id"] for g in groups], ["cpu:package:0"] if groups else [])
        return [r for g in groups for r in g["sensors"]]

    def ring(self, name="package_00_die_00", khz=None):
        path = self.put(f"devices/system/cpu/intel_uncore_frequency/{name}", current_freq_khz=khz or 0)
        if khz is None:
            (path / "current_freq_khz").chmod(0)
        return path / "current_freq_khz"

    def test_base_and_ring_clocks_use_the_measured_tsc_rate(self):
        from collector import MS7883_BOARD

        self.cpu_topology(0)
        self.put("devices/system/cpu/cpufreq/policy0", affected_cpus="0", scaling_cur_freq=2_900_000)
        self.ring()
        record = {"tsc_khz": 2_290_118, "uncore": [{"package": 0, "die": 0, "khz": 2_700_000}]}
        base, ring, core = self.clock_rows(22, record, board=MS7883_BOARD)
        # This board sets the clock in steps of 1/32 MHz, and its BIOS shows 104.09.
        self.assertEqual((base["label"], base["kind"], base["value"], base["method"], base["sampleMs"]),
                         ("Base clock", "cpu_clock", 104.09375, "bus_clock", 78_000))
        self.assertEqual((ring["label"], ring["kind"], ring["value"], ring["method"], ring["sampleMs"]),
                         ("Ring clock", "cpu_clock", 27 * 104.09375, "ring_clock", 78_000))
        self.assertEqual(core["label"], "Core 0 frequency")
        base, ring, _ = self.clock_rows(22, record)
        self.assertAlmostEqual(base["value"], 104.09627, places=5)
        self.assertAlmostEqual(ring["value"], 2810.59936, places=4)

    def test_later_cpus_keep_the_nominal_uncore_clock_without_a_base_clock(self):
        self.cpu_topology(0)
        self.ring()
        self.ring("package_00_die_01")
        self.ring("uncore00")  # Fabric clusters do not name their package here.
        record = {"tsc_khz": 2_290_118, "uncore": [{"package": 0, "die": 1, "khz": 2_400_000}]}
        rows = self.clock_rows(None, record)
        self.assertEqual([(r["label"], r["value"], r["status"]) for r in rows], [
            ("CPU 0 die 0 uncore clock", None, "unavailable"), ("CPU 0 die 1 uncore clock", 2400.0, "")])
        self.assertTrue(all(r["source"].endswith("× 100 MHz") for r in rows))

    def test_directly_readable_uncore_ratio_wins_over_the_service(self):
        self.cpu_topology(0)
        self.ring(khz=1_200_000)
        row, = self.clock_rows(None, {"tsc_khz": None, "uncore": [{"package": 0, "die": 0, "khz": 2_700_000}]})
        self.assertEqual((row["value"], row["status"], row.get("sampleMs")), (1200.0, "", None))

    def test_direct_ring_clock_requires_a_whole_seven_bit_ratio(self):
        self.cpu_topology(0)
        self.ring(khz=2_750_000)
        _, ring = self.clock_rows(22, {"tsc_khz": 2_290_118, "uncore": []})
        self.assertEqual((ring["value"], ring["status"]), (None, "unavailable"))

    def test_missing_stale_or_malformed_clocks_are_not_readings(self):
        self.cpu_topology(0)
        self.ring()
        die = {"package": 0, "die": 0, "khz": 2_700_000}
        good = {"tsc_khz": 2_290_118, "uncore": [die]}
        for record, stamp in [(None, 0), (good, 71_999), (good, 80_001)] + [(bad, 78_000) for bad in (
                {**good, "tsc_khz": True}, {**good, "tsc_khz": 2_290_118.5}, {**good, "tsc_khz": 99_999},
                {**good, "tsc_khz": 10_000_001}, {**good, "uncore": {}}, {**good, "uncore": [die, die]},
                {**good, "uncore": [{**die, "khz": 2_750_000}]}, {**good, "uncore": [{**die, "khz": 12_800_000}]},
                {**good, "uncore": [{**die, "khz": 0}]}, {**good, "uncore": [{**die, "die": -1}]},
                {**good, "uncore": [{**die, "extra": 1}]}, {**good, "extra": 1})]:
            with self.subTest(record=record, stamp=stamp):
                rows = self.clock_rows(22, record, stamp=stamp)
                self.assertEqual([(r["label"], r["value"], r["status"]) for r in rows], [
                    ("Base clock", None, "sampler_unavailable"), ("Ring clock", None, "sampler_unavailable")])
                self.assertTrue(all("sampleMs" not in r for r in rows))
        # The sampler gives no rate for an interval with a suspend. A ratio alone is not a clock then.
        rows = self.clock_rows(22, {**good, "tsc_khz": None})
        self.assertEqual([(r["value"], r["status"]) for r in rows], [(None, "unavailable")] * 2)

    def test_only_cpus_whose_tsc_follows_the_base_clock_get_a_ratio(self):
        from collector import base_ratio

        intel = {"vendor_id": "GenuineIntel", "cpu family": "6"}
        for model, name, expected in [
            ("79", "Intel(R) Xeon(R) CPU E5-2696 v4 @ 2.20GHz", 22),
            ("42", "Intel(R) Core(TM) i7-2600K CPU @ 3.40GHz", 34),
            ("79", "Intel(R) Core(TM) i7-6900K CPU @ 3.20GHz", 32),
            ("79", "Genuine Intel(R) CPU 0000", None),
            ("94", "Intel(R) Core(TM) i7-6700K CPU @ 4.00GHz", None),  # Has its own crystal for the TSC.
            ("26", "Intel(R) Core(TM) i7 CPU 920 @ 2.67GHz", None),  # 133 MHz base clock.
        ]:
            with self.subTest(name=name):
                self.assertEqual(base_ratio({**intel, "model": model, "model name": name}), expected)
        self.assertIsNone(base_ratio({**intel, "vendor_id": "AuthenticAMD", "model": "79",
                                      "model name": "AMD Test @ 2.20GHz"}))
        self.assertIsNone(base_ratio({}))

    def test_battery_prefers_direct_power_and_never_uses_advertised_ratings(self):
        self.put("class/power_supply/BAT0", type="Battery", status="Discharging", voltage_now=12_000_000,
                 current_now=-2_000_000, power_now=22_000_000, capacity=63)
        self.put("class/power_supply/BAT1", type="Battery", voltage_now=12_000_000, current_now=-2_000_000)
        self.put("class/power_supply/AC", type="Mains", online=1, voltage_max=20_000_000,
                 current_max=3_000_000)
        groups = {g["id"]: g["sensors"] for g in self.snapshot()["groups"]}
        self.assertNotIn("supply:AC", groups)
        self.assertEqual([(r["value"], r["method"]) for r in groups["supply:BAT0"] if r["kind"] == "power"],
                         [(22.0, "reading")])
        self.assertEqual([(r["value"], r["method"]) for r in groups["supply:BAT1"] if r["kind"] == "power"],
                         [(24.0, "estimated")])

    def test_ucsi_contract_is_not_draw_and_does_not_duplicate_hwmon(self):
        parent = self.put("devices/mock/power_supply/ucsi-source-psy-test", type="USB", online=1,
                          voltage_now=20_000_000, current_now=3_000_000)
        chip = self.put("devices/mock/power_supply/ucsi-source-psy-test/hwmon3",
                        name="ucsi_source_psy_test", in0_input=20000, curr1_input=3000)
        self.link("class/power_supply/ucsi-source-psy-test", parent)
        self.link("class/hwmon/hwmon3", chip)
        supply, = self.snapshot()["groups"]
        self.assertEqual([(r["kind"], r["value"], r["method"]) for r in supply["sensors"]],
                         [("voltage", 20.0, "contract"), ("current", 3.0, "contract")])
        (parent / "online").write_text("0\n")
        supply, = self.snapshot()["groups"]
        self.assertEqual([(r["value"], r["status"]) for r in supply["sensors"]],
                         [(None, "offline"), (None, "offline")])

    def test_pmbus_derives_only_uniquely_matched_input_or_same_output_page(self):
        self.put("class/hwmon/hwmon8", name="pmbus", in0_input=12_000, in0_label="vin",
                 curr1_input=2000, curr1_label="iin", power1_input=0, power1_label="pin",
                 in1_input=1250, in1_label="vout1", curr2_input=8000, curr2_label="iout1",
                 in2_input=1100, in2_label="vout2", curr3_input=5000, curr3_label="iout2.0",
                 in3_input=1000, in3_label="vout3", curr4_average=10_000, curr4_label="iout3",
                 in4_input=1100, in4_label="vout4", curr5_input=1100, curr5_label="iout4",
                 curr6_input=1200, curr6_label="iout4")
        self.put("class/hwmon/hwmon9", name="pmbus", curr1_input=1000, curr1_label="iout2")
        groups = self.snapshot()["groups"]
        self.assertEqual([(r["value"], r["method"]) for g in groups for r in g["sensors"] if r["kind"] == "power"],
                         [(0.0, "reading"), (10.0, "estimated")])


if __name__ == "__main__":
    unittest.main()
