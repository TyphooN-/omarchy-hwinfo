# Omarchy Hardware Sensors

`typhoon.hwinfo` is an Omarchy bar plugin inspired by HWiNFO64’s Sensors window. Click the chip icon, or run `omarchy-shell shell summon typhoon.hwinfo`.

| View | Key | Shows |
| --- | --- | --- |
| **Electrical** (default) | `1` | Watts, volts, amps, voltage requests, configured power limits and CPU frequencies |
| **Temperature** | `2` | Temperature readings only, grouped by device |
| **All sensors** | `3` | Every exposed reading, including fans and clocks |
| **Modules** | `4` | Memory slots, part numbers, configured speed, and readable SPD profiles |

**Current / Min / Max / Avg** share one set of samples across views. `R` resets the statistics; `Esc` closes the panel. Click a group heading to collapse it, or use `G` to focus the table and `↑`/`↓` and `Enter` to navigate. The collector refreshes about every 1.5 seconds while the panel is open.

Click **Compact** or **Expand** (or press `S`) to switch sizes without changing the selected view, collapsed groups, or statistics. Expanded is the default and grows to fit the rows up to the monitor's available height. Compact limits the panel's width and height. In both sizes, the table scrolls when needed while the controls and column headers stay visible.

On systems with one confirmed CPU package, its power, limits, CPU voltages and temperatures share one collapsible device heading, like the GPU sections. The same heading is used in each view that has matching rows. When Linux cannot establish a single package, CPU sensor sources stay separate rather than assigning a reading to the wrong socket.

**All sensors** shows the CPU frequency in MHz on the matching core’s temperature row when Linux identifies an unambiguous match on a single-die `coretemp` device. Otherwise, CPU frequencies keep their own rows. **Electrical** shows the clocks in the CPU section with current, minimum, maximum, and average readings. **Temperature** shows no clocks.

**Memory / DIMMs** groups system-memory readings identified by driver labels, a board profile, or a DIMM thermal driver. Electrical shows shared DRAM rails. Temperature shows memory temperatures, including module sensors exposed by [`jc42`](https://docs.kernel.org/hwmon/jc42.html) and [`spd5118`](https://docs.kernel.org/hwmon/spd5118.html). All sensors can show both. An I²C device address distinguishes module sensors when available; it is not a motherboard slot number. Unmapped board channels and GPU memory stay with their original devices. The widget does not scan the memory bus or infer per-stick voltage or wattage from a shared rail.

**Modules** reads the SMBIOS memory-device properties that systemd's udev already exposes to the desktop user. It shows each reported populated slot's capacity, manufacturer, part number, ranks, and configured and maximum speeds where the firmware supplies them. A supported G.Skill part-number match is labeled as such if the firmware doesn't supply a manufacturer. The DDR clock equivalent is half the firmware-configured transfer rate, not a live clock reading.

The same view can read the JEDEC base timings from already-bound DDR4 `ee1004` and DDR5 `spd5118` devices, and DDR4 XMP 2.0 profiles when present. SPD records are listed by I²C address, separately from firmware slots. Stored CL–tRCD–tRP–tRAS timings and profile voltage are **not** the controller's current settings. Active timings, XMP 3.0 and EXPO are not decoded. Missing firmware or unreadable SPD is reported as unavailable. The view needs no sudo, never exports serial numbers, and cannot change memory settings.

## Install

Requires Omarchy with the Quickshell `KeyboardPanel` plugin kit, `/usr/bin/python3` (3.9+), and `jq`. The full install also needs x86-64 and the standard Arch `base-devel` tools. Run these commands from a terminal in the Omarchy session as your desktop user, **not** under `sudo`:

```bash
git clone https://github.com/TyphooN-/omarchy-hwinfo.git
cd omarchy-hwinfo

bash install.sh
```

The default install builds a local Arch package and asks for administrator authorization to install it and start `omarchy-hwinfo-rapl.timer`. The timer shares CPU package watts rounded to 0.1 W locally when Linux exposes a usable counter. It does not grant privileges to the widget or change the raw counter's permissions. Initial watts can take a few seconds to appear. Update readers alongside the sampler: older readers expect integers. With an older sampler the new widget shows `.0` for whole-watt samples. Unsupported hardware still shows its other sensors.

- **No administrator access:** `bash install.sh --widget-only` does not install or change the sampler or its timer. Direct Linux readings still work. Omarchy's generic Git plugin installer also installs only the widget.
- **Update:** Pull the updated source in this checkout and rerun `bash install.sh`. An existing widget keeps its bar placement and enabled/disabled setting. The installer prints a backup path and restarts Omarchy's shell to load changed widget files; open applications are not restarted. Rerun the installer if first-time widget registration was interrupted.
- **Stop sharing package watts:** `sudo systemctl disable --now omarchy-hwinfo-rapl.timer`. The widget stops using a snapshot when it is more than eight seconds old; directly readable measurements still work. To remove the companion package too, run `sudo pacman -R omarchy-hwinfo-rapl`. To hide the widget without deleting it, run `omarchy plugin disable typhoon.hwinfo`.

See [CPU package power](docs/cpu-package-power.md) for the sampler's permission model and verification limits.

## What the numbers mean

| Source | Entries shown | Interpretation |
| --- | --- | --- |
| Linux `hwmon` | Power, voltages, current, temperatures, fan RPM, clocks and humidity | Instantaneous power is preferred when reported; otherwise the driver’s average is labeled. Configured caps are separate rows, not draw. GPUs retain their PCI address even when model names match. |
| Linux [CPUFreq](https://docs.kernel.org/admin-guide/pm/cpufreq.html) | CPU frequencies | Prefers the hardware reading. **Scaling** is the driver-reported fallback, which may be the last requested rate. **Shared** means one CPUFreq policy supplies the reading for more than one physical core, not that each was measured independently. |
| Intel/AMD `powercap` | Available package and subdomain readings and power limits | For energy-only counters, watts are the change in joules divided by elapsed time. Protected package counters use the installed sampler when available; those readings are labeled **RAPL service average**. Package and subdomain readings can overlap. |
| AMD Navi 21 firmware | SoC and memory VID for supported `gpu_metrics` v1.3 tables; GFX VID when core voltage is unavailable | These are voltage requests reported by the firmware, not independent multimeter measurements. One PPT reading does not imply separate per-rail power sensors or wall power. |
| Motherboard `hwmon` | Named channels and unknown electrical inputs | Fixed Nuvoton supply pins can be named from the driver’s pin mapping. `inN` rows without driver labels or explicit mappings are not identified PSU rails; a voltage divider can make their raw value different from the rail voltage. |
| PMBus and batteries | Direct readings, or conservative `V × A` estimates where appropriate | PMBus estimates pair unique, explicitly matching instantaneous channels on the same chip/page only. Battery power is a rate magnitude; the reported battery status gives direction. USB-C UCSI values are negotiated, not actual draw. |

**Total GPU Power Draw** sums one primary `power1` reading per reporting GPU, preferring input over driver average and counting duplicate PCI channels once. **Total System Power Draw** uses a readable RAPL platform (PSys) meter when available. Otherwise **~** marks a CPU package + GPU estimate, not wall power. It excludes other loads such as drives, fans and PSU losses. Integrated GPU and package telemetry can overlap. No estimate is shown without both kinds of input; a missing sample makes the affected sum unavailable, not zero. Min, Max and Avg track the combined readings, not the individual devices’ peaks.

NVIDIA and other devices are shown only where a Linux `hwmon` driver exports sensors. This version does not query NVIDIA’s proprietary interface, MSRs, EC registers, or vendor APIs. Measurements without a usable direct reading or fallback show as unavailable rather than zero. Actual wall power, PSU rail power, and per-rail GPU watts require dedicated exposed telemetry; the plugin does not infer them from TDP, utilization, or unrelated rails.

### MSI MS-7883 voltage profile

For the MSI X99A GODLIKE GAMING rev. 1.0 with a single NCT6792 hwmon device driven by Linux `nct6775`, the plugin uses a [15-input HWiNFO voltage profile](docs/ms-7883-voltage-profile.md). Each profiled row is an estimate and retains the raw Linux input and multiplier. VCCIN (`in0_input`), CPU SA, CPU VCCIO, Vcore (`in10_input`) and Ring appear under the CPU when the package is unambiguous; otherwise they stay with the board. The profiled DRAM rails (`in12_input` and `in13_input`) appear under **Memory / DIMMs** regardless of CPU package identification. The map was verified with emulated ADC inputs, not by measuring the physical board. Explicit driver labels take precedence over the profile.

On supported systems, Intel package watts can come from the same [RAPL counter used by btop 1.4.8](https://github.com/aristocratos/btop/blob/v1.4.8/src/linux/btop_collect.cpp#L1032-L1068). The widget never runs `btop` or `sudo`; it reads Linux directly or consumes the sampler's package average. Voltages, requested VID and configured power limits are separate from measured watts.

References: [Linux hwmon ABI](https://docs.kernel.org/hwmon/sysfs-interface.html), [AMD GPU hwmon](https://docs.kernel.org/gpu/amdgpu/thermal.html), [powercap](https://docs.kernel.org/power/powercap/powercap.html), [PMBus](https://docs.kernel.org/hwmon/pmbus.html), [power supply class](https://docs.kernel.org/power/power_supply_class.html).

## Development

Read a JSON snapshot with `/usr/bin/python3 -IB collector.py`, or add `--stream` to see successive samples and eligible powercap deltas. Run `/usr/bin/python3 -IB collector.py --memory` for the one-shot module inventory. The collector reads local Linux interfaces and makes no network requests.

Run the Python and Node.js test suites and validate the widget with:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
node --test tests/model.test.cjs
omarchy plugin validate "$PWD"
omarchy agent look plugin "$PWD"
```

`bash install.sh --build-package DIRECTORY` builds the companion package for inspection without installing it or starting the timer.

## License

See [LICENSE](LICENSE) for the GNU General Public License, version 3.
