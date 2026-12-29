# ADR 0001: Identify motherboard sensors by driver and bus

Accepted · 2026-12-29

## Problem

Two revisions sold under one name can have different voltage dividers. The same
monitor can appear on a motherboard, a graphics card or a USB adapter. Labeling
`in1` as Vcore based on a brand, or treating every fan as a motherboard fan,
can make a perfectly good ADC reading misleading during an overclock.

## Decision

Read the [Linux hwmon ABI](https://docs.kernel.org/hwmon/sysfs-interface.html)
as the current user. Use the named class device, or the physical device for
legacy layouts without a class name. Resolve aliases inside sysfs and read a
device once. Do not mix a named class device with its parent's attributes.
Use DMI board vendor/product and, for placeholders, the system identity for
**display**. Show identifiable chipset/bridge PCI IDs even if the local PCI
name database is missing. Identity without measurements gets an availability
row, not a zero. Unknown monitors can still show generic sensor readings.

| Board families in scope | Where readings can come from |
| --- | --- |
| ASUS ROG, Crosshair, Maximus and TUF | ASUS EC, WMI sensors, ATK0110, ASB100/AS99127F or a supported Super I/O |
| Gigabyte/AORUS | `gigabyte_wmi`, ITE IT86/87 series including IT87952, or other bound monitors |
| MSI MEG, MPG, MAG and X99 | Nuvoton including NCT6683/6686/6687 and NCT67xx, or the kernel's onboard `msi_mystic_light` hwmon provider |
| ASRock Taichi/OC Formula, EVGA DARK, BIOSTAR, NZXT N7, Colorful, MAXSUN, GALAX and SAPPHIRE | Standard hwmon exports such as Nuvoton, ITE, Fintek, Winbond and supported regulators; no reliance on a branded utility |
| Intel enthusiast boards, Supermicro/SUPERO, Dell, HUANANZHI and MACHINIST | Onboard monitors, thermal zones and any exposed firmware sensors; management-controller readings are [separate](0004-management-controllers.md) |
| ABIT, DFI, EPoX, ECS, Foxconn and SOYO | µGuru/µGuru3, Winbond W83, Fintek F71/F81, ITE, SMSC, National PC87, VIA and SiS families, including legacy attribute layouts |

These are examples, **not** a vendor allowlist, a wiring database or a claim
that each board ships a particular chip. The same rules apply to unlisted
manufacturers. Loading a missing driver, forcing a chip ID, accessing raw
ports or probing an I²C bus is outside this decision.

### Attribution and quality

- Check the nearest PCI function and the bound driver. Shared LM/ADM/ADT
  monitors need platform or host SMBus evidence. For PMBus regulators require
  host SMBus and a recognized I²C binding, such as `isl68137` (including
  RAA229004), `mp2975`, `xdpe12284` or `tps53679`. A `pmbus` name alone
  does not identify a motherboard. Exclude display and power-supply paths.
- USB is normally peripheral. Admit the kernel's DMI-matched MSI provider and
  the NCT6694 Super I/O's own `nct6694-hwmon` child, not every downstream
  device. A matching vendor string, cooler or RGB product ID is insufficient.
- Route explicit CPU electrical channels (e.g. CPU VDDP and CPU VRM output
  current) to CPU. Route DRAM/VDIMM/DDR rails and explicit DIMM temperatures
  to Memory. A socket thermistor, VRM temperature, bare VTT or a DIMM fan is
  still a board sensor. GPU memory belongs to its graphics card.
- Preserve kernel labels and units. Generic `inN`, `VIN5` and `Voltage #2`
  are raw pin readings. Documented Nuvoton supply pins identify chip supplies,
  not PSU rail mappings. The replay-derived MS-7883 estimate requires the exact
  MSI board/revision, one NCT6792 and its `nct6775` binding. Show the original
  millivolts and multiplier. Do not transfer the profile to a similar board.
- A disabled or faulted input is unavailable, including a zero returned by
  that channel. Do not add it to statistics. A threshold alarm alone does not
  invalidate a reading: a stopped fan may legitimately report 0 RPM. Caps,
  VID requests and driver averages stay distinct from instantaneous readings.
- Prefer direct power. A [PMBus](https://docs.kernel.org/hwmon/pmbus.html)
  estimate needs unique instantaneous `vin`/`iin` or matching `voutN`/`ioutN`
  on the same device and page. Never pair by file number, combine phases or
  add the estimate to system power. Keep estimates visibly distinct.

## Consequences and sources

A board can show fewer named rails than a vendor application. Adding a new
mapping requires routing and scaling evidence, an exact match, and a negative
fixture for the nearest lookalike. A synthetic DMI change tests identification,
not physical calibration. See Linux's [driver index](https://docs.kernel.org/hwmon/),
[IT87](https://docs.kernel.org/hwmon/it87.html),
[NCT6683](https://docs.kernel.org/hwmon/nct6683.html),
[NCT6775](https://docs.kernel.org/hwmon/nct6775.html),
[MSI provider](https://github.com/torvalds/linux/blob/master/drivers/hwmon/msi_mystic_light.c)
and [NCT6694 binding](https://github.com/torvalds/linux/blob/master/drivers/hwmon/nct6694-hwmon.c).

## Implementation and checks

[collector.py](../../collector.py) owns enumeration, attribution and power
estimation. [Board fixtures](../../tests/test_boards.py) exercise the identity
matrix, duplicate links, legacy layouts, bus exclusions, ownership and quality.
[Model tests](../../tests/model.test.cjs) check unavailable readings and history.
The [MS-7883 experiment](../ms-7883-voltage-profile.md) records the scope of
the sole board-specific voltage profile.
