"""Read-only Linux hardware sensors. Emits a versioned JSON snapshot or NDJSON stream."""

import argparse
import binascii
import functools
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
                                          "temperature", "cpu_clock", "fan", "clock", "percent", "availability",
                                          "mib", "mib_per_sec"))}
GROUP_ORDER = {key: i for i, key in enumerate(("system", "cpu_power", "cpu", "memory", "gpu_summary", "gpu",
                                              "board", "supply", "storage", "other", "bmc"))}
CPU_DRIVERS = {"coretemp", "k8temp", "k10temp", "zenpower", "zenpower3", "amd_energy", "fam15h_power",
               "sbrmi", "sbtsi", "sbtsi_temp", "amd_hsmp", "via_cputemp", "intel_peci", "peci_cputemp",
               "peci_cpu", "power_meter_cpu"}
# Match complete hwmon names, not vendor prefixes: coolers, PSUs and graphics
# cards can carry the very same branding as the motherboard.
BOARD_DRIVERS = frozenset("""
asus asusec asus_ec_sensors asus_wmi asus_wmi_sensors asus_atk0110 atk0110 asb100 as99127f
asrock gigabyte_wmi msi_ec msi_wmi_platform abituguru abituguru3
dell_smm dell_smm_hwmon dell_ddv dell_wmi dell_wmi_ddv alienware_wmi supermicro
ipmisensor ipmisensors ipmi_sensor ipmi_sensors
it87 it87952 nct6106 nct6116 nct6126 nct6683 nct6686 nct6687 nct6694 nct6775 nct6776 nct6779
nct6791 nct6792 nct6793 nct6795 nct6796 nct6797 nct6798 nct6799 nct7904
w83627hf w83627thf w83697hf w83637hf w83687thf w83627ehf w83627dhg w83627uhg w83667hg
w83781d w83782d w83783s w83791d w83792d w83793 w83795 w83795g w83795adg
f71805f f71872f f71808e f71808a f71858fg f71862fg f71868a f71869 f71869a f71882fg
f71889fg f71889ed f71889a f8000 f81768d f81865f f81866a
smsc47b397 smsc47m1 smsc47m2 smsc47m192 dme1737 sch5027 sch5127 sch311x sch5627 sch5636 theseus
pc87360 pc87363 pc87364 pc87365 pc87366 pc87427 via686a vt1211 vt8231 sis5595 intel_pch intel5500
fscpos fscher fscscy fschrc fschmd fschds fscsyl scylla ftsteutates fujitsu
acer acer_wmi hp hp_wmi hp_wmi_sensors hp_smm hp_omen omen thinkpad thinkstation ideapad
lenovo lenovo_ec lenovo_ec_sensors lenovo_wmi_other apple_smc applesmc macsmc framework cros_ec cros_ec_hwmon
""".split())
# These monitors can also live on expansion cards or external adapters.
SHARED_MONITORS = frozenset("""
lm78 lm79 lm80 lm81 lm85 lm85b lm85c lm87 lm93 lm94 lm96000 lm96080 ds1780
adm1024 adm1025 adm1026 adm1027 adm1029 adm1030 adm1031 adm9240 asc7621 asc7621a
adt7462 adt7463 adt7468 adt7470 adt7473 adt7475 adt7476 adt7490 emc6d100 emc6d101 emc6d102 emc6d103 emc6d103s
gl518sm gl520sm nct7363 nct7802 w83l786ng f75373 f75375 f75387
""".split())
# Linux PMBus families, not product names: e.g. raa229004 binds to isl68137.
VRM_DRIVERS = frozenset("""
ir35221 ir38064 xdpe12284 xdpe152c4 isl68137 mp2856 mp2975 mp2888 mp2891 tps53679
""".split())
BOARD_DIMM_TEMP = re.compile(r"(?:(?:PECI|PCH) DIMM [0-3]|PCH_DIM[0-3]_TEMP)")
CPU_THERMAL = re.compile(r"(?:x86_pkg_temp|cpu[0-9]*_(?:(?:big|little)_)?therm(?:al)?[0-9]*|cpu_temp[0-9]*|cpuss_[0-9]+_therm|soc_therm(?:al)?[0-9]*|bigcore_thermal|littlecore_thermal)")
BOARD_THERMAL = re.compile(r"(?:acpitz|pch_[a-z0-9_]+|board_thermal|motherboard|motherboard_thermal|system_thermal)")
CPU_LABEL = re.compile(r"(?:cpu[0-9]*(?:[ _-]+(?:core|vcore|soc|package|vccsa|vccio|sa|vddcr|die|temp|temperature|power|voltage|current))?|vcore|vddcr[ _-]cpu)(?:[ _-]+(?:voltage|current|power|temp|temperature))?", re.ASCII | re.IGNORECASE)
CPU_RAIL = re.compile(r"cpu[ _-]+(?:1p8|vddp|vddio|vtt(?: 1\.2v)?|vdda 2\.5v)(?: voltage)?", re.ASCII | re.IGNORECASE)
RAW_PIN = re.compile(r"(?:(?:vin|in)[ _-]?|voltage #)[0-9]{1,3}", re.ASCII | re.IGNORECASE)
GPU_DRIVERS = {"amdgpu", "radeon", "nouveau", "i915", "xe", "nvidia", "nvidia_gpu", "panfrost", "panthor",
               "mali", "lima", "msm_gpu", "adreno", "v3d", "vc4", "asahi", "gpu_thermal"}
GPU_VENDORS = {"0x10de": "NVIDIA", "0x1002": "AMD", "0x8086": "Intel", "0x1a03": "ASPEED",
               "0x102b": "Matrox", "0x15ad": "VMware", "0x1af4": "Virtio", "0x1234": "QEMU"}
DIMM_TEMP_DRIVERS = {"jc42", "spd5118"}
DRAM_LABEL = re.compile(r"(?:dram|vdimm|dimm(?:s|[0-9]{1,3})?|ddr[1-5]?)(?=$|[\s_:/-])", re.ASCII | re.IGNORECASE)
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
# Linux corsairpsu exports the total separately from its three DC rails.
CORSAIR_LABELS = {
    "in0": "AC input voltage", "curr1": "AC input current", "power1": "PSU total power",
    "temp1": "PSU VRM temperature", "temp2": "PSU case temperature", "fan1": "PSU fan",
    "in1": "+12 V voltage", "curr2": "+12 V current", "power2": "+12 V power",
    "in2": "+5 V voltage", "curr3": "+5 V current", "power3": "+5 V power",
    "in3": "+3.3 V voltage", "curr4": "+3.3 V current", "power4": "+3.3 V power",
}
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


def unique_keys(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate record key")
    return obj


def service_record(path, now_ms, fields, max_age_ms=8_000, *, private=False):
    """Bound the read and bind it to the checked directory, owner and clock."""
    limit = 65_536 if private else RAPL_CACHE_LIMIT
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        parent = os.open(path.parent, flags | os.O_DIRECTORY)
        try:
            directory = os.fstat(parent)
            if directory.st_mode & 0o022 or (private and (directory.st_uid != os.geteuid()
                                                          or stat.S_IMODE(directory.st_mode) != 0o700)):
                return None
            with os.fdopen(os.open(path.name, flags | os.O_NONBLOCK, dir_fd=parent), "rb") as handle:
                info = os.fstat(handle.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != directory.st_uid
                        or info.st_mode & 0o022 or info.st_size > limit
                        or (private and stat.S_IMODE(info.st_mode) != 0o600)):
                    return None
                data = handle.read(limit + 1)
        finally:
            os.close(parent)
        if len(data) > limit:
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


def spd_timings(kind, number, tck, times, mv, allowed_cas=None, nominal=(), max_period=2500, secondary_ps=None):
    # Rates are 2 / tCK; snap only nominal rates within one SPD fine tick.
    if not 125 <= tck <= max_period or not all(0 < x <= 200000 for x in times):
        return None
    standard = next((r for r in nominal if abs(2_000_000 - r * tck) <= r), None)
    rate = standard or (2_000_000 + tck // 2) // tck
    # At a nominal speed, use its period rather than flooring a quantized
    # tCK (e.g. 833 ps for DDR4-2400). Allow one fine tick in the timing.
    def clocks(ps):
        return max(1, math.ceil((ps - 1) * standard / 2_000_000 if standard else ps / tck))

    cycles = [clocks(ps) for ps in times]
    if allowed_cas is not None:
        cycles[0] = next((cl for cl in allowed_cas if cl >= cycles[0]), 0)
    if not all(0 < n <= 2048 for n in cycles) or not 500 <= mv <= 3600:
        return None
    row = {"kind": kind, "number": number, "rate": rate, "cycles": cycles, "mv": mv}
    extra = {key: clocks(ps) for key, ps in (secondary_ps or {}).items()
             if 125 <= ps <= (1_000_000 if key.startswith("tRFC") else 200_000)}
    if extra:
        row["secondary"] = extra
    return row


def ddr1_spd(d):
    # JEDEC 21-C 4.1.2.4, Appendix D: bits 0..6 denote CL 1..4 in half clocks.
    # A zero whole-ns subfield in the quarter-ns minima is undefined.
    if d[8] != 4 or not 1 <= d[18] <= 0x7f or d[27] < 4 or d[29] < 4 or not d[30]:
        return []
    primary = (d[29] * 250, d[27] * 250, d[30] * 1000)
    extra = {"tRRD": d[28] * 250} if d[28] >= 4 else {}
    if d[62] >> 4 == 1:  # Revision 1 added tRC and tRFC. Only tRC reserves FF.
        if 0 < d[41] < 255:
            extra["tRC"] = d[41] * 1000
        if d[42]:
            extra["tRFC"] = d[42] * 1000

    rows = []
    highest = d[18].bit_length() - 1
    for step, offset in enumerate((9, 23, 25)):  # X, X-0.5, X-1, never the next set bit
        bit = highest - step
        if bit < 0 or not d[18] & (1 << bit):
            continue
        whole, tenth = divmod(d[offset], 16)
        # Only unambiguous 3.0..15.9 ns periods; A-F are not DDR2 fractions.
        if whole < 3 or tenth > 9:
            if not step:
                return []
            continue
        period = whole * 1000 + tenth * 100
        cl = 1 + (bit / 2 if bit % 2 else bit // 2)
        cycles = [cl] + [math.ceil(ps / period) for ps in primary]
        row = {"kind": "jedec", "number": 0, "rate": (2_000_000 + period // 2) // period,
               "cycles": cycles, "mv": 2500}
        if extra:
            row["secondary"] = {key: math.ceil(ps / period) for key, ps in extra.items()}
        rows.append(row)
    return rows


def ddr2_spd(d):
    # Byte 9 specifies tCK at the highest supported CAS latency. Fractions
    # A-D denote quarter, third, two thirds and three quarters of a ns.
    fraction = d[9] & 15
    cl = d[18].bit_length() - 1
    if d[8] != 5 or not 2 <= cl <= 7 or fraction >= 14:
        return []
    ps = fraction * 100 if fraction < 10 else (250, 333, 667, 750)[fraction - 10]
    period = (d[9] >> 4) * 1000 + ps
    if not 1500 <= period <= 5000:
        return []
    # Byte 40 extends tRFC to nine bits and holds both fractional codes.
    def extended(ns, code):
        fractions = (0, 250, 330, 500, 660, 750)
        return ns * 1000 + fractions[code] if ns and code < len(fractions) else 0

    extra = {"tRC": extended(d[41], (d[40] >> 4) & 7),
             "tRFC": extended((d[40] & 1) * 256 + d[42], (d[40] >> 1) & 7)}
    extra.update({key: d[i] * 250 for key, i in (("tRRD", 28), ("tWR", 36), ("tWTR", 37), ("tRTP", 38))
                  if d[i] != 255})
    row = spd_timings("jedec", 0, period, [period * cl, d[29] * 250, d[27] * 250, d[30] * 1000],
                      1800, max_period=5000, secondary_ps=extra)
    return [row] if row else []


def spd_mtb(high, low):
    # DDR3/4 share high nibbles between tRAS and tRC, and tWTR_S/L.
    return ((high & 15) * 256 + low) * 125


def spd_word(data, offset):
    return struct.unpack_from("<H", data, offset)[0]


def ddr3_spd(d):
    # 125 ps MTB, 1 ps signed corrections from revision 1.1 onward.
    if d[10:12] != bytes((1, 8)) or (d[1] >= 0x11 and d[9] != 0x11):
        return []

    def cas(mask):
        return [bit + 4 for bit in range(15) if mask & (1 << bit)]

    def fine(data, index, enabled):
        return struct.unpack_from("b", data, index)[0] if enabled else 0

    # XMP 1.1-1.3: independent 35-byte profiles, each with its own MTB.
    # Only 1.3 has a shared FTB and signed fine offsets at +26..+30.
    profiles = []
    if (d[176:178] == b"\x0c\x4a" and d[179] in (0x11, 0x12, 0x13)
            and (d[179] != 0x13 or d[184] == 0x11)):
        for i, pos in enumerate((185, 220)):
            if not d[178] & (1 << i) or d[180 + 2 * i:182 + 2 * i] != bytes((1, 8)):
                continue
            p = d[pos:pos + 35]
            adj = [fine(p, j, d[179] == 0x13) for j in range(26, 31)]
            mv = ((p[0] >> 5) & 3) * 1000 + (p[0] & 31) * 50
            extra = {"tRC": spd_mtb(p[9] >> 4, p[11]) + adj[4], "tRFC": spd_word(p, 14) * 125,
                     "tCWL": p[5] * 125, "tWR": p[8] * 125, "tRRD": p[17] * 125, "tWTR": p[20] * 125,
                     "tRTP": p[16] * 125, "tFAW": spd_mtb(p[18], p[19])}
            row = spd_timings("xmp", i + 1, p[1] * 125 + adj[0],
                              [p[2] * 125 + adj[1], p[7] * 125 + adj[3], p[6] * 125 + adj[2], spd_mtb(p[9], p[10])],
                              mv, cas(spd_word(p, 3)), XMP_RATES, secondary_ps=extra)
            if row:
                profiles.append(row)

    def ps(index, correction):
        return d[index] * 125 + fine(d, correction, d[1] >= 0x11)

    mv = 1250 if d[6] & 4 else 1350 if d[6] & 2 else 0 if d[6] & 1 else 1500
    extra = {"tRC": spd_mtb(d[21] >> 4, d[23]) + fine(d, 38, d[1] >= 0x11), "tRFC": spd_word(d, 24) * 125,
             "tWR": d[17] * 125, "tRRD": d[19] * 125, "tWTR": d[26] * 125, "tRTP": d[27] * 125,
             "tFAW": spd_mtb(d[28], d[29])}
    row = spd_timings("jedec", 0, ps(12, 34), [ps(16, 35), ps(18, 36), ps(20, 37), spd_mtb(d[21], d[22])],
                      mv, cas(spd_word(d, 14)), (800, 1066, 1333, 1600, 1866, 2133), secondary_ps=extra)
    if row:
        profiles.append(row)
    return profiles


def ddr4_spd(data):
    def mtb_ftb(coarse, fine):
        return data[coarse] * 125 + int.from_bytes(data[fine:fine + 1], "little", signed=True)

    # tRAS through tRRD_L share a layout; fine corrections are profile-local.
    def common(i, fine):
        return {"tRC": spd_mtb(data[i] >> 4, data[i + 2]) + struct.unpack_from("b", data, fine)[0],
                "tRFC1": spd_word(data, i + 3) * 125, "tRFC2": spd_word(data, i + 5) * 125,
                "tRFC4": spd_word(data, i + 7) * 125, "tFAW": spd_mtb(data[i + 9], data[i + 10]),
                "tRRD_S": mtb_ftb(i + 11, fine - 1), "tRRD_L": mtb_ftb(i + 12, fine - 2)}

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
                                   mtb_ftb(offset + 10, offset + 35), spd_mtb(data[offset + 11], data[offset + 12])], mv,
                                  nominal=XMP_RATES, secondary_ps=common(offset + 11, offset + 34))
                if row:
                    profiles.append(row)
    tck = mtb_ftb(18, 125)
    mask = int.from_bytes(data[20:24], "little")
    start = 23 if mask & (1 << 31) else 7
    supported = [start + bit for bit in range(30) if mask & (1 << bit)]
    extra = common(27, 120)
    extra.update({"tCCD_L": mtb_ftb(40, 117), "tWR": spd_mtb(data[41], data[42]),
                  "tWTR_S": spd_mtb(data[43], data[44]), "tWTR_L": spd_mtb(data[43] >> 4, data[45])})
    row = spd_timings("jedec", 0, tck,
                      [mtb_ftb(24, 123), mtb_ftb(25, 122), mtb_ftb(26, 121), spd_mtb(data[27], data[28])],
                      1200, supported, DDR4_RATES, secondary_ps=extra)
    if row:
        profiles.append(row)
    return profiles


def ddr5_profile(d, number):
    # JEDEC and XMP 3.0 both store tAA through tWR in ps, then refresh
    # in ns. The following (ps, lower limit in clocks) triples differ in order.
    ck, cas, aa, triples = (5, 7, 13, 31) if number else (20, 24, 30, 70)
    mask = int.from_bytes(d[cas:cas + 5], "little")
    supported = [20 + 2 * bit for bit in range(40) if mask & (1 << bit)]
    rc, wr, rfc1, rfc2, rfcsb = struct.unpack_from("<5H", d, aa + 8)
    extra = {"tRC": rc, "tWR": wr, "tRFC1": rfc1 * 1000, "tRFC2": rfc2 * 1000, "tRFCsb": rfcsb * 1000}
    if number:
        if (d[1] & 31) >= 20:
            return None
        mv = (d[1] >> 5) * 1000 + (d[1] & 31) * 50
        names = ["tRRD_L", "tCCD_L_WR", "tCCD_L_WR2", "tCCD_L_WTR", "tCCD_S_WTR", "tCCD_L", "tRTP", "tFAW"]
    else:
        mv = 1100
        if 2 <= d[4] >> 5 <= 5:  # 3DS packages only
            extra.update({"tRFC1_dlr": spd_word(d, 48) * 1000, "tRFC2_dlr": spd_word(d, 50) * 1000,
                          "tRFCsb_dlr": spd_word(d, 52) * 1000})
        names = ["tRRD_L", "tCCD_L", "tCCD_L_WR", "tCCD_L_WR2", "tFAW", "tCCD_L_WTR", "tCCD_S_WTR", "tRTP"]
        if d[1] >= 0x12:
            names.extend(["tCCD_M", "tCCD_M_WR", "tCCD_M_WTR"])
    floors = {}
    for i, name in enumerate(names):
        ps, floor = struct.unpack_from("<HB", d, triples + 3 * i)
        if ps != 65535 and floor != 255:
            extra[name], floors[name] = ps, floor
    row = spd_timings("xmp" if number else "jedec", number, spd_word(d, ck), struct.unpack_from("<4H", d, aa),
                      mv, supported, range(3200, 12801, 100) if number else DDR5_RATES, secondary_ps=extra)
    if row:
        for name, floor in floors.items():
            if name in row.get("secondary", {}):
                row["secondary"][name] = max(row["secondary"][name], floor)
        if number and 1 <= (d[60] & 15) <= 3:
            row.setdefault("secondary", {})["CR"] = d[60] & 15
    return row


def expo_profile(d, number):
    # AMD EXPO 1.0 (DDR5XMPEditor RawEXPOProfile): 40 bytes per slot,
    # no XMP CAS bitmap or JEDEC minimum-clock bytes. A zero tCK is empty.
    if (d[0] & 31) >= 20:
        return None
    mv = (d[0] >> 5) * 1000 + (d[0] & 31) * 50
    names = ("tRC", "tWR", "tRFC1", "tRFC2", "tRFCsb", "tRRD_L", "tCCD_L", "tCCD_L_WR",
             "tCCD_L_WR2", "tFAW", "tCCD_L_WTR", "tCCD_S_WTR", "tRTP")
    extra = {key: value * (1000 if key.startswith("tRFC") else 1)
             for key, value in zip(names, struct.unpack_from("<13H", d, 14)) if value != 65535}
    return spd_timings("expo", number, spd_word(d, 4), struct.unpack_from("<4H", d, 6), mv,
                       nominal=range(3200, 12801, 100), secondary_ps=extra)


def ddr5_spd(data):
    profiles = []
    # Separate CRCs for the header and every enabled vendor profile.
    if data[640:643] == b"\x0c\x4a\x30" and binascii.crc_hqx(data[640:702], 0) == spd_word(data, 702):
        for i, pos in enumerate((704, 768, 832)):
            block = data[pos:pos + 64]
            if (data[643] & (1 << i) and not block.startswith(b"EXPO")
                    and binascii.crc_hqx(block[:62], 0) == spd_word(block, 62)):
                row = ddr5_profile(block, i + 1)
                if row:
                    profiles.append(row)
    # EXPO overlaps XMP slot 3; its CRC covers both profiles together.
    if data[832:837] == b"EXPO\x10" and binascii.crc_hqx(data[832:958], 0) == spd_word(data, 958):
        for number, pos in enumerate((842, 882), 1):
            row = expo_profile(data[pos:pos + 40], number)
            if row:
                profiles.append(row)
    if not data[19] & 1:  # Standard JEDEC timings only.
        row = ddr5_profile(data, 0)
        if row:
            profiles.append(row)
    return profiles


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


@functools.lru_cache(maxsize=1)
def dram_catalog():
    # Local data only. A missing catalog must not cost us the SPD inventory.
    table = read_text(Path(__file__).with_name("dram-ics.tsv"), 65536)
    rows = []
    for line in table.splitlines():
        if line.startswith("#"):
            continue
        fields = line.split("\t")
        if (len(fields) != 10 or not re.fullmatch(r"DDR[1-5]", fields[0])
                or not memory_number(fields[2], 65536) or not all(fields)
                or any(not s.isascii() or not s.isprintable() for s in fields)
                or max(map(len, fields)) > 160 or max(len(fields[i]) for i in (1, 3)) > 32):
            return []
        rows.append(fields)
    return rows


def dram_lookup(code):
    # Accept only the printed marking, a five-character suffix or a complete
    # G.Skill 042 code. Do not echo it or associate it with a physical slot.
    unknown = dict(type="", manufacturer="", densityMbit=None, die="", confidence="unknown",
                   evidence="No exact marking or label match", note="")
    if not re.fullmatch(r"[a-zA-Z0-9:.-]{1,32}", code):
        return unknown
    code = code.upper()
    label = code[-5:] if re.fullmatch(r"042[A-Z0-9]{8}", code) else code
    result = None
    for kind, maker, density, die, markings, sticker, _, _, _, note in dram_catalog():
        if code in markings.split(","):
            level, evidence = "confirmed", "Exact IC marking"
        elif label == sticker != "-":
            level, evidence = "high", "G.Skill 042 label (community decoding)"
        else:
            continue
        if result:
            return unknown
        result = dict(type=kind, manufacturer=maker, densityMbit=int(density), die=die,
                      confidence=level, evidence=evidence, note=note)
    return result or unknown


def dram_identity(d, module, part):
    # The validated SPD image is the only input. The manufacturing block is
    # outside the base CRC; check BOTH parity bits separately for each ID.
    kind = module["type"]
    if kind == "DDR5":
        pos, org, width = 552, d[234], d[6] >> 5
        densities = (None, 4096, 8192, 12288, 16384, 24576, 32768, 49152, 65536)
        code = d[4] & 31
        simple, bus = d[4] >> 5 == 0, d[235] == 0x22
    else:
        if kind == "DDR4":
            pos, org, simple, bus = 350, d[12], d[6] == 0, d[13] == 3
            densities = (256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 12288, 24576)
        else:
            pos, org, simple, bus = 148, d[7], not d[33] & 0x80, d[8] == 3
            densities = (256, 512, 1024, 2048, 4096, 8192, 16384)
        code, width = d[4] & 15, org & 7
    maker = jedec_vendor(d[pos], d[pos + 1])
    stepping = "" if kind == "DDR3" or d[pos + 2] == 255 else f"0x{d[pos + 2]:02X}"
    # Never collapse mixed ranks to the first package's geometry.
    uniform = not org & 0xc0
    density = densities[code] if uniform and code < len(densities) else None
    ranks = 1 + ((org >> 3) & 7)
    organization = f"{ranks}Rx{4 << width}" if uniform and width <= 3 else ""
    result = dict(manufacturer=maker, densityMbit=density, organization=organization, stepping=stepping,
                  die="", confidence="unknown", evidence="Insufficient or conflicting SPD evidence", note="")
    if (not maker or not density or not simple or not bus or d[3] != 2
            or organization not in ("1Rx8", "2Rx8") or not part or part == "-"):
        return result
    match = None
    for row in dram_catalog():
        if row[:3] != [kind, maker, str(density)]:
            continue
        if module["manufacturer"] == maker and part in row[5 + ranks].split(","):
            level, evidence = "high", "SPD part + chip ID + geometry"
        elif (module["manufacturer"] == "G.Skill" and ranks == 1
              and any(p["kind"] == "xmp" and p["mv"] == 1350
                      and row[8] == f"{part}@{p['rate']}:" + "-".join(map(str, p["cycles"]))
                      for p in module["profiles"])):
            level, evidence = "probable", "SPD part + chip ID + geometry + XMP"
        else:
            continue
        if match:
            return result
        match = dict(result, die=row[3], confidence=level, evidence=evidence, note=row[9])
    return match or result


def decode_spd(data, address):
    if len(data) == 256 and data[2] in (7, 8):
        if sum(data[:63]) & 255 != data[63]:
            return None
        if data[2] == 7 and data[62] != 0 and data[62] >> 4 != 1:
            return None
        # Before DDR3 the continuation bytes were stored literally.
        bank = next((i for i in range(8) if data[64 + i] != 0x7f), 8)
        vendor = ""
        if bank < 8 and bin(data[64 + bank]).count("1") % 2:
            vendor = JEP106.get((bank, data[64 + bank] & 127), "")
        kind, decode = ("DDR1", ddr1_spd) if data[2] == 7 else ("DDR2", ddr2_spd)
        part, length = 73, 18
    else:
        layout = {256: (11, "DDR3", 126, 117, 128, 18, ddr3_spd),
                  512: (12, "DDR4", 126, 320, 329, 20, ddr4_spd),
                  1024: (18, "DDR5", 510, 512, 521, 30, ddr5_spd)}.get(len(data))
        if not layout:
            return None
        signature, kind, end, maker, part, length, decode = layout
        covered = 117 if signature == 11 and data[0] & 128 else end
        if (data[2] != signature or data[1] >> 4 != 1
                or binascii.crc_hqx(data[:covered], 0) != int.from_bytes(data[end:end + 2], "little")):
            return None
        vendor = jedec_vendor(*data[maker:maker + 2])
    name = data[part:part + length].rstrip(b" \x00\xff")
    raw = name.decode("ascii") if name.isascii() else ""
    module = dict(address=address, type=kind, manufacturer=vendor, part=memory_label(raw), profiles=decode(data))
    if kind == "DDR4" and data[349] != 255:
        module["moduleRevision"] = f"0x{data[349]:02X}"
    if kind in ("DDR3", "DDR4", "DDR5"):
        module["dram"] = dram_identity(data, module, raw)
    return module


def spd_memory(sysfs):
    results, unreadable = [], 0
    physical, seen = sysfs / "devices", set()
    deadline = time.monotonic() + 2
    for driver, size in (("eeprom", 256), ("at24", 256), ("ee1004", 512), ("spd5118", 1024)):
        expected = "spd" if driver == "at24" else driver
        for alias in entries(sysfs / "bus/i2c/drivers" / driver):
            if not SPD_ADDRESS.fullmatch(alias.name) or alias.name in seen:
                continue
            device = resolved_under(alias, physical)
            if device is None or device.name != alias.name or read_text(device / "name", 32) != expected:
                continue
            if len(seen) >= MAX_MODULES:
                return results, unreadable
            seen.add(alias.name)
            if time.monotonic() >= deadline:
                unreadable += 1
                continue
            data = read_spd(device / "eeprom", size)
            spd = decode_spd(data, alias.name) if len(data) == size else None
            if spd is None:
                unreadable += 1
            else:
                results.append(spd)
    return results, unreadable


# Intel E5 v1/v2: 10.[0145] and (on two-HA parts) 1e.[0145];
# corresponding DIMMMTR functions at 0f.[2345] and 1d.[2345].
DDR3_LAYOUTS = (
    # Intel 326509 Table 4-14: v1 channels 0–3 use functions 4, 5, 0, 1.
    (("3cb4", "3cb5", "3cb0", "3cb1"), ("3caa", "3cab", "3cac", "3cad")),
    (("0eb0", "0eb1", "0eb4", "0eb5", "0ef0", "0ef1", "0ef4", "0ef5"),
     ("0eaa", "0eab", "0eac", "0ead", "0e6a", "0e6b", "0e6c", "0e6d")),
)


def ddr3_timings(registers, ivy):
    # Intel 326509 §4.4.11 (v1), 329188 §§2.6.10–25 (v2). The earlier
    # three-word sampler published only TCDBP, TCRAP and TCRFTP.
    if len(registers) not in (3, 7, 11) or 0xffffffff in registers:
        return None
    dbp, rap = registers[:2]
    refresh = registers[2 if len(registers) == 3 else 5]
    cr = rap >> 30
    cwl = dbp >> 14 & 31
    if cr == 1 or cwl < 5:
        return None
    # Follow the counter definition, not the copied v1 examples: v2
    # supplies bits 15:1 with a hardwired zero LSB; v1 supplies 14:0.
    t = {"CL": dbp >> 9 & 31, "tRCD": dbp & 31, "tRP": dbp >> 5 & 15, "tRAS": dbp >> 19 & 63,
         "CR": cr or 1, "tCWL": cwl, "tRFC": refresh >> 15 & 1023, "tREFI": (refresh & 32767) * (2 if ivy else 1),
         "tWR": rap >> 24 & 31, "tRTP": rap >> 4 & 15, "tWTR": rap >> 12 & 15,
         "tRRD": rap & 7, "tFAW": rap >> 16 & 63, "tCKE": rap >> 8 & 15}
    if (not all(t.values()) or not 4 <= t["CL"] <= 18 or t["tRAS"] < t["tRCD"]
            or t["tRFC"] < 32 or t["tREFI"] < 1000):
        return None
    # T_WTR is internal. Command separations use the unadjusted TCDBP CWL.
    t["tWRRDSR"] = cwl + 4 + t["tWTR"]
    if ivy and rap >> 22 & 3:
        t["tPRPDEN"] = rap >> 22 & 3
    if refresh >> 25:
        t["tREFIx9"] = (refresh >> 25) * 1024
    if len(registers) == 3:
        return t, {}
    rwp, other, rfp, _, sr = registers[2:7]
    adjust = other >> 8 & 7
    if adjust >= 4 and cwl == 5:
        return None
    delta = cwl - t["CL"]
    wrdr = (rwp >> 18 & 7) | ((rwp >> 30) << 3 if ivy else 0)
    t.update(tCWL=cwl + (adjust if adjust < 4 else -1), tCCD=4 + (rwp >> 27 & 7),
             tRDRDDR=5 + (rwp & 7), tRDRDDD=5 + (rwp >> 3 & 7),
             tWRWRDR=5 + (rwp >> 6 & 7), tWRWRDD=5 + (rwp >> 9 & 7),
             tWRRDDR=6 + delta + wrdr, tWRRDDD=6 + delta + (rwp >> 21 & 7))
    # Production v1 moved these to TCOTHP. v2 references TCOTHP2 but
    # does not specify its layout; neither stale copy is authoritative.
    if not ivy:
        t.update(tRDWRSR=6 - delta + (other >> 20 & 15), tRDWRDR=6 - delta + (other >> 12 & 15),
                 tRDWRDD=6 - delta + (other >> 16 & 15))
    if min(t.values()) <= 0:
        return None
    optional = {"tXP": other >> 5 & 7, "tXPDLL": other & 31, "tCS_OE": other >> 28,
                "tODT_OE": other >> 24 & 15, "OREFNI": rfp & 255, "tMOD": sr >> 27,
                "tZQoper": sr >> 16 & 1023}
    if 3 <= (offset := sr >> 12 & 15) <= 11:
        t["tXS"] = t["tRFC"] + offset
    if (sr & 4095) >= 128:
        t["tXSDLL"] = sr & 4095
    if len(registers) == 11:
        zq, rdimm, clock, mrs = registers[7:]
        # RDIMM command words (23c) are not DDR3 MRS commands (244).
        optional.update(tSTAB=rdimm >> 16 & 8191, tMRD_RDIMM=rdimm & 15, tMRD=mrs & 15)
        if (clock & 15) >= 2:
            t["tCKOFF"] = clock & 15
        if (zq >> 8 & 255) >= 32:
            t["tZQCS"] = zq >> 8 & 255
        if (zq & 255) >= 2:
            t["tZQCSperiod"] = (zq & 255) * 128 * t["tREFI"]
    t.update((key, value) for key, value in optional.items() if value)
    return t, {}


# Xeon E5 v4 DDR4 layout, cross-checked on the MS-7883.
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


def memory_snapshot(path, now_ms, legacy=None):
    # The service reads these once a minute.
    record = service_record(path, now_ms, ["channels", "modules", "scrambling"], 150_000)
    if record is None:
        return None
    scrambling = record["scrambling"]
    if legacy:
        timing, slots = ({device: divmod(i, 4) for i, device in enumerate(ids)} for ids in legacy)
        rows = record["channels"]
        if scrambling != [] or not isinstance(rows, list) or len(rows) > 64:
            return None
        channels = {}
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("registers"), list):
                return None
            words = row["registers"]
            count = len(words)
            parsed = channel_registers([row], timing, count)
            if not parsed or channels.keys() & parsed.keys():
                return None
            # Device 30 has only the common seven words. TCMRS is four
            # bits; don't accept DDR4's eleven words as a DDR3 payload.
            if count not in (3, 7 if row["device"] in legacy[0][4:] else 11) or (count == 11 and words[10] > 15):
                return None
            channels.update(parsed)
        modules = channel_registers(record["modules"], slots, 3)
    else:
        channels = channel_registers(record["channels"], TIMING_DEVICES, len(TIMING_REGISTERS))
        modules = channel_registers(record["modules"], MODULE_DEVICES, 3)
    if (channels is None or modules is None or not isinstance(scrambling, list) or len(scrambling) > 64
            or not all(whole(bits, 0, 7) for bits in scrambling)):
        return None
    return channels, modules, scrambling


# AMD 26094 rev 3.30 §§3.5.9–11: F2x88/8c/90/94. Tref describes a
# programmed clock/refresh pair, not a measured number of cycles.
def k8_timings(words):
    low, high, cfg, clk = words
    # DramEn, no init/self-refresh/disabled receivers, valid ratio and driven clock.
    if (cfg & 0x01003500 != 0x400 or not clk & (1 << 25) or not clk & 0x3c000000
            or clk & 0x418010f0 or low & 0xe8088008 or high & 0xff8fe08e):
        return None
    cl = {1: 2, 2: 3, 5: 2.5}.get(low & 7)
    rc, rcd, rrd, ras, rp = 7 + (low >> 4 & 15), low >> 12 & 7, low >> 16 & 7, low >> 20 & 15, low >> 24 & 7
    rwt, cwl = 1 + (high >> 4 & 7), 1 + (high >> 20 & 7)
    memclk = {0: 100, 2: 133, 5: 166, 7: 200}.get(clk >> 20 & 7)
    tref = high >> 8 & 31
    if (not cl or rc > 13 or not 2 <= rcd <= 6 or not 2 <= rrd <= 4 or ras < 5 or not 2 <= rp <= 6
            or rwt > 6 or cwl > 2 or not memclk or tref >> 3 > 2 or tref & 7 > 3):
        return None
    idle = (0, 4, 8, 16, 32, 64, 128, 256)[clk >> 16 & 7]
    timings = dict(CL=cl, tRCD=rcd, tRP=rp, tRAS=ras, tRC=rc, tRFC=9 + (low >> 8 & 15), tRRD=rrd,
                   tWR=2 + (low >> 28 & 1), tWTR=1 + (high & 1), tRWT=rwt, tCWL=cwl,
                   CR=1 + (cfg >> 28 & 1), IdleLimit=idle)
    interval, nominal = (15.6, 7.8, 3.9)[tref >> 3], (100, 133, 166, 200)[tref & 7]
    modes = dict(Idle="dynamic" if clk & (1 << 19) else "static", MemClk=f"{memclk} MHz",
                 Tref=f"{interval} us @ {nominal} MHz", AsyncLat=f"{clk & 15} ns",
                 RdPreamble=f"{2 + (clk >> 8 & 15) / 2:g} ns")
    return timings, modes


def i845_timings(pe, drt, drc):
    # Intel 82845 DDR §§3.5.17–18 vs 82845GE/PE §§3.5.1.18–19. Format rev 0,
    # initialization complete, normal operation and DDR (not SDR) are mandatory.
    if drc >> 29 != 1 or drc & 0x7f != 0x71:
        return None
    idle = drt >> (15 if pe else 16) & 7
    refresh = {1: "15.6 us", 2: "7.8 us", 3: "64 us", 7: "64 cycles"}.get(drc >> (7 if pe else 8) & 7)
    if idle > 4 or not refresh:
        return None
    modes = dict(Idle=("infinite", "0 cycles", "8 cycles", "16 cycles", "64 cycles")[idle], Tref=refresh)
    ras = drt >> 9 & 3
    if pe:
        cl, rcd, rp = drt >> 5 & 3, drt >> 2 & 3, drt & 3
        if cl == 3 or rcd not in (1, 2) or rp not in (1, 2) or drt & 0x800:
            return None
        modes["tRASmax"] = "120 us"
        return dict(CL=(2.5, 2, 1.5)[cl], tRCD=4 - rcd, tRP=4 - rp, tRAS=8 - ras), modes
    cl = drt >> 4 & 3
    if cl > 1 or ras == 3 or drc & 0x0f100000:
        return None
    return dict(CL=(2.5, 2)[cl], tRCD=3 - (drt >> 2 & 1), tRP=3 - (drt & 1), tRAS=7 - ras), modes


def k8_cpu(sysfs):
    # 1022:1102 is shared with DDR2. Check Linux's CPUID fields for every CPU.
    system = sysfs.parent if sysfs.name == "sys" else sysfs
    info = read_text(system / "proc/cpuinfo", 1 << 20)
    if not info:
        return False
    for cpu in info.split("\n\n"):
        fields = {}
        for line in cpu.splitlines():
            key, sep, value = line.partition(":")
            key = key.strip()
            if sep and key in ("vendor_id", "cpu family", "model"):
                if key in fields:
                    return False
                fields[key] = value.strip()
        if (fields.get("vendor_id") != "AuthenticAMD" or fields.get("cpu family") != "15"
                or not 4 <= (cpu_number(fields.get("model", "")) or 0) <= 0x2f):
            return False
    return True


def k8_snapshot(path, now_ms, devices):
    record = service_record(path, now_ms, ["k8"], 150_000) if path else None
    nodes = {}
    if not record or not isinstance(record["k8"], list) or not 1 <= len(record["k8"]) <= len(devices):
        return None
    for row in record["k8"]:
        if not isinstance(row, dict) or set(row) != {"slot", "registers"}:
            return None
        slot, words = row["slot"], row["registers"]
        if (not whole(slot, 0x18, 0x1f) or slot not in devices or slot in nodes or not isinstance(words, list)
                or len(words) != 4 or not all(whole(v, 0, 0xffffffff) for v in words)):
            return None
        nodes[slot] = words
    return nodes


def ddr1_config(device, expected, offsets):
    # Recheck identity on the same descriptor before reading beyond the header.
    try:
        fd = os.open(device / "config", os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode) or os.pread(fd, 4, 0) != struct.pack("<I", expected):
                return ()  # Wrong device, not a protected timing register.
            return tuple(struct.unpack("<I", os.pread(fd, 4, offset))[0] for offset in offsets)
        finally:
            os.close(fd)
    except (OSError, struct.error):
        return None


def ddr1_memory(sysfs, path, now_ms):
    def identify(addr, vendor):
        device = resolved_under(sysfs / "bus/pci/devices" / addr, sysfs)
        if device and device.name == addr and read_text(device / "vendor") == vendor:
            return device, read_text(device / "device")
        return None, None

    devices = {}
    for slot in range(0x18, 0x20):
        device, code = identify(f"0000:00:{slot:02x}.2", "0x1022")
        if code == "0x1102":
            devices[slot] = device
    sets, undecoded = [], 0
    if devices:
        if not k8_cpu(sysfs):
            return None
        nodes = {}
        for slot, device in devices.items():
            regs = ddr1_config(device, 0x11021022, (0x88, 0x8c, 0x90, 0x94))
            if regs == ():
                return None
            if regs:
                nodes[slot] = regs
        # Never splice a protected record into a direct reading.
        if not nodes:
            nodes = k8_snapshot(path, now_ms, devices)
            if not nodes:
                return dict(status="sampler_unavailable", undecoded=0, sets=[], grade=None, scrambling=None)
        for slot, regs in sorted(nodes.items()):
            decoded = k8_timings(regs)
            if decoded:
                group_channel(sets, f"00:{slot:02x}.2", *decoded)
            else:
                undecoded += 1
        source = "amd_k8"
    else:
        device, code = identify("0000:00:00.0", "0x8086")
        if code not in ("0x1a30", "0x2560"):
            return None
        regs = ddr1_config(device, int(code, 16) << 16 | 0x8086, (0x78, 0x7c))
        decoded = regs and i845_timings(code == "0x2560", *regs)
        if not decoded:
            return None
        group_channel(sets, "00:00.0", *decoded)
        source = "intel_845"
    if sets:
        return dict(source=source, type="DDR1", status="", undecoded=undecoded, sets=sets, grade=None, scrambling=None)
    return None


def controller_memory(sysfs, path, now_ms, modules):
    """Active timings from the memory controller, grouped by channels with equal values."""
    result = {"status": "unsupported", "undecoded": 0, "sets": [], "grade": None, "scrambling": None}
    if memory_type_matches("DDR1", modules):
        active = ddr1_memory(sysfs.resolve(), path, now_ms)
        if active:
            return active
    if any(m["type"] in ("DDR", "DDR1") for m in modules):
        return result
    devices = {(int(p.name[5:7], 16), read_text(p / "device").removeprefix("0x"))
               for p in entries(sysfs / "bus/pci/devices") if PCI.fullmatch(p.name)
               and read_text(p / "vendor") == "0x8086"}
    ids = {device for _, device in devices}
    legacy = next((layout for layout in DDR3_LAYOUTS if ids.intersection(layout[0])), None)
    if not legacy and not ids.intersection(TIMING_DEVICES):
        return result
    record = memory_snapshot(path, now_ms, legacy) if path else None
    if record is None:
        return {**result, "status": "sampler_unavailable"}
    channels, slots, scrambling = record
    # Match every published timing and DIMM function to this machine, not
    # just one PCI ID somewhere on another socket.
    if legacy:
        timing, dimm = ({key: divmod(i, 4) for i, key in enumerate(keys)} for keys in legacy)
    else:
        timing, dimm = TIMING_DEVICES, MODULE_DEVICES

    def present(mapping):
        return {(bus, *mapping[device]) for bus, device in devices if device in mapping}

    if not channels or not channels.keys() <= present(timing) or not slots.keys() <= present(dimm):
        return {**result, "status": "sampler_unavailable"}
    if legacy:
        result.update(source="xeon_ddr3", type="DDR3")
    rates = [m["configuredMts"] for m in modules if m["type"] == "DDR4" and m["configuredMts"]]
    rate = max(rates) if rates and len(rates) == len(modules) else None
    buses = {bus for bus, _, _ in channels}
    # Two-HA Ivy parts can enumerate unused upper channel functions.
    wide = {key[0] for key in channels if key[2] > 1 and (not legacy or
            (0xffffffff not in slots.get(key, ()) and any(m & 0x4000 for m in slots.get(key, ()))))}
    sets = []
    for place, registers in sorted(channels.items()):
        if legacy:
            populated = slots.get(place)
            if populated is None or 0xffffffff in populated:
                result["undecoded"] += 1
                continue
            if not any(m & 0x4000 for m in populated):
                continue
            decoded = ddr3_timings(registers, ivy=legacy is DDR3_LAYOUTS[1])
        else:
            decoded = channel_timings(registers)
        if decoded is None:
            result["undecoded"] += 1
            continue
        below = {}
        if rate and not legacy:
            result["grade"], below = below_minimum(decoded[0], rate, chip_width(slots.get(place, [])))
        # Large dies have two controllers with two channels each: A and B, then C and D.
        bus, controller, number = place
        each = 4 if bus in wide else 2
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


# CoreFreq x86_64 corefreq-cli -M, C locale. Match each entire heading before
# assigning its data columns. The JSON export aliases modern turnarounds as
# DDR3 and omits most Zen banks. Never parse the subsequent DIMM geometry.
CORE_ZEN = (
    ("Cha CL RCDr RCDw RP RAS RC RRDs RRDl FAW WTRs WTRl WR clRR clWW",
     "CL tRCD_RD tRCD_WR tRP tRAS tRC tRRD_S tRRD_L tFAW tWTR_S tWTR_L tWR tRDRDSCL tWRWRSCL"),
    ("CWL RTP RdWr WrRd scWW sdWW ddWW scRR sdRR ddRR drRR drWW drWR drRRD",
     "tCWL tRTP tRDWR tWRRD tWRWRSC tWRWRSD tWRWRDD tRDRDSC tRDRDSD tRDRDDD tRDRDSC_DLR tWRWRSC_DLR tWRRDSC_DLR tRRD_DLR"),
    ("REFI RFC1 RFC2 RFCsb RCPB RPPB BGS:Alt Ban Page CKE CMD GDM ECC",
     "tREFI tRFC1 tRFC2 tRFCsb tRCPB tRPPB BGS BGS_ALT Ban tRCPage tCKE CR GDM ECC"),
    ("MRD:PDA MOD:PDA WRMPR STAG PDM RDDATA WRD WRL RDL XS XP CPDED",
     "tMRD tMRD_PDA tMOD tMOD_PDA tWRMPR tSTAG PDM tRDDATA tPHYWRD tPHYWRL tPHYRDL tXS tXP tCPDED"),
)
CORE_INTEL = (
    ("Cha CL RCDr RCDw RP RAS RRDs RRDl FAW WR RTPr WTPr CWL CKE CMD",
     "CL tRCD_RD tRCD_WR tRP tRAS tRRD_S tRRD_L tFAW tWR tRTPr tWTPr tCWL tCKE CR"),
    ("sgRR dgRR drRR ddRR sgRW dgRW drRW ddRW sgWR dgWR drWR ddWR",
     "tRDRD_SG tRDRD_DG tRDRD_DR tRDRD_DD tRDWR_SG tRDWR_DG tRDWR_DR tRDWR_DD tWRRD_SG tWRRD_DG tWRRD_DR tWRRD_DD"),
    ("sgWW dgWW drWW ddWW REFI RFC XS XP CPDED GEAR ECC",
     "tWRWR_SG tWRWR_DG tWRWR_DR tWRWR_DD tREFI tRFC tXS tXP tCPDED Gear ECC"),
)
CORE_LEGACY = (
    ("Cha CL RCD RP RAS RRD RFC WR RTPr WTPr FAW B2B CWL CMD REFI",
     "CL tRCD tRP tRAS tRRD tRFC tWR tRTPr tWTPr tFAW B2B tCWL CR tREFI"),
    ("ddWR drWR srWR ddRW drRW srRW ddRR drRR srRR ddWW drWW srWW CKE ECC",
     "tWRRDDD tWRRDDR tWRRDSR tRDWRDD tRDWRDR tRDWRSR tRDRDDD tRDRDDR tRDRDSR tWRWRDD tWRWRDR tWRWRSR tCKE ECC"),
)
CORE_CHANNELS = {"Single": 1, "Dual": 2, "Triple": 3, "Quad": 4, "Six": 6, "Eight": 8, "Twelve": 12}


def corefreq_cell(timings, modes, key, value):
    if key in ("GDM", "BGS", "BGS_ALT"):
        if value not in ("ON", "OFF"):
            raise ValueError
        modes[key] = value
    elif key == "PDM":
        if not re.fullmatch(r"(?:[0-9]|1[0-5]):[FP]:[01]", value):
            raise ValueError
        modes[key] = value
    elif key == "Ban":
        m = re.fullmatch(r"R([0-9])W([0-9])", value)
        if not m:
            raise ValueError
        timings.update(tRDRDBAN=int(m[1]), tWRWRBAN=int(m[2]))
    elif key == "Gear":
        if value not in ("0", "1", "2", "4"):
            raise ValueError
        if value != "0":
            modes[key] = value
    else:
        if key == "CR":
            if not re.fullmatch("[0-3]T", value):
                raise ValueError
            value = value[:-1]
        if not re.fullmatch("[0-9]{1,7}", value) or int(value) > (1_048_575 if key == "tREFI" else 65535):
            raise ValueError
        # CoreFreq leaves unavailable fields at zero. ECC is not a timing.
        if key != "ECC" and int(value):
            timings[key] = int(value)


# Only the packaged, unprivileged helper can query the optional ryzen_smu
# device. Preserve the active P-state and every populated chip select with
# distinct refresh timings. Do not assume consecutive UMC or CS numbers.
UMC_FIELDS = frozenset("""CL tRAS tRCD_RD tRCD_WR tRP tRC CR tRRD_S tRRD_L tRRD_DLR tRTP tFAW tFAW_SLR tFAW_DLR
tCWL tWTR_S tWTR_L tWR tPPD tRCPage tRDRDDD tRDRDSD tRDRDSC tRDRDSC_DLR tRDRDSCL
tWRWRDD tWRWRSD tWRWRSC tWRWRSC_DLR tWRWRSCL tWRRD tRDWR tWRRDSC_DLR tZQCS tZQoper
tREFI tMRD tMOD tMRD_PDA tMOD_PDA tXS tDLL tALERT_CRC tALERT_PARITY tRANK_BUSY tPD
tPOWERDOWN tPRE_PD tSTAG tXP tCACSH tCPDED tCKE tRDDATA tPHYWRL tPHYRDL tPHYWRD tPARIN_LAT tWRMPR
""".split())
UMC_DDR5 = frozenset("tRCPB tRPPB tRDRDBAN tWRWRBAN tSTAGsb tRDPRE tWRPRE tRDPOST tWRPOST".split())
UMC_ZERO = frozenset("tPPD tWRRD tRDRDBAN tWRWRBAN tSTAGsb tPHYWRD tRDPOST tWRPOST".split())


def umc_memory(report, modules):
    if not report or len(report) > MAX_QUERY_BYTES or not report.isascii():
        return None
    try:
        raw = json.loads(report, object_pairs_hook=unique_keys)
        if (not isinstance(raw, dict) or set(raw) != {"version", "type", "channels"}
                or not whole(raw["version"], 1, 1) or not isinstance(raw["channels"], list)
                or not 1 <= len(raw["channels"]) <= 12):
            return None
        kind = raw["type"]
        if kind not in ("DDR4", "DDR5", "LPDDR4", "LPDDR5") or not memory_type_matches(kind, modules):
            return None
        fields = UMC_FIELDS | UMC_DDR5 if kind.endswith("5") else UMC_FIELDS
        refresh = {"tRFC1", "tRFC2", "tRFCsb", "tREFSBRD"} if kind.endswith("5") else {"tRFC1", "tRFC2", "tRFC4"}
        sets, seen = [], set()
        for ch in raw["channels"]:
            if not isinstance(ch, dict) or set(ch) != {"id", "pstate", "modes", "timings", "refresh"}:
                return None
            index, ps, modes, t, ranks = (ch[k] for k in ("id", "pstate", "modes", "timings", "refresh"))
            if (not whole(index, 0, 11) or index in seen or not whole(ps, 0, 3)
                    or modes not in ({"GDM":"ON"}, {"GDM":"OFF"}) or not isinstance(t, dict)
                    or not {"CL", "tRP", "tRCD_RD", "tRAS"} <= t.keys() <= fields
                    or not isinstance(ranks, list) or len(ranks) > 4):
                return None
            seen.add(index)
            for k, v in t.items():
                high = 2 if k == "CR" else 127 if k == "tRAS" else 63 if k in ("CL", "tRP", "tRCD_RD", "tRCD_WR") else 65535
                if not whole(v, 0 if k in UMC_ZERO else 1, high):
                    return None
            label = f"UMC{index}:P{ps}"
            if not ranks:
                group_channel(sets, label, t, modes)
            populated = set()
            for rank in ranks:
                if not isinstance(rank, dict) or not {"cs", "tRFC1"} <= rank.keys() <= refresh | {"cs"}:
                    return None
                cs = rank["cs"]
                times = {k:v for k,v in rank.items() if k != "cs"}
                if not whole(cs, 0, 3) or cs in populated or not all(whole(n, 1, 65535) for n in times.values()):
                    return None
                populated.add(cs)
                group_channel(sets, f"{label}:CS{cs}", t | times, modes)
        return dict(source="amd_umc", type=kind, status="", undecoded=0, sets=sets, grade=None, scrambling=None)
    except (ValueError, RecursionError):
        return None


def memory_type_matches(kind, modules):
    if kind == "DDR1":
        return all(m["type"] in ("", "DDR", "DDR1") for m in modules)
    kinds = ("DDR", "DDR1", "DDR2", "DDR3", "DDR4", "DDR5", "LPDDR2", "LPDDR3", "LPDDR4", "LPDDR5")
    return all(m["type"] not in kinds or m["type"] == kind for m in modules)


def group_channel(sets, label, timings, modes):
    same = next((s for s in sets if s["timings"] == timings and s["modes"] == modes), None)
    if same:
        same["channels"].append(label)
    else:
        sets.append(dict(channels=[label], timings=timings, modes=modes, chips={}, below={}))


def corefreq_memory(report, modules):
    """Return one complete provider snapshot, never a splice of two sources."""
    if not report or not report.isascii() or len(report) > MAX_QUERY_BYTES or "\0" in report:
        return None
    lines = [" ".join(line.split()) for line in report.splitlines() if line.strip()]
    starts = [i for i, line in enumerate(lines) if line.startswith("Controller #")]
    sets, undecoded, total, kind, layout = [], 0, 0, None, None
    try:
        for mc, i in enumerate(starts):
            head = lines[i].split()
            if head[:2] != ["Controller", f"#{mc}"] or mc >= 64:
                return None
            if head[2:] == ["Undefined"] and (i + 1 == len(lines) or lines[i + 1].startswith("Controller #")):
                continue
            if head[3:] != ["Channel"]:
                return None
            count = CORE_CHANNELS[head[2]]
            total += count
            match = re.fullmatch(r"^Bus Rate ?[0-9]+(?: (?:MHz|MT/s|MB/s))? Bus Speed ?[0-9]+(?: (?:MHz|MT/s|MB/s))?"
                                 r" (?:REG )?((?:LP)?DDR[2-5]) Speed ?[0-9]+(?: (?:MHz|MT/s|MB/s))?$", lines[i + 1])
            if not match or total > 64 or (kind and kind != match[1]):
                return None
            kind = match[1]
            if not memory_type_matches(kind, modules):
                return None
            i += 2
            banks = CORE_LEGACY if kind[-1] in "23" else CORE_ZEN if lines[i] == CORE_ZEN[0][0] else CORE_INTEL
            if layout and layout is not banks:
                return None
            layout = banks
            rows = [({}, {}) for _ in range(count)]
            for header, columns in banks:
                if kind.endswith("4"):
                    header, columns = header.replace("RFCsb", "RFC4"), columns.replace("tRFCsb", "tRFC4")
                if lines[i] != header:
                    return None
                i += 1
                for ch, (timings, modes) in enumerate(rows):
                    fields = lines[i].split()
                    # CoreFreq prints #%-2u%5u: channels 10/11 can touch tREFI.
                    if (ch >= 10 and columns.startswith("tREFI ")
                            and re.fullmatch(fr"#{ch}[0-9]{{5,7}}", fields[0])):
                        fields[:1] = [f"#{ch}", fields[0][3:]]
                    names = columns.split()
                    if len(fields) != len(names) + 1 or fields[0] != f"#{ch}":
                        return None
                    for key, value in zip(names, fields[1:]):
                        corefreq_cell(timings, modes, key, value)
                    i += 1
            if i < len(lines) and not lines[i].startswith(("DIMM Geometry ", "Controller #")):
                return None
            for ch, (timings, modes) in enumerate(rows):
                primary = ("CL", "tRCD" if banks is CORE_LEGACY else "tRCD_RD", "tRP", "tRAS")
                if not all(0 < timings.get(key, 0) <= 1023 for key in primary):
                    undecoded += 1
                    continue
                group_channel(sets, f"MC{mc}:{ch}", timings, modes)
    except (IndexError, KeyError, ValueError):
        return None
    if sets:
        return dict(source="corefreq", type=kind, status="", undecoded=undecoded, sets=sets, grade=None, scrambling=None)
    return None


def memory_inventory(sysfs, udevadm, controller=None):
    firmware, modules = firmware_memory(udev_memory_properties(udevadm))
    spd, unreadable = spd_memory(sysfs.resolve())
    active = controller_memory(sysfs, controller, boot_ms(), modules)
    if not active["sets"] and controller is not None and sysfs == Path("/sys"):
        active = (umc_memory(bounded_query(Path("/usr/lib/omarchy-hwinfo/umc-reader")), modules)
                  or corefreq_memory(bounded_query(Path("/usr/bin/corefreq-cli"), "-M"), modules) or active)
    return {"version": VERSION, "memory": {"firmware": firmware, "modules": modules, "spd": spd,
                                           "spdUnreadable": unreadable,
                                           "controller": active}}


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


def bmc_group(path, now_ms):
    """One opt-in, user-private management controller, never a local power domain."""
    frame = service_record(path, now_ms, ["target", "protocol", "sensors"], 120_000, private=True)
    if not frame:
        return None
    target, protocol, rows = frame["target"], frame["protocol"], frame["sensors"]
    names = {"redfish": "Redfish", "ipmi": "IPMI 2.0", "local": "Local IPMI"}
    if (not isinstance(target, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,31}", target)
            or not isinstance(protocol, str) or protocol not in names
            or not isinstance(rows, list) or len(rows) > 256):
        return None
    source = names[protocol]
    group = make_group(f"bmc:{protocol}:{target}", "bmc", f"BMC · {target} · {source}", "Management controller")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "label", "kind", "value"}:
            return None
        key, label, kind, value = row["id"], row["label"], row["kind"], row["value"]
        if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}", key) or key in seen
                or not isinstance(label, str) or not re.fullmatch(r"[ -~]{1,72}", label) or not label.strip()
                or "<" in label or ">" in label
                or kind not in ("power", "voltage", "current", "temperature", "fan", "percent")):
            return None
        if value is not None:
            low = 0 if kind in ("power", "fan", "percent") else -1e9
            high = 100 if kind == "percent" else 1e9
            if type(value) not in (float, int) or not low <= value <= high:
                return None
        seen.add(key)
        group["sensors"].append(sample(key, label, kind, value, "bmc", f"{source} / {key}"))
    if not rows:
        group["sensors"].append(sample("bmc/telemetry", "BMC telemetry", "availability", None, "bmc", source))
    for sensor in group["sensors"]:
        sensor["sampleMs"] = frame["sampled_ms"]
    return group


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
        label = memory_label(label)
        if label.lower().replace(".", "") in {
                "to be filled by oem", "default string", "system product name", "system manufacturer",
                "base board product name", "base board manufacturer", "baseboard product name", "baseboard manufacturer"}:
            return ""
        return label
    vendor = usable(identity[0]) or usable(read_text(dmi / "sys_vendor"))
    product = usable(identity[1]) or usable(read_text(dmi / "product_name"))
    if product.lower().startswith(vendor.lower() + " "):
        return product
    return clean(f"{vendor} {product}")


def board_monitor(root, driver, device, slot):
    # This exact hwmon provider is an onboard, DMI-matched USB device.
    # Let the kernel choose the board-specific offsets, not the USB product ID.
    if driver == "msi_mystic_light":
        return True
    # The NCT6694 is itself a USB multifunction Super I/O. Require the
    # hwmon child, not a peripheral on the chip's downstream I2C bus.
    parts = device.relative_to(root).parts
    if "power_supply" in parts:
        return False
    if any(re.fullmatch(r"usb[0-9]+", part) for part in parts):
        return (driver == "nct6694" and resolved_under(device / "driver", root)
                == root / "bus/platform/drivers/nct6694-hwmon")
    bus = ""
    if slot:
        parent = next(p for p in (device, *device.parents) if p.name == slot)
        bus = read_text(parent / "class").lower() if parent.is_relative_to(root) else ""
        if not re.fullmatch(r"0x(?:060[01]|0c05|1180|0880)[0-9a-f]{2}", bus):
            return False
    if driver in BOARD_DRIVERS or re.fullmatch(r"it8[67][0-9]{2}[ef]?", driver) or BOARD_THERMAL.fullmatch(driver):
        return True
    if driver in SHARED_MONITORS:
        return bus.startswith("0x0c05") or device.parent == root / "devices/platform"
    # Some vendor kernels publish a different chip name. Require the actual
    # bound platform driver, never a substring of the device path or DMI.
    bound = resolved_under(device / "driver", root)
    if bound is None:
        return False
    if bound.parent == root / "bus/i2c/drivers":
        return bus.startswith("0x0c05") and bound.name in VRM_DRIVERS
    return bound.parent == root / "bus/platform/drivers" and bound.name.replace("-", "_") in BOARD_DRIVERS


def hwmon_devices(root):
    """Index by the directory owning the ABI to coalesce class aliases."""
    chips = {}
    for entry in entries(root / "class/hwmon"):
        if not re.fullmatch(r"hwmon[0-9]+", entry.name):
            continue
        path = resolved_under(entry, root)
        if path is None or path in chips:
            continue
        device = resolved_under(path / "device", root)
        if not device:
            if path.parent == root / "class/hwmon":
                device = path
            else:
                # NVMe can place hwmonN directly under the device.
                device = path.parent.parent if path.parent.name == "hwmon" else path.parent
        if device == root or not device.is_relative_to(root):
            continue
        # hwmon_device_register() leaves name and all readings on the physical
        # device. Never mix those files into a named modern class device.
        if not (path / "name").exists():
            path = device
        name = read_text(path / "name")
        if name:
            chips[path] = (name, device)
    return chips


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
    used = value("memory.used", 0, 1e9)
    usage = vram_row(used, value("memory.total", 1, 1e9),
                     "nvidia-smi/memory.used / memory.total")
    if usage:
        yield usage
        yield sample("gpu/vram_used", "VRAM allocated", "mib", used, "reading", "nvidia-smi/memory.used")


def amd_rows(device):
    for key, title in (("gpu_busy_percent", "GPU utilization"), ("mem_busy_percent", "Memory controller load")):
        percent, _ = read_int(device / key)
        if percent is not None and 0 <= percent <= 100:
            yield sample(key, title, "percent", percent, "reading", "amdgpu/" + key)
    for pool, label in (("vram", "VRAM allocated"), ("vis_vram", "CPU-visible VRAM allocated"), ("gtt", "GTT allocated")):
        key = f"mem_info_{pool}_used"
        used, total = read_int(device / key)[0], read_int(device / f"mem_info_{pool}_total")[0]
        if used is None or total is None or total <= 0 or not 0 <= used <= total:
            continue
        if pool == "vram":
            yield vram_row(used, total, "amdgpu/mem_info_vram_used / mem_info_vram_total")
        yield sample(f"gpu/{pool}_used", label, "mib", used / 2**20, "reading", "amdgpu/" + key)
    # An active DPM level is a driver power state, not a measured frequency.
    for suffix, label in (("socclk", "SoC"), ("fclk", "Fabric"), ("dcefclk", "Display"), ("vclk", "Video"),
                          ("dclk", "Decoder"), ("vclk1", "Video 1"), ("dclk1", "Decoder 1")):
        key = "pp_dpm_" + suffix
        marked = [line for line in read_text(device / key, 4096).splitlines() if "*" in line]
        if len(marked) == 1:
            active = re.fullmatch(r"\s*(?:[0-9]+|S):\s*([0-9]{1,5})\s*MHz\s*\*\s*", marked[0], re.I)
            if active:
                yield sample(key, f"{label} clock (DPM)", "clock", int(active[1]), "reading", "amdgpu/" + key)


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
    products = {}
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
            if collector.hardware is None and vendor == "0x1002":
                rev = read_text(device / "revision").lower()
                if product := collector.amd_names.get((code, rev)):
                    products[slot] = {"Product": product}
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
                if collector.hardware is None:
                    fields = products.setdefault(slot, {})
                    if name not in ("", "N/A", "[Not Supported]"):
                        fields["Product"] = group["label"]
                    total = nvidia_value(card["memory.total"], 1, 1e9)
                    used = nvidia_value(card["memory.used"], 0, 1e9)
                    if total and (used is None or used <= total):
                        fields["VRAM"] = f"{total:.0f} MiB"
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
    return products


def add_power_totals(power, hardware):
    """Select one primary channel per device before merging CPU groups."""
    gpus, packages, platform = {}, {}, {}

    def choose(target, key, group, row):
        # A readable alias beats a missing one. Prefer direct input, then MSR over MMIO.
        value = row["value"]
        rank = (value is None or value < 0, row["method"] != "reading",
                group["id"].startswith("powercap:intel-rapl-"), group["id"])
        if key not in target or rank < target[key][0]:
            target[key] = (rank, row)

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
            rank, row = devices[key]
            if rank[0]:
                return None, row["status"] or "unavailable"
            watts += row["value"]
        return watts, ""

    if gpus:
        gpu, status = total(gpus)
        source = f"GPU × {len(gpus)}"
        summary = make_group("graphics:power", "gpu_summary", "Graphics Summary", source)
        summary["sensors"].append(sample("total/gpu", "Total GPU Power Draw", "power", gpu, "sum", source, status))
        power.append(summary)
    if platform and not platform["psys"][0][0]:
        # PSys is a platform measurement, never another term in the component sum.
        row = platform["psys"][1]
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


def cpu_fields(path):
    """Keep x86 identifiers in the same processor record, separate from the brand."""
    fields = {}
    try:
        with path.open("rb") as handle:
            data = handle.read(65536).decode("utf-8", errors="replace")
    except OSError:
        return fields
    for line in itertools.islice(data.splitlines(), 128):
        key, sep, value = line.partition(":")
        key = key.strip()
        if "vendor_id" in fields and (not line.strip() or key == "processor"):
            break
        if sep:
            fields.setdefault(key, value.strip())
    return fields


# Only advertise extensions reported by Linux, not inferred from a model number.
CPU_FEATURES = {
    "mmx": "MMX", "sse": "SSE", "sse2": "SSE2", "pni": "SSE3",
    "ssse3": "SSSE3", "sse4_1": "SSE4.1", "sse4_2": "SSE4.2", "sse4a": "SSE4A",
    "aes": "AES", "pclmulqdq": "PCLMULQDQ", "avx": "AVX", "avx2": "AVX2",
    "avx512f": "AVX-512F", "avx512bw": "AVX-512BW", "avx512vl": "AVX-512VL", "avx512_vnni": "AVX-512VNNI",
    "avx_vnni": "AVX-VNNI", "fma": "FMA", "fma4": "FMA4", "f16c": "F16C",
    "bmi1": "BMI1", "bmi2": "BMI2", "sha_ni": "SHA", "amx_tile": "AMX-TILE",
    "vmx": "VT-x", "svm": "AMD-V", "lm": "x86-64",
}


def cpu_number(raw, maximum=999999):
    if re.fullmatch(r"[0-9]{1,6}", raw) and int(raw) <= maximum:
        return int(raw)


def cpu_records(path):
    fields = None
    for line in read_text(path, 16 << 20).splitlines():
        key, sep, value = line.partition(":")
        key = key.strip()
        if not line.strip() or key == "processor":
            if fields is not None:
                yield fields
            fields = {} if key == "processor" else None
        if sep and fields is not None:
            fields.setdefault(key, value.strip())
    if fields is not None:
        yield fields


def cpu_caches(base, online, members):
    # Each index is repeated under every sibling. A level alone cannot identify
    # an instance: hybrid cores and multiple dies can have different geometries.
    seen, counts = set(), {}
    for n in sorted(members):
        for entry in entries(base / f"cpu{n}/cache")[:32]:
            if not re.fullmatch(r"index[0-9]{1,3}", entry.name) or not resolved_under(entry, base):
                continue
            level = cpu_number(read_text(entry / "level"), 8)
            kind = read_text(entry / "type")
            if not level or kind not in ("Instruction", "Data", "Unified"):
                continue
            sharing = frozenset(cpu_numbers(read_text(entry / "shared_cpu_list", 4096))) & online
            key = level, kind, sharing
            if n not in sharing or not sharing <= members or key in seen:
                continue
            match = re.fullmatch(r"([0-9]{1,9})([KMG])", read_text(entry / "size"))
            if not match:
                continue
            size = int(match[1]) << (10 * "KMG".index(match[2]))
            if not 1 <= size <= 1 << 30:
                continue
            ways = cpu_number(read_text(entry / "ways_of_associativity"), 65536) or 0
            line = cpu_number(read_text(entry / "coherency_line_size"), 65536) or 0
            shape = level, kind, size, ways, line, len(sharing)
            seen.add(key)
            counts[shape] = counts.get(shape, 0) + 1
    return [dict(level=level, type=kind, sizeKiB=size, ways=ways or None, lineBytes=line or None,
                 sharedThreads=sharing, count=count)
            for (level, kind, size, ways, line, sharing), count in sorted(counts.items())[:32]]


def cpu_packages(sysfs, cpuinfo):
    base = sysfs / "devices/system/cpu"
    online = set(cpu_numbers(read_text(base / "online", 4096) or read_text(base / "present", 4096)))
    records = {}
    for fields in cpu_records(cpuinfo):
        n = cpu_number(fields.get("processor", ""))
        if n is not None and len(records) < 4096:
            records.setdefault(n, fields)
    if not online:
        online = set(records)
    packages = {}
    for n in sorted(online):
        path = base / f"cpu{n}/topology"
        fields = records.get(n, {})
        socket = cpu_number(read_text(path / "physical_package_id") or fields.get("physical id", ""))
        if socket is None:
            continue
        die = cpu_number(read_text(path / "die_id"))
        core = cpu_number(read_text(path / "core_id") or fields.get("core id", ""))
        packages.setdefault(socket, {})[n] = (die, core)
    result = []
    for socket, topology in sorted(packages.items())[:64]:
        fields = next((records[n] for n in topology if n in records), {})
        dies = {d for d, _ in topology.values()}
        cores = set(topology.values())
        flags = set(fields.get("flags", "").split())
        microcode = fields.get("microcode", "")
        result.append(dict(socket=socket, name=clean(fields.get("model name", "")),
                           vendor=clean(fields.get("vendor_id", ""), 32),
                           family=cpu_number(fields.get("cpu family", ""), 270),
                           model=cpu_number(fields.get("model", ""), 255),
                           stepping=cpu_number(fields.get("stepping", ""), 15),
                           microcode=microcode if re.fullmatch(r"0x[0-9a-fA-F]{1,16}", microcode) else "",
                           features=[v for k, v in CPU_FEATURES.items() if k in flags],
                           threads=len(topology), dies=len(dies) if None not in dies else None,
                           cores=len(cores) if all(c is not None for _, c in cores) else None,
                           caches=cpu_caches(base, online, set(topology))))
    return result


def cpu_identity(fields):
    brand = clean(fields.get("model name") or fields.get("Processor") or fields.get("Hardware", ""))
    vendor = fields.get("vendor_id")
    fallback = {"GenuineIntel": "Intel CPU", "AuthenticAMD": "AMD CPU"}.get(vendor)

    def number(key, maximum):
        raw = fields.get(key, "")
        if re.fullmatch(r"[0-9]{1,3}", raw) and int(raw) <= maximum:
            return int(raw)

    family, model, stepping = number("cpu family", 270), number("model", 255), number("stepping", 15)
    if not fallback or family is None or model is None:
        return brand
    suffix = f" · {vendor} family {family} model {model}"
    if stepping is not None:
        suffix += f" stepping {stepping}"
    # Leave room for a six-digit physical package prefix on multi-socket hosts.
    return (brand or fallback)[:99 - len(suffix)].rstrip() + suffix


def pci_device_names(system, wanted):
    """Read only device names under their own vendor, never subsystem/board lines."""
    names = {}
    for directory in ("usr/share/hwdata", "usr/share/misc", "usr/share", "var/lib/pciutils"):
        database = read_text(system / directory / "pci.ids", 4 << 20)
        if not database:
            continue
        vendor = ""
        for line in database.splitlines():
            if not line or line.startswith("#"):
                continue
            if not line.startswith("\t"):
                vendor = line[:4].lower() if line[4:5] == " " else ""
            elif line[5:6] == " " and not line.startswith("\t\t"):
                key = f"{vendor}:{line[1:5].lower()}"
                if key in wanted:
                    names[key] = clean(line[6:240])
        break
    return names


# Conservative shared families for common bridges on systems without hwdata.
PCI_FAMILIES = {
    "1022:1100": "K8 HyperTransport", "1022:1101": "K8 Address Map",
    "1022:1102": "K8 DRAM Controller", "1022:1103": "K8 Miscellaneous Control",
    "8086:1a30": "845 (Brookdale) host bridge", "8086:2560": "845G/GL/GE/PE MCH",
    "8086:2570": "865G/PE/P MCH", "8086:2578": "875P/E7210 MCH",
    "8086:2440": "82801BA LPC", "8086:2480": "82801CA LPC",
    "8086:24c0": "ICH4/ICH4-L LPC", "8086:24cc": "ICH4-M LPC",
    "8086:24d0": "ICH5/ICH5R LPC", "8086:24dc": "ICH5 LPC",
    "8086:2443": "82801BA/BAM SMBus", "8086:2483": "82801CA/CAM SMBus",
    "8086:24c3": "ICH4/ICH4-L/ICH4-M SMBus", "8086:24d3": "ICH5/ICH5R SMBus",
    "8086:27b8": "ICH7 LPC", "8086:2810": "ICH8/R LPC", "8086:29a0": "P965/G965 MCH",
    "8086:1d40": "C600/X79 LPC", "8086:1d41": "C600/X79 LPC", "8086:1d22": "C600/X79 SMBus",
    "8086:0e00": "Xeon E7 v2/Xeon E5 v2/Core i7 DMI2", "8086:8d22": "C610/X99 SMBus",
    "8086:7a84": "Z690 eSPI", "8086:7a04": "Z790 eSPI", "1002:438d": "SB600 LPC",
    "1002:439d": "SB7x0/SB8x0/SB9x0 LPC", "1002:4385": "SBx00 SMBus",
    "1022:780b": "FCH SMBus", "1022:780e": "FCH LPC", "1022:790b": "FCH SMBus",
    "1022:790e": "FCH LPC", "1022:1450": "Family 17h (00h-0fh) Root Complex",
    "1022:1480": "Starship/Matisse Root Complex", "1022:14d8": "Raphael/Granite Ridge Root Complex",
}


def platform_identity(sysfs):
    """Representative PCI functions in BDF order, not a retail chipset or DIMM inference."""
    devices = {}
    roles = {"0601": "ISA bridge", "0c05": "SMBus", "0600": "host bridge"}
    for path in entries(sysfs / "bus/pci/devices"):
        if not PCI.fullmatch(path.name) or int(path.name[8:10], 16) > 31 or not resolved_under(path, sysfs):
            continue
        code = read_text(path / "class").lower()
        role = roles.get(code[2:6])
        if not role or role in devices or not re.fullmatch(r"0x[0-9a-f]{6}", code):
            continue
        vendor = read_text(path / "vendor").lower()
        device = read_text(path / "device").lower()
        if vendor in ("0x8086", "0x1022", "0x1002") and re.fullmatch(r"0x[0-9a-f]{4}", device) and device != "0xffff":
            devices[role] = f"{vendor[2:]}:{device[2:]}"
    if not devices:
        return "", ""
    system = sysfs.parent if sysfs.name == "sys" else sysfs
    names = pci_device_names(system, set(devices.values()))

    def describe(role):
        key = devices[role]
        brand = "Intel" if key.startswith("8086:") else "AMD"
        fallback = "C610/X99 LPC" if key.startswith("8086:8d4") else PCI_FAMILIES.get(key, role)
        title = names.get(key) or fallback
        return clean(f"{brand} {title}", 54).rstrip() + f" [{key}]"

    primary = next(role for role in roles.values() if role in devices)
    extra = []
    if "host bridge" in devices and primary != "host bridge":
        extra.append(describe("host bridge"))
    if primary == "ISA bridge" and "SMBus" in devices:
        extra.append(f"SMBus [{devices['SMBus']}]")
    return describe(primary), " · ".join(extra)


def with_identity(title, suffix):
    if not suffix or not title:
        return title or suffix
    return title[:117 - len(suffix)].rstrip() + " · " + suffix


# Static inventory is independent of live sensor groups and DIMM probing. Only
# request named attributes; never dump uevent, DMI tables or driver records.
_HW_PRIVATE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|"
                         r"(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}|^(?:enx|wlx)?[0-9a-f]{12,}$", re.I | re.ASCII)
_HW_EMPTY = {"unknown", "none", "n/a", "not specified", "default string", "to be filled by o.e.m.",
             "to be filled by oem", "system product name", "system manufacturer", "system version",
             "base board product name"}


def _hw_bytes(root, file, limit=4096):
    # Resolve class/bus links inside the supplied tree. Attribute files must be
    # regular, not symlinks to private files, devices or blocking FIFOs.
    parent = resolved_under(file.parent, root)
    if not parent or parent == root:
        return b""
    path = parent / file.name
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return b""
        flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return b""
            data = handle.read(limit + 1)
        return data if len(data) <= limit else b""
    except OSError:
        return b""


def _hw_number(raw, low, high):
    if re.fullmatch(r"[0-9]{1,20}", raw) and low <= int(raw) <= high:
        return int(raw)
    return None


def _hw_system(root, read):
    dmi = root / "class/dmi/id"
    types = ("", "", "", "Desktop", "Low profile desktop",
             "Pizza box", "Mini tower", "Tower", "Portable", "Laptop",
             "Notebook", "Handheld", "Docking station", "All-in-one", "Subnotebook",
             "Space-saving", "Lunch box", "Main server chassis", "Expansion chassis", "Subchassis",
             "Bus expansion chassis", "Peripheral chassis", "RAID chassis", "Rack mount", "Sealed-case PC",
             "Multi-system chassis", "CompactPCI", "AdvancedTCA", "Blade", "Blade enclosure",
             "Tablet", "Convertible", "Detachable", "IoT gateway", "Embedded PC",
             "Mini PC", "Stick PC")
    chassis = _hw_number(read(dmi, "chassis_type"), 3, len(types) - 1)
    return {"Manufacturer": read(dmi, "sys_vendor"), "Product": read(dmi, "product_name"),
            "Family": read(dmi, "product_family"), "Version": read(dmi, "product_version"),
            "Chassis vendor": read(dmi, "chassis_vendor"), "Chassis type": types[chassis] if chassis else "",
            "Chassis version": read(dmi, "chassis_version"),
            "Device tree model": read(root, "firmware/devicetree/base/model")}


def _hw_board(root, read):
    dmi = root / "class/dmi/id"
    efi = resolved_under(root / "firmware/efi", root)
    return {"Board vendor": read(dmi, "board_vendor"), "Board": read(dmi, "board_name"),
            "Board version": read(dmi, "board_version"), "BIOS vendor": read(dmi, "bios_vendor"),
            "BIOS version": read(dmi, "bios_version"), "BIOS date": read(dmi, "bios_date"),
            "BIOS release": read(dmi, "bios_release"), "EC firmware": read(dmi, "ec_firmware_release"),
            "Boot mode": "UEFI" if efi and efi != root and efi.is_dir() else ""}


def _hw_token(raw):
    return raw if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]{0,63}", raw) else ""


def _hw_scaled(n, decimals, unit):
    whole, fraction = divmod(n, 10 ** decimals)
    return f"{whole}.{fraction:0{decimals}d}".rstrip("0").rstrip(".") + " " + unit


def _hw_ranges(numbers):
    out = []
    for _, group in itertools.groupby(enumerate(numbers), lambda pair: pair[1] - pair[0]):
        ids = [n for _, n in group]
        out.append(str(ids[0]) if len(ids) == 1 else f"{ids[0]}-{ids[-1]}")
    return ", ".join(out)


def _hw_cpu(root, read, paths):
    cpu = root / "devices/system/cpu"
    system = root.parent if root.name == "sys" else root
    fields, info = {}, {}
    if not (system / "proc").is_symlink():
        data = _hw_bytes(system, system / "proc/cpuinfo", 16 << 20)
        for line in data.decode("utf-8", errors="replace").split("\n", 128)[:128]:
            key, sep, value = line.partition(":")
            key = key.strip()
            if not line.strip() or (key == "processor" and key in info):
                break
            if sep:
                info[key] = value.strip()
    flags = info.get("flags", "").split()
    names = (("vmx", "VT-x"), ("svm", "AMD-V"), ("hypervisor", "Hypervisor"))
    fields["Virtualization flags"] = ", ".join(label for flag, label in names if flag in flags)
    address = info.get("address sizes", "")
    if re.fullmatch(r"(?:[1-5][0-9]|6[0-4]) bits physical, (?:[1-5][0-9]|6[0-4]) bits virtual", address):
        fields["Address sizes"] = address
    if _hw_number(info.get("CPU architecture", ""), 1, 99):
        fields["CPU architecture"] = info["CPU architecture"]
    switch = {"0": "Disabled", "1": "Enabled"}
    fields["SMT active"] = switch.get(read(cpu, "smt/active"))
    fields["Boost"] = switch.get(read(cpu, "cpufreq/boost"))
    fields["Intel Turbo"] = {"0": "Enabled", "1": "Disabled"}.get(read(cpu, "intel_pstate/no_turbo"))
    fields["Intel P-state"] = _hw_token(read(cpu, "intel_pstate/status"))
    fields["AMD P-state"] = _hw_token(read(cpu, "amd_pstate/status"))
    for key, file in (("Intel minimum performance", "intel_pstate/min_perf_pct"),
                      ("Intel maximum performance", "intel_pstate/max_perf_pct")):
        if (n := _hw_number(read(cpu, file), 0, 100)) is not None:
            fields[key] = f"{n}%"
    yield "cpu", "CPU capabilities and control", fields

    # Group policies only if every observed control and limit matches.
    groups = {}
    policies = [(n, p) for p in paths("devices/system/cpu/cpufreq") if p.name.startswith("policy")
                and (n := _hw_number(p.name[6:], 0, 999999)) is not None]
    for policy, path in sorted(policies):
        values = {"Driver": _hw_token(read(path, "scaling_driver")),
                  "Governor": _hw_token(read(path, "scaling_governor")),
                  "Energy preference": _hw_token(read(path, "energy_performance_preference"))}
        for key, file in (("Base frequency", "base_frequency"), ("Hardware minimum", "cpuinfo_min_freq"),
                          ("Hardware maximum", "cpuinfo_max_freq"), ("Policy minimum", "scaling_min_freq"),
                          ("Policy maximum", "scaling_max_freq"), ("Firmware limit", "bios_limit"),
                          ("AMD P-state maximum", "amd_pstate_max_freq")):
            if n := _hw_number(read(path, file), 1, 100_000_000):
                values[key] = _hw_scaled(n, 3, "MHz")
        values["Boost"] = switch.get(read(path, "boost"))
        if any(values.values()):
            groups.setdefault(tuple(values.items()), []).append(policy)
    for values, ids in groups.items():
        yield "cpu", "CPU frequency policy", {"Policies": _hw_ranges(ids), **dict(values)}


def _hw_capacity(size):
    for div, unit in ((1 << 40, "TiB"), (1 << 30, "GiB"), (1 << 20, "MiB"), (1 << 10, "KiB")):
        if size >= div:
            if not size % div:
                return f"{size // div} {unit}"
            return f"{_hw_scaled(size * 100 // div, 2, unit)} ({size} B)"
    return f"{size} B"


def _hw_driver(root, read, device):
    path = resolved_under(device / "driver", root)
    if not path or path == root or path.name == "driver" or not _hw_token(path.name):
        return {}
    version = read(path, "module/version") or read(root, f"module/{path.name.replace('-', '_')}/version")
    return {"Driver": path.name, "Driver version": version}


def _hw_awake(read, device, *, cached=False):
    # Suppress link and driver probes during runtime suspend or a transition.
    for file, active in (("power/runtime_status", "active"), ("power_state", "D0")):
        if os.path.lexists(device / file):
            status = read(device, file)
            # Class-only objects often have no PM driver. This is not suspend.
            if status != active and not (cached and active == "active" and status == "unsupported"):
                return False
    return True


_HW_SLOT = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.[0-7]")


def _hw_pci_devices(root, read, paths, pci):
    slots = {p.name: p for p in pci}
    cards = {}
    for card in paths("class/drm"):
        if re.fullmatch(r"card[0-9]{1,5}", card.name):
            dev = resolved_under(card / "device", root)
            if dev and _HW_SLOT.fullmatch(dev.name):
                slots.setdefault(dev.name, dev)
                cards[dev.name] = card
    controllers = {"0100": "SCSI controller", "0101": "IDE controller", "0104": "RAID controller",
                   "0106": "SATA controller", "0107": "SAS controller"}
    roles = {"0200": "Ethernet controller", "0280": "Network controller", "0401": "Audio controller",
             "0403": "Audio controller", "0400": "Multimedia controller", "0480": "Multimedia controller",
             "0600": "Host bridge", "0601": "ISA bridge", "0805": "SD host controller", "0c03": "USB controller",
             "0c05": "SMBus controller", "0c80": "Serial bus controller", "1180": "Signal processor",
             "1200": "Accelerator"}
    for address, path in sorted(slots.items()):
        code = read(path, "class").lower()
        if (not code and address in cards) or display_class(code):
            kind, title = "gpu", GPU_VENDORS.get(read(path, "vendor").lower(), "PCI") + " GPU"
        elif not re.fullmatch(r"0x[0-9a-f]{6}", code):
            continue
        elif code.startswith("0x01"):
            kind = "storage"
            title = "NVMe controller" if code == "0x010802" else controllers.get(code[2:6], "Storage controller")
        elif code[2:6] in roles:
            kind, title = "pci", roles[code[2:6]]
        else:
            continue
        yield kind, f"{title} {address}", path, code, cards.get(address)


def _hw_compute(read, paths, devices):
    # KFD location_id packs bus/device/function, not the domain or a DRM index.
    def number(data, key, high=65535):
        hits = [p for p in map(str.split, data.splitlines()) if p and p[0] == key]
        if len(hits) == 1 and len(hits[0]) == 2:
            return _hw_number(hits[0][1], 0, high)

    nodes = "class/kfd/kfd/topology/nodes"
    cards = {}
    for node in paths(nodes):
        if _hw_number(node.name, 0, 65535) is None:
            continue
        raw = read(node, "properties")
        domain, loc, vendor, code = (number(raw, key) for key in ("domain", "location_id", "vendor_id", "device_id"))
        if None in (domain, loc, code) or vendor != 0x1002:
            continue
        slot = f"{domain:04x}:{loc >> 8:02x}:{(loc >> 3) & 31:02x}.{loc & 7}"
        cards[slot] = None if slot in cards else (node, raw, code)
    for kind, _, device, _, _ in devices:
        info = cards.get(device.name)
        if kind != "gpu" or not info:
            continue
        node, raw, code = info
        if (code in (0, 65535) or read(device, "vendor") != "0x1002" or
                read(device, "device").lower() != f"0x{code:04x}" or not _hw_awake(read, device)):
            continue
        fields = {}
        if target := number(raw, "gfx_target_version", 999999):
            fields["GFX target version"] = str(target)
        simds, per = number(raw, "simd_count"), number(raw, "simd_per_cu", 128)
        if simds and per and simds % per == 0:
            fields.update({"Compute units": str(simds // per), "SIMDs per CU": str(per)})
        if (wave := number(raw, "wave_front_size", 64)) in (32, 64):
            fields["Wavefront size"] = str(wave)
        banks = set()
        for bank in paths(f"{nodes}/{node.name}/mem_banks"):
            if _hw_number(bank.name, 0, 65535) is None:
                continue
            data = read(bank, "properties")
            if number(data, "heap_type", 5) in (1, 2):  # public/private framebuffer, not system RAM
                banks.add((number(data, "width", 65536), number(data, "mem_clk_max", 100000)))
        if len(banks) == 1:
            width, clock = banks.pop()
            if width:
                fields["VRAM bus width"] = f"{width} bits"
            if clock:
                fields["Memory clock maximum"] = f"{clock} MHz"
        yield "gpu", f"AMD compute {device.name}", fields


def _hw_gpu(read, path, card):
    fields = {"Product": read(path, "product_name"), "Boot display": {"0": "No", "1": "Yes"}.get(read(path, "boot_vga"))}
    for key, file in (("VRAM", "mem_info_vram_total"), ("GTT", "mem_info_gtt_total"),
                      ("CPU-visible VRAM", "mem_info_vis_vram_total")):
        if n := _hw_number(read(path, file), 1, 1 << 60):
            fields[key] = _hw_capacity(n)
    fields["VRAM vendor"] = read(path, "mem_info_vram_vendor")
    fields["VBIOS"] = read(path, "vbios_version")
    fields["VBIOS build"] = read(path, "vbios_build")
    # These are state tables, not live clocks. Ignore the selected-state marker.
    for key, file in (("Core clock states", "pp_dpm_sclk"), ("Memory clock states", "pp_dpm_mclk"),
                      ("SoC clock states", "pp_dpm_socclk"), ("Fabric clock states", "pp_dpm_fclk")):
        states = []
        for line in read(path, file).split("\n"):
            found = re.fullmatch(r"[0-9]{1,3}:[ \t]*([0-9]{1,6})[ \t]*[Mm][Hh][Zz](?:[ \t]*\*)?", line.strip())
            if found and (mhz := _hw_number(found[1], 1, 100000)) and mhz not in states:
                states.append(mhz)
        if states:
            fields[key] = ", ".join(map(str, states)) + " MHz"
    if card:
        for key, file in (("GT minimum", "gt_RPn_freq_mhz"), ("GT efficient", "gt_RP1_freq_mhz"),
                          ("GT maximum", "gt_RP0_freq_mhz"), ("GT boost", "gt_boost_freq_mhz")):
            if n := _hw_number(read(card, file), 1, 100000):
                fields[key] = f"{n} MHz"
    return fields


def _hw_pci(root, read, devices, requested, products=None):
    for kind, title, path, code, card in devices:
        if kind != requested:
            continue
        fields = {}
        for key, vid, did in (("PCI ID", "vendor", "device"), ("Subsystem ID", "subsystem_vendor", "subsystem_device")):
            vendor, device = read(path, vid).lower(), read(path, did).lower()
            if vendor != "0x0000" and all(re.fullmatch(r"0x[0-9a-f]{4}", x) and x != "0xffff" for x in (vendor, device)):
                fields[key] = f"{vendor[2:]}:{device[2:]}"
        rev = read(path, "revision").lower()
        if re.fullmatch(r"0x[0-9a-f]{2}", rev):
            fields["Revision"] = rev
        fields["PCI class"] = code
        fields.update(_hw_driver(root, read, path))
        status = read(path, "power/runtime_status")
        if status in ("active", "suspended", "suspending", "resuming", "unsupported", "error"):
            fields["Runtime power"] = status
        if _hw_awake(read, path):
            for key, prefix in (("PCIe current", "current"), ("PCIe maximum", "max")):
                speed = read(path, f"{prefix}_link_speed")
                width = read(path, f"{prefix}_link_width")
                parts = []
                if match := re.fullmatch(r"(2\.5|(?:5|8|16|32|64|128)(?:\.0)?) GT/s(?: PCIe)?", speed):
                    parts.append(match[1] + " GT/s")
                if width in ("1", "2", "4", "8", "12", "16", "32"):
                    parts.append("x" + width)
                fields[key] = " ".join(parts)
            if kind == "gpu":
                fields.update((products or {}).get(path.name, {}))
                fields.update((k, v) for k, v in _hw_gpu(read, path, card).items() if v)
        yield kind, title, fields


def _hw_edid(data):
    # Only decode the checksummed base block and its model descriptor, never
    # the numeric serial, serial descriptor or arbitrary strings/extensions.
    b = data[:128]
    if (len(b) != 128 or b[:8] != bytes.fromhex("00 ff ff ff ff ff ff 00") or sum(b) % 256
            or b[18] != 1 or b[19] > 4):
        return {}
    fields = {"EDID": f"1.{b[19]}"}
    code = int.from_bytes(b[8:10], "big")
    letters = [(code >> shift) & 31 for shift in (10, 5, 0)]
    if code < 0x8000 and all(1 <= n <= 26 for n in letters):
        fields["Manufacturer"] = "".join(chr(64 + n) for n in letters)
    fields["Product code"] = f"0x{int.from_bytes(b[10:12], 'little'):04x}"
    for start in range(54, 126, 18):
        desc = b[start:start + 18]
        if desc[:5] == b"\0\0\0\xfc\0":
            model = re.split(rb"[\x00\n]", desc[5:], maxsplit=1)[0]
            if all(32 <= v <= 126 for v in model):
                fields["Model"] = model.decode("ascii")
                break
    if 1 <= b[17] <= 120:
        fields["Model year" if b[16] == 255 else "Manufacture year"] = str(1990 + b[17])
    if b[21] and b[22]:
        fields["Size"] = f"{b[21]} x {b[22]} cm"
    depth = (b[20] >> 4) & 7
    if b[19] == 4 and b[20] & 0x80 and 1 <= depth <= 6:
        fields["Digital input depth"] = f"{4 + depth * 2} bits per channel"
    d = b[54:72]
    h, v = d[2] + ((d[4] >> 4) << 8), d[5] + ((d[7] >> 4) << 8)
    if any(d[:2]) and not d[17] & 128 and h and v:
        fields["First detailed timing"] = f"{h}x{v}"
    return fields


def _hw_displays(root, read, paths):
    for path in paths("class/drm"):
        match = re.fullmatch(r"(card[0-9]{1,5})-[A-Za-z0-9-]{1,40}-[0-9]{1,5}", path.name)
        if not match:
            continue
        card = root / "class/drm" / match[1]
        devices = [resolved_under(p, root) for p in (path, path / "device", card, card / "device")]
        if (any(p and p != root and not _hw_awake(read, p, cached=True) for p in devices)
                or read(path, "status") != "connected"):
            continue
        fields = {"Status": "connected"}
        enabled = read(path, "enabled")
        if enabled in ("enabled", "disabled"):
            fields["Enabled"] = enabled
        fields.update(_hw_edid(_hw_bytes(root, path / "edid", 32768)))
        seen, modes, number = set(), "", 1
        for mode in map(str.strip, read(path, "modes").split("\n")):
            res = re.fullmatch(r"([1-9][0-9]{0,4})x([1-9][0-9]{0,4})i?", mode)
            if not res or int(res[1]) > 65535 or int(res[2]) > 65535 or mode in seen:
                continue
            seen.add(mode)
            if len(modes) + len(mode) + 2 > 120:
                fields["Modes" if number == 1 else f"Modes {number}"] = modes
                modes, number = "", number + 1
            modes += (", " if modes else "") + mode
        fields["Modes" if number == 1 else f"Modes {number}"] = modes
        yield "display", f"Display {path.name}", fields


def _hw_disks(root, read, paths):
    for path in paths("class/block") or paths("block"):
        disk = re.fullmatch(r"[hsv]d[a-z]{1,4}|xvd[a-z]{1,4}|dasd[a-z]{1,4}|(nvme[0-9]{1,6})(?:c[0-9]{1,6})?"
                            r"n[0-9]{1,8}|(?:mmcblk|pmem|sr)[0-9]{1,6}", path.name)
        if not disk or (path / "partition").exists():
            continue
        fields = {}
        sources = [path / "device"]
        if disk[1]:
            sources.append(root / "class/nvme" / disk[1])
        devices = [dev for p in sources if (dev := resolved_under(p, root)) and dev != root]
        if _hw_awake(read, path, cached=True) and all(_hw_awake(read, dev, cached=True) for dev in devices):
            for key, files in (("Vendor", ("vendor",)), ("Model", ("model", "name")),
                               ("Firmware", ("firmware_rev", "rev", "fwrev")), ("Transport", ("transport",))):
                fields[key] = next((v for dev in devices for file in files if (v := read(dev, file))), "")
            if devices:
                fields.update(_hw_driver(root, read, devices[0]))
        # Kernel sector count always uses 512 B units, including on 4Kn media.
        if n := _hw_number(read(path, "size"), 1, (2**64 - 1) // 512):
            fields["Capacity"] = _hw_capacity(n * 512)
        for key, file in (("Logical sector", "queue/logical_block_size"), ("Physical sector", "queue/physical_block_size")):
            n = _hw_number(read(path, file), 512, 1 << 20)
            if n and not n & (n - 1):
                fields[key] = f"{n} B"
        for key, file in (("Rotational", "queue/rotational"), ("Removable", "removable"), ("Read-only", "ro")):
            fields[key] = {"0": "No", "1": "Yes"}.get(read(path, file))
        cache = read(path, "queue/write_cache")
        if cache in ("write back", "write through"):
            fields["Write cache"] = cache
        if n := _hw_number(read(path, "queue/discard_max_bytes"), 1, 2**64 - 1):
            fields["Discard maximum"] = _hw_capacity(n)
        yield "storage", f"Disk {path.name}", fields


def _hw_network(root, read, paths):
    index = 0
    for path in paths("class/net"):
        dev = resolved_under(path / "device", root)
        if not dev or dev == root:
            continue
        # Predictable interface names may embed a MAC address. Use ordinals.
        index += 1
        wireless = any(resolved_under(path / key, root) not in (None, root) for key in ("wireless", "phy80211"))
        types = {"1": "Ethernet", "32": "InfiniBand", "280": "CAN", "512": "PPP"}
        fields = {"Type": "Wi-Fi" if wireless else types.get(read(path, "type"))}
        fields.update(_hw_driver(root, read, dev))
        if PCI.fullmatch(dev.name) and dev.name[8] in "01":
            fields["PCI function"] = dev.name
        state = read(path, "operstate")
        if state in ("up", "down", "dormant", "testing", "lowerlayerdown", "notpresent"):
            fields["Link state"] = state
        if state == "up" and _hw_awake(read, dev):
            if n := _hw_number(read(path, "speed"), 1, 10_000_000):
                fields["Speed"] = f"{n} Mb/s"
            duplex = read(path, "duplex")
            if duplex in ("full", "half"):
                fields["Duplex"] = duplex
        if n := _hw_number(read(path, "mtu"), 1, 1 << 20):
            fields["MTU"] = str(n)
        yield "network", f"Network adapter {index}", fields


def _hw_audio(root, read, paths):
    sound = paths("class/sound")
    codecs = {}
    for path in sound + paths("bus/hdaudio/devices"):
        if match := re.fullmatch(r"(?:hw|hdaudio)C([0-9]{1,4})D([0-9]{1,3})", path.name):
            codecs.setdefault(match[1], []).append((match[2], path))
    for path in sound:
        card = re.fullmatch(r"card([0-9]{1,4})", path.name)
        if not card:
            continue
        fields = {"Card": _hw_token(read(path, "id"))}
        dev = resolved_under(path / "device", root)
        if dev and dev != root:
            fields.update(_hw_driver(root, read, dev))
            if PCI.fullmatch(dev.name) and dev.name[8] in "01":
                fields["PCI function"] = dev.name
        if not dev or dev == root or _hw_awake(read, dev, cached=True):
            for number, codec in codecs.get(card[1], []):
                key = f"Codec {number}"
                if key not in fields and (name := read(codec, "chip_name")):
                    fields[key] = f"{read(codec, 'vendor_name')} {name}".strip()
        yield "audio", f"Sound card {card[1]}", fields


def _hw_usb(read, paths):
    for path in paths("bus/usb/devices"):
        if not re.fullmatch(r"[0-9]{1,4}-[0-9]{1,3}(?:\.[0-9]{1,3}){0,6}", path.name):
            continue
        vendor, product = read(path, "idVendor").lower(), read(path, "idProduct").lower()
        if not all(re.fullmatch(r"[0-9a-f]{4}", x) for x in (vendor, product)):
            continue
        fields = {"USB ID": f"{vendor}:{product}", "Manufacturer": read(path, "manufacturer"),
                  "Product": read(path, "product")}
        speed = read(path, "speed")
        if speed in ("1.5", "12", "480", "5000", "10000", "20000", "40000", "80000", "120000"):
            fields["Speed"] = f"{speed} Mb/s"
        version = read(path, "version")
        if re.fullmatch(r"[1-9]\.[0-9]{2}", version):
            fields["USB version"] = version
        for key, file, width in (("Device release", "bcdDevice", 4), ("Device class", "bDeviceClass", 2)):
            raw = read(path, file).lower()
            if len(raw) == width and re.fullmatch(r"[0-9a-f]+", raw):
                fields[key] = "0x" + raw
        if n := _hw_number(read(path, "bNumInterfaces"), 1, 255):
            fields["Interfaces"] = str(n)
        power = read(path, "bMaxPower")
        if power.endswith("mA") and (n := _hw_number(power[:-2].strip(), 0, 10000)) is not None:
            fields["Declared maximum"] = f"{n} mA"
        yield "usb", f"USB {path.name}", fields


def _hw_batteries(read, paths):
    index = 0
    for path in paths("class/power_supply"):
        if read(path, "type") != "Battery" or read(path, "present") == "0":
            continue
        index += 1
        fields = {"Manufacturer": read(path, "manufacturer"), "Model": read(path, "model_name"),
                  "Technology": read(path, "technology")}
        for key, file, unit in (("Design energy", "energy_full_design", "Wh"), ("Full energy", "energy_full", "Wh"),
                                ("Design charge", "charge_full_design", "Ah"), ("Full charge", "charge_full", "Ah"),
                                ("Design minimum", "voltage_min_design", "V"), ("Design maximum", "voltage_max_design", "V")):
            if n := _hw_number(read(path, file), 1, 1_000_000_000_000):
                fields[key] = _hw_scaled(n, 6, unit)
        if (count := _hw_number(read(path, "cycle_count"), 0, 10_000_000)) is not None:
            fields["Cycle count"] = str(count)
        yield "battery", f"Battery {index}", fields


def _hw_throttle(read, paths):
    # Package and core notifications can be repeated on sibling CPUs. Report
    # the highest observation per attribute, not a sum or a current state.
    metrics = [(scope.lower() + "_" + file, scope + " " + label, unit)
               for scope in ("Core", "Package")
               for file, label, unit in (("throttle_count", "thermal events", ""),
                                         ("throttle_total_time_ms", "thermal time", " ms"),
                                         ("throttle_max_time_ms", "longest event", " ms"),
                                         ("power_limit_count", "power limit events", ""))]
    peaks = {}
    for cpu in paths("devices/system/cpu"):
        if not re.fullmatch(r"cpu[0-9]{1,6}", cpu.name):
            continue
        index = int(cpu.name[3:])
        for file, _, _ in metrics:
            n = _hw_number(read(cpu / "thermal_throttle", file), 0, (1 << 64) - 1)
            if n is not None and (file not in peaks or (n, -index) > peaks[file]):
                peaks[file] = n, -index
    return {label: f"{peaks[file][0]}{unit} (CPU {-peaks[file][1]})"
            for file, label, unit in metrics if file in peaks}


def _hw_edac(read, paths):
    base = "devices/system/edac/mc"
    for mc in paths(base):
        if not re.fullmatch(r"mc[0-9]{1,4}", mc.name):
            continue
        title = f"EDAC memory errors {mc.name}"
        fields = {}
        for key, file in (("Corrected", "ce_count"), ("Uncorrected", "ue_count")):
            if (n := _hw_number(read(mc, file), 0, (1 << 64) - 1)) is not None:
                fields[key] = str(n)
        elapsed = _hw_number(read(mc, "seconds_since_reset"), 0, (1 << 64) - 1)
        if elapsed is not None:
            fields["Time since reset"] = f"{elapsed} s"
        for slot in paths(f"{base}/{mc.name}"):
            match = re.fullmatch(r"(dimm|rank)([0-9]{1,6})", slot.name)
            if not match:
                continue
            key = ("DIMM " if match[1] == "dimm" else "Rank ") + match[2]
            counts = {}
            for name, file in (("corrected", "dimm_ce_count"), ("uncorrected", "dimm_ue_count")):
                if (n := _hw_number(read(slot, file), 0, (1 << 64) - 1)) is not None:
                    counts[f"{key} {name}"] = str(n)
            if not counts:
                continue
            # Keep the slot together across the 24-field section boundary.
            label = read(slot, "dimm_label")
            if len(fields) + len(counts) + bool(label) > 24:
                yield "memory", title, fields
                title, fields = f"EDAC memory errors {mc.name} (continued)", {}
            if label:
                fields[key] = label
            fields.update(counts)
        if fields.keys() - {"Time since reset"}:
            yield "memory", title, fields


def _hw_aer(read, devices):
    # An error message can set multiple bits. Only TOTAL_ERR_* counts messages.
    severities = (("Correctable", "correctable", "cor"), ("Non-fatal", "nonfatal", "nonfatal"),
                  ("Fatal", "fatal", "fatal"))
    for dev in devices:
        if not _hw_awake(read, dev, cached=True):
            continue
        fields = {}
        for label, file, code in severities:
            key = "TOTAL_ERR_" + code.upper()
            totals = [words for line in read(dev, "aer_dev_" + file).splitlines()
                      if (words := line.split()) and words[0] == key]
            if len(totals) == 1 and len(totals[0]) == 2:
                if n := _hw_number(totals[0][1], 1, (1 << 64) - 1):
                    fields[label] = str(n)
        for label, _, code in severities:
            if n := _hw_number(read(dev, "aer_rootport_total_err_" + code), 1, (1 << 64) - 1):
                fields["Root port " + label.lower()] = str(n)
        if fields:
            yield "pci", f"PCIe AER errors {dev.name}", fields


def hardware_inventory(sysfs, products):
    if Path(sysfs).is_symlink():
        return [], False
    root = Path(sysfs).resolve()
    truncated = False
    sections = []
    remaining = 512

    def read(directory, name):
        try:
            return _hw_bytes(root, directory / name).decode("utf-8").strip()
        except UnicodeDecodeError:
            return ""

    def paths(relative):
        nonlocal truncated
        directory = resolved_under(root / relative, root)
        if not directory or directory == root:
            return []
        try:
            with os.scandir(directory) as scan:
                names = [entry.name for entry in itertools.islice(scan, 2049)]
        except OSError:
            return []
        truncated |= len(names) > 2048
        return [directory / name for name in sorted(names[:2048])
                if resolved_under(directory / name, root) not in (None, root)]

    def label(raw):
        # Check for identifiers before clipping, even across the 120-character boundary.
        value = clean("".join(c for c in raw if c.isascii() or c.isalnum() or c.isspace()
                              or c in "®™©×°µ–—…"), len(raw))
        if not value or value.lower() in _HW_EMPTY or _HW_PRIVATE.search(value):
            return ""
        return value

    def field_lines(raw):
        nonlocal truncated
        line = ""
        for word in label(raw).split():
            if line and len(line) + len(word) + 1 > 120:
                yield line
                line = ""
            truncated |= len(word) > 120
            line += (" " if line else "") + word[:120]
        if line:
            yield line

    def items():
        yield "system", "System and chassis", _hw_system(root, read)
        yield from _hw_cpu(root, read, paths)
        yield "board", "Motherboard and firmware", _hw_board(root, read)
        yield "cpu", "CPU throttle history (max per counter)", _hw_throttle(read, paths)
        yield from _hw_edac(read, paths)
        pci = [p for p in paths("bus/pci/devices") if _HW_SLOT.fullmatch(p.name)]
        devices = list(_hw_pci_devices(root, read, paths, pci))
        yield from _hw_pci(root, read, devices, "gpu", products)
        yield from _hw_compute(read, paths, devices)
        yield from _hw_displays(root, read, paths)
        yield from _hw_disks(root, read, paths)
        yield from _hw_pci(root, read, devices, "storage")
        yield from _hw_network(root, read, paths)
        yield from _hw_audio(root, read, paths)
        yield from _hw_usb(read, paths)
        yield from _hw_batteries(read, paths)
        yield from _hw_aer(read, pci)
        yield from _hw_pci(root, read, devices, "pci")

    for kind, title, fields in items():
        title = label(title)
        truncated |= len(title) > 120
        title = title[:120]
        pairs = []
        for key, raw in fields.items():
            if not raw:
                continue
            for n, value in enumerate(field_lines(raw), 1):
                field = key if n == 1 else f"{key} ({n})"
                if field.isascii() and 0 < len(field) <= 48:
                    pairs.append([field, value])
        if not title or not pairs:
            continue
        if len(sections) == 64 or not remaining:
            truncated = True
            break
        limit = min(24, remaining)
        truncated |= len(pairs) > limit
        sections.append({"kind": kind, "title": title, "fields": pairs[:limit]})
        remaining -= min(limit, len(pairs))
    return sections, truncated


# A snapshot retains only the previous counters. In particular, missing devices
# must warm up again, not inherit a rate measured across their absence.
def usage_number(raw):
    if re.fullmatch(r"[0-9]{1,20}", raw) and int(raw) < 1 << 64:
        return int(raw)


def usage_text(path, limit=4096):
    # Class links are resolved separately under sysfs. Never follow a fixture's
    # proc directory or an attribute link into another tree.
    if resolved_under(path, path.parent) == path:
        return read_text(path, limit)
    return ""


def memory_usage(proc):
    fields = {}
    for line in usage_text(proc / "meminfo", 65536).splitlines():
        key, _, raw = line.partition(":")
        if key not in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
            continue
        parts = raw.split()
        fields[key] = usage_number(parts[0]) if key not in fields and parts[1:] == ["kB"] else None
    group = make_group("memory:usage", "memory", "System memory", "/proc/meminfo")
    for prefix, total_key, free_key, free_label in (
            ("Memory", "MemTotal", "MemAvailable", "available"), ("Swap", "SwapTotal", "SwapFree", "free")):
        total, free = fields.get(total_key), fields.get(free_key)
        if total is None or free is None or not 0 < total <= 1_024_000_000_000 or free > total:
            continue
        # Linux meminfo's kB are KiB. MemFree alone is not MemAvailable.
        source = f"/proc/meminfo · {total_key} / {free_key}"
        for suffix, kind, value in (("load", "percent", 100.0 * (total - free) / total),
                                    ("used", "mib", (total - free) / 1024), (free_label, "mib", free / 1024)):
            group["sensors"].append(sample(f"{prefix.lower()}:{suffix}", f"{prefix} {suffix}", kind,
                                           value, "reading", source))
    return group


def cpu_ticks(line):
    # guest and guest_nice are already included in user and nice.
    ticks = tuple(usage_number(field) for field in line.split()[1:9])
    if len(ticks) == 8 and all(n is not None and n < 1 << 63 for n in ticks):
        return ticks


def cpu_threads(sysfs, lines):
    base = sysfs / "devices/system/cpu"
    threads = {}
    for line in lines:
        key = line.split(None, 1)[0]
        cpu = cpu_number(key[3:])
        ticks = cpu_ticks(line)
        if cpu is None or ticks is None or cpu in threads or len(threads) >= 4096:
            return {}
        directory = base / f"cpu{cpu}/topology"
        core = tuple(cpu_number(usage_text(directory / attr)) for attr in ("physical_package_id", "die_id", "core_id"))
        if None in core:
            return {}  # An unidentified thread could be a sibling of any core.
        threads[cpu] = (core, ticks)
    online = usage_text(base / "online")
    if online and cpu_numbers(online) != sorted(threads):
        return {}
    return threads


def tick_delta(before, after):
    if before is None:
        return None
    changes = [b - a for a, b in zip(before, after)]
    # iowait can go backwards. A regression or wrap in any used column
    # invalidates this interval even if the sum still advanced.
    total = sum(changes)
    if min(changes) < 0 or not total:
        return None
    return total, total - changes[3] - changes[4], changes[4], changes[7]


def cpu_usage(sysfs, proc, previous, current, extra):
    lines = [line for line in usage_text(proc / "stat", 1 << 20).splitlines() if line.startswith("cpu")]
    aggregate = [line for line in lines if line.split(None, 1)[0] == "cpu"]
    if len(aggregate) != 1 or not (ticks := cpu_ticks(aggregate[0])):
        return False
    threads = cpu_threads(sysfs, (line for line in lines if line != aggregate[0]))
    current["cpu"], current["threads"] = ticks, threads
    old = previous.get("threads", {})
    same = threads.keys() == old.keys() and all(core == old[n][0] for n, (core, _) in threads.items())
    packages, cores, dies = {}, {}, {}
    for n, (core, counters) in threads.items():
        socket, die, _ = core
        delta = tick_delta(old[n][1], counters) if same else None
        dies.setdefault(socket, set()).add(die)
        for totals, key in ((packages, socket), (cores, core)):
            prior = totals.get(key, (0, 0))
            totals[key] = (prior[0] + delta[0], prior[1] + delta[1]) if prior and delta else None

    def package(socket):
        return make_group(f"cpu:package:{socket}", "cpu", f"CPU package {socket}", "/proc/stat")

    def percent(key, label, delta, field=1):
        value = 100.0 * delta[field] / delta[0] if delta else None
        return sample(key, label, "percent", value, "counter", "/proc/stat", "warming")

    summary = (package(next(iter(packages))) if len(packages) == 1
               else make_group("cpu:usage", "cpu", "CPU utilization", "/proc/stat"))
    total = tick_delta(previous.get("cpu"), ticks)
    summary["sensors"] = [percent("usage:cpu", "Total CPU usage", total),
                          percent("usage:iowait", "CPU I/O wait", total, 2),
                          percent("usage:steal", "CPU steal time", total, 3)]
    extra.insert(0, summary)
    if len(packages) > 1:
        for socket in sorted(packages)[:16]:
            group = package(socket)
            group["sensors"].append(percent("usage:package", "Package CPU usage", packages[socket]))
            extra.append(group)
    for socket, die, core in sorted(cores)[:128]:
        label = f"Core {core} usage" if len(dies[socket]) == 1 else f"Die {die} core {core} usage"
        group = package(socket)
        group["sensors"].append(percent(f"usage:core:{socket}:{die}:{core}", label, cores[socket, die, core]))
        extra.append(group)
    return len(cores) > 128 or len(packages) > 16


def disk_usage(path):
    if not re.fullmatch(r"(?:[sh]d[a-z]+|nvme[0-9]+n[0-9]+|mmcblk[0-9]+|pmem[0-9]+)", path.name):
        return None
    dev = usage_text(path / "dev")
    match = re.fullmatch(r"([1-9][0-9]{0,3}):([0-9]{1,7})", dev)
    if (not match or int(match[1]) > 4095 or int(match[2]) > 1048575 or (path / "partition").exists()
            or usage_text(path / "queue/iostats") == "0"):
        return None
    fields = usage_text(path / "stat").split()
    if len(fields) not in (11, 15, 17):
        return None
    # Block statistics always count 512-byte sectors, even on 4K drives.
    counts = tuple(usage_number(fields[i]) for i in (2, 6, 9))
    specs = (("read", "Read rate", 2048, "block/stat · sectors read"),
             ("write", "Write rate", 2048, "block/stat · sectors written"),
             ("busy", "Drive utilization", 10, "block/stat · I/O milliseconds"))
    return make_group(f"storage:usage:{dev}", "storage", f"Drive {dev}", "Block I/O"), counts, specs


def network_usage(path):
    index = usage_number(usage_text(path / "ifindex"))
    if not index or index > 2147483647 or usage_text(path / "type") != "1":
        return None
    counts = tuple(usage_number(usage_text(path / "statistics" / key)) for key in ("rx_bytes", "tx_bytes"))
    specs = (("rx", "Receive rate", 1048576, "net/statistics/rx_bytes"),
             ("tx", "Transmit rate", 1048576, "net/statistics/tx_bytes"))
    return make_group(f"network:usage:{index}", "other", f"Network adapter {index}", "Network I/O"), counts, specs


def io_usage(sysfs, now, previous, current, extra):
    clipped = False
    virtual = sysfs / "devices/virtual"
    block = sysfs / "class/block"
    for base, reader in ((block if block.is_dir() else sysfs / "block", disk_usage),
                         (sysfs / "class/net", network_usage)):
        seen = set()
        if not resolved_under(base, sysfs):
            continue
        for entry in entries(base):
            path = resolved_under(entry, sysfs)
            device = resolved_under(path / "device", sysfs) if path else None
            if (not device or not device.is_dir() or path.is_relative_to(virtual) or device.is_relative_to(virtual)
                    or any(re.fullmatch(r"virtio[0-9]+", part) for part in device.relative_to(sysfs).parts)):
                continue
            result = reader(path)
            if not result:
                continue
            group, counts, specs = result
            if None in counts or group["id"] in seen:
                continue
            if len(seen) == 8:
                clipped = True
                break
            seen.add(group["id"])
            # Only numeric public IDs leave the collector. Paths and diskseq
            # are private continuity checks, never labels or sources.
            key = (group["id"], path, device, usage_text(path / "diskseq") if reader is disk_usage else "")
            current[key] = now, counts
            then, old = previous.get(key, (now, counts))
            elapsed = now - then
            valid = 0.2 <= elapsed <= 8 and all(b >= a for a, b in zip(old, counts))
            for a, b, (name, label, divisor, source) in zip(old, counts, specs):
                value = (b - a) / (elapsed * divisor) if valid else None
                kind = "percent" if name == "busy" else "mib_per_sec"
                if value is None or value <= (100 if name == "busy" else 1e9):
                    group["sensors"].append(sample(name, label, kind, value, "counter", source, "warming"))
            extra.append(group)
    return clipped


def battery_usage(supplies, groups, extra):
    count = 0
    for key, path in supplies.items():
        if (usage_text(path / "type") != "Battery" or usage_text(path / "present") not in ("", "1")
                or usage_text(path / "scope") == "Device" or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,23}", key)):
            continue
        group = make_group(f"supply:{key}", "supply", f"Battery · {key}", "power_supply")
        original = next((g for g in groups if g["id"] == group["id"]), None)
        if original:
            original["sensors"] = [r for r in original["sensors"] if r["id"] != "capacity"
                                   or (r["value"] is not None and 0 <= r["value"] <= 100)]
        capacity = original and any(r["id"] == "capacity" for r in original["sensors"])
        wear = False
        for prefix in ("energy", "charge"):
            full = usage_number(usage_text(path / f"{prefix}_full"))
            if not full:
                continue
            now = usage_number(usage_text(path / f"{prefix}_now"))
            design = usage_number(usage_text(path / f"{prefix}_full_design"))
            if not capacity and now is not None and now <= full:
                source = f"power_supply/{prefix}_now / {prefix}_full"
                group["sensors"].append(sample("capacity", "Charge level", "percent", 100.0 * now / full, "reading", source))
                capacity = True
            if not wear and design and full <= design:
                source = f"power_supply/{prefix}_full / {prefix}_full_design"
                group["sensors"].append(sample("wear", "Battery wear", "percent", 100.0 * (design - full) / design,
                                               "reading", source))
                wear = True
        if group["sensors"]:
            if count == 8:
                return True
            count += 1
            extra.append(group)
    return False


def add_usage(collector, groups, supplies):
    proc = collector.cpuinfo.parent
    current = {}
    extra = [memory_usage(proc)]
    clipped = io_usage(collector.sysfs, collector.clock(), collector.usage, current, extra)
    clipped |= battery_usage(supplies, groups, extra)
    clipped |= cpu_usage(collector.sysfs, proc, collector.usage, current, extra)
    collector.usage = current
    # Reserve existing sensor and group slots first, before the global sort.
    groups[:] = [g for g in groups if g["sensors"] and not (g["id"] == "cpu:identity" and "cpu" in current)]
    known = {g["id"]: g for g in groups}
    room = max(0, MAX_SENSORS - sum(len(g["sensors"]) for g in groups))
    for group in extra:
        if not group["sensors"]:
            continue
        target = known.get(group["id"])
        if not room or (not target and len(groups) >= MAX_GROUPS):
            clipped = True
            continue
        rows = group["sensors"][:room]
        clipped |= len(rows) != len(group["sensors"])
        room -= len(rows)
        if target:
            target["sensors"].extend(rows)
        else:
            group["sensors"] = rows
            known[group["id"]] = group
            groups.append(group)
    return clipped


class Collector:
    def __init__(self, sysfs=Path("/sys"), clock=time.monotonic):
        self.sysfs = Path(sysfs).resolve()
        self.clock = clock
        self.boot_ms = boot_ms
        self.rapl_cache = RAPL_CACHE if self.sysfs == Path("/sys") else None
        self.energy = {}
        self.hwmon_energy = {}
        self.usage = {}
        system = self.sysfs.parent if self.sysfs.name == "sys" else self.sysfs
        runtime = Path("/run/user") / str(os.geteuid()) if self.sysfs == Path("/sys") else system / "run"
        self.bmc_cache = runtime / "hwinfo-bmc/sensors.json"
        self.cpuinfo = system / "proc/cpuinfo"
        fields = cpu_fields(self.cpuinfo)
        self.cpu = cpu_identity(fields)
        self.cpu_packages = cpu_packages(self.sysfs, self.cpuinfo)
        self.hardware = None
        self.base_ratio = base_ratio({k: clean(v) for k, v in fields.items()})
        self.amd_names = {}
        self.nvidia_query = None
        self.nvidia_power_query = None
        self.next_power_probe = 0
        if self.sysfs == Path("/sys"):
            if NVIDIA_SMI.is_file():
                self.nvidia_query = nvidia_query
                self.nvidia_power_query = lambda: nvidia_query(NVIDIA_POWER_FIELDS)
            self.amd_names = amdgpu_names(Path("/usr/share/libdrm/amdgpu.ids"))
        dmi = self.sysfs / "class/dmi/id"
        self.board_id = tuple(read_text(dmi / key) for key in ("board_vendor", "board_name", "board_version"))
        self.board = board_name(dmi, self.board_id) or clean(read_text(self.sysfs / "firmware/devicetree/base/model"))
        self.chipset, self.bridges = platform_identity(self.sysfs)

    def hwmon_group(self, chip, device):
        slot = pci_slot(device)
        tag = f"{chip} · {slot}" if slot else chip
        key = f"hwmon:{chip}:{device.relative_to(self.sysfs)}"
        driver = chip.lower().replace("-", "_")
        if driver in GPU_DRIVERS or driver.startswith(("xe_gt", "i915_gt")) or (slot and display_class(read_text(device / "class"))):
            name = self.amd_names.get((read_text(device / "device"), read_text(device / "revision"))) if chip == "amdgpu" else ""
            return make_group(f"gpu:{slot}" if slot else key, "gpu", name or chip, tag)
        if chip == "corsairpsu":
            return make_group(key, "supply", "Corsair PSU", tag)
        if driver in CPU_DRIVERS or CPU_THERMAL.fullmatch(driver):
            return make_group(key, "cpu", self.cpu or chip, tag)
        if driver in ("mpt2sas", "mpt3sas", "mpi3mr"):
            return make_group(key, "storage", "SAS controller", tag)
        if chip in ("nvme", "drivetemp"):
            return make_group(key, "storage", read_text(device / "model") or chip, tag)
        if board_monitor(self.sysfs, driver, device, slot):
            return make_group(key, "board", self.board or chip, tag)
        return make_group(key, "other", chip, tag)

    def hwmon_sample(self, files, chip, feature, stem, variants, kernel_label, read, profile=None):
        label = kernel_label
        if chip == "amdgpu":
            label = AMD_LABELS.get(stem, label)
        elif chip == "corsairpsu":
            label = CORSAIR_LABELS.get(stem, label)
        if not label and chip in NCT_KNOWN:
            label = NCT_FIXED.get(stem, "")
        kind, divisor = KINDS[feature]
        chosen = None
        for suffix in variants:
            filename = f"{stem}_{suffix}"
            raw, status = read(files[filename])
            unmapped = kind == "voltage" and (not label or RAW_PIN.fullmatch(label))
            method = "raw" if unmapped else ("driver_avg" if suffix == "average" else "reading")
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
        chips = hwmon_devices(self.sysfs)
        ms7883 = self.board_id == MS7883_BOARD and sum(name == "nct6792" for name, _ in chips.values()) == 1
        used_groups = set()
        next_energy = {}
        cpu = make_group("cpu:board", "cpu", self.cpu or "CPU", "Motherboard sensors")
        memory = make_group("memory:dram", "memory", "Memory / DIMMs", "System DRAM")
        for path, (name, device) in chips.items():
            chip = clean(name, 48)
            if not chip or device in supplies:
                continue  # power_supply exports the same channels with clearer semantics.
            group = self.hwmon_group(chip, device)
            profiled = (ms7883 and name == "nct6792" and path != device and group["kind"] == "board"
                        and resolved_under(device / "driver", self.sysfs) == self.sysfs / "bus/platform/drivers/nct6775")
            sleeping = (group["kind"] == "gpu" or chip == "corsairpsu") and sleeping_gpu(device)

            files = {item.name: item for item in entries(path)}

            def read(file):
                if sleeping:
                    return None, "sleeping"
                stem, _, suffix = file.name.partition("_")
                # A threshold alarm can accompany a real measurement. A fault
                # or disabled sensor cannot, even if the input returns zero.
                if suffix in ("input", "average"):
                    for flag, healthy, reason in (("enable", 1, "disabled"), ("fault", 0, "fault")):
                        attr = files.get(f"{stem}_{flag}")
                        if attr:
                            value, status = read_int(attr)
                            if value != healthy:
                                return None, status or (reason if value in (0, 1) else "unavailable")
                return read_int(file)

            if group["id"] in used_groups:
                group["id"] += f":{path.name}"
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
                kernel_label = "" if sleeping and chip == "corsairpsu" else read_text(path / (stem + "_label"))
                profile = MS7883_VOLTAGES.get(stem) if profiled and not kernel_label else None
                row, label = self.hwmon_sample(files, chip, feature, stem, variants, kernel_label, read, profile)
                dimm_temp = chip in DIMM_TEMP_DRIVERS and feature == "temp"
                # System memory needs an explicit board label or an admitted board profile.
                # An unlabeled input, bare VTT, or GPU memory is not a DIMM rail.
                dram = (group["kind"] == "board" and feature in ("in", "curr", "power", "temp") and (
                    DRAM_LABEL.match(kernel_label) or (feature == "temp" and BOARD_DIMM_TEMP.fullmatch(kernel_label)) or
                    (row is not None and row["method"] == "hwinfo_profile" and row["id"] in MS7883_DRAM_INPUTS)))
                processor = (group["kind"] == "board" and feature in ("in", "curr", "power", "temp")
                             and (CPU_LABEL.fullmatch(kernel_label)
                                  or (feature == "in" and CPU_RAIL.fullmatch(kernel_label))
                                  or (feature == "curr" and kernel_label.lower() == "cpu vrm output current")))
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
        if (self.board or self.chipset) and not any(g["kind"] == "board" for g in hardware):
            board = make_group("board:identity", "board", self.board, "Motherboard")
            board["sensors"].append(sample("board/telemetry", "Board telemetry", "availability", None,
                                            "reading", "hwmon / thermal"))
            hardware.append(board)
        if self.chipset:
            for group in hardware:
                if group["kind"] == "board":
                    group["label"] = with_identity(group["label"], self.chipset)
                    group["detail"] = with_identity(group["detail"], self.bridges)
        products = graphics(self, hardware)
        if self.hardware is None:
            self.hardware, self.hardware_truncated = hardware_inventory(self.sysfs, products)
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
        # Package titles are join keys until topology and power grouping finish.
        for package in packages:
            if self.cpu and package["kind"] == "cpu_power":
                package["label"] = clean(f"{package['label']} · {self.cpu}")
        if self.cpu and not any(g["kind"] in ("cpu", "cpu_power") and g["sensors"] for g in power + hardware):
            cpu = make_group("cpu:identity", "cpu", self.cpu, "CPU")
            cpu["sensors"].append(sample("cpu/telemetry", "CPU telemetry", "availability", None,
                                          "reading", "hwmon / thermal / CPUFreq"))
            hardware.append(cpu)
        # Only after local topology, domain joins and totals are complete.
        remote = bmc_group(self.bmc_cache, self.boot_ms())
        if remote:
            hardware.append(remote)
        groups = power + hardware + list(self.power_supplies(supplies))
        usage_clipped = add_usage(self, groups, supplies)
        groups.sort(key=lambda group: (GROUP_ORDER[group["kind"]], group["id"]))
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
        result = {"version": VERSION, "groups": kept,
                  "truncated": usage_clipped or self.hardware_truncated or len(kept) != len(groups)
                  or count != sum(len(group["sensors"]) for group in groups)}
        if self.cpu_packages:
            result["cpuPackages"] = self.cpu_packages
        if self.hardware:
            result["hardware"] = [{**s, "fields": [pair.copy() for pair in s["fields"]]} for s in self.hardware]
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stream", action="store_true", help="emit one snapshot per line while running")
    mode.add_argument("--memory", action="store_true", help="emit one read-only memory inventory and exit")
    mode.add_argument("--dram-ic", metavar="CODE", help="look up an IC marking or G.Skill 042 suffix offline (JSON)")
    parser.add_argument("--sysfs", type=Path, help="read from this sysfs tree (fixture testing)")
    parser.add_argument("--udevadm", type=Path, help="use this udev property reader with --sysfs (fixture testing)")
    args = parser.parse_args()
    if args.dram_ic is not None:
        if len(sys.argv) != 3 or sys.argv[1] != "--dram-ic":
            parser.error("--dram-ic is a standalone lookup")
        print(json.dumps(dram_lookup(args.dram_ic), separators=(",", ":")))
        return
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
