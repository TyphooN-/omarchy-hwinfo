"""Exercise the public snapshot with private, unprivileged Linux fixtures."""
import tempfile
import unittest
from pathlib import Path

from collector import Collector


class Inventory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sys = Path(tmp.name) / "sys"

    def put(self, path, **files):
        path = self.sys / path
        path.mkdir(parents=True, exist_ok=True)
        for name, value in files.items():
            (path / name).write_text(str(value))
        return path

    def snapshot(self):
        return Collector(self.sys).snapshot()

    def test_kfd_topology_requires_a_unique_matching_gpu(self):
        slot = "bus/pci/devices/0001:07:00.0"
        self.put(slot, vendor="0x1002", device="0x73bf", mem_info_vram_vendor="Samsung",
                 vbios_build="2024-06-01", **{"class": "0x030000"})
        props = ("location_id 1792\ndomain 1\nvendor_id 4098\ndevice_id 29631\nsimd_count 160\n"
                 "simd_per_cu 2\ngfx_target_version 100300\nwave_front_size 32\nunique_id 55555555\n")
        node = "class/kfd/kfd/topology/nodes/4"
        self.put(node, properties=props)
        self.put(node + "/mem_banks/0", properties="heap_type 0\nwidth 32\n")
        self.put(node + "/mem_banks/1", properties="heap_type 1\nwidth 256\nmem_clk_max 1000\n")
        inventory = self.snapshot()["hardware"]
        self.assertIn(["VRAM vendor", "Samsung"], inventory[0]["fields"])
        self.assertEqual(inventory[1], {"kind": "gpu", "title": "AMD compute 0001:07:00.0", "fields": [
            ["GFX target version", "100300"], ["Compute units", "80"], ["SIMDs per CU", "2"],
            ["Wavefront size", "32"], ["VRAM bus width", "256 bits"], ["Memory clock maximum", "1000 MHz"]]})
        self.assertNotIn("55555555", str(inventory))
        for bad in (props.replace("domain 1", "domain 0"), props.replace("29631", "29630"), props + "domain 1\n"):
            self.put(node, properties=bad)
            self.assertEqual(len(self.snapshot()["hardware"]), 1)
        self.put(node, properties=props)
        self.put(slot + "/power", runtime_status="suspended")
        self.assertEqual(len(self.snapshot()["hardware"]), 1)
        self.put(slot + "/power", runtime_status="active")
        self.put("class/kfd/kfd/topology/nodes/7", properties=props)
        self.assertEqual(len(self.snapshot()["hardware"]), 1)

    def test_empty_hardware_is_omitted(self):
        self.assertNotIn("hardware", self.snapshot())

    def test_edac_preserves_sparse_ids_rank_scope_and_zero(self):
        base = "devices/system/edac/mc/mc3"
        self.put(base, ce_count=7, ue_count=0, seconds_since_reset=96)
        self.put(base + "/dimm5", dimm_label="Channel A", dimm_ce_count=3, dimm_ue_count=0)
        self.put(base + "/rank9", dimm_label="aa:bb:cc:dd:ee:ff", dimm_ue_count=1)
        self.put(base + "/dimm6", dimm_label="label only", dimm_ce_count="-1")
        self.put(base + "x", ce_count=11)
        self.assertEqual(self.snapshot()["hardware"], [{
            "kind": "memory", "title": "EDAC memory errors mc3", "fields": [
                ["Corrected", "7"], ["Uncorrected", "0"], ["Time since reset", "96 s"],
                ["DIMM 5", "Channel A"], ["DIMM 5 corrected", "3"], ["DIMM 5 uncorrected", "0"],
                ["Rank 9 uncorrected", "1"]]}])

    def test_edac_keeps_the_last_slot_on_large_controllers(self):
        base = "devices/system/edac/mc/mc0"
        self.put(base, ce_count=0, ue_count=1, seconds_since_reset=4)
        for i in range(8):
            self.put(base + f"/dimm{i}", dimm_ce_count=0, dimm_ue_count=int(i == 7), dimm_label=f"Slot {i}")
        data = self.snapshot()
        self.assertFalse(data["truncated"])
        self.assertEqual(data["hardware"][1]["fields"][-1], ["DIMM 7 uncorrected", "1"])

    def test_aer_uses_message_totals_not_error_bits_and_separates_root_ports(self):
        pci = "bus/pci/devices/"
        self.put(pci + "0001:04:1f.2", aer_dev_correctable="Receiver Error 4\nBad TLP 3\nTOTAL_ERR_COR 5\n",
                 aer_dev_nonfatal="TOTAL_ERR_NONFATAL 0", aer_dev_fatal="TOTAL_ERR_FATAL 1",
                 aer_rootport_total_err_cor=8, aer_rootport_total_err_nonfatal=2)
        self.put(pci + "0000:00:20.0", aer_dev_fatal="TOTAL_ERR_FATAL 7")
        self.put(pci + "0000:04:01.0", aer_dev_correctable="TOTAL_ERR_COR 0", aer_rootport_total_err_cor=0)
        self.assertEqual(self.snapshot()["hardware"], [{
            "kind": "pci", "title": "PCIe AER errors 0001:04:1f.2", "fields": [
                ["Correctable", "5"], ["Fatal", "1"], ["Root port correctable", "8"],
                ["Root port non-fatal", "2"]]}])

    def test_unusable_health_counters_are_not_guesses(self):
        base = "devices/system/edac/mc/mc0"
        mc = self.put(base, seconds_since_reset=9, ue_count="18446744073709551616")
        (mc / "ce_count").symlink_to(mc / "seconds_since_reset")
        pci = "bus/pci/devices/0000:00:01.0"
        self.put(pci, aer_dev_correctable="Bad TLP 1\nTOTAL_ERR_COR 1\nTOTAL_ERR_COR 2",
                 aer_dev_nonfatal="TOTAL_ERR_FATAL 6", aer_dev_fatal="Bad DLLP 3\nTOTAL_ERR_FATAL 2 trailing",
                 aer_rootport_total_err_cor="-4")
        self.put(pci + "/power", runtime_status="active")
        self.assertNotIn("hardware", self.snapshot())
        self.put(pci, aer_dev_fatal="TOTAL_ERR_FATAL 8")
        self.put(pci + "/power", runtime_status="suspended")
        self.assertNotIn("hardware", self.snapshot())

    def test_throttling_reports_peaks_not_broadcast_sums(self):
        cpu = "devices/system/cpu/"
        for i in (2, 10):
            self.put(cpu + f"cpu{i}/thermal_throttle", package_throttle_count=5,
                     core_throttle_count=i, core_throttle_total_time_ms=9, package_throttle_max_time_ms=0,
                     core_power_limit_count=-2, package_power_limit_count=4)
        self.put(cpu + "cpu0extra/thermal_throttle", core_throttle_count=999)
        self.assertEqual(self.snapshot()["hardware"], [{
            "kind": "cpu", "title": "CPU throttle history (max per counter)", "fields": [
                ["Core thermal events", "10 (CPU 10)"], ["Core thermal time", "9 ms (CPU 2)"],
                ["Package thermal events", "5 (CPU 2)"], ["Package longest event", "0 ms (CPU 2)"],
                ["Package power limit events", "4 (CPU 2)"]]}])

    def test_cpu_capabilities_and_distinct_policy_limits(self):
        self.put("../proc", **{"cpuinfo": "processor : 0\nflags : vmx hypervisor\naddress sizes : 46 bits physical, 48 bits virtual\n\nprocessor : 1\nflags : svm\n"})
        self.put("devices/system/cpu/intel_pstate", **{"no_turbo": "0"})
        self.put("devices/system/cpu/cpufreq/policy10", **{"base_frequency": "3200500",
                 "cpuinfo_min_freq": "800000", "cpuinfo_max_freq": "4800000", "scaling_max_freq": "3600000",
                 "scaling_min_freq": "-1", "scaling_driver": "intel_pstate", "scaling_governor": "powersave",
                 "energy_performance_preference": "balance_power"})
        self.put("devices/system/cpu/cpufreq/policy2", **{"base_frequency": "3200500",
                 "cpuinfo_min_freq": "800000", "cpuinfo_max_freq": "4800000", "scaling_max_freq": "3600000",
                 "scaling_min_freq": "-1", "scaling_driver": "intel_pstate", "scaling_governor": "powersave",
                 "energy_performance_preference": "balance_power"})
        self.put("devices/system/cpu/cpufreq/policy3", **{"base_frequency": "1800000",
                 "cpuinfo_max_freq": "9999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999",
                 "scaling_governor": "!invalid"})
        snapshot = self.snapshot()
        self.assertEqual(snapshot.get("hardware"), [
            {"kind": "cpu", "title": "CPU capabilities and control", "fields": [
                ["Virtualization flags", "VT-x, Hypervisor"],
                ["Address sizes", "46 bits physical, 48 bits virtual"],
                ["Intel Turbo", "Enabled"]]},
            {"kind": "cpu", "title": "CPU frequency policy", "fields": [
                ["Policies", "2, 10"], ["Driver", "intel_pstate"], ["Governor", "powersave"],
                ["Energy preference", "balance_power"], ["Base frequency", "3200.5 MHz"],
                ["Hardware minimum", "800 MHz"], ["Hardware maximum", "4800 MHz"],
                ["Policy maximum", "3600 MHz"]]},
            {"kind": "cpu", "title": "CPU frequency policy", "fields": [
                ["Policies", "3"], ["Base frequency", "1800 MHz"]]},
        ])
        self.assertFalse(snapshot["truncated"])

    def test_headless_gpu_links_clocks_and_sleep(self):
        self.put("bus/pci/devices/0001:02:00.0", **{"class": "0x030200", "vendor": "0x1002", "device": "0x73bf",
                 "revision": "0xc1", "subsystem_vendor": "0x1234", "subsystem_device": "0xabcd",
                 "current_link_speed": "8.0 GT/s PCIe", "current_link_width": "8",
                 "max_link_speed": "16.0 GT/s PCIe", "max_link_width": "16", "mem_info_vram_total": "8589934592",
                 "mem_info_gtt_total": "2147483648", "vbios_version": "V7",
                 "pp_dpm_sclk": "0: 500Mhz\n1: 2200Mhz *\n2: -10Mhz", "pp_dpm_mclk": "0: 1000MHz *",
                 "unique_id": "PRIVATE"})
        self.put("bus/pci/devices/0001:02:00.0/power", **{"runtime_status": "active"})
        self.put("bus/pci/drivers/amdgpu/module", **{"version": "1.2"})
        device = self.sys / "bus/pci/devices/0001:02:00.0"
        (device / "driver").symlink_to(self.sys / "bus/pci/drivers/amdgpu")
        snapshot = self.snapshot()
        self.assertEqual(snapshot.get("hardware"), [
            {"kind": "gpu", "title": "AMD GPU 0001:02:00.0", "fields": [
                ["PCI ID", "1002:73bf"], ["Subsystem ID", "1234:abcd"], ["Revision", "0xc1"],
                ["PCI class", "0x030200"], ["Driver", "amdgpu"], ["Driver version", "1.2"],
                ["Runtime power", "active"], ["PCIe current", "8.0 GT/s x8"],
                ["PCIe maximum", "16.0 GT/s x16"], ["VRAM", "8 GiB"], ["GTT", "2 GiB"],
                ["VBIOS", "V7"], ["Core clock states", "500, 2200 MHz"],
                ["Memory clock states", "1000 MHz"]]},
        ])
        self.assertFalse(snapshot["truncated"])
        self.put("bus/pci/devices/0001:02:00.0/power", runtime_status="suspended")
        self.assertEqual(self.snapshot()["hardware"][0]["fields"], snapshot["hardware"][0]["fields"][:6] + [
            ["Runtime power", "suspended"]])

    def test_display_validates_edid_and_ignores_serial(self):
        self.put("class/drm/card0-DP-1", **{"status": "connected", "enabled": "enabled",
                 "modes": "1920x1080\n1920x1080\ninvalid\n800x600\n"})
        self.put("class/drm/card0-DP-2", **{"status": "disconnected"})
        edid = bytearray(128)
        edid[:16] = bytes.fromhex("00 ff ff ff ff ff ff 00 10 ac 34 12 01 02 03 04")
        edid[18:23] = bytes([1, 4, 0, 52, 29])
        edid[57:65] = b"\xfc\0Panel\n"
        edid[75:85] = b"\xff\0PRIVATE\n"
        edid[127] = -sum(edid) % 256
        file = self.sys / "class/drm/card0-DP-1/edid"
        file.write_bytes(edid)
        snapshot = self.snapshot()
        self.assertEqual(snapshot.get("hardware"), [
            {"kind": "display", "title": "Display card0-DP-1", "fields": [
                ["Status", "connected"], ["Enabled", "enabled"], ["EDID", "1.4"],
                ["Manufacturer", "DEL"], ["Product code", "0x1234"], ["Model", "Panel"],
                ["Size", "52 x 29 cm"], ["Modes", "1920x1080, 800x600"]]},
        ])
        self.assertFalse(snapshot["truncated"])
        edid[127] ^= 1
        file.write_bytes(edid)
        self.assertEqual(len(self.snapshot()["hardware"][0]["fields"]), 3)

    def test_whole_disks_and_controllers(self):
        self.put("class/block/nvme0n1", **{"size": "2097152", "removable": "0"})
        self.put("class/block/nvme0n1/queue", **{"logical_block_size": "4096", "physical_block_size": "4096",
                 "rotational": "0"})
        self.put("class/nvme/nvme0", **{"model": "Fast SSD", "firmware_rev": "F1", "serial": "PRIVATE",
                 "transport": "pcie"})
        self.put("class/block/nvme0n1p1", **{"size": "42", "partition": "1"})
        self.put("class/block/sda", **{"size": "9223372036854775808"})
        self.put("class/block/sda/queue", **{"physical_block_size": "513"})
        self.put("bus/pci/devices/0000:01:00.0", **{"class": "0x010802", "vendor": "0x144d", "device": "0xa808"})
        snapshot = self.snapshot()
        self.assertEqual(snapshot.get("hardware"), [
            {"kind": "storage", "title": "Disk nvme0n1", "fields": [
                ["Model", "Fast SSD"], ["Firmware", "F1"], ["Transport", "pcie"],
                ["Capacity", "1 GiB"], ["Logical sector", "4096 B"],
                ["Physical sector", "4096 B"], ["Rotational", "No"], ["Removable", "No"]]},
            {"kind": "storage", "title": "NVMe controller 0000:01:00.0", "fields": [
                ["PCI ID", "144d:a808"], ["PCI class", "0x010802"]]},
        ])
        self.assertFalse(snapshot["truncated"])

    def test_peripherals_without_private_identifiers(self):
        self.put("class/net/enx112233aabbcc", **{"type": "1", "mtu": "1500", "operstate": "up", "speed": "1000",
                 "duplex": "full", "address": "PRIVATE"})
        self.put("class/net/enx112233aabbcc/device", **{})
        self.put("class/net/lo", **{"type": "772", "mtu": "65536"})
        self.put("class/sound/card1", **{"id": "PCH"})
        self.put("class/sound/hwC1D0", **{"vendor_name": "Realtek", "chip_name": "ALC1220"})
        self.put("bus/usb/devices/1-3", **{"idVendor": "1234", "idProduct": "beef", "manufacturer": "Acme",
                 "product": "Keyboard", "speed": "12", "serial": "PRIVATE"})
        self.put("bus/usb/devices/1-3:1.0", **{"idVendor": "1234", "idProduct": "beef"})
        self.put("class/power_supply/BAT0", **{"type": "Battery", "manufacturer": "Acme",
                 "model_name": "AA:BB:CC:DD:EE:FF", "technology": "Li-ion", "energy_full_design": "60000000",
                 "energy_full": "55000000", "cycle_count": "0", "serial_number": "PRIVATE"})
        self.put("bus/pci/devices/0000:02:00.3", **{"class": "0x0c0330", "vendor": "0x8086", "device": "0x1234"})
        snapshot = self.snapshot()
        self.assertEqual(snapshot.get("hardware"), [
            {"kind": "network", "title": "Network adapter 1", "fields": [
                ["Type", "Ethernet"], ["Link state", "up"], ["Speed", "1000 Mb/s"],
                ["Duplex", "full"], ["MTU", "1500"]]},
            {"kind": "audio", "title": "Sound card 1", "fields": [
                ["Card", "PCH"], ["Codec 0", "Realtek ALC1220"]]},
            {"kind": "usb", "title": "USB 1-3", "fields": [
                ["USB ID", "1234:beef"], ["Manufacturer", "Acme"], ["Product", "Keyboard"],
                ["Speed", "12 Mb/s"]]},
            {"kind": "battery", "title": "Battery 1", "fields": [
                ["Manufacturer", "Acme"], ["Technology", "Li-ion"], ["Design energy", "60 Wh"],
                ["Full energy", "55 Wh"], ["Cycle count", "0"]]},
            {"kind": "pci", "title": "USB controller 0000:02:00.3", "fields": [
                ["PCI ID", "8086:1234"], ["PCI class", "0x0c0330"]]},
        ])
        self.assertFalse(snapshot["truncated"])

    def test_refuse_external_attributes_and_devices(self):
        self.put("class/dmi/id", **{"product_name": "Local"})
        self.put("../outside", **{"model": "PRIVATE", "idVendor": "1234", "idProduct": "5678"})
        self.put("bus/usb/devices", **{})
        self.put("class/block/sda/device", **{"model": ""})
        other = self.sys.parent / "outside"
        (self.sys / "bus/usb/devices/2-1").symlink_to(other)
        (self.sys / "class/dmi/id/bios_version").symlink_to(other / "model")
        (self.sys / "class/block/sda/device/model").write_text("x" * 4097)
        snapshot = self.snapshot()
        self.assertEqual(snapshot.get("hardware"), [
            {"kind": "system", "title": "System and chassis", "fields": [
                ["Product", "Local"]]},
        ])
        self.assertFalse(snapshot["truncated"])

    def test_section_field_and_label_budgets_are_visible(self):
        for n in range(1, 66):
            self.put(f"bus/usb/devices/1-{n}", idVendor="0123", idProduct="5678")
        short = self.snapshot()
        self.assertTrue(short["truncated"])
        self.assertEqual(len(short["hardware"]), 64)
        for n in range(1, 66):
            self.put(f"bus/usb/devices/1-{n}", manufacturer="vendor", product="device", speed=480, version="2.00",
                     bcdDevice="0214", bDeviceClass="09", bNumInterfaces=2, bMaxPower="500mA")
        full = self.snapshot()
        self.assertTrue(full["truncated"])
        self.assertEqual(sum(len(s["fields"]) for s in full["hardware"]), 512)
        self.assertTrue(all(1 <= len(s["fields"]) <= 24 for s in full["hardware"]))
        self.sys = self.sys.parent / "another/sys"
        self.put("class/dmi/id", product_name="z" * 121)
        long = self.snapshot()
        self.assertTrue(long["truncated"])
        self.assertEqual(long["hardware"][0]["fields"][0][1], "z" * 120)

    def test_unsupported_class_pm_is_not_a_sleeping_parent(self):
        from unittest.mock import patch
        import collector

        dev = self.put("devices/0000:01:00.0", vendor="0x8086", device="0x1234", **{"class": "0x030000"})
        power = self.put("devices/0000:01:00.0/power", runtime_status="active")
        card = self.put("class/drm/card2", gt_RP0_freq_mhz=1300)
        (card / "device").symlink_to(dev)
        self.put("class/drm/card2/power", runtime_status="unsupported")
        self.put("class/drm/card2-HDMI-A-1", status="connected", modes="1280x720")
        self.put("class/block/sdb/power", runtime_status="unsupported")
        self.put("class/block/sdb/device", model="Disk B", rev="12")
        with patch.object(collector, "_hw_bytes", wraps=collector._hw_bytes) as reads:
            active = self.snapshot()["hardware"]
            self.assertEqual(len(active), 3)
            self.assertEqual(active[0]["fields"][3], ["GT maximum", "1300 MHz"])
            self.assertEqual(active[1]["fields"][1], ["Modes", "1280x720"])
            self.assertEqual(active[2]["fields"][0], ["Model", "Disk B"])
            probes = {"modes", "edid", "gt_RP0_freq_mhz", "current_link_width", "pp_dpm_sclk", "vbios_version"}
            self.assertTrue(probes <= {call.args[1].name for call in reads.call_args_list})
            reads.reset_mock()
            (power / "runtime_status").write_text("suspending")
            sleeping = self.snapshot()["hardware"]
            self.assertEqual(len(sleeping), 2)
            self.assertEqual(len(sleeping[0]["fields"]), 3)
            self.assertEqual(sleeping[1]["kind"], "storage")
            self.assertTrue(probes.isdisjoint(call.args[1].name for call in reads.call_args_list))

    def test_sanitize_before_clipping_and_limit_each_section(self):
        self.put("class/dmi/id", product_name="Bo\u00adx", product_version="x" * 115 + "aa:bb:cc:dd:ee:ff")
        self.put("class/sound/card0", id="Main")
        for i in range(25):
            self.put(f"class/sound/hwC0D{i}", chip_name="Codec")
        snapshot = self.snapshot()
        self.assertEqual(snapshot["hardware"][0]["fields"], [["Product", "Box"]])
        self.assertEqual(len(snapshot["hardware"][1]["fields"]), 24)
        self.assertTrue(snapshot["truncated"])

    def test_wrap_long_descriptions_without_losing_data(self):
        model = "A" * 120
        self.put("class/dmi/id", board_name="X870 " + model)
        snapshot = self.snapshot()
        self.assertFalse(snapshot["truncated"])
        self.assertEqual(snapshot["hardware"][0]["fields"], [["Board", "X870"], ["Board (2)", model]])

    def test_snapshot_does_not_expose_mutable_inventory_cache(self):
        self.put("class/dmi/id", product_name="Desktop")
        collector = Collector(self.sys)
        first = collector.snapshot()["hardware"]
        first[0]["fields"][0][1] = "changed"
        self.assertEqual(collector.snapshot()["hardware"][0]["fields"], [["Product", "Desktop"]])

    def test_cached_optional_hardware_wire(self):
        dmi = self.put("class/dmi/id", sys_vendor=" Acme  Corp\n", product_name="Desk\u202etop", board_name="B1",
                       bios_version="2.1", chassis_type=9, product_uuid="PRIVATE", board_serial="PRIVATE",
                       chassis_asset_tag="PRIVATE")
        collector = Collector(self.sys)
        expected = [
            {"kind": "system", "title": "System and chassis", "fields": [
                ["Manufacturer", "Acme Corp"], ["Product", "Desktop"], ["Chassis type", "Laptop"]]},
            {"kind": "board", "title": "Motherboard and firmware", "fields": [
                ["Board", "B1"], ["BIOS version", "2.1"]]},
        ]
        self.assertEqual(collector.snapshot().get("hardware"), expected)
        (dmi / "board_name").write_text("changed")
        self.assertEqual(collector.snapshot().get("hardware"), expected)
        self.assertNotEqual(self.snapshot().get("hardware"), expected)
