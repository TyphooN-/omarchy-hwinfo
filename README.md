# ![Omarchy HWInfo](docs/assets/omarchy-hwinfo.svg)

Hardware Sensors (`typhoon.hwinfo`) is an Omarchy bar plugin inspired by HWiNFO64’s Sensors window. Click the chip icon or run `omarchy-shell shell summon typhoon.hwinfo`.

[Install](#install) · [Headless readers](#headless-readers) · [Hardware coverage](#hardware-coverage-and-missing-readings)

[![The Hardware Sensors panel on Electrical, with current, minimum, maximum and average readings for CPU power, voltages and clocks](docs/assets/panel.png)](docs/assets/panel.png)

| View | Key | Shows |
| --- | --- | --- |
| **Electrical** (default) | `1` | Watts, volts, amps, voltage requests, configured power limits and CPU frequencies |
| **Temperature** | `2` | Temperature readings only, grouped by device |
| **All sensors** | `3` | Every exposed reading, including fans and clocks |
| **Memory** | `4` | Live DRAM voltages and DIMM temperatures, active timings where supported, installed memory and stored SPD profiles |
| **CPU** | `5` | Processor identity, core and cache layout per socket, followed by live CPU power, limits, voltages, temperatures and clocks |
| **Graphics** | `6` | Each GPU’s sensors, including video memory, fans, clocks and power, plus total GPU power where available |

For **Hardware inventory**, select **All sensors** (`3`) and press `I` to jump to the inventory. Click its heading to fold or expand it. Use `Home` and `End` to jump through the list. It includes chassis, motherboard and firmware, CPU policies, PCIe links, GPU memory and firmware, displays, disks, network, USB, audio and battery details where Linux exposes them. CPU and Graphics offer just their relevant sections. Close and reopen the panel to rescan.

**All sensors** also tracks total, package and physical-core CPU usage, I/O wait, steal time, memory and swap usage, drive activity, network throughput, graphics memory allocations and battery wear. Rates need two samples. Missing readings stay unavailable rather than counting as zero.

Use `←` and `→` to cycle through the views. **Current / Min / Max / Avg** share one set of samples across views. `R` resets the statistics; `Esc` closes the panel. Click a group heading to collapse it, or use `G` to focus the table and `↑`/`↓` and `Enter` to navigate. The collector refreshes about every 1.5 seconds while the panel is open.

Click **Compact** or **Expand** (or press `S`) to switch sizes without changing the selected view, collapsed groups, or statistics. Expanded is the default and grows to fit the rows up to the monitor's available height. Compact limits the panel's width and height. In both sizes, the controls stay visible. In Memory, scroll past live readings to see timings and slot details. `Page Up`, `Page Down`, `Home` and `End` move through long views.

**CPU** starts with the processor name, vendor, family/model/stepping, microcode, instruction sets and online dies, cores and threads where Linux reports them. Each cache row shows the number of instances × size per instance, associativity, line size and how many online threads share an instance. A shared L3 counts once, not once per logical CPU. The data comes from `/proc/cpuinfo` and Linux topology and cache attributes in sysfs.

On systems with one confirmed CPU package, its power, limits, CPU voltages and temperatures share one collapsible device heading, like the GPU sections. The same heading is used in each view that has matching rows. On multi-socket hosts the plugin separates CPU packages by physical ID. It pairs core clocks and temperatures only when topology and `coretemp` agree on a unique socket and core. Linux core IDs can have gaps. Ambiguous sources stay separate.

**All sensors** and **CPU** show the CPU frequency in MHz on the matching core’s temperature row when Linux identifies an unambiguous match on a single-die `coretemp` device. Otherwise, CPU frequencies keep their own rows. **Electrical** shows the clocks in the CPU section with current, minimum, maximum, and average readings. **Temperature** shows no clocks.

**Memory / DIMMs** groups system-memory readings identified by driver labels, a board profile, or a DIMM thermal driver. Electrical shows shared DRAM rails. Temperature shows memory temperatures, including module sensors exposed by [`jc42`](https://docs.kernel.org/hwmon/jc42.html) and [`spd5118`](https://docs.kernel.org/hwmon/spd5118.html). All sensors can show both. An I²C device address distinguishes module sensors when available; it is not a motherboard slot number. Unmapped board channels and GPU memory stay with their original devices. The widget does not scan the memory bus or infer per-stick voltage or wattage from a shared rail.

**Memory** reads the SMBIOS memory-device properties that systemd's udev already exposes to the desktop user. It shows each reported populated slot's capacity, manufacturer, part number, ranks, and configured and maximum speeds where the firmware supplies them. A supported G.Skill part-number match is labeled as such if the firmware doesn't supply a manufacturer. The DDR clock equivalent is half the firmware-configured transfer rate, not a live clock reading.

**Stored timings (SPD)** come from readable EEPROMs already bound to Linux drivers: `eeprom` or `at24` (device name `spd`) for DDR1–DDR3, `ee1004` for DDR4 and `spd5118` for DDR5. The collector checks the base checksum or CRC and decodes JEDEC timings, supported DDR3 XMP 1.1–1.3, DDR4 XMP 2.0, DDR5 XMP 3.0 and AMD EXPO 1.0 profiles. It lists profiles by I²C address, not slot, and shows secondary timings where available. Stored timings and voltages do not identify the active profile. Missing firmware and unreadable SPD are reported separately. No serial numbers are exported.

**Active timings** are read when you first open Memory. Reopen the panel for a new snapshot. Linux has no universal timing interface. The collector tries these sources in order and never combines different providers into a single channel:

- **DDR1:** selected AMD K8 nodes (direct or via the memory service) and Intel 845 controllers (direct only). Half-cycle CAS values such as 2.5 are preserved. DDR2 active timings require a compatible CoreFreq report.
- **Intel Xeon:** selected E5 v1/v2 DDR3 and E5 v4 DDR4 PCI functions. The packaged memory service can supply a fresh snapshot when the extended registers are protected. Channels with matching settings are grouped. DDR4 MR0 chip tWR and tRTP are separate from controller timings; the scrambling flag is not an encryption or stability check.
- **AMD Zen:** the packaged `umc-reader` can read DDR4/DDR5 through a compatible [ryzen_smu](https://github.com/brauliobo/ryzen_smu) driver already exposing unprivileged UMC reads. `UMC2:P1:CS0` means controller 2, active memory state 1, chip select 0. Distinct refresh values stay separate.
- **CoreFreq:** if available, `/usr/bin/corefreq-cli -M` reads the existing local service’s timing report. Recognized legacy, Intel and Zen tables cover DDR2–DDR5 depending on the hardware and driver. The CLI needs access to its daemon’s shared memory, including write access for some versions. The collector requests only the report.

The panel shows primaries first, then the available refresh, secondary, turnaround and other timings, including separate read/write delays where reported. The number of fields varies by controller and driver. Neither the widget nor the installer loads third-party drivers or probes raw I²C buses.

For native E5 v4 readings with firmware-reported DDR4 speeds, the view flags timings below the reference minimum in cycles for the configured rate, speed grade and chip width. It uses the fastest reported rate when modules differ, and conservative x4 minimums for unknown width. These comparisons are informational: they neither diagnose errors nor change anything. Missing or contradictory controller readings never fall back to stored profiles.

## Install

Requires Omarchy with the Quickshell `KeyboardPanel` plugin kit, `/usr/bin/python3` (3.9+), and `jq`. The full install also needs x86-64, systemd 253 or later and the standard Arch `base-devel` tools. Run these commands from a terminal in the Omarchy session as your desktop user, **not** under `sudo`:

```bash
git clone https://github.com/TyphooN-/omarchy-hwinfo.git
cd omarchy-hwinfo

bash install.sh
```

The default install builds a local Arch package and asks for administrator authorization to install it and enable two timers. `omarchy-hwinfo-rapl.timer` shares package, core-domain and DRAM watts rounded to 0.1 W, the TSC rate and current uncore ratios locally. `omarchy-hwinfo-memory.timer` shares selected memory-controller fields once a minute on supported hardware. The installer does not grant privileges to the widget or change the raw counter's permissions. Initial watts can take a few seconds to appear. Update readers alongside the sampler: older readers expect integers. With an older sampler the new widget shows `.0` for whole-watt samples. Unsupported hardware still shows its other sensors.

- **No administrator access:** `bash install.sh --widget-only` does not install or change the system readers or timers. Direct Linux readings still work. Omarchy's generic Git plugin installer also installs only the widget.
- **Update:** Pull the updated source in this checkout and rerun `bash install.sh`. An existing widget keeps its bar placement and enabled/disabled setting. The installer prints a backup path and restarts Omarchy's shell to load changed widget files; open applications are not restarted. Rerun the installer if first-time widget registration was interrupted.
- **Missing from the bar after an update or layout reset?** Run `omarchy plugin enable typhoon.hwinfo` as your desktop user. This restores the chip icon without reinstalling the system readers or restarting the shell.
- **Stop both timers:** `sudo systemctl disable --now omarchy-hwinfo-rapl.timer omarchy-hwinfo-memory.timer`. New reads reject power and clock samples older than eight seconds and timing samples older than 150 seconds. Direct and on-demand readings still work. To remove the companion package too, run `sudo pacman -R omarchy-hwinfo-rapl`. To hide the widget without deleting it, run `omarchy plugin disable typhoon.hwinfo`.

See [CPU package power](docs/cpu-package-power.md) for the sampler's permission model and verification limits.

### Headless readers

On x86-64 Arch with systemd 253+, `base-devel`, `jq` and `sudo`, run this from a reviewed **omarchy-hwinfo 1.10.0 or newer** checkout on the monitored machine as your regular user:

```bash
bash install.sh --readers-only
systemctl is-enabled omarchy-hwinfo-rapl.timer omarchy-hwinfo-memory.timer
```

This installs the same system package with administrator approval and enables both timers. No desktop or widget is required. The memory timer skips hosts without a candidate Xeon or K8 PCI layout. The AMD Zen reader runs on demand, independently of both timers. Use `--sampler-only` to enable just power and clocks without changing the memory timer. The timers cannot create counters that the kernel does not expose.

## Hardware coverage and missing readings

Open **Graphics** (`6`) to see all graphics readings, not just electrical ones.
PCI display devices, including headless 3D controllers, can appear without a
monitor, a desktop session or a `hwmon` driver. PCI addresses distinguish
identical cards. An `availability` row means the device was identified but has
no readings here. It has no unit and is never treated as zero watts.

- **NVIDIA:** With the NVIDIA driver, run `nvidia-smi -L` as the same user on
  the machine being monitored. If that fails, check that the matching driver
  utilities are installed (`nvidia-utils` on Arch) and the device is accessible
  in that session or container. The optional `/usr/bin/nvidia-smi` query reads
  names, watts, power limits, temperature, utilization, clocks, fan percentage
  and VRAM use without X11. Unsupported fields may be absent. A failed query
  leaves PCI discovery and native sensors intact. To avoid waking a sleeping
  NVIDIA GPU, the all-card query is skipped while one is runtime-suspended.
  Nouveau uses the kernel's sensor interfaces; it does not require NVIDIA tools.
  If both hwmon and `power.draw` lack a reading, a separate query tries
  `power.draw.instant` then `power.draw.average` for that PCI address. The
  collector waits a minute before retrying if neither field returns a usable
  reading on any missing card. A working temperature sensor or a power limit
  does not mean the GPU reports actual watts.
- **AMD and Intel graphics:** AMDGPU can report GPU and memory-controller load
  and VRAM use in addition to `hwmon` readings. Intel i915 and Xe can report
  actual GT clocks via DRM. GPU `devfreq` clocks on platforms such as Mali
  and Adreno are labeled as reported clocks. Memory-controller load measures
  activity; **VRAM used** is the percentage of capacity occupied.
- **CPUs:** Intel `coretemp` and PECI, AMD `k10temp`, `zenpower` and energy
  counters, and CPU or SoC thermal zones are supported where exposed. Without
  CPUFreq policies, a reported MHz value from `/proc/cpuinfo` is for a logical
  CPU, not a measured physical-core clock. This is common in virtual machines.
- **Motherboards:** Open **All sensors** (`3`) for board and chipset identity,
  voltages, VRM temperatures, fan RPM and any other channels Linux exposes.
  ASUS ROG/TUF, Gigabyte/AORUS, MSI, ASRock, EVGA, BIOSTAR and other boards
  use the same driver-based discovery. It covers modern and legacy Nuvoton,
  ITE, Winbond, Fintek and µGuru layouts, vendor firmware interfaces and
  selected onboard PMBus regulators. See the [manufacturer and driver
  matrix](docs/decisions/0001-motherboard-sensors.md) for examples and limits.
  An unlisted brand can work without a profile.
- **Missing or ambiguous readings:** Check CPU (`5`) for labeled CPU rails and
  Memory (`4`) for DRAM/VDIMM and DIMM temperatures. Socket, fan and VRM
  thermistors stay with the board. `VIN5` is a raw pin, not necessarily +5 V.
  Disabled or faulted channels do not enter statistics; a real 0 RPM does.
  If only the board name appears, Linux has not exposed a usable board sensor
  to this user. Running the monitor as root cannot supply a wiring diagram.

No driver is loaded and no hardware permissions are changed by the collector.
The [Linux sensor ABI](https://docs.kernel.org/hwmon/sysfs-interface.html) and
[NVIDIA query interface](https://docs.nvidia.com/deploy/nvidia-smi/) expose
only what the hardware, drivers and current user allow.

## DRAM chip identification

Open **Memory** (`4`) to see the chip maker separately from the module brand.
When the stored SPD data supports a match, the panel shows the chip family,
confidence, evidence and a historical overclocking note. For a label lookup
without reading hardware, run `/usr/bin/python3 -IB collector.py --dram-ic 8810B`
from the plugin directory. See [DRAM markings and confidence](docs/dram-ics.md).

## What the numbers mean

| Source | Entries shown | Interpretation |
| --- | --- | --- |
| Linux `hwmon` | Power, voltages, current, temperatures, fan RPM, clocks and humidity | Instantaneous power is preferred when reported; otherwise the driver’s average is labeled. Configured caps are separate rows, not draw. GPUs retain their PCI address even when model names match. |
| Linux [CPUFreq](https://docs.kernel.org/admin-guide/pm/cpufreq.html) | CPU frequencies | Prefers the hardware reading. **Scaling** is the driver-reported fallback, which may be the last requested rate. **Shared** means one CPUFreq policy supplies the reading for more than one physical core, not that each was measured independently. |
| Intel base clock and [uncore frequency](https://docs.kernel.org/admin-guide/pm/intel_uncore_frequency_scaling.html) | Base clock (BCLK), ring or uncore MHz in Electrical and All | On supported Sandy Bridge through Broadwell CPUs, BCLK is the TSC rate divided by the nominal CPU ratio; the MS-7883 profile rounds to the nearest 1/32 MHz. The kernel reports the current uncore multiplier (MSR `0x621` on this Xeon) scaled by 100 MHz. Ring MHz uses BCLK instead. If the CPU has no supported BCLK calculation, the uncore row uses the driver's nominal scale. |
| Intel/AMD `powercap` | Available package and subdomain readings and power limits | For energy-only counters, watts are the change in joules divided by elapsed time. Protected package and immediate `core` and `dram` counters use the installed sampler when available; those readings are labeled **RAPL service average**. Package and subdomain readings can overlap. |
| AMD Navi 21 firmware | SoC and memory VID for supported `gpu_metrics` v1.3 tables; GFX VID when core voltage is unavailable | These are voltage requests reported by the firmware, not independent multimeter measurements. One PPT reading does not imply separate per-rail power sensors or wall power. |
| Motherboard `hwmon` | Named channels and unknown electrical inputs | Fixed Nuvoton supply pins can be named from the driver’s pin mapping. `inN` rows without driver labels or explicit mappings are not identified PSU rails; a voltage divider can make their raw value different from the rail voltage. |
| PMBus and batteries | Direct readings, or conservative `V × A` estimates where appropriate | PMBus estimates pair unique, explicitly matching instantaneous channels on the same chip/page only. Battery power is a rate magnitude; the reported battery status gives direction. USB-C UCSI values are negotiated, not actual draw. |

System power has its own group in **Electrical** and **All sensors**. DRAM and integrated GPU power domains appear in **Memory** and **Graphics** respectively, even if Linux lists their counters under the CPU package.

**Total GPU Power Draw** uses one primary reading per reporting GPU: `power1` input or driver average, a `hwmon` energy delta on energy-only devices, or NVIDIA `power.draw`. Duplicate PCI channels count once. **Total System Power Draw** uses a readable RAPL platform (PSys) meter when available. An [ACPI power meter](https://docs.kernel.org/hwmon/acpi_power_meter.html) that isn't marked as a battery appears under **System** with its own reading. The meter can cover only part of a machine, so it is not labeled as wall power or added to other readings. Without either reading, **~** marks a CPU package + GPU estimate, not wall power. It excludes other loads such as drives, fans and PSU losses. Integrated GPU and package telemetry can overlap. No estimate is shown without both kinds of input; a missing sample makes the affected sum unavailable, not zero. Min, Max and Avg track the combined readings, not the individual devices’ peaks.

This version does not open raw MSR devices or EC registers. Measurements without a usable direct reading or fallback show as unavailable rather than zero. Actual wall power, PSU rail power, and per-rail GPU watts require dedicated exposed telemetry; the plugin does not infer them from TDP, utilization, or unrelated rails.

### MSI MS-7883 voltage profile

For the MSI X99A GODLIKE GAMING rev. 1.0 with a single NCT6792 hwmon device driven by Linux `nct6775`, the plugin uses a [15-input HWiNFO voltage profile](docs/ms-7883-voltage-profile.md). Each profiled row is an estimate and retains the raw Linux input and multiplier. VCCIN (`in0_input`), CPU SA, CPU VCCIO, Vcore (`in10_input`) and Ring appear under the CPU when the package is unambiguous; otherwise they stay with the board. The profiled DRAM rails (`in12_input` and `in13_input`) appear under **Memory / DIMMs** regardless of CPU package identification. The map was verified with emulated ADC inputs, not by measuring the physical board. Explicit driver labels take precedence over the profile.

On supported systems, Intel package watts can come from the same [RAPL counter used by btop 1.4.8](https://github.com/aristocratos/btop/blob/v1.4.8/src/linux/btop_collect.cpp#L1032-L1068). The widget never runs `btop` or `sudo`; it reads Linux directly or consumes the sampler's package average. Voltages, requested VID and configured power limits are separate from measured watts.

References: [Linux hwmon ABI](https://docs.kernel.org/hwmon/sysfs-interface.html), [AMD GPU hwmon](https://docs.kernel.org/gpu/amdgpu/thermal.html), [powercap](https://docs.kernel.org/power/powercap/powercap.html), [PMBus](https://docs.kernel.org/hwmon/pmbus.html), [power supply class](https://docs.kernel.org/power/power_supply_class.html).

## Optional Dell iDRAC and Supermicro BMC readings

The widget reads a private local file. The separate `hwinfo-bmc` command
comes with [rusty-hwinfo](https://github.com/TyphooN-/rusty-hwinfo); it is
not part of the widget or its system reader package. On the same Linux host,
install the Rust tools from a checkout that includes `hwinfo-bmc` for this
optional feature. Normal hardware monitoring does not need Rust.

Use the interface the **management firmware** actually offers. A DDR1-era
system may only have a local IPMI device or no controller at all. A newer
PowerEdge or Supermicro board may offer IPMI 2.0, Redfish, or both. Neither
application contacts a BMC automatically. Run **one** of these one-shot
commands as the user running the monitor, never under sudo:

```sh
hwinfo-bmc local rack1
hwinfo-bmc ipmi rack1 bmc.example.org observer "$HOME/.config/hwinfo/ipmi-password"
hwinfo-bmc redfish rack1 bmc.example.org System.Embedded.1 "$HOME/.config/hwinfo/bmc.netrc"
hwinfo-bmc redfish-sensors rack1 bmc.example.org 1 "$HOME/.config/hwinfo/bmc.netrc"
```

Replace the example host and chassis ID with an authorized target. `rack1`
is a display alias; use a different one for each machine. Local IPMI needs
`/usr/bin/ipmitool` and existing device access. Remote IPMI requires LAN+
cipher 17 and a file containing the password. Redfish needs `/usr/bin/curl`,
a trusted HTTPS certificate and a netrc entry for the exact host. Use a
read-only account and a private regular file you own (mode `0600`, not a
symlink). Never put a password on the command line. `redfish` reads Thermal
and Power; `redfish-sensors` reads the chassis Sensors collection.

Look for **BMC · rack1** in **All sensors**. The last successful publication
replaces the previous target and expires after 120 seconds; rerun the sampler
to refresh. IPMI and Redfish readings never enter local power totals. See
[transport and cache limits](docs/decisions/0004-management-controllers.md).

## Architecture decisions

- [Motherboard identification, raw inputs and calibration](docs/decisions/0001-motherboard-sensors.md)
- [Per-socket caches, clocks and power accounting](docs/decisions/0002-cpu-and-power.md)
- [DDR1–DDR5 profiles, live timings and provider order](docs/decisions/0003-memory-timings.md)
- [Local IPMI and optional out-of-band management](docs/decisions/0004-management-controllers.md)
- [Hardware inventory, live utilization and Linux coverage limits](docs/decisions/0005-hardware-inventory.md)

## Development

Read a JSON snapshot with `/usr/bin/python3 -IB collector.py`, or add `--stream` to see successive samples and eligible powercap and hwmon energy deltas. Run `/usr/bin/python3 -IB collector.py --memory` for the one-shot module inventory. The collector reads local Linux interfaces and makes no network requests.

The optional `hardware` array contains ordered sections: `kind`, `title` and `fields` (pairs of label and formatted value). Use `groups` for numeric sensors, including `mib` (MiB) and `mib_per_sec` (MiB/s). A `warming` counter has no usable delta yet. Check `truncated` before comparing snapshots.

Run the Python and Node.js test suites and validate the widget with:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
node --test tests/model.test.cjs
omarchy plugin validate "$PWD"
omarchy agent look plugin "$PWD"
```

`bash install.sh --build-package DIRECTORY` builds the companion package for inspection without installing it or starting the timers.

## License

See [LICENSE](LICENSE) for the GNU General Public License, version 3.
