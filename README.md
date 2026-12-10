# Omarchy Hardware Sensors

`typhoon.hwinfo` is an Omarchy bar plugin inspired by HWiNFO64’s Sensors window. Click the chip icon, or run `omarchy-shell shell summon typhoon.hwinfo`.

| View | Key | Sensors |
| --- | --- | --- |
| **Electrical** (default) | `1` | Watts, volts, amps, voltage requests and configured power limits |
| **Temperature** | `2` | Temperature readings only, grouped by device |
| **All sensors** | `3` | Every exposed reading, including fans and clocks |

**Current / Min / Max / Avg** share one set of samples across views. `R` resets the statistics; `Esc` closes the panel. Click a group heading to collapse it, or use `G` to focus the table and `↑`/`↓` and `Enter` to navigate. The collector refreshes about every 1.5 seconds while the panel is open.

## Install

Requires a Quickshell-based Omarchy with the `KeyboardPanel` plugin kit and `/usr/bin/python3` (3.9+). No extra Python packages or root access are needed. Run these commands from a terminal in the Omarchy session:

```bash
git clone https://github.com/TyphooN-/omarchy-hwinfo.git
cd omarchy-hwinfo

# Create a new plugin directory; stop rather than overwriting an existing copy.
plugin_dir="${XDG_CONFIG_HOME:-$HOME/.config}/omarchy/plugins/typhoon.hwinfo"
mkdir -p -- "$(dirname -- "$plugin_dir")" &&
  mkdir -- "$plugin_dir" &&
  install -m 0644 manifest.json SensorWidget.qml SensorPanel.qml Model.js collector.py "$plugin_dir/" &&
  install -Dm0644 i18n/en.json "$plugin_dir/i18n/en.json" &&
  omarchy plugin validate "$plugin_dir" &&
  omarchy-shell shell rescanPlugins &&
  omarchy plugin enable typhoon.hwinfo --section right
```

If the plugin directory already exists, back up the installed copy before replacing it. To remove the widget from the bar without deleting files, run `omarchy plugin disable typhoon.hwinfo`.

## What the numbers mean

| Source | Entries shown | Interpretation |
| --- | --- | --- |
| Linux `hwmon` | Power, voltages, current, temperatures, fan RPM, clocks and humidity | Instantaneous power is preferred when reported; otherwise the driver’s average is labeled. Configured caps are separate rows, not draw. GPUs retain their PCI address even when model names match. |
| Intel/AMD `powercap` | Available package and subdomain readings and power limits | For energy-only counters, watts are the change in joules divided by elapsed monotonic seconds. First samples, permission errors and invalid intervals are not zero. Package and subdomain readings can overlap. |
| AMD Navi 21 firmware | SoC and memory VID for supported `gpu_metrics` v1.3 tables; GFX VID when core voltage is unavailable | These are voltage requests reported by the firmware, not independent multimeter measurements. One PPT reading does not imply separate per-rail power sensors or wall power. |
| Motherboard `hwmon` | Named channels and unknown electrical inputs | Fixed Nuvoton supply pins can be named from the driver’s pin mapping. `inN` rows without driver labels or explicit mappings are not identified PSU rails; a voltage divider can make their raw value different from the rail voltage. |
| PMBus and batteries | Direct readings, or conservative `V × A` estimates where appropriate | PMBus estimates pair unique, explicitly matching instantaneous channels on the same chip/page only. Battery power is a rate magnitude; the reported battery status gives direction. USB-C UCSI values are negotiated, not actual draw. |

NVIDIA and other devices are shown only where a Linux `hwmon` driver exports sensors. This version does not query NVIDIA’s proprietary interface, MSRs, EC registers, or vendor APIs. The plugin never changes permissions. If the CPU energy counter is root-only, its row shows **Permission denied**. Actual wall power, PSU rail power, and per-rail GPU watts require dedicated exposed telemetry; the plugin does not infer them from TDP, utilization, or unrelated rails.

### MSI MS-7883 voltage profile

For the MSI X99A GODLIKE GAMING rev. 1.0 with a single NCT6792 hwmon device driven by Linux `nct6775`, the plugin uses a [15-input HWiNFO voltage profile](docs/ms-7883-voltage-profile.md). Each profiled row is an estimate and retains the raw Linux input and multiplier. VCCIN (`in0_input`), CPU SA, CPU VCCIO, Vcore (`in10_input`) and Ring appear beside the Intel package wattage when there is one unambiguous package; otherwise they stay with the board. The map was verified with emulated ADC inputs, not by measuring the physical board. Explicit driver labels and ordinary readings on other hardware are unchanged.

Intel package watts come from the same [RAPL counter used by btop 1.4.8](https://github.com/aristocratos/btop/blob/v1.4.8/src/linux/btop_collect.cpp#L1032-L1068). They appear after two valid samples when the user's process has read access. btop's binary can have capabilities that an ordinary launcher does not inherit. The plugin does not execute btop or sudo, change access policy, derive package wattage from voltage, or treat configured limits as readings.

References: [Linux hwmon ABI](https://docs.kernel.org/hwmon/sysfs-interface.html), [AMD GPU hwmon](https://docs.kernel.org/gpu/amdgpu/thermal.html), [powercap](https://docs.kernel.org/power/powercap/powercap.html), [PMBus](https://docs.kernel.org/hwmon/pmbus.html), [power supply class](https://docs.kernel.org/power/power_supply_class.html).

## Development

Read a JSON snapshot with `/usr/bin/python3 -IB collector.py`, or add `--stream` to see successive samples and eligible powercap deltas. The collector reads local Linux interfaces and makes no network requests.

Run the Python and Node.js test suites and validate the widget with:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
node --test tests/model.test.cjs
omarchy plugin validate "$PWD"
omarchy agent look plugin "$PWD"
```

## License

See [LICENSE](LICENSE) for the GNU General Public License, version 3.
