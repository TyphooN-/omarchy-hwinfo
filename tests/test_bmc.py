"""Passive, isolated management-controller frames. No credentials or live endpoints."""
import json
import tempfile
import unittest
from pathlib import Path

from collector import Collector


class ManagementController(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.cache = root / "run/hwinfo-bmc/sensors.json"
        self.cache.parent.mkdir(mode=0o700, parents=True)
        self.app = Collector(root / "sys")
        self.app.boot_ms = lambda: 200_000
        self.frame = {"version": 1, "sampled_ms": 180_000, "target": "r720", "protocol": "redfish", "sensors": [
            {"id": "rail1", "kind": "voltage", "label": "CPU Vcore", "value": 1.125},
            {"id": "inlet", "kind": "temperature", "label": "Inlet", "value": None},
            {"id": "chassis", "kind": "power", "label": "System", "value": 123.4},
            {"id": "sys", "kind": "fan", "label": "FAN1", "value": 0},
        ]}

    def write(self, **overrides):
        self.cache.write_text(json.dumps({**self.frame, **overrides}))
        self.cache.chmod(0o600)

    def groups(self):
        return self.app.snapshot()["groups"]

    def test_bmc_readings_are_not_local_power_or_cpu_sensors(self):
        self.assertEqual(self.groups(), [])
        for protocol, source in [("redfish", "Redfish"), ("ipmi", "IPMI 2.0"), ("local", "Local IPMI")]:
            self.write(protocol=protocol)
            groups = self.groups()
            self.assertEqual([g["kind"] for g in groups], ["bmc"])
            self.assertEqual(groups[0]["label"], f"BMC · r720 · {source}")
            self.assertEqual([(r["kind"], r["value"], r["status"], r["sampleMs"], r["method"])
                              for r in groups[0]["sensors"]], [
                ("power", 123.4, "", 180_000, "bmc"), ("voltage", 1.125, "", 180_000, "bmc"),
                ("temperature", None, "unavailable", 180_000, "bmc"), ("fan", 0, "", 180_000, "bmc")])
        self.write(sensors=[])
        self.assertEqual(self.groups()[0]["sensors"][0]["status"], "unavailable")

    def test_psu_efficiency_is_a_published_sample_not_a_local_power_total(self):
        watts = [{"id": "input.A", "label": "PS 1 input", "kind": "power", "value": 200},
                 {"id": "output.A", "label": "PS 1 output", "kind": "power", "value": 175}]
        self.write(sensors=watts)
        self.assertEqual([r["id"] for r in self.groups()[0]["sensors"]], ["input.A", "output.A"])
        for value, status in [(87.5, ""), (0, ""), (None, "unavailable")]:
            self.write(sensors=watts + [{"id": "efficiency.A", "label": "PS 1 efficiency (calc)",
                                         "kind": "percent", "value": value}])
            group, = self.groups()
            self.assertEqual(group["kind"], "bmc")
            self.assertEqual([(r["id"], r["value"]) for r in group["sensors"]],
                             [("input.A", 200), ("output.A", 175), ("efficiency.A", value)])
            row = group["sensors"][-1]
            self.assertEqual((row["method"], row["source"], row["sampleMs"], row["status"]),
                             ("bmc", "Redfish / efficiency.A", 180_000, status))

    def test_bmc_fails_closed_on_untrusted_stale_and_ambiguous_frames(self):
        self.write(sampled_ms=80_000)
        self.assertTrue(self.groups())
        row = self.frame["sensors"][0]
        for fields in [{"version": 2}, {"target": "a/host"}, {"protocol": "shell"}, {"sampled_ms": 200_001},
                       {"sampled_ms": 79_999}, {"sampled_ms": 1.0}, {"extra": 1}, {"sensors": [row, row]},
                       {"sensors": [{**row, "id": str(i)} for i in range(257)]}]:
            self.write(**fields)
            self.assertFalse(self.groups(), fields)
        for change in [{"kind": "cpu_clock"}, {"label": "<img>"}, {"label": "bad\n"}, {"id": ".. /"},
                       {"value": True}, {"value": "1"}, {"value": float("nan")}, {"value": 1e10},
                       {"kind": "percent", "value": 101}, {"kind": "fan", "value": -1}, {"part": 3}]:
            self.write(sensors=[{**row, **change}])
            self.assertFalse(self.groups(), change)
        self.write()
        self.cache.write_text(self.cache.read_text().replace('"value": 0', '"value": 1, "value": 0'))
        self.assertFalse(self.groups())
        self.write()
        self.cache.chmod(0o644)
        self.assertFalse(self.groups())
        self.cache.chmod(0o600)
        self.cache.parent.chmod(0o755)
        self.assertFalse(self.groups())
        self.cache.parent.chmod(0o700)
        self.cache.symlink_to(self.cache.rename(self.cache.with_name("real")))
        self.assertFalse(self.groups())
