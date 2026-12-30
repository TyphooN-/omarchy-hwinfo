"""Live readings from paired, disposable sysfs and procfs trees."""
import json
import tempfile
import unittest
from pathlib import Path

from collector import Collector


class Usage(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.sys = Path(scratch.name) / "sys"
        self.sys.mkdir()
        self.now = 10
        self.collector = Collector(self.sys, clock=lambda: self.now)

    def put(self, directory, **attrs):
        path = self.sys / directory
        path.mkdir(parents=True, exist_ok=True)
        for key, value in attrs.items():
            (path / key).write_text(f"{value}\n")
        return path

    def read(self):
        self.now += 2
        snapshot = self.collector.snapshot()
        self.assertFalse(snapshot["truncated"])
        groups = snapshot["groups"]
        self.assertEqual(len(groups), len({g["id"] for g in groups}))
        for group in groups:
            self.assertEqual(len(group["sensors"]), len({r["id"] for r in group["sensors"]}))
        return {g["id"]: {r["id"]: r for r in g["sensors"]} for g in groups}

    def test_cpu_smt_uses_tick_sums_and_matches_physical_packages(self):
        self.put("devices/system/cpu", present="0,4,8", online="0,4,8")
        for cpu, socket in [(0, 2), (4, 2), (8, 5)]:
            self.put(f"devices/system/cpu/cpu{cpu}/topology", physical_package_id=socket, die_id=0, core_id=7)
        self.put("devices/system/cpu/cpufreq/policy8", affected_cpus="8", scaling_cur_freq=2700000)
        self.put("../proc", stat="cpu 200 20 40 1000 20 3 2 1 50 5\n"
                 "cpu0 100 10 20 500 10 1 1 1 25 3\ncpu4 80 10 20 200 10 2 1 0 25 2\n"
                 "cpu8 20 0 0 300 0 0 0 0 0 0")
        first = self.read()
        self.assertIn("cpu:usage", first)
        self.assertEqual(first["cpu:usage"]["usage:cpu"]["status"], "warming")
        self.put("../proc", stat="cpu 260 25 55 1150 30 6 4 6 80 7\n"
                 "cpu8 20 0 0 400 0 0 0 0 0 0\ncpu0 150 10 25 540 10 4 3 1 50 3\n"
                 "cpu4 90 15 30 210 20 2 1 5 30 4")
        groups = self.read()
        total = groups["cpu:usage"]
        self.assertEqual({k: v["value"] for k, v in total.items()},
                         {"usage:cpu": 36, "usage:iowait": 4, "usage:steal": 2})
        self.assertEqual((total["usage:cpu"]["method"], total["usage:cpu"]["label"]),
                         ("counter", "Total CPU usage"))
        self.assertEqual(groups["cpu:package:2"]["usage:core:2:0:7"]["value"], 60)
        self.assertEqual(groups["cpu:package:2"]["usage:package"]["value"], 60)
        second = groups["cpu:package:5"]
        self.assertEqual(second["usage:core:5:0:7"]["value"], 0)
        self.assertEqual(second["cpufreq:5:0:7"]["value"], 2700)

    def test_cpu_regressions_missing_files_and_topology(self):
        self.assertEqual(self.read(), {})
        self.put("devices/system/cpu/cpu0/topology", physical_package_id=9, core_id=0)
        for ticks in ["10 0 1 90 8", "15 0 1 94 7", "1 0 1 99 7", "1 0 1 99 7"]:
            self.put("../proc", stat=f"cpu {ticks} 0 0 0\ncpu0 {ticks} 0 0 0")
            groups = self.read()
            self.assertEqual(set(groups), {"cpu:usage"})
            row = groups["cpu:usage"]["usage:cpu"]
            self.assertEqual((row["value"], row["status"]), (None, "warming"))
        self.put("../proc", stat="cpu 10 0 1 100 7 0 0 0")
        self.assertEqual(self.read()["cpu:usage"]["usage:cpu"]["value"], 90)
        self.put("../proc", stat="cpu 18446744073709551616 0 0 0 0 0 0 0")
        self.assertEqual(self.read(), {})
        self.put("../proc", stat="cpu 11 0 1 110 7 0 0 0")
        self.assertIsNone(self.read()["cpu:usage"]["usage:cpu"]["value"])

    def test_memory_uses_available_not_free_and_omits_invalid_pairs(self):
        self.put("../proc", meminfo="MemTotal: 8192 kB\nMemFree: 500 kB\nMemAvailable: 3072 kB\n"
                 "SwapTotal: 4096 kB\nSwapFree: 1024 kB")
        groups = self.read()
        self.assertIn("memory:usage", groups)
        rows = groups["memory:usage"]
        self.assertEqual({k: (r["kind"], r["value"]) for k, r in rows.items()}, {
            "memory:used": ("mib", 5), "memory:available": ("mib", 3), "memory:load": ("percent", 62.5),
            "swap:used": ("mib", 3), "swap:free": ("mib", 1), "swap:load": ("percent", 75)})
        self.assertTrue(all(r["method"] == "reading" for r in rows.values()))
        for wrong in ["MemFree: 20 kB", "MemAvailable: 2000 kB", "MemAvailable: 200 B",
                      "MemAvailable: -1 kB", "MemAvailable: 40 kB\nMemAvailable: 41 kB"]:
            self.put("../proc", meminfo=f"MemTotal: 1000 kB\n{wrong}\nSwapTotal: 0 kB\nSwapFree: 0 kB")
            self.assertEqual(self.read(), {})

    def test_physical_io_rates_exclude_virtual_devices_partitions_and_resets(self):
        initial = "2 0 100 0 3 0 500 0 0 0 0"
        disk = self.put("class/block/sda", dev="8:0", stat=initial)
        (disk / "device").mkdir()
        for name in ("loop0", "dm-0", "sdb"):
            fake = self.put(f"class/block/{name}", dev="8:1", stat=initial)
            (fake / "device").mkdir()
        self.put("class/block/sdb", partition=1)
        nic = "class/net/private-name"
        self.put(f"{nic}/device")
        self.put(nic, ifindex=7, type=1)
        self.put(f"{nic}/statistics", rx_bytes=4096, tx_bytes=8192)
        self.put("class/net/lo", ifindex=1, type=772)
        self.put("class/net/lo/statistics", rx_bytes=4, tx_bytes=5)
        self.put("class/net/bridge", ifindex=8, type=1)
        self.put("class/net/bridge/statistics", rx_bytes=4, tx_bytes=5)
        first = self.read()
        self.assertEqual(set(first), {"storage:usage:8:0", "network:usage:7"})
        self.assertTrue(all(r["value"] is None and r["status"] == "warming"
                            for g in first.values() for r in g.values()))
        self.put("class/block/sda", stat="3 0 6244 0 4 0 1524 0 0 250 0")
        self.put(f"{nic}/statistics", rx_bytes=528384, tx_bytes=3153920)
        groups = self.read()
        self.assertNotIn("private-name", json.dumps(groups))
        self.assertEqual({r["label"]: (r["kind"], r["value"]) for g in groups.values() for r in g.values()}, {
            "Read rate": ("mib_per_sec", 1.5), "Write rate": ("mib_per_sec", 0.25),
            "Drive utilization": ("percent", 12.5), "Receive rate": ("mib_per_sec", 0.25),
            "Transmit rate": ("mib_per_sec", 1.5)})
        self.put("class/block/sda", stat=initial)
        self.put(f"{nic}/statistics", rx_bytes=0, tx_bytes=0)
        self.assertTrue(all(r["value"] is None for g in self.read().values() for r in g.values()))
        self.assertEqual(self.read()["network:usage:7"]["rx"]["value"], 0)
        self.now += 100
        self.assertIsNone(self.read()["network:usage:7"]["rx"]["value"])
        self.put("class/block/sda", stat="bad")
        self.put(f"{nic}/statistics", rx_bytes=-1, tx_bytes="bad")
        self.assertEqual(self.read(), {})

    def test_battery_ratios_must_have_matching_units_and_valid_ranges(self):
        self.put("class/power_supply/BAT0", type="Battery", capacity=35, energy_full=68000,
                 energy_full_design=80000, energy_now=65000)
        self.put("class/power_supply/BAT1", type="Battery", charge_now=1530, charge_full=1800, energy_full_design=2000)
        self.put("class/power_supply/BAT2", type="Battery", capacity=120, energy_full=600, energy_full_design=500)
        self.put("class/power_supply/BAT3", type="Battery", present=0, energy_full=400, energy_full_design=500)
        self.put("class/power_supply/BAT4", type="Battery", charge_full=800, charge_full_design=1000)
        self.assertEqual({key: {k: r["value"] for k, r in rows.items()} for key, rows in self.read().items()}, {
            "supply:BAT0": {"capacity": 35, "wear": 15}, "supply:BAT1": {"capacity": 85},
            "supply:BAT4": {"wear": 20}})

    def test_preserves_existing_group_and_row_budgets(self):
        self.put("../proc", meminfo="MemTotal: 8192 kB\nMemAvailable: 3072 kB")
        for i in range(79):
            self.put(f"class/power_supply/AC{i}", type="Mains", voltage_now=12000000)
        self.assertEqual(len(self.read()), 80)
        self.put("class/power_supply/AC79", type="Mains", voltage_now=12000000)
        full = self.collector.snapshot()
        self.assertTrue(full["truncated"])
        self.assertEqual({g["id"] for g in full["groups"]}, {f"supply:AC{i}" for i in range(80)})

    def test_single_package_and_escaping_proc_link(self):
        self.put("devices/system/cpu", present=1)
        self.put("devices/system/cpu/cpu1/topology", physical_package_id=3, die_id=1, core_id=4)
        self.put("class/hwmon/hwmon1", name="coretemp", temp1_input=42000)
        proc = self.put("../proc")
        with tempfile.TemporaryDirectory() as other:
            meminfo = Path(other) / "meminfo"
            meminfo.write_text("MemTotal: 4096 kB\nMemAvailable: 1024 kB")
            (proc / "meminfo").symlink_to(meminfo)
            for times in ["10 0 0 90 0 0 0 0", "20 0 0 100 0 0 0 0"]:
                self.put("../proc", stat=f"cpu {times}\ncpu1 {times}")
                groups = self.read()
                self.assertEqual(set(groups), {"cpu:package:3"})
                rows = groups["cpu:package:3"]
                self.assertTrue(any(r["kind"] == "temperature" for r in rows.values()))
            self.assertIn("usage:cpu", rows)
            self.assertEqual(rows["usage:cpu"]["value"], 50)
            self.assertEqual(rows["usage:core:3:1:4"]["value"], 50)

    def test_preserves_all_existing_rows_before_adding_telemetry(self):
        self.put("../proc", meminfo="MemTotal: 8192 kB\nMemAvailable: 3072 kB")
        self.put("class/hwmon/hwmon0", name="sample", **{f"fan{n}_input": 1200 for n in range(1, 512)})
        full = self.collector.snapshot()
        self.assertTrue(full["truncated"])
        self.assertEqual(sum(r["kind"] == "fan" for g in full["groups"] for r in g["sensors"]), 511)


if __name__ == "__main__":
    unittest.main()
