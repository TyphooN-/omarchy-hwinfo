"""Optional AMD UMC reader, with fixed synthetic output and no hardware access."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import collector


class UmcTest(unittest.TestCase):
    def read(self, raw, kind="DDR5"):
        with (patch.object(collector, "firmware_memory", return_value=(True, [{"type":kind}])),
              patch.object(collector, "udev_memory_properties", return_value=""),
              patch.object(collector, "spd_memory", return_value=([], 0)),
              patch.object(collector, "controller_memory", return_value={"status":"unsupported", "sets":[]}),
              patch.object(collector, "bounded_query", side_effect=[raw, ""]) as query):
            result = collector.memory_inventory(Path("/sys"), None, collector.RAPL_CACHE.with_name("memory.json"))
            if result["memory"]["controller"]["sets"]:
                query.assert_called_once_with(Path("/usr/lib/omarchy-hwinfo/umc-reader"))
            return result["memory"]["controller"]

    def setUp(self):
        self.record = {"version":1, "type":"DDR5", "channels":[{
            "id":11, "pstate":2, "modes":{"GDM":"ON"},
            "timings":{"CL":36, "tRCD_RD":34, "tRCD_WR":32, "tRP":34, "tRAS":64, "tWRRD":0,
                       "tPHYWRD":0, "tREFI":65535, "tPOWERDOWN":3, "tFAW_DLR":15, "tRDPOST":0,
                       "tPRE_PD":2, "tWRMPR":23},
            "refresh":[{"cs":0, "tRFC1":818, "tRFC2":439, "tRFCsb":379, "tREFSBRD":60}, {"cs":3, "tRFC1":800}]}]}

    def test_rank_local_refresh_and_zero_turnaround(self):
        c = self.read(json.dumps(self.record))
        self.assertEqual(c.get("source"), "amd_umc")
        self.assertEqual((c["type"], c["status"], c["scrambling"], c["grade"]), ("DDR5", "", None, None))
        a, b = c["sets"]
        self.assertEqual((a["channels"], b["channels"]), (["UMC11:P2:CS0"], ["UMC11:P2:CS3"]))
        for ch, rank in zip(c["sets"], self.record["channels"][0]["refresh"]):
            self.assertEqual(ch["timings"], self.record["channels"][0]["timings"] |
                             {k:v for k,v in rank.items() if k != "cs"})
            self.assertEqual(ch["modes"], {"GDM":"ON"})
        self.record["channels"][0]["refresh"] = []
        ch, = self.read(json.dumps(self.record))["sets"]
        self.assertEqual(ch["channels"], ["UMC11:P2"])
        self.assertNotIn("tRFC1", ch["timings"])

    def test_reject_ambiguous_or_invalid_channel(self):
        raw = json.dumps(self.record)
        self.assertFalse(self.read(raw, "DDR4")["sets"])
        ch = self.record["channels"][0]
        for changed in ({"channels":[ch, ch]}, {"version":True}, {"type":"DDR3"}, {"extra":1}, {"channels":[]}):
            self.assertFalse(self.read(json.dumps(self.record | changed))["sets"])
        for k,v in (("id", 12), ("pstate", 4), ("modes", {"GDM":"?"}), ("refresh", [ch["refresh"][0]] * 2),
                    ("refresh", [{"cs":1, "tRFC1":10, "tRFC4":100}]), ("refresh", [None])):
            changed = self.record | {"channels":[ch | {k:v}]}
            self.assertFalse(self.read(json.dumps(changed))["sets"])
        for sub in ['"CL": 0', '"CL": 36, "CL": 30', '"CL": 36, "unknown": 5', '"CL": false']:
            self.assertFalse(self.read(raw.replace('"CL": 36', sub))["sets"])
