"""Synthetic channels printed by CoreFreq 2.1.7 -M; whitespace normalized."""
import unittest
from pathlib import Path
from unittest.mock import call, patch

import collector

ZEN = """Controller #0 Dual Channel
Bus Rate 0 MHz Bus Speed 0 MHz DDR5 Speed 3200 MT/s
Cha CL RCDr RCDw RP RAS RC RRDs RRDl FAW WTRs WTRl WR clRR clWW
#0 16 18 17 19 38 57 4 7 20 5 11 20 9 10
#1 16 18 17 19 38 57 4 7 20 5 11 20 9 10
CWL RTP RdWr WrRd scWW sdWW ddWW scRR sdRR ddRR drRR drWW drWR drRRD
#0 14 10 5 6 11 12 7 13 14 8 15 16 17 18
#1 14 10 5 6 11 12 7 13 14 8 15 16 17 18
REFI RFC1 RFC2 RFCsb RCPB RPPB BGS:Alt Ban Page CKE CMD GDM ECC
#0 23456 550 362 259 41 22 ON OFF R1W2 12 6 2T ON 0
#1 23456 550 362 259 41 22 ON OFF R1W2 12 6 2T ON 0
MRD:PDA MOD:PDA WRMPR STAG PDM RDDATA WRD WRL RDL XS XP CPDED
#0 8 10 24 25 23 42 0:F:0 9 7 5 34 600 6 5
#1 8 10 24 25 23 42 0:F:0 9 7 5 35 600 6 5"""

INTEL = """Controller #0 Dual Channel
Bus Rate 0 MHz Bus Speed 0 MHz DDR5 Speed 3200 MT/s
Cha CL RCDr RCDw RP RAS RRDs RRDl FAW WR RTPr WTPr CWL CKE CMD
#0 16 18 17 19 38 4 7 20 20 10 12 14 6 2T
#1 16 18 17 19 38 4 7 20 20 10 12 14 6 2T
sgRR dgRR drRR ddRR sgRW dgRW drRW ddRW sgWR dgWR drWR ddWR
#0 5 6 7 8 9 10 11 12 13 14 15 16
#1 5 6 7 8 9 10 11 12 13 14 15 16
sgWW dgWW drWW ddWW REFI RFC XS XP CPDED GEAR ECC
#0 17 18 1 2 123456 550 600 6 5 2 0
#1 17 18 1 2 123456 550 600 6 5 2 0"""

LEGACY = """Controller #0 Dual Channel
Bus Rate 0 MHz Bus Speed 0 MHz DDR2 Speed 3200 MT/s
Cha CL RCD RP RAS RRD RFC WR RTPr WTPr FAW B2B CWL CMD REFI
#0 16 18 19 38 4 550 20 10 12 20 4 14 2T 23456
#1 16 18 19 38 4 550 20 10 12 20 4 14 2T 23456
ddWR drWR srWR ddRW drRW srRW ddRR drRR srRR ddWW drWW srWW CKE ECC
#0 6 14 13 5 12 11 8 10 9 7 16 15 6 0
#1 6 14 13 5 12 11 8 10 9 7 16 15 6 0"""


class CoreFreqTest(unittest.TestCase):
    def read(self, report, kind="", native=None):
        modules = [{"type": kind}] if kind else []
        with (patch.object(collector, "firmware_memory", return_value=(bool(modules), modules)),
              patch.object(collector, "spd_memory", return_value=([], 0)),
              patch.object(collector, "controller_memory", return_value=native or {"sets": [], "status": "unsupported"}),
              patch.object(collector, "udev_memory_properties", return_value=""),
              patch.object(collector, "bounded_query", side_effect=["", report]) as query):
            result = collector.memory_inventory(Path("/sys"), None, collector.RAPL_CACHE.with_name("memory.json"))
            if native:
                query.assert_not_called()
            elif result["memory"]["controller"]["sets"]:
                self.assertEqual(query.call_args_list, [call(Path("/usr/lib/omarchy-hwinfo/umc-reader")),
                                                       call(Path("/usr/bin/corefreq-cli"), "-M")])
            return result["memory"]["controller"]

    def test_zen_reads_all_banks_and_keeps_phy_differences(self):
        c = self.read(ZEN, "DDR5")
        self.assertEqual(c["status"], "")
        self.assertEqual((c["source"], c["type"], c["grade"], c["scrambling"]), ("corefreq", "DDR5", None, None))
        a, b = c["sets"]
        self.assertEqual((a["channels"], b["channels"]), (["MC0:0"], ["MC0:1"]))
        self.assertEqual(a["timings"], {
            "CL":16, "tRCD_RD":18, "tRCD_WR":17, "tRP":19, "tRAS":38, "tRC":57, "tRRD_S":4, "tRRD_L":7,
            "tFAW":20, "tWTR_S":5, "tWTR_L":11, "tWR":20, "tRDRDSCL":9, "tWRWRSCL":10, "tCWL":14, "tRTP":10,
            "tRDWR":5, "tWRRD":6, "tWRWRSC":11, "tWRWRSD":12, "tWRWRDD":7, "tRDRDSC":13, "tRDRDSD":14,
            "tRDRDDD":8, "tRDRDSC_DLR":15, "tWRWRSC_DLR":16, "tWRRDSC_DLR":17, "tRRD_DLR":18,
            "tREFI":23456, "tRFC1":550, "tRFC2":362, "tRFCsb":259, "tRCPB":41, "tRPPB":22,
            "tRDRDBAN":1, "tWRWRBAN":2, "tRCPage":12, "tCKE":6, "CR":2, "tMRD":8, "tMRD_PDA":10, "tMOD":24,
            "tMOD_PDA":25, "tWRMPR":23, "tSTAG":42, "tRDDATA":9, "tPHYWRD":7, "tPHYWRL":5, "tPHYRDL":34,
            "tXS":600, "tXP":6, "tCPDED":5})
        self.assertEqual(b["timings"], dict(a["timings"], tPHYRDL=35))
        self.assertNotIn("tRFCsb", self.read(ZEN.replace("DDR5", "DDR4").replace("RFCsb", "RFC4"))["sets"][0]["timings"])
        self.assertEqual(a["modes"], {"GDM":"ON", "BGS":"ON", "BGS_ALT":"OFF", "PDM":"0:F:0"})

    def test_intel_and_legacy_turnarounds_and_grouping(self):
        a, = self.read(INTEL)["sets"]
        self.assertEqual(a["channels"], ["MC0:0", "MC0:1"])
        self.assertEqual(a["modes"], {"Gear":"2"})
        self.assertEqual((a["timings"]["tREFI"], a["timings"]["tWRRD_DG"], a["timings"]["tWRWR_DD"]), (123456, 14, 2))
        self.assertEqual(len(a["timings"]), 35)
        b, = self.read(LEGACY + "\n" + LEGACY.replace("Controller #0", "Controller #1"))["sets"]
        self.assertEqual(b["channels"], ["MC0:0", "MC0:1", "MC1:0", "MC1:1"])
        self.assertEqual((b["timings"]["tRCD"], b["timings"]["tWRRDSR"], len(b["timings"])), (18, 13, 27))

    def test_geometry_is_not_a_timing_bank_and_fixtures_are_isolated(self):
        geometry = "\n DIMM Geometry for channel #0\n Slot Bank Rank Rows Columns Memory Size (MB)\n #0 8 1 16 10 8192"
        sample = "Chipset [  0]\n" + ZEN.replace("DDR5", "LPDDR5") + geometry
        self.assertEqual(self.read(sample, "LPDDR5")["sets"][1]["timings"]["tPHYRDL"], 35)
        with (patch.object(collector, "udev_memory_properties", return_value=""),
              patch.object(collector, "bounded_query", return_value=ZEN) as query):
            data = collector.memory_inventory(Path("/no-such-sysfs"), None)
            self.assertFalse(data["memory"]["controller"]["sets"])
            query.assert_not_called()

    def test_twelve_channels_use_fixed_width_refresh(self):
        # #%-2u%5u joins a two-digit channel and a five-digit tREFI.
        lines = []
        for line in ZEN.splitlines():
            if line.startswith("#0 "):
                for ch in range(12):
                    row = line.replace("#0", f"#{ch}")
                    lines.append(row.replace(" 23456", "23456") if ch >= 10 else row)
            elif not line.startswith("#1 "):
                lines.append(line.replace("Dual Channel", "Twelve Channel"))
        active, = self.read("\n".join(lines))["sets"]
        self.assertEqual(active["channels"], [f"MC0:{i}" for i in range(12)])
        self.assertEqual(active["timings"]["tREFI"], 23456)

    def test_one_layout_per_report(self):
        mixed = ZEN + "\n" + INTEL.replace("Controller #0", "Controller #1")
        for bad in (mixed, ZEN.replace("Dual Channel", "Dual"), ZEN.replace("Bus Rate", "Error"),
                    ZEN.replace("Speed 3200", "Speed 3200 DDR4 Speed 3200")):
            self.assertFalse(self.read(bad)["sets"])

    def test_refuse_wrong_layout_mixed_or_incomplete_samples(self):
        native = {"status": "", "sets": [{"channels": ["A"]}]}
        self.assertEqual(self.read(ZEN, native=native), native)
        self.assertFalse(self.read(ZEN, "DDR4")["sets"])
        for bad in [ZEN.replace("RFCsb", "RFC4"), ZEN.replace("RCDr RCDw", "RCDw RCDr"), ZEN + "\n" + ZEN,
                    ZEN.replace("#1 14", "#0 14"), ZEN.replace("#1 14", "#1 14 14"), ZEN.rsplit("\n", 1)[0],
                    ZEN.replace("23456", "-1"), ZEN.replace("2T", "7T"), INTEL.replace("123456", "4294967295"),
                    LEGACY.replace("#1 16", "#1 16\x00"), LEGACY.replace("DDR2", "DRAM")]:
            self.assertFalse(self.read(bad)["sets"], bad)
        partial = self.read(ZEN.replace("#1 16", "#1 0").replace(" 23 42 ", " 0 42 "))
        self.assertEqual(partial["undecoded"], 1)
        self.assertNotIn("tWRMPR", partial["sets"][0]["timings"])
