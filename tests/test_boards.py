"""Synthetic Linux hwmon layouts, not claims about retail board wiring."""
import tempfile
import unittest
from pathlib import Path

from collector import Collector


class Boards(unittest.TestCase):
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

    def read(self):
        snapshot = Collector(self.sys).snapshot()
        self.assertFalse(snapshot["truncated"])
        return snapshot["groups"]

    def test_legacy_device_attributes(self):
        self.put("class/dmi/id", board_vendor="ABIT", board_name="IP35 Pro")
        dev = self.put("devices/platform/abituguru3.0", name="abituguru3", in0_label="CPU Core", in0_input=1320,
                       in1_label="DDR2", in1_input=1920, temp1_label="System", temp1_input=34500,
                       fan1_label="CPU Fan", fan1_input=0, fan1_min=900, pwm1=173)
        for i in range(2):
            (self.put(f"class/hwmon/hwmon{i}") / "device").symlink_to(dev)
        # A second physical device can also use the older layout without a device link.
        self.put("devices/platform/unknown", name="another_chip", temp2_input=28000)
        (self.sys / "class/hwmon/hwmon2").symlink_to(self.put("devices/platform/unknown/hwmon/hwmon2"))
        outside = self.put("../outside", name="w83627hf", fan1_input=3000)
        (self.put("class/hwmon/hwmon3") / "device").symlink_to(outside)
        self.assertCountEqual([(g["kind"], r["source"], r["label"], r["value"]) for g in self.read() for r in g["sensors"]], [
            ("cpu", "abituguru3/in0_input", "CPU Core", 1.32), ("memory", "abituguru3/in1_input", "DDR2", 1.92),
            ("board", "abituguru3/temp1_input", "System", 34.5), ("board", "abituguru3/fan1_input", "CPU Fan", 0),
            ("other", "another_chip/temp2_input", "temp2", 28)])

    def test_class_attributes_win_without_splicing(self):
        dev = self.put("devices/platform/it87.0", name="it87", in1_input=1220, fan1_input=700)
        (self.put("class/hwmon/hwmon0", name="it8689", fan1_input=850) / "device").symlink_to(dev)
        group, = self.read()
        self.assertEqual([(r["source"], r["value"]) for r in group["sensors"]], [("it8689/fan1_input", 850)])

    def test_board_driver_names(self):
        names = ("atk0110 asb100 as99127f asusec asus-ec-sensors asus_wmi_sensors gigabyte-wmi msi_wmi_platform "
                 "nct6683 nct6686 nct6687 nct6799 nct7904 it87 it8712 it8688 it8689 it8696 it8698 it8792 it87952 "
                 "w83627hf w83627ehf w83781d w83782d w83795g w83795adg f71882fg f8000 f81768d f81865f f81866a "
                 "dme1737 sch311x sch5027 sch5127 theseus pc87366 pc87427 vt1211 vt8231 via686a sis5595 "
                 "abituguru abituguru3 dell_smm dell_ddv alienware_wmi ipmisensors ftsteutates").split()
        for i, chip in enumerate(names):
            self.put(f"class/hwmon/hwmon{i}", name=chip, fan1_input=930)
        self.assertCountEqual([(g["kind"], g["detail"], g["sensors"][0]["value"]) for g in self.read()],
                              [("board", chip, 930) for chip in names])

    def test_board_identity_is_not_a_calibration(self):
        self.put("class/hwmon/hwmon0", name="nct6792", in1_input=976)
        for vendor, model in [("ASUSTeK COMPUTER INC.", "ROG CROSSHAIR X670E HERO"), ("ASUS", "TUF GAMING"),
                              ("ASRock", "Z590 Taichi"), ("ASRock", "Z590 OC Formula"),
                              ("Micro-Star International Co., Ltd.", "MEG"), ("Gigabyte Technology Co., Ltd.", "AORUS"),
                              ("EVGA", "DARK"), ("BIOSTAR", "RACING"), ("DFI", "LANParty"), ("ABIT", "IP35 Pro"),
                              ("ECS", "Black Series"), ("Foxconn", "BloodRage"), ("EPoX", "8RDA+"),
                              ("COLORFUL", "iGame"), ("NZXT", "N7"), ("MAXSUN", "iCraft"),
                              ("GALAX", "HOF"), ("SOYO", "Dragon"), ("SAPPHIRE", "PURE Black"),
                              ("Intel Corporation", "DX79SI"), ("Supermicro", "SUPERO"),
                              ("HUANANZHI", "X99-F8"), ("MACHINIST", "X99"), ("Dell Inc.", "PowerEdge"),
                              ("Supermicro", "X11"), ("Other", "Model")]:
            with self.subTest(model=model):
                self.put("class/dmi/id", board_vendor=vendor, board_name=model, board_version="1.0")
                group, = self.read()
                row, = group["sensors"]
                self.assertEqual((group["kind"], group["label"]), ("board", f"{vendor} {model}"))
                self.assertEqual((row["label"], row["value"], row["method"]), ("in1", 0.976, "raw"))
                self.assertNotIn("scale", row)

    def test_placeholder_fallback_is_display_only(self):
        self.put("class/dmi/id", board_vendor="BaseBoard Manufacturer", board_name="To Be Filled By OEM",
                 sys_vendor="MSI", product_name="X99A GODLIKE GAMING (MS-7883)", board_version="1.0")
        dev = self.put("devices/platform/nct6775.0")
        (dev / "driver").symlink_to(self.put("bus/platform/drivers/nct6775"))
        (self.put("class/hwmon/hwmon0", name="nct6792", in1_input=976) / "device").symlink_to(dev)
        group, = self.read()
        self.assertEqual(group["label"], "MSI X99A GODLIKE GAMING (MS-7883)")
        self.assertEqual(group["sensors"][0]["method"], "raw")
        self.put("class/dmi/id", board_vendor="ASRock", board_name="ASRock Z590 OC Formula")
        self.assertEqual(self.read()[0]["label"], "ASRock Z590 OC Formula")

    def test_device_names_are_not_board_evidence(self):
        self.put("class/dmi/id", board_vendor="ASUS", board_name="ROG")
        chips = ("asus_rog_ryujin gigabyte_waterforce evga_icx msi_psu supermicro_psu asrock_gpu ipmi_psu "
                 "nzxt_smart2 corsairpsu pmbus nct1008 nct7718 w83773g it87_extra adt7473 lm85 unknown").split()
        for i, chip in enumerate(chips):
            self.put(f"class/hwmon/hwmon{i}", name=chip, temp1_input=39000, temp1_label="CPU", in1_input=908,
                     in1_label="DRAM VDD")
        groups = self.read()
        self.assertCountEqual([(g["kind"], g["label"], len(g["sensors"])) for g in groups],
                              [("other", chip, 2) for chip in chips if chip != "corsairpsu"] +
                              [("supply", "Corsair PSU", 2), ("board", "ASUS ROG", 1)])
        self.assertEqual(groups[0]["id"], "board:identity")
        self.assertIsNone(groups[0]["sensors"][0]["value"])

    def test_shared_controller_needs_local_board_evidence(self):
        self.put("class/dmi/id", board_vendor="Supermicro", board_name="X11")
        self.put("devices/0000:00:1f.3", **{"class": "0x0c0500"})
        self.put("devices/0000:01:00.0", **{"class": "0x030000"})
        cases = [("devices/0000:00:1f.3/i2c-0/0-002e", "adt7473", "board"),
                 ("devices/platform/lm78.0", "lm78", "board"), ("devices/platform/new-sio", "unusual", "board"),
                 ("devices/0000:00:1f.3/i2c-0/0-0040", "ina226", "other"),
                 ("devices/0000:01:00.0/i2c-1/1-002e", "adt7473", "other"),
                 ("devices/0000:01:00.0/i2c-1/1-002f", "w83795g", "other"),
                 ("devices/platform/usb1/1-3", "it87", "other"), ("devices/0000:01:00.0", "it87", "gpu")]
        for i, (path, chip, _) in enumerate(cases):
            dev = self.put(path)
            (self.put(f"class/hwmon/hwmon{i}", name=chip, fan1_input=900 + i) / "device").symlink_to(dev)
        (self.sys / "devices/platform/new-sio/driver").symlink_to(self.put("bus/platform/drivers/it87"))
        self.assertCountEqual([(g["kind"], r["value"]) for g in self.read() for r in g["sensors"]],
                              [(kind, 900 + i) for i, (_, _, kind) in enumerate(cases)])

    def test_board_regulator_bus_and_usb_superio(self):
        # The I2C driver identifies the regulator family even when the chip
        # name is a particular model. Only attribute a host SMBus endpoint.
        self.put("devices/0000:00:1f.4", **{"class": "0x0c0500"})
        self.put("devices/0000:02:00.0", **{"class": "0x030000"})
        cases = [("0000:00:1f.4/i2c-0/0-0040", "raa229004", "i2c/isl68137", "board"),
                 ("0000:00:1f.4/i2c-0/0-0041", "mp2975", "i2c/mp2975", "board"),
                 ("0000:00:1f.4/i2c-0/0-0042", "xdpe12284", "i2c/xdpe12284", "board"),
                 ("0000:00:1f.4/i2c-0/0-0043", "tps53681", "i2c/tps53679", "board"),
                 ("0000:00:1f.4/i2c-0/0-0044", "pmbus", "i2c/pmbus", "other"),
                 ("0000:02:00.0/i2c-2/2-0040", "raa229004", "i2c/isl68137", "other"),
                 ("platform/usb2/2-1/i2c-3/3-0041", "mp2975", "i2c/mp2975", "other"),
                 ("platform/usb2/2-2/nct6694-hwmon.0.auto", "nct6694", "platform/nct6694-hwmon", "board"),
                 ("platform/usb2/2-3/nct6694-hwmon.1.auto", "nct6694", "platform/other", "other")]
        for i, (path, chip, binding, _) in enumerate(cases):
            dev = self.put("devices/" + path)
            bus, driver = binding.split("/")
            (dev / "driver").symlink_to(self.put(f"bus/{bus}/drivers/{driver}"))
            (self.put(f"class/hwmon/hwmon{i}", name=chip, temp1_label="VRM", temp1_input=41000 + 1000*i)
             / "device").symlink_to(dev)
        self.assertCountEqual([(g["kind"], r["source"], r["value"]) for g in self.read() for r in g["sensors"]],
                              [(kind, chip + "/temp1_input", 41 + i) for i, (_, chip, _, kind) in enumerate(cases)])

    def test_nuvoton_explicit_dimm_temperatures(self):
        self.put("class/hwmon/hwmon0", name="nct6686", temp1_input=41000, temp1_label="PECI DIMM 0",
                 temp2_input=42000, temp2_label="PCH DIMM 3", temp3_input=48000, temp3_label="PCH CHIP CPU MAX",
                 fan1_input=810, fan1_label="DIMM Fan", in1_input=960, in1_label="PCH DIMM 3")
        self.put("class/hwmon/hwmon1", name="nct6776", temp1_input=43000, temp1_label="PCH_DIM2_TEMP",
                 temp2_input=32000, temp2_label="CPUTIN")
        self.assertCountEqual([(g["kind"], r["label"], r["value"]) for g in self.read() for r in g["sensors"]], [
            ("memory", "PECI DIMM 0", 41), ("memory", "PCH DIMM 3", 42), ("memory", "PCH_DIM2_TEMP", 43),
            ("board", "PCH CHIP CPU MAX", 48), ("board", "CPUTIN", 32), ("board", "DIMM Fan", 810),
            ("board", "PCH DIMM 3", 0.96)])

    def test_enthusiast_board_providers_and_rails(self):
        # MSI's DMI-matched onboard USB controller supplements the Super I/O.
        dev = self.put("devices/0000:00:14.0/usb1/1-4/1-4:1.0/0003:0DB0:0076.0001")
        self.put("devices/0000:00:14.0", **{"class": "0x0c0330"})
        (self.put("class/hwmon/hwmon0", name="msi_mystic_light", in0_label="CPU 1P8", in0_input=1806,
                  in1_label="CHIP Core", in1_input=1010) / "device").symlink_to(dev)
        self.put("class/hwmon/hwmon1", name="nct6687", in0_label="CPU VDDP", in0_input=972,
                 in1_label="VDIMM", in1_input=1360, in2_label="VIN5", in2_input=504,
                 in3_label="Voltage #2", in3_input=892,
                 temp1_label="CPU Socket", temp1_input=41250, fan1_label="CPU Fan", fan1_input=1132)
        self.put("class/hwmon/hwmon2", name="asus_wmi_sensors", curr1_label="CPU VRM Output Current",
                 curr1_input=18600, temp1_label="CPU VRM Temperature", temp1_input=54000)
        self.put("class/hwmon/hwmon3", name="abituguru3", in0_label="DDR1 VTT", in0_input=1250,
                 in1_label="CPU VTT 1.2V", in1_input=1200, in2_label="VTT", in2_input=928)
        self.assertCountEqual([(g["kind"], r["label"], r["value"], r["method"]) for g in self.read() for r in g["sensors"]], [
            ("cpu", "CPU 1P8", 1.806, "reading"), ("board", "CHIP Core", 1.01, "reading"),
            ("cpu", "CPU VDDP", 0.972, "reading"), ("memory", "VDIMM", 1.36, "reading"),
            ("board", "VIN5", 0.504, "raw"), ("board", "Voltage #2", 0.892, "raw"),
            ("board", "CPU Socket", 41.25, "reading"),
            ("board", "CPU Fan", 1132, "reading"), ("cpu", "CPU VRM Output Current", 18.6, "reading"),
            ("board", "CPU VRM Temperature", 54, "reading"), ("memory", "DDR1 VTT", 1.25, "reading"),
            ("cpu", "CPU VTT 1.2V", 1.2, "reading"), ("board", "VTT", 0.928, "reading")])

    def test_board_sensor_quality_flags(self):
        self.put("class/hwmon/hwmon0", name="it8689", temp1_input=127000, temp1_fault=1,
                 fan1_input=0, fan1_fault=0, fan1_alarm=1, fan2_input=0, fan2_fault=1,
                 in0_input=1290, in0_label="CPU Core", in0_enable=0, in1_input=816, in1_enable=1,
                 temp2_input=68000, temp2_max_alarm=1, temp2_fault=0, temp3_input=5000, temp3_fault="?",
                 power1_input=9830000, power1_average=9800000, power1_enable=0, power1_cap=35000000,
                 energy2_input=1200, energy2_enable=0)
        self.assertEqual({r["label"]: (r["value"], r["status"]) for g in self.read() for r in g["sensors"]}, {
            "temp1": (None, "fault"), "fan1": (0, ""), "fan2": (None, "fault"), "CPU Core": (None, "disabled"),
            "in1": (0.816, ""), "temp2": (68, ""), "temp3": (None, "unavailable"),
            "power1": (None, "disabled"), "power1 limit": (35, ""), "energy2 power": (None, "disabled")})

    def test_legacy_bridge_families_without_pci_database(self):
        for vendor, code, device, title in [
            ("1022", "060000", "1100", "AMD K8 HyperTransport"),
            ("1022", "060000", "1101", "AMD K8 Address Map"),
            ("1022", "060000", "1102", "AMD K8 DRAM Controller"),
            ("1022", "060000", "1103", "AMD K8 Miscellaneous Control"),
            ("8086", "060000", "1a30", "Intel 845 (Brookdale) host bridge"),
            ("8086", "060000", "2560", "Intel 845G/GL/GE/PE MCH"),
            ("8086", "060000", "2570", "Intel 865G/PE/P MCH"),
            ("8086", "060000", "2578", "Intel 875P/E7210 MCH"),
            ("8086", "060100", "2440", "Intel 82801BA LPC"),
            ("8086", "060100", "2480", "Intel 82801CA LPC"),
            ("8086", "060100", "24c0", "Intel ICH4/ICH4-L LPC"),
            ("8086", "060100", "24cc", "Intel ICH4-M LPC"),
            ("8086", "060100", "24d0", "Intel ICH5/ICH5R LPC"),
            ("8086", "060100", "24dc", "Intel ICH5 LPC"),
            ("8086", "0c0500", "2443", "Intel 82801BA/BAM SMBus"),
            ("8086", "0c0500", "2483", "Intel 82801CA/CAM SMBus"),
            ("8086", "0c0500", "24c3", "Intel ICH4/ICH4-L/ICH4-M SMBus"),
            ("8086", "0c0500", "24d3", "Intel ICH5/ICH5R SMBus"),
        ]:
            with self.subTest(device=device):
                self.put("bus/pci/devices/0000:00:00.0", vendor="0x" + vendor, device="0x" + device,
                         **{"class": "0x" + code})
                group, = self.read()
                self.assertEqual(group["label"], f"{title} [{vendor}:{device}]")
                self.assertEqual(group["id"], "board:identity")
                self.assertIsNone(group["sensors"][0]["value"])


if __name__ == "__main__":
    unittest.main()
