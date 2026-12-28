"""Read-only Linux hardware sensors. Emits a versioned JSON snapshot or NDJSON stream."""

import argparse
import binascii
import hashlib
import itertools
import json
import math
import os
import re
import selectors
import stat
import struct
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

VERSION = 1
INTERVAL = 1.5
MAX_GROUPS = 80
MAX_SENSORS = 512
MAX_MODULES = 64
UDEVADM = Path("/usr/bin/udevadm")
MAX_QUERY_BYTES = 65536
NVIDIA_SMI = Path("/usr/bin/nvidia-smi")
NVIDIA_FIELDS = ("pci.bus_id", "name", "power.draw", "power.limit", "temperature.gpu", "utilization.gpu",
                 "utilization.memory", "clocks.current.graphics", "clocks.current.memory", "fan.speed",
                 "memory.used", "memory.total")
NVIDIA_POWER_FIELDS = ("pci.bus_id", "power.draw.instant", "power.draw.average")
MATROX_G200 = {"0x0530": "G200EV", "0x0532": "G200eW", "0x0533": "G200EH",
               "0x0534": "G200eR2", "0x0536": "G200eW3", "0x0538": "G200eH3"}
PCI = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", re.ASCII)
I2C_DEVICE = re.compile(r"[0-9]{1,6}-[0-9a-f]{4}")
HWMON = re.compile(r"(in|curr|power|temp|fan|freq|humidity)(\d{1,3})_(input|average|cap)")
VID = re.compile(r"cpu\d{1,3}_vid")
# Linux powercap zone directory IDs are hexadecimal; the package label is decimal.
ZONE = re.compile(r"[A-Za-z0-9_-]+(?::[0-9a-f]{1,8}){1,6}")
RAPL_ZONE = re.compile(r"(intel-rapl(?:-mmio|-tpmi)?|amd-rapl):[0-9a-f]{1,8}")
PACKAGE_ZONE = re.compile(r"package-([0-9]{1,6})(?:-die-([0-9]{1,6}))?")
UNCORE_DOMAIN = re.compile(r"package_([0-9]{2,4})_die_([0-9]{2,4})")
RAPL_CACHE = Path("/run/omarchy-hwinfo/power.json")
RAPL_CACHE_LIMIT = 16_384
CONSTRAINT = re.compile(r"(constraint_[0-9]{1,2})_power_limit_uw")
KINDS = {
    "power": ("power", 1_000_000), "in": ("voltage", 1_000), "curr": ("current", 1_000),
    "temp": ("temperature", 1_000), "fan": ("fan", 1), "freq": ("clock", 1_000_000),
    "humidity": ("percent", 1_000),
}
ORDER = {key: i for i, key in enumerate(("power", "voltage", "current", "vid", "limit",
                                          "temperature", "cpu_clock", "fan", "clock", "percent", "availability"))}
GROUP_ORDER = {key: i for i, key in enumerate(("system", "cpu_power", "cpu", "memory", "gpu", "board", "supply", "storage", "other"))}
CPU_DRIVERS = {"coretemp", "k8temp", "k10temp", "zenpower", "zenpower3", "amd_energy", "fam15h_power",
               "sbrmi", "sbtsi", "sbtsi_temp", "amd_hsmp", "via_cputemp", "intel_peci", "peci_cputemp",
               "peci_cpu", "power_meter_cpu"}
BOARD_PREFIXES = ("nct", "it86", "it87", "it88", "it89", "w83", "wpc", "f718", "f753", "sch56", "sch31",
                  "smsc", "dme17", "asus", "gigabyte", "asrock", "msi", "biostar", "evga", "supermicro",
                  "dell_smm", "dell_ddv", "dell_wmi", "thinkpad", "thinkstation", "lenovo", "ideapad",
                  "hp_wmi", "hp_smm", "hp_omen", "omen", "apple_smc", "applesmc", "macsmc", "framework",
                  "cros_ec", "acer_wmi", "fujitsu", "fsc", "scylla", "intel_pch", "pch_", "ipmisensor",
                  "ipmi_", "via686", "sis5595", "abit")
CPU_THERMAL = re.compile(r"(?:x86_pkg_temp|cpu[0-9]*_(?:(?:big|little)_)?therm(?:al)?[0-9]*|cpu_temp[0-9]*|cpuss_[0-9]+_therm|soc_therm(?:al)?[0-9]*|bigcore_thermal|littlecore_thermal)")
BOARD_THERMAL = re.compile(r"(?:acpitz|pch_[a-z0-9_]+|board_thermal|motherboard|motherboard_thermal|system_thermal)")
CPU_LABEL = re.compile(r"(?:cpu[0-9]*(?:[ _-]+(?:core|vcore|soc|package|vccsa|vccio|sa|vddcr|die|temp|temperature|power|voltage|current))?|vcore|vddcr[ _-]cpu)(?:[ _-]+(?:voltage|current|power|temp|temperature))?", re.ASCII | re.IGNORECASE)
GPU_DRIVERS = {"amdgpu", "radeon", "nouveau", "i915", "xe", "nvidia", "nvidia_gpu", "panfrost", "panthor",
               "mali", "lima", "msm_gpu", "adreno", "v3d", "vc4", "asahi", "gpu_thermal"}
GPU_VENDORS = {"0x10de": "NVIDIA", "0x1002": "AMD", "0x8086": "Intel", "0x1a03": "ASPEED",
               "0x102b": "Matrox", "0x15ad": "VMware", "0x1af4": "Virtio", "0x1234": "QEMU"}
DIMM_TEMP_DRIVERS = {"jc42", "spd5118"}
DRAM_LABEL = re.compile(r"(?:dram|dimm(?:s|[0-9]{1,3})?|ddr[2-5]?)(?=$|[\s_:/-])", re.ASCII | re.IGNORECASE)
# These NCT6779/679x channels are fixed chip pins with driver-side scaling.
# Other pins may have motherboard-specific routing and resistor dividers.
# https://codebrowser.dev/linux/linux/drivers/hwmon/nct6775-core.c.html
NCT_FIXED = {"in2": "AVSB (analog supply)", "in3": "3VCC (chip supply)",
             "in7": "3VSB (standby supply)", "in8": "VBAT (RTC battery)"}
NCT_KNOWN = {"nct6779", "nct6791", "nct6792", "nct6793", "nct6795", "nct6796", "nct6797", "nct6798", "nct6799"}
MS7883_BOARD = ("MSI", "X99A GODLIKE GAMING (MS-7883)", "1.0")
# HWiNFO label, Linux mV per ADC code, multiplier on Linux mV.
# Replay-derived estimates, not proof of physical routing or calibration.
# See docs/ms-7883-voltage-profile.md.
MS7883_VOLTAGES = {
    "in0": ("VCCIN", 8, 2), "in1": ("+5V", 8, 5), "in2": ("+3.3V (AVCC)", 16, 1),
    "in3": ("+3.3V (3VCC)", 16, 1), "in4": ("+12V", 8, 12), "in5": ("CPU SA", 8, 1),
    "in6": ("CPU VCCIO", 8, 1), "in7": ("3VSB", 16, 1), "in8": ("VBAT", 16, 1),
    "in9": ("VTT", 8, 1), "in10": ("Vcore", 8, 1), "in11": ("Ring", 8, 1),
    "in12": ("DRAM CH_C/D", 8, 2), "in13": ("DRAM CH_A/B", 8, 2), "in14": ("VIN7", 8, 1),
}
MS7883_CPU_INPUTS = {"in0_input", "in5_input", "in6_input", "in10_input", "in11_input"}
MS7883_DRAM_INPUTS = {"in12_input", "in13_input"}
AMD_LABELS = {"in0": "GPU core voltage (VDDGFX)", "in1": "Northbridge voltage (VDDNB)",
              "temp1": "GPU edge temperature", "temp2": "GPU hotspot temperature",
              "temp3": "GPU memory temperature", "freq1": "Graphics clock", "freq2": "Memory clock",
              "power1": "GPU power (PPT)", "fan1": "GPU fan"}
NAVI21 = {"0x73a1", "0x73a3", "0x73ab", "0x73af", "0x73bf"}


def clean(value, limit=120):
    """Bound labels and remove control characters, including bidi overrides."""
    return " ".join("".join(c for c in value if unicodedata.category(c)[0] != "C").split())[:limit]


def read_text(path, limit=1024):
    try:
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
        if len(data) <= limit:
            return data.decode("utf-8", errors="replace").strip()
    except OSError:
        pass
    return ""


def read_int(path):
    try:
        with path.open("rb") as handle:
            raw = handle.read(65)
    except PermissionError:
        return None, "denied"
    except OSError:
        return None, "unavailable"
    if len(raw) > 64 or not re.fullmatch(rb"[+-]?\d{1,20}", raw.strip()):
        return None, "unavailable"
    return int(raw), ""


def boot_ms():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME) // 1_000_000


def service_record(path, now_ms, fields, max_age_ms=8_000):
    """Read one bounded, fresh record from the service-owned runtime directory."""
    def unique_keys(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate service record key")
        return obj

    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        parent = os.open(path.parent, flags | os.O_DIRECTORY)
        try:
            directory = os.fstat(parent)
            if directory.st_mode & 0o022:
                return None
            with os.fdopen(os.open(path.name, flags | os.O_NONBLOCK, dir_fd=parent), "rb") as handle:
                info = os.fstat(handle.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != directory.st_uid
                        or info.st_mode & 0o022 or info.st_size > RAPL_CACHE_LIMIT):
                    return None
                data = handle.read(RAPL_CACHE_LIMIT + 1)
        finally:
            os.close(parent)
        if len(data) > RAPL_CACHE_LIMIT:
            return None
        record = json.loads(data.decode("ascii"), object_pairs_hook=unique_keys)
    except (OSError, ValueError, RecursionError):
        return None
    if (not isinstance(record, dict) or set(record) != {"version", "sampled_ms", *fields}
            or type(record["version"]) is not int or record["version"] != 1):
        return None
    stamp = record["sampled_ms"]
    return record if type(stamp) is int and stamp >= 0 and 0 <= now_ms - stamp <= max_age_ms else None


def whole(value, low, high):
    """JSON booleans and fractions are not counts."""
    return type(value) is int and low <= value <= high


def valid_rapl(zone, name, domains):
    if not isinstance(zone, str) or not isinstance(name, str):
        return False
    if domains:
        zone, _, child = zone.rpartition(":")
        name, _, kind = name.rpartition("/")
        if not re.fullmatch(r"[0-9a-f]{1,8}", child) or kind not in ("core", "dram"):
            return False
    return bool(RAPL_ZONE.fullmatch(zone) and PACKAGE_ZONE.fullmatch(name))


def rapl_identity(root, zone, name):
    # A domain number is local to its parent, which need not have the same
    # index as the physical socket. Verify the canonical path and both names.
    domain = name in ("core", "dram")
    parent = zone.parent if domain else zone
    match = RAPL_ZONE.fullmatch(parent.name)
    if not match or parent.parent != root / "devices/virtual/powercap" / match[1]:
        return None
    if domain:
        if not zone.name.startswith(parent.name + ":"):
            return None
        name = read_text(parent / "name") + "/" + name
    return name if valid_rapl(zone.name, name, domain) else None


def rapl_snapshot(path, now_ms, *, domains=False):
    record = service_record(path, now_ms, ["zones"])
    zones = record["zones"] if record else None
    if not isinstance(zones, list) or len(zones) > 32:
        return {}
    result = {}
    for item in zones:
        if not isinstance(item, dict) or set(item) != {"zone", "name", "watts"}:
            return {}
        zone, name, watts = item["zone"], item["name"], item["watts"]
        if (not valid_rapl(zone, name, domains) or zone in result
                or type(watts) not in (int, float) or not 0 <= watts <= 10_000
                or not (watts * 10.0).is_integer()):
            return {}
        result[zone] = (name, watts, record["sampled_ms"])
    return result


def clock_snapshot(path, now_ms):
    """The TSC rate in kHz, the uncore ratio of each die times 100 MHz, and the sample time."""
    record = service_record(path, now_ms, ["tsc_khz", "uncore"])
    if record is None:
        return None
    tsc, uncore = record["tsc_khz"], record["uncore"]
    if not (tsc is None or whole(tsc, 100_000, 10_000_000)) or not isinstance(uncore, list) or len(uncore) > 32:
        return None
    ratios = {}
    for item in uncore:
        if not isinstance(item, dict) or set(item) != {"package", "die", "khz"}:
            return None
        die, khz = (item["package"], item["die"]), item["khz"]
        if (not all(whole(n, 0, 9999) for n in die) or die in ratios
                or not whole(khz, 100_000, 12_700_000) or khz % 100_000):
            return None
        ratios[die] = khz
    return tsc, ratios, record["sampled_ms"]


# From Sandy Bridge to Broadwell the TSC runs at the nominal multiplier of the base clock,
# so its rate shows the real base clock. Later models have a separate crystal for the TSC.
TSC_FOLLOWS_BASE = {42, 45, 58, 60, 61, 62, 63, 69, 70, 71, 79, 86}


def base_ratio(cpuinfo):
    if cpuinfo.get("vendor_id") != "GenuineIntel" or cpuinfo.get("cpu family") != "6":
        return None
    match = re.search(r"@ ([0-9])\.([0-9])0GHz$", cpuinfo.get("model name", ""))
    model = cpuinfo.get("model", "")
    if not match or not model.isdecimal() or int(model) not in TSC_FOLLOWS_BASE:
        return None
    return int(match[1] + match[2]) or None


def entries(path):
    try:
        return sorted(itertools.islice(path.iterdir(), 2048), key=lambda p: p.name)
    except OSError:
        return []


def resolved_under(path, root):
    try:
        resolved = path.resolve(strict=True)
        return resolved if resolved.is_relative_to(root) else None
    except (OSError, RuntimeError):
        return None


def pci_slot(path):
    return next((part for part in reversed(path.parts) if PCI.fullmatch(part)), "")


def natural(value):
    return [int(token) if i % 2 else token for i, token in enumerate(re.split(r"([0-9]+)", value))]


# systemd's dmi_memory_id publishes only system-memory devices. Read its
# existing properties, not the root-only DMI table or the udev event command.
MEMORY_PROPERTY = re.compile(r"MEMORY_DEVICE_([0-9]{1,4})_(PRESENT|LOCATOR|BANK_LOCATOR|SIZE|TYPE|FORM_FACTOR|"
                             r"RANK|SPEED_MTS|CONFIGURED_SPEED_MTS|CONFIGURED_VOLTAGE|MANUFACTURER|PART_NUMBER)")
SPD_ADDRESS = re.compile(r"[0-9]{1,6}-005[0-7]")
JEP106 = {(0, 44): "Micron", (0, 45): "SK hynix", (0, 78): "Samsung", (1, 24): "Kingston",
          (2, 30): "Corsair", (4, 77): "G.Skill", (4, 111): "Team Group", (5, 2): "Patriot Memory",
          (5, 27): "Crucial"}
MISSING_MEMORY_LABELS = {"", "unknown", "undefined", "not specified", "not provided", "not available", "none",
                         "n/a", "to be filled by o.e.m."}
DDR4_RATES = (1333, 1600, 1866, 2133, 2400, 2666, 2933, 3200)
DDR5_RATES = range(3200, 12801, 400)
XMP_RATES = sorted({*DDR4_RATES, *range(1600, 7201, 100)})


def udev_memory_properties(executable):
    return bounded_query(executable, "info", "--query=property", "--path=/sys/class/dmi/id")


def nvidia_query(fields=NVIDIA_FIELDS):
    return bounded_query(NVIDIA_SMI, "--query-gpu=" + ",".join(fields), "--format=csv,noheader,nounits")


def bounded_query(executable, *args):
    if executable is None:
        return ""
    deadline = time.monotonic() + 2
    try:
        with subprocess.Popen([executable, *args], cwd="/",
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env={"PATH": "/usr/bin", "LC_ALL": "C"}) as child:
            try:
                pipe = child.stdout
                assert pipe is not None
                with selectors.DefaultSelector() as reader:
                    reader.register(pipe, selectors.EVENT_READ)
                    data = bytearray()
                    while len(data) <= MAX_QUERY_BYTES:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0 or not reader.select(remaining):
                            return ""
                        chunk = os.read(pipe.fileno(), MAX_QUERY_BYTES + 1 - len(data))
                        if not chunk:
                            if child.wait(timeout=max(0, deadline - time.monotonic())) == 0:
                                return data.decode("utf-8", errors="replace")
                            return ""
                        data.extend(chunk)
            finally:
                if child.poll() is None:
                    child.kill()
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return ""


def memory_label(value):
    label = clean(value)
    return "" if label.casefold() in MISSING_MEMORY_LABELS else label


def memory_number(value, maximum):
    number = int(value) if re.fullmatch(r"[0-9]{1,16}", value) else 0
    return number if 0 < number <= maximum else None


def memory_voltage(value):
    # Some firmware publishes placeholder values (e.g. 3 mV).
    if re.fullmatch(r"[0-9]\.[0-9]{1,3}|[0-9]", value):
        whole, _, fraction = value.partition(".")
        mv = int(whole) * 1000 + int(fraction.ljust(3, "0"))
        if 500 <= mv <= 3600:
            return mv
    return None


def jedec_vendor(bank, code):
    # Both bytes use odd parity; the first is the continuation count.
    if bin(bank).count("1") % 2 and bin(code).count("1") % 2:
        return JEP106.get((bank & 0x7f, code & 0x7f), "")
    return ""


def firmware_memory(properties):
    fields = {}
    available = False
    for line in properties.splitlines():
        key, sep, value = line.partition("=")
        if not sep:
            continue
        if key == "MEMORY_ARRAY_NUM_DEVICES" and memory_number(value, 65535):
            available = True
        match = MEMORY_PROPERTY.fullmatch(key)
        if match:
            available = True
            fields.setdefault(int(match[1]), {})[match[2]] = value
    modules = []
    for index, row in sorted(fields.items()):
        size = memory_number(row.get("SIZE", ""), 0x7fffffff << 20)
        if row.get("PRESENT") == "0" or size is None or size < 1 << 20:
            continue
        slot = memory_label(row.get("LOCATOR", "")) or str(index + 1)
        part = memory_label(row.get("PART_NUMBER", ""))
        maker = memory_label(row.get("MANUFACTURER", ""))
        if re.fullmatch(r"[0-9A-Fa-f]{4}", maker):
            maker = jedec_vendor(*bytes.fromhex(maker))
        source = "firmware" if maker else ""
        # Recognize the public Trident Z RGB/Neo DDR4 part format. Do not
        # present a part-number match as a firmware vendor or an SPD profile.
        if not maker and re.fullmatch(r"F4-[0-9]{4}C[0-9]{2}-[0-9]{1,3}GTZ(?:R|NC)", part):
            maker, source = "G.Skill", "part_number"
        modules.append({"slot": slot, "bank": memory_label(row.get("BANK_LOCATOR", "")), "part": part,
                        "type": memory_label(row.get("TYPE", "")), "form": memory_label(row.get("FORM_FACTOR", "")),
                        "sizeMiB": size // (1 << 20), "ranks": memory_number(row.get("RANK", ""), 15),
                        "maxMts": memory_number(row.get("SPEED_MTS", ""), 65534),
                        "configuredMts": memory_number(row.get("CONFIGURED_SPEED_MTS", ""), 65534),
                        "configuredMv": memory_voltage(row.get("CONFIGURED_VOLTAGE", "")),
                        "manufacturer": maker, "manufacturerSource": source})
        if len(modules) >= MAX_MODULES:
            break
    return available, modules


def spd_timings(kind, number, tck, times, mv, allowed_cas=None, nominal=()):
    # Rates are 2 / tCK; snap only nominal rates within one SPD fine tick.
    if not 125 <= tck <= 2500 or not all(0 < x <= 200000 for x in times):
        return None
    standard = next((r for r in nominal if abs(2_000_000 - r * tck) <= r), None)
    rate = standard or round(2_000_000 / tck)
    # At a nominal speed, use its period rather than flooring a quantized
    # tCK (e.g. 833 ps for DDR4-2400). Allow one fine tick in the timing.
    cycles = [max(1, math.ceil((ps - 1) * standard / 2_000_000 if standard else ps / tck)) for ps in times]
    if allowed_cas is not None:
        cycles[0] = next((cl for cl in allowed_cas if cl >= cycles[0]), 0)
    if not all(0 < n <= 2048 for n in cycles) or not 500 <= mv <= 3600:
        return None
    return {"kind": kind, "number": number, "rate": rate, "cycles": cycles, "mv": mv}


def ddr4_spd(data):
    def mtb_ftb(coarse, fine):
        return data[coarse] * 125 + int.from_bytes(data[fine:fine + 1], "little", signed=True)

    def tras(high, low):
        return ((data[high] & 15) * 256 + data[low]) * 125

    if data[17] != 0:  # Only the defined 125 ps / 1 ps JEDEC timebases.
        return []
    profiles = []
    if data[384:386] == b"\x0c\x4a" and data[387] == 0x20:
        for number, offset in enumerate((393, 440), 1):
            if data[386] & (1 << (number - 1)):
                encoded = data[offset]
                mv = (encoded >> 7) * 1000 + (encoded & 0x7f) * 10
                row = spd_timings("xmp", number, mtb_ftb(offset + 3, offset + 38),
                                  [mtb_ftb(offset + 8, offset + 37), mtb_ftb(offset + 9, offset + 36),
                                   mtb_ftb(offset + 10, offset + 35), tras(offset + 11, offset + 12)], mv,
                                  nominal=XMP_RATES)
                if row:
                    profiles.append(row)
    tck = mtb_ftb(18, 125)
    mask = int.from_bytes(data[20:24], "little")
    start = 23 if mask & (1 << 31) else 7
    supported = [start + bit for bit in range(30) if mask & (1 << bit)]
    row = spd_timings("jedec", 0, tck, [mtb_ftb(24, 123), mtb_ftb(25, 122), mtb_ftb(26, 121), tras(27, 28)],
                      1200, supported, DDR4_RATES)
    if row:
        profiles.append(row)
    return profiles


def ddr5_spd(data):
    mask = int.from_bytes(data[24:29], "little")
    supported = [20 + 2 * bit for bit in range(40) if mask & (1 << bit)]
    row = spd_timings("jedec", 0, struct.unpack_from("<H", data, 20)[0],
                      struct.unpack_from("<4H", data, 30), 1100, supported, DDR5_RATES)
    return [row] if row else []


def read_spd(path, size):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb", buffering=0) as handle:
            st = os.fstat(handle.fileno())
            if stat.S_ISREG(st.st_mode) and st.st_size == size:
                return handle.read(size) or b""
    except OSError:
        pass
    return b""


def spd_memory(sysfs):
    results, unreadable = [], 0
    physical, seen = sysfs / "devices", set()
    deadline = time.monotonic() + 2
    for driver, size, memory_type, signature, crc_len, maker, part, part_len, decode in (
        ("ee1004", 512, "DDR4", 0x0c, 126, 320, 329, 20, ddr4_spd),
        ("spd5118", 1024, "DDR5", 0x12, 510, 512, 521, 30, ddr5_spd),
    ):
        for alias in entries(sysfs / "bus/i2c/drivers" / driver):
            if not SPD_ADDRESS.fullmatch(alias.name) or alias.name in seen:
                continue
            device = resolved_under(alias, physical)
            if device is None or device.name != alias.name or read_text(device / "name", 32) != driver:
                continue
            if len(seen) >= MAX_MODULES:
                return results, unreadable
            seen.add(alias.name)
            if time.monotonic() >= deadline:
                unreadable += 1
                continue
            data = read_spd(device / "eeprom", size)
            if (len(data) != size or data[2] != signature or data[1] >> 4 != 1
                    or binascii.crc_hqx(data[:crc_len], 0) != int.from_bytes(data[crc_len:crc_len + 2], "little")):
                unreadable += 1
                continue
            name = data[part:part + part_len].rstrip(b" \x00\xff")
            results.append({"address": alias.name, "type": memory_type,
                            "manufacturer": jedec_vendor(*data[maker:maker + 2]),
                            "part": memory_label(name.decode("ascii")) if name.isascii() else "",
                            "profiles": decode(data)})
    return results, unreadable


# Active timings of the DDR4 controller in a Xeon E5 v4: register, lowest and highest bit. The
# layout is in volume 2 of Intel's datasheet for the Xeon E5 v2, and the registers from 0x298 on
# came with DDR4. On the MS-7883 all of these agree with the values and names in the BIOS.
TIMING_REGISTERS = (0x200, 0x204, 0x208, 0x20c, 0x214, 0x218, 0x220, 0x22c, 0x23c, 0x298, 0x2a0)
TIMING_FIELDS = {
    "CL": (0x200, 9, 13), "tRCD": (0x200, 0, 4), "tRP": (0x200, 27, 31), "tRAS": (0x200, 19, 24),
    "CR": (0x204, 30, 31), "tCWL": (0x200, 14, 18), "tRFC": (0x214, 15, 24), "tREFI": (0x214, 0, 14),
    "tWR": (0x204, 24, 28), "tRTP": (0x204, 4, 7), "tWTR": (0x204, 12, 15), "tWTR_L": (0x2a0, 8, 15),
    "tRRD": (0x204, 0, 2), "tRRD_L": (0x2a0, 0, 7), "tFAW": (0x204, 16, 21),
    "tCCD_L": (0x2a0, 16, 23), "tCCD_WR_L": (0x2a0, 24, 31),
    "tRDRDDR": (0x208, 0, 2), "tRDRDDD": (0x208, 3, 5), "tWRWRDR": (0x208, 6, 8), "tWRWRDD": (0x208, 9, 11),
    "tWRRDDR": (0x208, 18, 20), "tRDWRSR": (0x298, 10, 14), "tRDWRDR": (0x298, 0, 4), "tRDWRDD": (0x298, 5, 9),
    "tCKE": (0x204, 8, 11), "tXP": (0x20c, 5, 7), "tXPDLL": (0x20c, 0, 4), "tPRPDEN": (0x204, 22, 23),
    "tMOD": (0x218, 27, 31), "tMRD": (0x23c, 0, 3), "tZQoper": (0x218, 16, 25), "tZQCS": (0x220, 8, 15),
    "tXSDLL": (0x218, 0, 11),
}
# Two PCI functions of each channel, with the controller and the channel number. The first one
# holds the timings, and the second one describes the modules.
TIMING_DEVICES = {"6fb0": (0, 0), "6fb1": (0, 1), "6fb4": (0, 2), "6fb5": (0, 3),
                  "6fd0": (1, 0), "6fd1": (1, 1), "6fd4": (1, 2), "6fd5": (1, 3)}
MODULE_DEVICES = {"6faa": (0, 0), "6fab": (0, 1), "6fac": (0, 2), "6fad": (0, 3),
                  "6f6a": (1, 0), "6f6b": (1, 1), "6f6c": (1, 2), "6f6d": (1, 3)}
# CL, and tWR with tRTP, as DDR4 encodes them in mode register 0.
MODE_CL = (9, 10, 11, 12, 13, 14, 15, 16, 18, 20, 22, 24, 23, 17, 19, 21)
MODE_WRITE = ((10, 5), (12, 6), (14, 7), (16, 8), (18, 9), (20, 10), (24, 12), (22, 11))
# What DDR4 asks for at least, in clocks and in nanoseconds. tRCD, tRP and tRAS are missing,
# because modules are sold for faster values than the standard has.
DDR4_MINIMUM = {"tCKE": (3, 5), "tWR": (10, 15), "tRTP": (4, 7.5), "tWTR": (2, 2.5), "tWTR_L": (4, 7.5),
                "tMOD": (24, 15), "tMRD": (8, 0), "tZQCS": (128, 0)}
# These depend on the speed grade: tCCD_L, and then tRRD, tRRD_L and tFAW in nanoseconds for chips
# with 4, 8 and 16 data lines. Servers often have the first kind, and home computers the second.
DDR4_GRADES = {
    1600: (6.25, (5, 6, 20), (5, 6, 25), (6, 7.5, 35)),
    1866: (5.355, (4.2, 5.3, 17), (4.2, 5.3, 23), (5.3, 6.4, 30)),
    2133: (5.355, (3.7, 5.3, 15), (3.7, 5.3, 21), (5.3, 6.4, 30)),
    2400: (5, (3.3, 4.9, 13), (3.3, 4.9, 21), (5.3, 6.4, 30)),
    2666: (5, (3, 4.9, 12), (3, 4.9, 21), (5.3, 6.4, 30)),
    2933: (5, (2.7, 4.9, 10.875), (2.7, 4.9, 21), (5.3, 6.4, 30)),
    3200: (5, (2.5, 4.9, 10), (2.5, 4.9, 21), (5.3, 6.4, 30)),
}
FAW_CLOCKS = (16, 20, 28)


def channel_timings(registers):
    """Decode one channel, or return None if the registers contradict this layout."""
    words = dict(zip(TIMING_REGISTERS, registers))

    def field(register, low, high):
        return words[register] >> low & (1 << high - low + 1) - 1

    timings = {name: field(*place) for name, place in TIMING_FIELDS.items()}
    # The controller keeps a copy of what it wrote to the memory chips, so CL is there twice.
    if (timings["CL"] != MODE_CL[field(0x22c, 4, 6) << 1 | field(0x22c, 2, 2)]
            or timings["tREFI"] < 1000 or timings["tRFC"] < 100):
        return None
    # Command rate 1 is stored as 0, and these two count from 4.
    timings.update(CR=max(1, timings["CR"]), tCCD_L=timings["tCCD_L"] + 4, tCCD_WR_L=timings["tCCD_WR_L"] + 4)
    return timings, dict(zip(("tWR", "tRTP"), MODE_WRITE[field(0x22c, 9, 11)]))


def chip_width(modules):
    """Data lines of the widest chips on a channel, because those need the longest pauses."""
    # Bit 14 marks a used slot, and bits 8 and 9 hold the width, as in the kernel's sb_edac driver.
    codes = [word >> 8 & 3 for word in modules if word >> 14 & 1]
    # The narrow chips have the lowest minimums, so an unknown width gives no false alarm.
    return 4 << max(codes) if codes and max(codes) < 3 else 4


def below_minimum(timings, rate, width):
    """Timings that are faster than the DDR4 grade allows at this transfer rate, with what they need."""
    grade = max((n for n in DDR4_GRADES if n <= rate + 8), default=1600)
    column = (4, 8, 16).index(width)
    ccd_l, rrd, rrd_l, faw = DDR4_GRADES[grade][0], *DDR4_GRADES[grade][1 + column]
    minimum = {**DDR4_MINIMUM, "tRRD": (4, rrd), "tRRD_L": (4, rrd_l), "tCCD_L": (5, ccd_l),
               "tCCD_WR_L": (5, ccd_l), "tFAW": (FAW_CLOCKS[column], faw)}
    below = {}
    for name, clocks in timings.items():
        if name in minimum:
            least, ns = minimum[name]
            need = max(least, int(ns * rate / 2000 + 0.974))  # The rounding rule of the standard.
            if name == "tWR":
                need += need % 2
            if clocks < need:
                below[name] = need
    return grade, below


def channel_registers(rows, devices, count):
    """Registers by bus, controller and channel. None if any part of the list is malformed."""
    if not isinstance(rows, list) or len(rows) > 64:
        return None
    result = {}
    for item in rows:
        if not isinstance(item, dict) or set(item) != {"bus", "device", "registers"}:
            return None
        bus, device, registers = item["bus"], item["device"], item["registers"]
        place = devices.get(device) if isinstance(device, str) else None
        if (place is None or not whole(bus, 0, 255) or (bus, *place) in result or not isinstance(registers, list)
                or len(registers) != count or not all(whole(n, 0, 0xffffffff) for n in registers)):
            return None
        result[(bus, *place)] = registers
    return result


def memory_snapshot(path, now_ms):
    # The service reads these once a minute.
    record = service_record(path, now_ms, ["channels", "modules", "scrambling"], 150_000)
    if record is None:
        return None
    channels = channel_registers(record["channels"], TIMING_DEVICES, len(TIMING_REGISTERS))
    modules = channel_registers(record["modules"], MODULE_DEVICES, 3)
    scrambling = record["scrambling"]
    if (channels is None or modules is None or not isinstance(scrambling, list) or len(scrambling) > 64
            or not all(whole(bits, 0, 7) for bits in scrambling)):
        return None
    return channels, modules, scrambling


def controller_memory(sysfs, path, now_ms, modules):
    """Active timings from the memory controller, grouped by channels with equal values."""
    result = {"status": "unsupported", "undecoded": 0, "sets": [], "grade": None, "scrambling": None}
    if not any(read_text(p / "device").removeprefix("0x") in TIMING_DEVICES and read_text(p / "vendor") == "0x8086"
               for p in entries(sysfs / "bus/pci/devices")):
        return result
    record = memory_snapshot(path, now_ms) if path else None
    if record is None:
        return {**result, "status": "sampler_unavailable"}
    channels, slots, scrambling = record
    rates = [m["configuredMts"] for m in modules if m["type"] == "DDR4" and m["configuredMts"]]
    rate = max(rates) if rates and len(rates) == len(modules) else None
    buses = {bus for bus, _, _ in channels}
    sets = []
    for place, registers in sorted(channels.items()):
        decoded = channel_timings(registers)
        if decoded is None:
            result["undecoded"] += 1
            continue
        below = {}
        if rate:
            result["grade"], below = below_minimum(decoded[0], rate, chip_width(slots.get(place, [])))
        # Large dies have two controllers with two channels each: A and B, then C and D.
        bus, controller, number = place
        each = 4 if any(b == bus and n > 1 for b, _, n in channels) else 2
        name = "ABCDEFGH"[each * controller + number]
        label = f"{bus:02x} {name}" if len(buses) > 1 else name
        found = {"timings": decoded[0], "chips": decoded[1], "below": below}
        match = next((s for s in sets if all(s[key] == value for key, value in found.items())), None)
        if match:
            match["channels"].append(label)
        else:
            sets.append({"channels": [label], **found})
    # Three bits are set in every channel when the BIOS turns scrambling on, and clear otherwise.
    states = set(scrambling)
    return {**result, "status": "" if sets else "undecoded", "sets": sets,
            "scrambling": states == {7} if states in ({7}, {0}) else None}


def memory_inventory(sysfs, udevadm, controller=None):
    firmware, modules = firmware_memory(udev_memory_properties(udevadm))
    spd, unreadable = spd_memory(sysfs.resolve())
    return {"version": VERSION, "memory": {"firmware": firmware, "modules": modules, "spd": spd,
                                           "spdUnreadable": unreadable,
                                           "controller": controller_memory(sysfs, controller, boot_ms(), modules)}}


def cpu_numbers(value):
    cpus, remaining = set(), 4096
    for span in re.split(r"\s*,\s*|\s+", value):
        match = re.fullmatch(r"([0-9]{1,6})(?:-([0-9]{1,6}))?", span)
        if not match:
            return []
        first, last = int(match[1]), int(match[2] or match[1])
        if not 0 < last - first + 1 <= remaining:
            return []
        remaining -= last - first + 1
        cpus.update(range(first, last + 1))
    return sorted(cpus)


def sample(sensor_id, label, kind, value, method, source, status=""):
    if value is not None and (not math.isfinite(value) or abs(value) > 1e9):
        value, status = None, "unavailable"
    return {"id": sensor_id, "label": clean(label), "kind": kind, "value": value, "method": method,
            "source": clean(source, 72), "status": (status or "unavailable") if value is None else ""}


def make_group(group_id, kind, label, detail):
    return {"id": group_id, "kind": kind, "label": clean(label), "detail": clean(detail), "sensors": []}


def amdgpu_names(path):
    names = {}
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in itertools.islice(handle, 4096):
                match = re.fullmatch(r"([0-9a-fA-F]{4}),\s*([0-9a-fA-F]{2}),\s*(.+)", line.rstrip())
                if match:
                    names[("0x" + match[1].lower(), "0x" + match[2].lower())] = clean(match[3])
    except OSError:
        return {}
    return names


def navi21_vid(device, has_gfx_voltage):
    if read_text(device / "device") not in NAVI21:
        return
    # Linux gpu_metrics_v1_3 on little-endian kernels. Do not guess offsets
    # for other sizes/revisions; the regular hwmon data still works.
    try:
        with (device / "gpu_metrics").open("rb") as handle:
            data = handle.read(121)
    except OSError:
        return
    if len(data) != 120 or struct.unpack_from("<HBB", data) != (120, 1, 3):
        return
    soc, gfx, mem = struct.unpack_from("<HHH", data, 104)
    for rail, raw in (("GFX", gfx), ("SoC", soc), ("memory", mem)):
        if 0 < raw <= 5000 and (rail != "GFX" or not has_gfx_voltage):
            sid = "voltage_" + ("mem" if rail == "memory" else rail.lower())
            yield sample(f"gpu_metrics/{sid}", f"GPU {rail} VID", "vid", raw / 1000,
                         "firmware", f"amdgpu/gpu_metrics v1.3/{sid}")


def pmbus_estimates(rows, chip):
    # Match the kernel's PAGE-level vin/iin and voutY/ioutY labels, not the
    # unrelated hwmon channel indices or a phase current (ioutY.Z).
    # https://docs.kernel.org/hwmon/pmbus.html
    direct = {label for label, row in rows if row["kind"] == "power"}
    if any(not re.fullmatch(r"p(in|out)([0-9]+(\.[0-9]+)?)?", label) for label in direct):
        return  # Unidentified direct wattage might already describe this rail.
    candidates = {}
    for label, row in rows:
        if row["value"] is not None and row["id"].endswith("_input"):
            candidates.setdefault((row["kind"], label), []).append(row)
    for kind, name in candidates:
        if kind != "voltage":
            continue
        if name == "vin":
            amps, watts, title = "iin", "pin", "Input power"
            if any(label.startswith("pin") for label in direct):
                continue
        elif re.fullmatch(r"vout[0-9]+", name):
            page = name[4:]
            amps, watts, title = f"iout{page}", f"pout{page}", f"Output rail {page} power"
        else:
            continue
        volts = candidates[(kind, name)]
        current = candidates.get(("current", amps), [])
        if watts not in direct and len(volts) == len(current) == 1 and volts[0]["value"] > 0:
            yield sample(f"pmbus:{watts}", title, "power", volts[0]["value"] * current[0]["value"],
                         "estimated", f"{chip}/{name} × {amps}")


def board_name(dmi, identity):
    # Cosmetic fallback only; the exact raw DMI tuple still gates calibration.
    def usable(label):
        return "" if label.casefold() in {"default string", "system product name", "base board product name",
                                           "system manufacturer", "base board manufacturer"} else memory_label(label)
    vendor = usable(identity[0]) or usable(read_text(dmi / "sys_vendor"))
    product = usable(identity[1]) or usable(read_text(dmi / "product_name"))
    return clean(f"{vendor} {product}")


def reported_clocks(path):
    """On VMs without CPUFreq, Linux can report MHz for logical CPUs, not physical cores."""
    if path is None:
        return
    seen = set()
    cpu = None
    for line in read_text(path, 4 << 20).splitlines():
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if key == "processor" or not line.strip():
            cpu = value if re.fullmatch(r"[0-9]{1,6}", value) else None
        elif (key == "cpu MHz" and cpu is not None and cpu not in seen
              and re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,9})?", value) and 0 < float(value) <= 100000):
            seen.add(cpu)
            yield sample(f"cpuinfo:{cpu}", f"CPU {cpu} reported frequency", "cpu_clock",
                         float(value), "reading", "/proc/cpuinfo · cpu MHz")


def display_class(code):
    return bool(re.fullmatch(r"0x03[0-9a-f]{4}", code.lower()))


def sleeping_gpu(device):
    return read_text(device / "power/runtime_status") in ("suspended", "suspending")


def nvidia_cards(data, columns=NVIDIA_FIELDS):
    """NVML enumeration order is not stable. Join only unambiguous PCI addresses."""
    cards = {}
    for line in data.splitlines():
        fields = [s.strip() for s in line.split(",")]
        slot = fields[0].lower()
        if len(slot) == 16 and slot.startswith("0000"):
            slot = slot[4:]
        if len(fields) != len(columns) or not PCI.fullmatch(slot) or int(slot[8:10], 16) > 31:
            continue
        cards[slot] = None if slot in cards else dict(zip(columns, fields))
    return {slot: card for slot, card in cards.items() if card}


def vram_row(used, total, source):
    if used is not None and total is not None and 0 <= used <= total and total > 0:
        return sample("gpu/vram", "VRAM used", "percent", 100.0 * used / total, "reading", source)
    return None


def nvidia_value(raw, lo, hi):
    if re.fullmatch(r"-?[0-9]{1,12}(?:\.[0-9]{1,9})?", raw):
        number = float(raw)
        if lo <= number <= hi:
            return number
    return None


def extra_nvidia_draw(collector, missing):
    # Older drivers reject the entire query for an unknown field. Keep it
    # separate and back off if the driver has no additional measurements.
    if not missing or not collector.nvidia_power_query or time.monotonic() < collector.next_power_probe:
        return
    cards = nvidia_cards(collector.nvidia_power_query() or "", NVIDIA_POWER_FIELDS)
    found = False
    for slot, row in missing.items():
        if slot in cards:
            for field in NVIDIA_POWER_FIELDS[1:]:
                watts = nvidia_value(cards[slot][field], 0, 10000)
                if watts is not None:
                    row.update(value=watts, status="", source="nvidia-smi/" + field,
                               method="driver_avg" if field.endswith(".average") else "reading")
                    found = True
                    break
    if not found:
        collector.next_power_probe = time.monotonic() + 60


def nvidia_rows(card, known):
    def value(field, lo, hi):
        return nvidia_value(card[field], lo, hi)

    for field, label, kind, low, high, aliases in (
        ("power.draw", "GPU power", "power", 0, 10000, ("power1_input", "power1_average", "energy1_input")),
        ("power.limit", "GPU power limit", "limit", 0, 10000, ("power1_cap",)),
        ("temperature.gpu", "GPU temperature", "temperature", -100, 200, ("temp1_input",)),
        ("utilization.gpu", "GPU utilization", "percent", 0, 100, ()),
        ("utilization.memory", "Memory controller load", "percent", 0, 100, ()),
        ("clocks.current.graphics", "Graphics clock", "clock", 1, 100000, ("freq1_input",)),
        ("clocks.current.memory", "Memory clock", "clock", 1, 100000, ("freq2_input",)),
        ("fan.speed", "GPU fan speed", "percent", 0, 100, ()),
    ):
        if known.isdisjoint(aliases):
            reading = value(field, low, high)
            # Retain a missing draw: the sum of only the responding cards is not the total.
            if reading is not None or field == "power.draw":
                yield sample("nvidia/" + field, label, kind, reading, "limit" if kind == "limit" else "reading",
                             "nvidia-smi/" + field)
    usage = vram_row(value("memory.used", 0, 1e9), value("memory.total", 1, 1e9),
                     "nvidia-smi/memory.used / memory.total")
    if usage:
        yield usage


def amd_rows(device):
    for key, title in (("gpu_busy_percent", "GPU utilization"), ("mem_busy_percent", "Memory controller load")):
        percent, _ = read_int(device / key)
        if percent is not None and 0 <= percent <= 100:
            yield sample(key, title, "percent", percent, "reading", "amdgpu/" + key)
    usage = vram_row(read_int(device / "mem_info_vram_used")[0], read_int(device / "mem_info_vram_total")[0],
                     "amdgpu/mem_info_vram_used / mem_info_vram_total")
    if usage:
        yield usage


def intel_rows(device, card):
    # Actual MHz only. cur_freq and rps_cur_freq_mhz are requests, not measurements.
    clocks = []
    for tile in entries(device):
        if re.fullmatch(r"tile[0-9]+", tile.name):
            for gt in entries(tile):
                if re.fullmatch(r"gt[0-9]+", gt.name):
                    clocks.append((f"{tile.name}/{gt.name}", gt / "freq0/act_freq", device))
    if card:
        for gt in entries(card / "gt"):
            if re.fullmatch(r"gt[0-9]+", gt.name):
                clocks.append((gt.name, gt / "rps_act_freq_mhz", card))
    found = False
    for key, path, base in clocks:
        mhz, _ = read_int(path)
        if mhz is not None and 0 < mhz <= 100000:
            label = "Graphics clock" + (f" ({key})" if len(clocks) > 1 else "")
            yield sample("drm/" + key, label, "clock", mhz, "reading", "drm/" + str(path.relative_to(base)))
            found = True
    if not found and card:
        mhz, _ = read_int(card / "gt_act_freq_mhz")
        if mhz is not None and 0 < mhz <= 100000:
            yield sample("drm/gt", "Graphics clock", "clock", mhz, "reading", "drm/gt_act_freq_mhz")


def platform_graphics(root, hardware):
    # Non-PCI ARM SoCs often expose devfreq rather than a DRM or hwmon clock.
    seen = set()
    for path in entries(root / "class/devfreq"):
        if not resolved_under(path, root):
            continue
        dev = resolved_under(path / "device", root)
        if not dev or dev in seen or pci_slot(dev):
            continue
        driver = resolved_under(dev / "driver", root)
        chip = driver.name if driver else dev.name
        if not any(re.search(r"(?:^|[._-])(?:gpu|mali|panfrost|panthor|adreno|v3d|lima|asahi|kgsl(?:_3d0)?)(?:[0-9]*$)", s.lower()) for s in (chip, dev.name, path.name)):
            continue
        seen.add(dev)
        key = "gpu:platform:" + str(dev.relative_to(root))
        group = next((g for g in hardware if g["id"] == key or (g["kind"] == "gpu" and
                      g["id"].startswith("hwmon:") and g["id"].endswith(":" + str(dev.relative_to(root))))), None)
        if group is None:
            group = make_group(key, "gpu", "GPU · " + chip, path.name)
            hardware.append(group)
        if any(r["kind"] == "clock" and r["value"] is not None for r in group["sensors"]):
            continue
        hz, status = (None, "sleeping") if sleeping_gpu(dev) else read_int(path / "cur_freq")
        mhz = hz / 1e6 if hz is not None and 0 < hz <= 100_000_000_000 else None
        group["sensors"].append(sample("devfreq/cur_freq", "Reported GPU clock", "clock", mhz,
                                       "reading", f"devfreq/{path.name}/cur_freq", status))


def graphics(collector, hardware):
    """PCI covers headless cards too. DRM supplies optional driver files, not identity."""
    root, query = collector.sysfs, collector.nvidia_query
    platform_graphics(root, hardware)
    cards, devices, blocked = {}, {}, set()
    for card in entries(root / "class/drm"):
        if re.fullmatch(r"card[0-9]+", card.name) and resolved_under(card, root):
            device = resolved_under(card / "device", root)
            if device and PCI.fullmatch(device.name):
                devices[device.name] = device
                cards[device.name] = card
    for path in entries(root / "bus/pci/devices"):
        if not PCI.fullmatch(path.name):
            continue
        device = resolved_under(path, root)
        if not device:
            continue
        code = read_text(device / "class")
        if display_class(code):
            devices[path.name] = device
        elif path.name not in cards and code:
            blocked.add(path.name)
    vendors = {slot: read_text(dev / "vendor").lower() for slot, dev in devices.items()}
    sleeping = {slot for slot, dev in devices.items() if sleeping_gpu(dev)}
    # One global query can wake a runtime-suspended notebook dGPU. Skip it in that case.
    smi, missing = {}, {}
    possible = (root != Path("/sys") or "0x10de" in vendors.values() or Path("/dev/nvidiactl").exists()
                or Path("/proc/driver/nvidia/gpus").exists())
    if query and possible and not any(vendors[s] == "0x10de" for s in sleeping):
        smi = nvidia_cards(query() or "")
    for slot in sorted((devices.keys() | smi.keys()) - blocked):
        device = devices.get(slot)
        vendor = vendors.get(slot) or ("0x10de" if slot in smi else "")
        card = smi.get(slot) if vendor == "0x10de" else None
        key = "gpu:" + slot
        aliases = [g for g in hardware if g["id"].partition(":hwmon")[0] == key]
        known = {r["id"] for g in aliases for r in g["sensors"] if r["value"] is not None and
                 (r["kind"] != "power" or r["value"] >= 0)}
        model = GPU_VENDORS.get(vendor, "PCI") + " GPU"
        if device:
            code = read_text(device / "device").lower()
            if vendor == "0x102b" and code in MATROX_G200:
                model = "Matrox " + MATROX_G200[code]
            elif re.fullmatch(r"0x[0-9a-f]{4}", code):
                model += " " + code
        if aliases:
            group = aliases[0]
            if vendor in GPU_VENDORS and group["label"] == group["detail"].split(" · ")[0]:
                group["label"] = model
        else:
            driver = resolved_under(device / "driver", root) if device else None
            detail = driver.name if driver else ("nvidia-smi" if card else "PCI")
            group = make_group(key, "gpu", model, f"{detail} · {slot}")
            hardware.append(group)
        rows = group["sensors"]
        if slot not in sleeping:
            if card:
                name = clean(card["name"])
                if name and name != "N/A":
                    group["label"] = clean(name if "nvidia" in name.lower() else "NVIDIA " + name)
                for row in nvidia_rows(card, known):
                    rows.append(row)
                    if row["kind"] == "power" and row["value"] is None:
                        missing[slot] = row
            elif (vendor == "0x10de" and smi and
                  known.isdisjoint(("power1_input", "power1_average", "energy1_input"))):
                rows.append(sample("nvidia/power.draw", "GPU power", "power", None, "reading", "nvidia-smi/power.draw"))
            elif vendor == "0x1002":
                rows.extend(amd_rows(device))
            elif vendor == "0x8086" and "freq1_input" not in known:
                rows.extend(intel_rows(device, cards.get(slot)))
        if not rows:
            status = "sleeping" if slot in sleeping else "unavailable"
            rows.append(sample("gpu/telemetry", "GPU telemetry", "availability", None, "reading", "PCI " + slot, status))
    extra_nvidia_draw(collector, missing)


def add_power_totals(power, hardware):
    """Select one primary channel per device before merging CPU groups."""
    gpus, packages, platform = {}, {}, {}

    def choose(target, key, group, row):
        # A readable alias beats a missing one. Prefer direct input, then MSR over MMIO.
        value = row["value"]
        rank = (value is None or value < 0, row["method"] != "reading",
                group["id"].startswith("powercap:intel-rapl-"), group["id"])
        if key not in target or rank < target[key][0]:
            target[key] = (rank, group, row)

    for group in hardware:
        if group["kind"] != "gpu":
            continue
        for row in group["sensors"]:
            if row["id"] in ("power1_input", "power1_average", "energy1_input", "nvidia/power.draw"):
                choose(gpus, group["id"].partition(":hwmon")[0], group, row)
    for group in power:
        zone = group["id"].removeprefix("powercap:")
        if not RAPL_ZONE.fullmatch(zone):
            continue
        for row in group["sensors"]:
            if row["kind"] != "power" or row["id"].partition("/")[0] != zone:
                continue  # Nested core, DRAM and integrated GPU counters overlap package power.
            if re.fullmatch(r"CPU package [0-9]+", group["label"]):
                choose(packages, group["label"], group, row)
            elif group["kind"] == "system":
                choose(platform, "psys", group, row)

    def total(devices):
        watts = 0.0
        for key in sorted(devices):
            rank, _, row = devices[key]
            if rank[0]:
                return None, row["status"] or "unavailable"
            watts += row["value"]
        return watts, ""

    if gpus:
        gpu, status = total(gpus)
        owner = gpus[min(gpus)][1]
        owner["sensors"].append(sample("total/gpu", "Total GPU Power Draw", "power", gpu,
                                       "sum", f"GPU × {len(gpus)}", status))
    if platform and not platform["psys"][0][0]:
        # PSys is a platform measurement, never another term in the component sum.
        row = platform["psys"][2]
        row.update(label="Total System Power Draw", source="Platform (PSys) · " + row["source"])
    elif gpus and packages and not any(
            g["kind"] == "system" and any(r["kind"] == "power" and r["value"] is not None and r["value"] >= 0
                                          for r in g["sensors"]) for g in hardware):
        cpu, cpu_status = total(packages)
        estimate = None if cpu is None or gpu is None else cpu + gpu
        system = make_group("system:power", "system", "System", "CPU + GPU")
        system["sensors"].append(sample("total/system", "Total System Power Draw", "power", estimate,
                                        "package_gpu", f"CPU × {len(packages)} + GPU × {len(gpus)}",
                                        cpu_status or status))
        power.append(system)


class Collector:
    def __init__(self, sysfs=Path("/sys"), clock=time.monotonic):
        self.sysfs = Path(sysfs).resolve()
        self.clock = clock
        self.boot_ms = boot_ms
        self.rapl_cache = RAPL_CACHE if self.sysfs == Path("/sys") else None
        self.energy = {}
        self.hwmon_energy = {}
        self.cpuinfo = None
        self.cpu = ""
        self.base_ratio = None
        self.amd_names = {}
        self.nvidia_query = None
        self.nvidia_power_query = None
        self.next_power_probe = 0
        if self.sysfs == Path("/sys"):
            if NVIDIA_SMI.is_file():
                self.nvidia_query = nvidia_query
                self.nvidia_power_query = lambda: nvidia_query(NVIDIA_POWER_FIELDS)
            self.amd_names = amdgpu_names(Path("/usr/share/libdrm/amdgpu.ids"))
            fields = {}
            self.cpuinfo = Path("/proc/cpuinfo")
            try:
                with self.cpuinfo.open(encoding="utf-8", errors="replace") as handle:
                    for line in itertools.islice(handle, 128):
                        key, _, value = line.partition(":")
                        fields.setdefault(key.strip(), clean(value))
            except OSError:
                pass
            self.cpu = fields.get("model name") or fields.get("Processor") or fields.get("Hardware", "")
            self.base_ratio = base_ratio(fields)
        dmi = self.sysfs / "class/dmi/id"
        self.board_id = tuple(read_text(dmi / key) for key in ("board_vendor", "board_name", "board_version"))
        self.board = board_name(dmi, self.board_id) or clean(read_text(self.sysfs / "firmware/devicetree/base/model"))

    def hwmon_group(self, chip, device):
        slot = pci_slot(device)
        tag = f"{chip} · {slot}" if slot else chip
        key = f"hwmon:{chip}:{device.relative_to(self.sysfs)}"
        driver = chip.lower().replace("-", "_")
        if driver in GPU_DRIVERS or driver.startswith(("xe_gt", "i915_gt")) or (slot and display_class(read_text(device / "class"))):
            name = self.amd_names.get((read_text(device / "device"), read_text(device / "revision"))) if chip == "amdgpu" else ""
            return make_group(f"gpu:{slot}" if slot else key, "gpu", name or chip, tag)
        if driver in CPU_DRIVERS or CPU_THERMAL.fullmatch(driver):
            return make_group(key, "cpu", self.cpu or chip, tag)
        if driver.startswith(BOARD_PREFIXES) or BOARD_THERMAL.fullmatch(driver):
            return make_group(key, "board", self.board or chip, tag)
        if driver in ("mpt2sas", "mpt3sas", "mpi3mr"):
            return make_group(key, "storage", "SAS controller", tag)
        if chip in ("nvme", "drivetemp"):
            return make_group(key, "storage", read_text(device / "model") or chip, tag)
        return make_group(key, "other", chip, tag)

    def hwmon_sample(self, files, chip, feature, stem, variants, kernel_label, read, profile=None):
        label = kernel_label
        if chip == "amdgpu":
            label = AMD_LABELS.get(stem, label)
        if not label and chip in NCT_KNOWN:
            label = NCT_FIXED.get(stem, "")
        kind, divisor = KINDS[feature]
        chosen = None
        for suffix in variants:
            filename = f"{stem}_{suffix}"
            raw, status = read(files[filename])
            method = "raw" if kind == "voltage" and not label else ("driver_avg" if suffix == "average" else "reading")
            row = sample(filename, label or stem, kind, None if raw is None else raw / divisor,
                         method, f"{chip}/{filename}", status)
            if profile and suffix == "input":
                profile_label, step_mv, scale = profile
                if raw is None or (0 <= raw <= 255 * step_mv and raw % step_mv == 0):
                    row.update(label=profile_label, method="hwinfo_profile", rawMv=raw, scale=scale,
                               value=None if raw is None else raw * scale / divisor)
            if chosen is None or row["value"] is not None:
                chosen = row
            if row["value"] is not None:
                break
        return chosen, label

    def thermal_zones(self, hardware):
        # A thermal zone can also be registered as hwmon. Don't show both copies.
        measured = {r["source"].split("/", 1)[0].lower().replace("-", "_")
                    for g in hardware for r in g["sensors"] if r["kind"] == "temperature" and r["value"] is not None}
        cpu_temp = any(g["kind"] == "cpu" and g["id"] != "cpu:board" and any(r["kind"] == "temperature" and r["value"] is not None
                                                   for r in g["sensors"]) for g in hardware)
        for entry in entries(self.sysfs / "class/thermal"):
            if not re.fullmatch(r"thermal_zone[0-9]+", entry.name):
                continue
            zone = resolved_under(entry, self.sysfs)
            if not zone:
                continue
            label = clean(read_text(zone / "type"), 48)
            tag = label.lower().replace("-", "_")
            if tag in measured:
                continue
            if CPU_THERMAL.fullmatch(tag) and not cpu_temp:
                kind, title = "cpu", self.cpu or "CPU"
            elif BOARD_THERMAL.fullmatch(tag):
                kind, title = "board", self.board or "Motherboard"
            else:
                continue
            value, status = read_int(zone / "temp")
            temp = value / 1000 if value is not None and -100000 <= value <= 250000 else None
            group = make_group("thermal:" + entry.name, kind, title, label)
            group["sensors"].append(sample("temp", label, "temperature", temp, "reading",
                                           f"thermal/{entry.name}/temp", status))
            yield group

    def energy_readings(self, files, read, group, chip, next_energy):
        # The hwmon ABI reports cumulative microjoules, not instantaneous microwatts.
        for name, path in files.items():
            match = re.fullmatch(r"energy([0-9]{1,3})_input", name)
            if not match or group["kind"] not in ("cpu", "gpu", "board"):
                continue
            index = match[1]
            if any(f"power{index}_{suffix}" in files for suffix in ("input", "average")):
                continue
            raw, status = read(path)
            watts = None
            if raw is not None and 0 <= raw < 2 ** 63:
                now = self.clock()
                watts = self.delta_watts(self.hwmon_energy.get(path), now, raw, None)
                next_energy[path] = (now, raw, None)
                status = "warming" if watts is None else ""
            label = read_text(path.with_name(f"energy{index}_label")) or f"energy{index}"
            group["sensors"].append(sample(name, label + " power", "power", watts, "counter",
                                           f"{chip}/{name}", status))

    def hwmon(self, supplies):
        chips = {}
        for entry in entries(self.sysfs / "class/hwmon"):
            if not re.fullmatch(r"hwmon\d+", entry.name):
                continue
            path = resolved_under(entry, self.sysfs)
            if path is None or path in chips:
                continue
            chips[path] = read_text(path / "name")
        ms7883 = self.board_id == MS7883_BOARD and list(chips.values()).count("nct6792") == 1
        used_groups = set()
        next_energy = {}
        cpu = make_group("cpu:board", "cpu", self.cpu or "CPU", "Motherboard sensors")
        memory = make_group("memory:dram", "memory", "Memory / DIMMs", "System DRAM")
        for path, name in chips.items():
            chip = clean(name, 48)
            if not chip:
                continue
            device = path.parent.parent if path.parent.name == "hwmon" else path.parent
            # Some layouts (e.g. NVMe) place hwmonN directly under the device.
            if path.parent == self.sysfs / "class/hwmon":
                device = path
            device = resolved_under(path / "device", self.sysfs) or device
            if device == self.sysfs or not device.is_relative_to(self.sysfs):
                continue
            if device in supplies:
                continue  # power_supply exports the same channels with clearer semantics.
            profiled = (ms7883 and name == "nct6792" and resolved_under(device / "driver", self.sysfs)
                        == self.sysfs / "bus/platform/drivers/nct6775")
            group = self.hwmon_group(chip, device)
            sleeping = group["kind"] == "gpu" and sleeping_gpu(device)

            def read(file):
                return (None, "sleeping") if sleeping else read_int(file)

            if group["id"] in used_groups:
                group["id"] += f":{path.name}"
            files = {item.name: item for item in entries(path)}
            candidates = {}
            for filename, item in files.items():
                match = HWMON.fullmatch(filename)
                if match:
                    feature, index, mode = match.groups()
                    if mode != "cap" or feature == "power":
                        candidates.setdefault((feature, feature + index), set()).add(mode)
                elif VID.fullmatch(filename):
                    raw, status = read(item)
                    group["sensors"].append(sample(filename, filename.upper(), "vid",
                                                   None if raw is None else raw / 1_000,
                                                   "request", f"{chip}/{filename}", status))
            self.energy_readings(files, read, group, chip, next_energy)
            pmbus, memory_rows, cpu_rows = [], [], []
            for (feature, stem), modes in candidates.items():
                variants = [mode for mode in ("input", "average") if mode in modes]
                kernel_label = read_text(path / (stem + "_label"))
                profile = MS7883_VOLTAGES.get(stem) if profiled and not kernel_label else None
                row, label = self.hwmon_sample(files, chip, feature, stem, variants, kernel_label, read, profile)
                dimm_temp = chip in DIMM_TEMP_DRIVERS and feature == "temp"
                # System memory needs an explicit board label or an admitted board profile.
                # An unlabeled input, bare VTT, or GPU memory is not a DIMM rail.
                dram = group["kind"] == "board" and (DRAM_LABEL.match(kernel_label) or (
                    row is not None and row["method"] == "hwinfo_profile" and row["id"] in MS7883_DRAM_INPUTS))
                processor = (group["kind"] == "board" and feature in ("in", "curr", "power", "temp")
                             and CPU_LABEL.fullmatch(kernel_label))
                rows = memory_rows if dimm_temp or dram else cpu_rows if processor else group["sensors"]
                if row is not None:
                    if dimm_temp:
                        address = device.name if I2C_DEVICE.fullmatch(device.name) else ""
                        if address:
                            row["source"] = f"{chip}/{address}/{row['id']}"
                        if not kernel_label:
                            row["label"] = f"DIMM temp ({address})" if address else "DIMM temperature"
                    rows.append(row)
                    if feature in ("in", "curr", "power"):
                        pmbus.append((kernel_label, row))
                if "cap" in modes:
                    filename = stem + "_cap"
                    raw, status = read(files[filename])
                    rows.append(sample(filename, f"{label or stem} limit", "limit",
                                       None if raw is None else raw / 1_000_000,
                                       "limit", f"{chip}/{filename}", status))
            if chip in ("power_meter", "acpi_power_meter"):
                # ACPI meters can cover a subset of the system. Do not call this wall power.
                battery = read_text(path / "power1_is_battery")
                if battery == "1":
                    group.update(kind="supply", label="ACPI battery meter")
                elif battery in ("", "0"):
                    group.update(kind="system", label="System", detail="ACPI power meter")
                    for row in group["sensors"]:
                        if row["id"] in ("power1_average", "power1_input") and row["label"] == "power1":
                            row["label"] = "ACPI meter power"
            group["sensors"].extend(pmbus_estimates(pmbus, chip))
            if chip == "amdgpu" and not sleeping:
                gfx = any(row["id"] == "in0_input" and row["value"] is not None for row in group["sensors"])
                group["sensors"].extend(navi21_vid(device, gfx))
            if memory_rows or cpu_rows:
                namespace = hashlib.blake2s(group["id"].encode(), digest_size=12).hexdigest()
                for target, rows in ((memory, memory_rows), (cpu, cpu_rows)):
                    target["sensors"].extend({**r, "id": f"{namespace}/{r['id']}"} for r in rows)
            if group["sensors"] or memory_rows or cpu_rows:
                used_groups.add(group["id"])
            if group["sensors"]:
                yield group
        self.hwmon_energy = next_energy
        if cpu["sensors"]:
            yield cpu
        if memory["sensors"]:
            yield memory

    def power_supplies(self, paths):
        for key, path in paths.items():
            supply_type = clean(read_text(path / "type"), 32)
            if not supply_type or read_int(path / "present")[0] == 0:
                continue
            battery = supply_type == "Battery"
            usb_c = key.startswith(("ucsi-source-psy-", "ucsi-sink-psy-"))
            offline = not battery and read_int(path / "online")[0] == 0
            state = clean(read_text(path / "status"), 32) if battery else ("Offline" if offline else "")
            name = "USB-C port" if usb_c else supply_type
            model = read_text(path / "model_name")
            group = make_group(f"supply:{key}", "supply", f"{name} · {model or key}",
                               f"power_supply · {state}" if state else "power_supply")
            rows = {}
            for file, kind, label, divisor in (
                ("voltage_now", "voltage", "Voltage", 1_000_000),
                ("current_now", "current", "Current", 1_000_000),
                ("power_now", "power", "Battery power (rate)" if battery else "Power", 1_000_000),
                ("capacity", "percent", "Charge level", 1),
                ("temp", "temperature", "Temperature", 10),
            ):
                if (usb_c and kind not in ("voltage", "current")) or not (path / file).is_file():
                    continue
                raw, status = (None, "offline") if offline else read_int(path / file)
                method = "contract" if usb_c else "reading"
                if usb_c:
                    label = f"Negotiated {label.lower()}"
                if raw is not None and battery and kind == "power":
                    raw = abs(raw)  # Power magnitude; the device status describes direction.
                rows[file] = sample(file, label, kind, None if raw is None else raw / divisor,
                                    method, f"power_supply/{file}", status)
            if battery and "power_now" not in rows and "voltage_now" in rows and "current_now" in rows:
                volts, amps = rows["voltage_now"]["value"], rows["current_now"]["value"]
                if volts is not None and volts > 0 and amps is not None:
                    rows["rate"] = sample("rate", "Battery power (rate)", "power", abs(volts * amps),
                                          "estimated", "power_supply/voltage_now × current_now")
            group["sensors"] = list(rows.values())
            if group["sensors"]:
                yield group

    def zone_paths(self):
        visited = set()
        queue = entries(self.sysfs / "class/powercap")
        while queue and len(visited) < 256:
            path = resolved_under(queue.pop(), self.sysfs)
            if path is None or path in visited or not path.is_dir():
                continue
            visited.add(path)
            if ZONE.fullmatch(path.name):
                yield path
            queue.extend(child for child in entries(path) if ZONE.fullmatch(child.name))

    def powercap(self):
        groups, next_energy = {}, {}
        cached_rapl = {}
        zones = sorted(self.zone_paths(), key=lambda path: natural(path.name))
        for zone in zones:
            raw_name = clean(read_text(zone / "name"), 48)
            if not raw_name:
                continue
            # A nested powercap zone can measure a different device than its parent.
            kind = {"dram": "memory", "gpu": "gpu", "psys": "system"}.get(raw_name, "cpu_power")
            key = ":".join(zone.name.split(":")[:2]) if kind == "cpu_power" else zone.name
            domain = {"core": "CPU core domain", "uncore": "Uncore domain", "dram": "DRAM domain",
                      "psys": "Platform (PSys)", "gpu": "Integrated GPU domain"}.get(raw_name, raw_name)
            package = PACKAGE_ZONE.fullmatch(raw_name)
            if package:
                domain = "Package"
            if key not in groups:
                title = f"CPU package {package[1]}" if package else f"Power domains · {raw_name}"
                if package and package[2]:
                    title += f" · die {package[2]}"
                groups[key] = make_group(f"powercap:{key}", kind, title if kind == "cpu_power" else domain,
                                         f"powercap · {key}")
            rows = groups[key]["sensors"]
            files = {item.name: item for item in entries(zone)}
            direct, direct_status = None, "unavailable"
            if "power_uw" in files:
                direct, direct_status = read_int(files["power_uw"])
            if direct is not None or ("power_uw" in files and "energy_uj" not in files):
                rows.append(sample(f"{zone.name}/power_uw", f"{domain} power", "power",
                                   None if direct is None else direct / 1_000_000,
                                   "reading", "powercap/power_uw", direct_status))
            elif "energy_uj" in files:
                energy, status = read_int(files["energy_uj"])
                top, _ = read_int(zone / "max_energy_range_uj")
                value = None
                method, source, stamp = "counter", "powercap/energy_uj", None
                if energy is not None and energy >= 0 and (top is None or 0 <= energy < top):
                    now = self.clock()
                    next_energy[zone] = (now, energy, top)
                    value = self.delta_watts(self.energy.get(zone), now, energy, top)
                    status = "warming"
                elif status == "denied" and self.rapl_cache is not None:
                    identity = rapl_identity(self.sysfs, zone, raw_name)
                    if identity:
                        is_child = not package
                        if is_child not in cached_rapl:
                            path = self.rapl_cache.with_name("domains.json") if is_child else self.rapl_cache
                            cached_rapl[is_child] = rapl_snapshot(path, self.boot_ms(), domains=is_child)
                        method, source, status = "rapl_service", "omarchy-hwinfo-rapl", "sampler_unavailable"
                        cached_row = cached_rapl[is_child].get(zone.name)
                        if cached_row and cached_row[0] == identity:
                            _, value, stamp = cached_row
                row = sample(f"{zone.name}/energy_uj", f"{domain} power", "power", value, method, source, status)
                if stamp is not None:
                    row["sampleMs"] = stamp
                rows.append(row)
            for filename, path in files.items():
                constraint = CONSTRAINT.fullmatch(filename)
                if constraint is None:
                    continue
                label = clean(read_text(zone / (constraint[1] + "_name")), 40) or constraint[1]
                raw, status = read_int(path)
                rows.append(sample(f"{zone.name}/{filename}", f"{domain} {label} limit", "limit",
                                   None if raw is None or raw < 0 else raw / 1_000_000, "limit",
                                   f"powercap/{filename}", status))
        self.energy = next_energy
        for key, group in groups.items():
            if group["kind"] in ("memory", "gpu") and key.count(":") == 2:
                parent = groups.get(key.rsplit(":", 1)[0])
                if parent and parent["label"].startswith("CPU package "):
                    group["detail"] = parent["label"] + " · " + group["detail"]
        return (group for group in groups.values() if group["sensors"])

    @staticmethod
    def delta_watts(previous, now, energy, top):
        if previous is None:
            return None
        then, before, last_top = previous
        elapsed = now - then
        if not 0.2 <= elapsed <= 8 or last_top != top:
            return None
        delta = energy - before
        if delta < 0:
            # A regression away from the wrap boundary is a reset, not a spike.
            if top is None or before < 0.8 * top or energy > 0.2 * top:
                return None
            delta += top
        watts = delta / (1_000_000 * elapsed)
        return watts if watts <= 10_000 else None

    @staticmethod
    def group_profile_cpu_rails(package, hardware):
        # Group the estimates without treating them as part of the power budget.
        for group in hardware:
            kept = []
            for row in group["sensors"]:
                if row["method"] == "hwinfo_profile" and row["id"] in MS7883_CPU_INPUTS:
                    package["sensors"].append({**row, "id": row["source"]})
                else:
                    kept.append(row)
            group["sensors"] = kept

    def single_cpu_package(self):
        cpus = self.sysfs / "devices/system/cpu"
        package = None
        for cpu in cpu_numbers(read_text(cpus / "present", 4096)):
            socket, _ = read_int(cpus / f"cpu{cpu}/topology/physical_package_id")
            if socket is None or socket < 0 or (package is not None and socket != package):
                return None
            package = socket
        return package

    def package_clocks(self):
        """The base clock, and the present ring or mesh clock of each die."""
        dies = {}
        for path in entries(self.sysfs / "devices/system/cpu/intel_uncore_frequency"):
            match = UNCORE_DOMAIN.fullmatch(path.name)
            if match:
                dies[int(match[1]), int(match[2])] = (path.name, *read_int(path / "current_freq_khz"))
        denied = any(status == "denied" for _, _, status in dies.values())
        record = None
        if self.rapl_cache is not None and (self.base_ratio or denied):
            record = clock_snapshot(self.rapl_cache.with_name("clocks.json"), self.boot_ms())
        tsc, ratios, stamp = record or (None, {}, None)
        missing = "unavailable" if record else "sampler_unavailable"

        def clock(identifier, label, mhz, method, source, status, sample_ms):
            row = sample(identifier, label, "cpu_clock", mhz, method, source, status)
            if mhz is not None and sample_ms is not None:
                row["sampleMs"] = sample_ms
            return row

        base = None
        if self.base_ratio:
            source = f"TSC ÷ {self.base_ratio}"
            if tsc is not None:
                base = tsc / 1000 / self.base_ratio
            if self.board_id == MS7883_BOARD:
                # The BIOS shows that this board sets the clock in steps of 1/32 MHz. The kernel
                # measures it a little too high, so the nearest step is the true value.
                source += ", in steps of 1/32 MHz"
                base = None if base is None else round(base * 32) / 32
            yield clock("clock:base", "Base clock", base, "bus_clock", source, missing, stamp)
        name = "ring clock" if self.base_ratio else "uncore clock"  # Later Xeons have a mesh.
        for (package, die), (directory, khz, status) in sorted(dies.items()):
            sample_ms = None
            if status == "denied":
                khz, status, sample_ms = ratios.get((package, die)), missing, stamp
            if khz is None or not 0 < khz <= 12_700_000 or khz % 100_000:
                mhz = None
            elif self.base_ratio:
                # Linux reports the ratio times 100 MHz, whatever the base clock is.
                mhz, status = None if base is None else khz / 100_000 * base, status or missing
            else:
                mhz = khz / 1000
            label = name.capitalize() if len(dies) == 1 else f"CPU {package} die {die} {name}"
            yield clock(f"clock:ring:{package}:{die}", label, mhz, "ring_clock",
                        f"intel_uncore_frequency/{directory} × {'base clock' if self.base_ratio else '100 MHz'}",
                        status, sample_ms)

    def split_sockets(self, power, hardware, readings, topology):
        """Join by topology, never by hwmon, policy, or RAPL enumeration order."""
        domains = {(socket, die) for socket, die, _ in topology.values()}
        sockets = {socket for socket, _ in domains}
        if len(sockets) < 2 or len(domains) != len(sockets):
            return
        # coretemp can report logical dies as Package ids. Require a bijection,
        # matching physical and die IDs and an unambiguous local core set.
        chips = [g for g in hardware if g["id"].startswith("hwmon:coretemp:")]
        sensors = {}
        for group in chips:
            ids = [int(m[1]) for r in group["sensors"] if r["kind"] == "temperature"
                   and (m := re.fullmatch(r"Package id ([0-9]{1,6})", r["label"]))]
            if len(ids) == 1:
                sensors[ids[0]] = group
        if len(chips) != len(sockets) or sensors.keys() != sockets or any(s != d for s, d in domains):
            sensors.clear()
        for socket, die in sorted(domains):
            title = f"CPU package {socket}"
            packages = [g for g in power if g["kind"] == "cpu_power" and g["label"] == title]
            if len(packages) > 1:
                continue  # Don't pick one of several overlapping controllers.
            package = packages[0] if packages else make_group("", "cpu", title, "")
            if not packages:
                power.append(package)
            package.update(id=f"cpu:package:{socket}", kind="cpu",
                           label=clean(f"{title} · {self.cpu}") if self.cpu else title)
            details = [package["detail"]]
            cores = {c for s, _, c in topology.values() if s == socket}
            thermal = {}
            group = sensors.get(socket)
            if group:
                for row in group["sensors"]:
                    m = re.fullmatch(r"Core ([0-9]{1,6})", row["label"])
                    if m and row["kind"] == "temperature":
                        core = int(m[1])
                        if core not in cores or core in thermal:
                            thermal.clear()
                            break
                        thermal[core] = "coretemp/" + row["id"]
                if thermal:
                    details.append("coretemp")
                    package["sensors"].extend({**r, "id": "coretemp/" + r["id"]} for r in group["sensors"])
                    group["sensors"].clear()
            for core in sorted(cores):
                row = readings.pop(f"cpufreq:{socket}:{die}:{core}", None)
                if row:
                    if "CPUFreq" not in details:
                        details.append("CPUFreq")
                    row["label"] = f"Core {core} frequency"
                    if core in thermal:
                        row["coreTempId"] = thermal[core]
                    package["sensors"].append(row)
            ring = readings.pop(f"clock:ring:{socket}:{die}", None)
            if ring:
                package["sensors"].append(ring)
            package["detail"] = clean(" · ".join(filter(None, details)))

    def cpu_frequencies(self, package, power, hardware):
        cpus = self.sysfs / "devices/system/cpu"
        policies = [p for p in entries(cpus / "cpufreq") if re.fullmatch(r"policy[0-9]{1,6}", p.name)]
        present = cpu_numbers(read_text(cpus / "present", 4096))
        topology = {}
        for cpu in present:
            directory = cpus / f"cpu{cpu}/topology"
            ids = tuple(read_int(directory / key)[0] for key in ("physical_package_id", "die_id", "core_id"))
            if all(value is not None and 0 <= value <= 999999 for value in ids):
                topology[cpu] = ids
        domains = {ids[:2] for ids in topology.values()}
        # coretemp numbers its packages by logical die, not physical socket.
        # Pair only when the whole topology and a single coretemp device agree.
        thermal = {}
        if package and len(domains) == 1 and len(topology) == len(present):
            rows = [r for r in package["sensors"] if r["kind"] == "temperature" and r["source"].startswith("coretemp/")]
            if len({r["id"].split("/", 1)[0] for r in rows}) == 1:
                for row in rows:
                    match = re.fullmatch(r"Core ([0-9]{1,6})", row["label"])
                    if match:
                        core = int(match[1])
                        thermal[core] = None if core in thermal else row["id"]

        readings = {row["id"]: row for row in self.package_clocks()}
        for entry in sorted(policies, key=lambda path: natural(path.name)):
            policy = resolved_under(entry, self.sysfs)
            if policy is None or policy != entry or not policy.is_dir():
                continue
            affected = cpu_numbers(read_text(policy / "affected_cpus", 4096))
            if not affected:
                continue  # related_cpus includes offline CPUs
            field, method = "cpuinfo_cur_freq", "reading"
            value, hw_status = read_int(policy / field)
            status = hw_status
            if value is None or not 0 < value <= 1_000_000_000:
                field, method = "scaling_cur_freq", "scaling_clock"
                value, status = read_int(policy / field)
            mhz = value / 1000 if value is not None and 0 < value <= 1_000_000_000 else None
            if mhz is None and hw_status == "denied":
                status = hw_status
            source = f"cpufreq/{entry.name}/{field}"
            if any(cpu not in topology for cpu in affected):
                identifier = f"cpufreq:{entry.name}"
                readings[identifier] = sample(identifier, f"CPU frequency ({entry.name})", "cpu_clock",
                                              mhz, method, source, status)
                continue
            cores = {topology[cpu] for cpu in affected}
            shared = len(cores) > 1
            for socket, die, core in sorted(cores):
                identifier = f"cpufreq:{socket}:{die}:{core}"
                old = readings.get(identifier)
                # SMT may expose multiple policies for one core. Prefer a
                # readable hardware value or a core-specific policy, then
                # keep the lowest policy ID among equally good sources.
                quality = (mhz is not None, method == "reading", not shared)
                if old and (old["value"] is not None, old["method"] == "reading", not old["sharedPolicy"]) >= quality:
                    continue
                label = f"Core {core} frequency" if len(domains) == 1 else f"CPU {socket} die {die} core {core} frequency"
                row = sample(identifier, label, "cpu_clock", mhz, method, source, status)
                row["sharedPolicy"] = shared
                if thermal.get(core):
                    row["coreTempId"] = thermal[core]
                readings[identifier] = row

        if not policies:
            readings.update((row["id"], row) for row in reported_clocks(self.cpuinfo))
        if package is None and len(topology) == len(present):
            self.split_sockets(power, hardware, readings, topology)
        if not readings:
            return None
        if package is not None:
            package["sensors"].extend(readings.values())
            return None
        sockets = {socket for socket, _ in domains}
        detail = "/proc/cpuinfo" if any(k.startswith("cpuinfo:") for k in readings) else "CPUFreq"
        if all(k.startswith("clock:") for k in readings):
            detail = "Package clocks"
        group = make_group("cpu:frequency", "cpu", self.cpu or "CPU frequencies", detail)
        if len(sockets) > 1 and list(readings) == ["clock:base"]:
            group.update(label="CPU reference clock", detail="TSC-derived")
        elif len(sockets) == 1 and len(topology) == len(present):
            socket = next(iter(sockets))
            group.update(id=f"cpu:package:{socket}", label=self.cpu or f"CPU package {socket}")
        group["sensors"].extend(readings.values())
        return group

    def merge_cpu_package(self, power, hardware, packages):
        sources = [group for group in hardware if group["kind"] == "cpu"]
        if len(packages) > 1 or not (packages or sources):
            return None
        # Coretemp's device/label index can describe a logical die, not the
        # physical package used by RAPL. Only join on proven single-package hosts.
        socket = self.single_cpu_package()
        title = f"CPU package {socket}"
        if socket is None or (packages and packages[0]["label"] != title):
            return None
        key = f"cpu:package:{socket}"
        if packages:
            package = packages[0]
        else:
            package = make_group(key, "cpu", title, "")
            power.append(package)
        details = ([title] if self.cpu else []) + [g["detail"] for g in [package, *sources]]
        package.update(id=key, kind="cpu", label=self.cpu or title,
                       detail=clean(" · ".join(filter(None, details))))
        for group in sources:
            # Hwmon repeats filenames such as temp1_input across devices.
            namespace = hashlib.blake2s(group["id"].encode(), digest_size=12).hexdigest()
            package["sensors"].extend({**r, "id": f"{namespace}/{r['id']}"} for r in group["sensors"])
            group["sensors"].clear()
        return package

    def snapshot(self):
        supplies = {}
        seen = set()
        for entry in entries(self.sysfs / "class/power_supply"):
            path = resolved_under(entry, self.sysfs)
            if path is not None and path not in seen:
                seen.add(path)
                supplies[entry.name] = path
        power, hardware = list(self.powercap()), list(self.hwmon(seen))
        hardware.extend(list(self.thermal_zones(hardware)))
        if self.board and not any(g["kind"] == "board" for g in hardware):
            board = make_group("board:identity", "board", self.board, "Motherboard")
            board["sensors"].append(sample("board/telemetry", "Board telemetry", "availability", None,
                                            "reading", "hwmon / thermal"))
            hardware.append(board)
        graphics(self, hardware)
        add_power_totals(power, hardware)
        packages = [group for group in power if re.fullmatch(r"CPU package [0-9]+", group["label"])]
        profile_package = (packages[0] if len(packages) == 1 and packages[0]["id"].startswith("powercap:intel-rapl:")
                           else None)
        combined_cpu = self.merge_cpu_package(power, hardware, packages)
        if combined_cpu or profile_package:
            self.group_profile_cpu_rails(combined_cpu or profile_package, hardware)
        clocks = self.cpu_frequencies(combined_cpu, power, hardware)
        if clocks:
            hardware.append(clocks)
        if self.cpu and not any(g["kind"] in ("cpu", "cpu_power") and g["sensors"] for g in power + hardware):
            cpu = make_group("cpu:identity", "cpu", self.cpu, "CPU")
            cpu["sensors"].append(sample("cpu/telemetry", "CPU telemetry", "availability", None,
                                          "reading", "hwmon / thermal / CPUFreq"))
            hardware.append(cpu)
        groups = sorted((group for group in itertools.chain(power, hardware, self.power_supplies(supplies))
                         if group["sensors"]), key=lambda group: (GROUP_ORDER[group["kind"]], group["id"]))
        count = 0
        kept = []
        for group in groups[:MAX_GROUPS]:
            available = MAX_SENSORS - count
            if not available:
                break
            rows = sorted(group["sensors"], key=lambda row: (ORDER[row["kind"]], row["method"] in ("raw", "estimated"),
                                                           natural(row["id"])))
            count += min(available, len(rows))
            kept.append({**group, "sensors": rows[:available]})
        return {"version": VERSION, "groups": kept, "truncated": len(kept) != len(groups)
                or count != sum(len(group["sensors"]) for group in groups)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stream", action="store_true", help="emit one snapshot per line while running")
    mode.add_argument("--memory", action="store_true", help="emit one read-only memory inventory and exit")
    parser.add_argument("--sysfs", type=Path, help="read from this sysfs tree (fixture testing)")
    parser.add_argument("--udevadm", type=Path, help="use this udev property reader with --sysfs (fixture testing)")
    args = parser.parse_args()
    if args.udevadm is not None and (args.sysfs is None or not args.udevadm.is_absolute()):
        parser.error("--udevadm requires a fixture --sysfs and an absolute executable path")
    sysfs = args.sysfs or Path("/sys")
    try:
        if args.memory:
            # A synthetic sysfs tree must not silently report the host's DIMMs.
            reader = args.udevadm or (UDEVADM if args.sysfs is None else None)
            controller = RAPL_CACHE.with_name("memory.json") if args.sysfs is None else None
            print(json.dumps(memory_inventory(sysfs, reader, controller), separators=(",", ":"), ensure_ascii=True), flush=True)
            return
        collector = Collector(sysfs)
        while True:
            started = time.monotonic()
            print(json.dumps(collector.snapshot(), separators=(",", ":"), ensure_ascii=True, allow_nan=False), flush=True)
            if not args.stream:
                return
            time.sleep(max(0.1, INTERVAL - (time.monotonic() - started)))
    except (BrokenPipeError, KeyboardInterrupt):
        return


if __name__ == "__main__":
    main()
