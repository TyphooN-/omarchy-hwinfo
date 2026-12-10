"""Read-only Linux hardware sensors. Emits a versioned JSON snapshot or NDJSON stream."""

import argparse
import itertools
import json
import math
import re
import struct
import sys
import time
import unicodedata
from pathlib import Path

VERSION = 1
INTERVAL = 1.5
MAX_GROUPS = 80
MAX_SENSORS = 512
PCI = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", re.ASCII)
HWMON = re.compile(r"(in|curr|power|temp|fan|freq|humidity)(\d{1,3})_(input|average|cap)")
VID = re.compile(r"cpu\d{1,3}_vid")
ZONE = re.compile(r"[A-Za-z0-9_-]+(?::[0-9]+){1,6}")
CONSTRAINT = re.compile(r"(constraint_[0-9]{1,2})_power_limit_uw")
KINDS = {
    "power": ("power", 1_000_000), "in": ("voltage", 1_000), "curr": ("current", 1_000),
    "temp": ("temperature", 1_000), "fan": ("fan", 1), "freq": ("clock", 1_000_000),
    "humidity": ("percent", 1_000),
}
ORDER = {key: i for i, key in enumerate(("power", "voltage", "current", "vid", "limit",
                                          "temperature", "fan", "clock", "percent"))}
GROUP_ORDER = {key: i for i, key in enumerate(("cpu_power", "gpu", "board", "supply", "cpu", "storage", "other"))}
CPU_DRIVERS = {"coretemp", "k10temp", "zenpower", "amd_energy", "fam15h_power", "sbrmi", "cpu_thermal", "x86_pkg_temp"}
GPU_DRIVERS = {"amdgpu", "radeon", "nouveau", "i915", "xe", "nvidia"}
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


class Collector:
    def __init__(self, sysfs=Path("/sys"), clock=time.monotonic):
        self.sysfs = Path(sysfs).resolve()
        self.clock = clock
        self.energy = {}
        self.cpu = ""
        self.amd_names = {}
        if self.sysfs == Path("/sys"):
            self.amd_names = amdgpu_names(Path("/usr/share/libdrm/amdgpu.ids"))
            try:
                with Path("/proc/cpuinfo").open(encoding="utf-8", errors="replace") as handle:
                    for line in itertools.islice(handle, 128):
                        key, _, value = line.partition(":")
                        if key.strip() == "model name":
                            self.cpu = clean(value)
                            break
            except OSError:
                self.cpu = ""
        dmi = self.sysfs / "class/dmi/id"
        self.board_id = tuple(read_text(dmi / key) for key in ("board_vendor", "board_name", "board_version"))
        self.board = clean(" ".join(filter(None, self.board_id[:2])))

    def hwmon_group(self, chip, device):
        slot = pci_slot(device)
        tag = f"{chip} · {slot}" if slot else chip
        key = f"hwmon:{chip}:{device.relative_to(self.sysfs)}"
        if chip in GPU_DRIVERS:
            name = self.amd_names.get((read_text(device / "device"), read_text(device / "revision"))) if chip == "amdgpu" else ""
            return make_group(f"gpu:{slot}" if slot else key, "gpu", name or chip, tag)
        if chip in CPU_DRIVERS:
            return make_group(key, "cpu", self.cpu or chip, tag)
        if chip.startswith(("nct", "it87", "w83", "f718", "asus", "gigabyte", "asrock", "msi")):
            return make_group(key, "board", self.board or chip, tag)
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
        for path, name in chips.items():
            chip = clean(name, 48)
            if not chip:
                continue
            device = path.parent.parent if path.parent.name == "hwmon" else path.parent
            device = resolved_under(path / "device", self.sysfs) or device
            # Some layouts (e.g. NVMe) place hwmonN directly under the device.
            if path.parent == self.sysfs / "class/hwmon":
                device = path
            if device == self.sysfs or not device.is_relative_to(self.sysfs):
                continue
            if device in supplies:
                continue  # power_supply exports the same channels with clearer semantics.
            profiled = (ms7883 and name == "nct6792" and resolved_under(device / "driver", self.sysfs)
                        == self.sysfs / "bus/platform/drivers/nct6775")
            group = self.hwmon_group(chip, device)
            sleeping = group["kind"] == "gpu" and read_text(device / "power/runtime_status") in ("suspended", "suspending")

            def read(file):
                return (None, "sleeping") if sleeping else read_int(file)

            if group["id"] in used_groups:
                group["id"] += f":{path.name}"
            used_groups.add(group["id"])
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
            pmbus = []
            for (feature, stem), modes in candidates.items():
                variants = [mode for mode in ("input", "average") if mode in modes]
                kernel_label = read_text(path / (stem + "_label"))
                profile = MS7883_VOLTAGES.get(stem) if profiled and not kernel_label else None
                row, label = self.hwmon_sample(files, chip, feature, stem, variants, kernel_label, read, profile)
                if row is not None:
                    group["sensors"].append(row)
                    if feature in ("in", "curr", "power"):
                        pmbus.append((kernel_label, row))
                if "cap" in modes:
                    filename = stem + "_cap"
                    raw, status = read(files[filename])
                    group["sensors"].append(sample(filename, f"{label or stem} limit", "limit",
                                                   None if raw is None else raw / 1_000_000,
                                                   "limit", f"{chip}/{filename}", status))
            group["sensors"].extend(pmbus_estimates(pmbus, chip))
            if chip == "amdgpu" and not sleeping:
                gfx = any(row["id"] == "in0_input" and row["value"] is not None for row in group["sensors"])
                group["sensors"].extend(navi21_vid(device, gfx))
            if group["sensors"]:
                yield group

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
        zones = sorted(self.zone_paths(), key=lambda path: natural(path.name))
        for zone in zones:
            raw_name = clean(read_text(zone / "name"), 48)
            if not raw_name:
                continue
            key = ":".join(zone.name.split(":")[:2])
            domain = {"core": "CPU core domain", "uncore": "Uncore domain", "dram": "DRAM domain",
                      "psys": "Platform (PSys)", "gpu": "Integrated GPU domain"}.get(raw_name, raw_name)
            package = re.fullmatch(r"package-([0-9]+)", raw_name)
            if package:
                domain = "Package"
            if key not in groups:
                title = f"CPU package {package[1]}" if package else f"Power domains · {raw_name}"
                groups[key] = make_group(f"powercap:{key}", "cpu_power", title, f"powercap · {key}")
            rows = groups[key]["sensors"]
            files = {item.name: item for item in entries(zone)}
            if "power_uw" in files:
                raw, status = read_int(files["power_uw"])
                rows.append(sample(f"{zone.name}/power_uw", f"{domain} power", "power",
                                   None if raw is None else raw / 1_000_000, "reading", "powercap/power_uw", status))
            elif "energy_uj" in files:
                energy, status = read_int(files["energy_uj"])
                top, _ = read_int(zone / "max_energy_range_uj")
                value = None
                if energy is not None and energy >= 0 and (top is None or 0 <= energy < top):
                    now = self.clock()
                    next_energy[zone] = (now, energy, top)
                    value = self.delta_watts(self.energy.get(zone), now, energy, top)
                    status = "warming"
                rows.append(sample(f"{zone.name}/energy_uj", f"{domain} power", "power", value,
                                   "counter", "powercap/energy_uj", status))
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
    def group_profile_cpu_rails(power, hardware):
        # Place estimates alongside a unique Intel package, not in its power budget.
        packages = [group for group in power if re.fullmatch(r"CPU package [0-9]+", group["label"])]
        if len(packages) != 1 or not packages[0]["id"].startswith("powercap:intel-rapl:"):
            return
        for group in hardware:
            kept = []
            for row in group["sensors"]:
                if row["method"] == "hwinfo_profile" and row["id"] in MS7883_CPU_INPUTS:
                    packages[0]["sensors"].append({**row, "id": row["source"]})
                else:
                    kept.append(row)
            group["sensors"] = kept

    def snapshot(self):
        supplies = {}
        seen = set()
        for entry in entries(self.sysfs / "class/power_supply"):
            path = resolved_under(entry, self.sysfs)
            if path is not None and path not in seen:
                seen.add(path)
                supplies[entry.name] = path
        power, hardware = list(self.powercap()), list(self.hwmon(seen))
        self.group_profile_cpu_rails(power, hardware)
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
    parser.add_argument("--stream", action="store_true", help="emit one snapshot per line while running")
    parser.add_argument("--sysfs", type=Path, default=Path("/sys"), help="read from this sysfs tree (fixture testing)")
    args = parser.parse_args()
    collector = Collector(args.sysfs)
    try:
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
