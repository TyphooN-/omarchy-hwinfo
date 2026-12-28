"""Native sampler tests. No service, capabilities, or real counters are modified."""
import json
import os
import selectors
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class RaplSamplerTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.work = Path(scratch.name)
        self.tree = self.work / "powercap"
        self.uncore = self.work / "uncore"
        self.out = self.work / "output"
        self.clocks = None
        self.tree.mkdir()
        self.out.mkdir()

    def compile(self, source):
        self.assertTrue((ROOT / "packaging/rapl-sampler.c").is_file(), "native package-power sampler is missing")
        binary = self.work / "sampler"
        result = subprocess.run([*shlex.split(os.environ.get("CC", "cc")), "-std=c17", "-Wall", "-Wextra", "-Werror",
                                 "-O2", str(ROOT / source), "-o", str(binary)],
                                text=True, capture_output=True, timeout=15, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return binary

    def zone(self, driver, zone, label, before, top=1_000_000_000):
        path = self.tree / driver / zone
        path.mkdir(parents=True)
        for key, value in {"name": label, "energy_uj": before, "max_energy_range_uj": top}.items():
            (path / key).write_text(f"{value}\n", encoding="ascii")
        return path

    def ring(self, name, khz):
        path = self.uncore / name
        path.mkdir(parents=True)
        (path / "current_freq_khz").write_text(f"{khz}\n", encoding="ascii")
        return path

    def sample(self, binary, expected, update=lambda: None, *, args=()):
        with subprocess.Popen([binary, self.tree, self.out, self.uncore, *args], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as child:
            try:
                assert child.stdout is not None
                with selectors.DefaultSelector() as ready:
                    ready.register(child.stdout, selectors.EVENT_READ)
                    self.assertTrue(ready.select(timeout=5), "native baseline capture timed out")
                self.assertEqual(child.stdout.readline().strip(), str(expected))
                update()
                _, stderr = child.communicate("\n", timeout=5)
                self.assertEqual(child.returncode, 0, stderr)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.communicate(timeout=5)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["clocks.json", "domains.json", "power.json"])
        self.domains = json.loads((self.out / "domains.json").read_text())
        self.clocks = json.loads((self.out / "clocks.json").read_text())
        return json.loads((self.out / "power.json").read_text())

    def test_package_only_native_snapshot_keeps_zone_identity_and_drops_raw_energy(self):
        binary = self.compile("tests/rapl_fixture.c")
        msr = self.zone("intel-rapl", "intel-rapl:0", "package-0", 10_000_000)
        mmio = self.zone("intel-rapl-mmio", "intel-rapl-mmio:0", "package-0", 11_000_000)
        amd = self.zone("amd-rapl", "amd-rapl:a", "package-4-die-2", 123_456_789)
        reset = self.zone("intel-rapl", "intel-rapl:2", "package-2", 20_000_000)
        self.zone("intel-rapl", "intel-rapl:0:0", "core", 10_000_000)
        self.zone("intel-rapl", "intel-rapl:1", "psys", 10_000_000)
        self.zone("other", "other:0", "package-0", 10_000_000)
        fake = self.zone("intel-rapl", "intel-rapl:3", "package-3", 23_000_000)
        (fake / "energy_uj").unlink()
        (fake / "energy_uj").symlink_to(msr / "energy_uj")
        (msr.parent / "intel-rapl:4").symlink_to(msr, target_is_directory=True)
        old = self.out / "power.json"
        old.write_text("previous snapshot\n", encoding="ascii")

        def update():
            self.assertEqual(old.read_text(), "previous snapshot\n")
            # Over two seconds, 58.7 J is 29.35 W: round once to the nearest tenth.
            for zone, value in [(msr, 68_700_000), (mmio, 71_000_000), (reset, 1_000_000)]:
                (zone / "energy_uj").write_text(f"{value}\n", encoding="ascii")

        with old.open() as previous_handle:
            result = self.sample(binary, 4, update)
            self.assertEqual(previous_handle.read(), "previous snapshot\n")
        self.assertEqual(set(result), {"version", "sampled_ms", "zones"})
        self.assertEqual(result["version"], 1)
        self.assertGreater(result["sampled_ms"], 0)
        self.assertCountEqual(result["zones"], [
            {"zone": "intel-rapl:0", "name": "package-0", "watts": 29.4},
            {"zone": "intel-rapl-mmio:0", "name": "package-0", "watts": 30},
            {"zone": "amd-rapl:a", "name": "package-4-die-2", "watts": 0},
        ])
        self.assertEqual(old.stat().st_mode & 0o777, 0o644)
        self.assertEqual((amd / "energy_uj").read_text(), "123456789\n")

    def test_domains_are_bounded_nested_and_separate_from_package_watts(self):
        binary = self.compile("tests/rapl_fixture.c")
        zone = "intel-rapl:1"
        parent = self.zone("intel-rapl", zone, "package-0", 10_000_000)
        root = "intel-rapl/" + zone
        core = self.zone(root, zone + ":0", "core", 10_000_000)
        dram = self.zone(root, zone + ":1", "dram", 10_000_000)
        self.zone(root, zone + ":2", "gpu", 10_000_000)
        self.zone(root, "intel-rapl:0:3", "core", 10_000_000)
        self.zone(root, zone + ":3:0", "dram", 10_000_000)
        (parent / (zone + ":4")).symlink_to(core, target_is_directory=True)

        def update():
            for path, after in [(parent, 73_000_000), (core, 50_800_000), (dram, 18_400_000)]:
                (path / "energy_uj").write_text(f"{after}\n")

        record = self.sample(binary, 3, update)
        self.assertEqual(record["zones"], [{"zone": zone, "name": "package-0", "watts": 31.5}])
        self.assertCountEqual(self.domains["zones"], [
            {"zone": zone + ":0", "name": "package-0/core", "watts": 20.4},
            {"zone": zone + ":1", "name": "package-0/dram", "watts": 4.2}])
        self.assertEqual(self.domains["sampled_ms"], record["sampled_ms"])
        self.assertEqual((self.out / "domains.json").stat().st_mode & 0o777, 0o644)
        result = self.sample(binary, 3, lambda: (parent / "name").write_text("package-2\n"))
        self.assertEqual(result["zones"], [])
        self.assertEqual(self.domains["zones"], [])

    def test_final_counter_reads_use_each_zones_actual_elapsed_time(self):
        binary = self.compile("tests/rapl_fixture.c")
        nominal = self.zone("intel-rapl", "intel-rapl:0", "package-0", 10_000_000)
        delayed = self.zone("intel-rapl-mmio", "intel-rapl-mmio:1", "package-1", 10_000_000)
        too_late = self.zone("amd-rapl", "amd-rapl:2", "package-2", 10_000_000)

        def update():
            for path, energy in ((nominal, 68_000_000), (delayed, 100_000_000), (too_late, 130_030_000)):
                (path / "energy_uj").write_text(f"{energy}\n", encoding="ascii")

        result = self.sample(binary, 3, update, args=("delayed-final-reads",))
        self.assertCountEqual(result["zones"], [
            {"zone": "intel-rapl:0", "name": "package-0", "watts": 29},
            {"zone": "intel-rapl-mmio:1", "name": "package-1", "watts": 30},
        ])
        # Slow counters come after the clock interval has ended.
        self.assertEqual(self.clocks["tsc_khz"], 2_290_118)

    def test_empty_then_late_driver_and_invalid_intervals(self):
        binary = self.compile("tests/rapl_fixture.c")
        self.assertEqual(self.sample(binary, 0)["zones"], [])
        # Base-clock sampling does not need any readable package-power domains.
        self.assertEqual(self.clocks["tsc_khz"], 2_290_118)
        self.assertEqual(self.clocks["uncore"], [])
        self.zone("intel-rapl", "intel-rapl:0", "package-0", 10_000_000)
        self.assertEqual(self.sample(binary, 1)["zones"], [{"zone": "intel-rapl:0", "name": "package-0", "watts": 0}])
        result = subprocess.run([binary, "delta"], text=True, capture_output=True, timeout=5, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_clock_snapshot_has_tsc_rate_and_present_uncore_ratios(self):
        binary = self.compile("tests/rapl_fixture.c")
        self.zone("intel-rapl", "intel-rapl:0", "package-0", 10_000_000)
        self.ring("package_00_die_00", 2_700_000)
        moved = self.ring("package_01_die_00", 1_200_000)
        self.ring("package_02_die_00", 0)
        self.ring("package_03_die_00", 2_750_000)  # The register only holds whole ratios.
        self.ring("package_05_die_00", 12_800_000)  # Above the seven-bit ratio.
        self.ring("uncore00", 2_000_000)  # Fabric clusters use other files to name their package.
        (self.uncore / "package_04_die_00").symlink_to(moved, target_is_directory=True)

        def update():
            (moved / "current_freq_khz").write_text("2900000\n", encoding="ascii")

        power = self.sample(binary, 1, update)
        self.assertEqual(set(power), {"version", "sampled_ms", "zones"})
        self.assertEqual(set(self.clocks), {"version", "sampled_ms", "tsc_khz", "uncore"})
        self.assertEqual(self.clocks["version"], 1)
        self.assertEqual(self.clocks["sampled_ms"], 3000)
        self.assertEqual(self.clocks["tsc_khz"], 2_290_118)
        self.assertCountEqual(self.clocks["uncore"], [
            {"package": 0, "die": 0, "khz": 2_700_000},
            {"package": 1, "die": 0, "khz": 2_900_000},
        ])
        self.assertEqual((self.out / "clocks.json").stat().st_mode & 0o777, 0o644)

    def test_clock_snapshot_allows_small_raw_clock_drift(self):
        binary = self.compile("tests/rapl_fixture.c")
        self.zone("intel-rapl", "intel-rapl:0", "package-0", 10_000_000)
        self.sample(binary, 1, args=("slew",))
        self.assertEqual(self.clocks["tsc_khz"], 2_290_118)

    def test_clock_snapshot_drops_tsc_rate_across_suspend_or_counter_reset(self):
        binary = self.compile("tests/rapl_fixture.c")
        self.zone("intel-rapl", "intel-rapl:0", "package-0", 10_000_000)
        self.ring("package_00_die_00", 2_700_000)
        for mode in ("suspend", "tsc-reset"):
            with self.subTest(mode=mode):
                self.assertEqual(len(self.sample(binary, 1, args=(mode,))["zones"]), 1)
                self.assertIsNone(self.clocks["tsc_khz"])
                self.assertEqual(self.clocks["uncore"], [{"package": 0, "die": 0, "khz": 2_700_000}])

    def test_installed_entry_point_accepts_no_client_options(self):
        binary = self.compile("packaging/rapl-sampler.c")
        result = subprocess.run([binary, str(self.tree), str(self.out)], text=True, capture_output=True,
                                timeout=5, check=False)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(list(self.out.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
