# ADR 0005: Separate hardware inventory from live measurements

Accepted · 2026-12-29

## Problem

A device can have a useful identity without any readable sensors. Conversely,
a drive's I/O rate or a GPU's memory allocation cannot be represented by a
static device description. Linux also exposes different details depending on
the driver, its power state and the permissions of the current user.

## Decision

Collect an ordered, read-only inventory at the first sensor snapshot. Cache it
for that collector's lifetime, including negotiated PCIe links, power state,
display modes and network link speed. Reopen to rescan after hotplug or a
configuration change. Keep live values in the normal sensor groups. Do not
start a service, bind a driver, scan an I²C bus or log in to a remote system to
populate inventory. Use selected public attributes rather than raw firmware
tables, device serials, machine UUIDs or MAC addresses.

Both monitors use the same optional `hardware` array. Each section carries a
`kind`, `title` and ordered `fields` of `[label, value]` strings. Repeated titles
are legitimate. Collectors emit at most 64 sections, 24 fields per section and 512 fields
overall. Check `truncated` before treating a report as complete. Per-socket
`cpuPackages` and the separate memory inventory keep their existing formats.

| Area | What Linux can supply | Interpretation |
| --- | --- | --- |
| CPU | `/proc/cpuinfo`, topology, caches, SMT, boost, P-state and CPUFreq policies | Feature flags do not prove virtualization is enabled in firmware. Group identical policies, not physical cores. Frequency limits are not measured clocks. |
| Board and chassis | DMI system, board, chassis, BIOS version/date and EFI presence | Use firmware labels as reported. Missing EFI evidence does not establish legacy boot. |
| PCI and graphics | PCI IDs, subsystem, revision, driver, current/maximum link, GPU model, VBIOS, memory pools and clock states | Match the full PCI address, not a card index. AMD KFD topology must uniquely match the GPU and device ID. Compute units require an integral SIMD ratio; conflicting memory banks do not establish bus width. |
| Displays | DRM connector modes and validated EDID base data, including model, size, input depth and first detailed timing | Supported modes and monitor capabilities do not identify the current desktop resolution or output color depth. |
| Storage | Controllers, whole drives, firmware, capacity, sector sizes, write cache and discard limits | Linux block size counts use 512-byte sectors even on 4K devices. Throughput and busy time cannot diagnose SMART health. |
| Devices | Network adapter and link, USB identity and declared power, sound cards and codecs, battery chemistry, capacities and cycles | Advertised USB current is not consumption. Charge and energy use different units. |

## Live readings

- Use successive `/proc/stat` counters for total, package and physical-core
  usage. Combine sibling tick deltas, not percentages. Do not add guest time
  twice. Exclude idle and I/O wait from busy time; show wait and steal separately.
- Use `MemTotal - MemAvailable` for used memory, not `MemTotal - MemFree`.
  Keep swap separate. Compute battery wear from full versus design capacity
  only when the units match.
- Divide whole-drive sector and adapter byte deltas by elapsed time for MiB/s.
  Drive utilization uses time with I/O in progress. A missing baseline or
  discontinuity needs a new sample (`warming`), not a made-up zero or spike.
- Keep allocated GPU memory separate from controller load. AMD CPU-visible
  VRAM is a window onto VRAM, not extra memory; GTT is a separate pool.
  A marked DPM state is a driver selection, not a measured oscillator clock.

## Limits

These sources cover parts of CPU-Z, GPU-Z and HWiNFO64, not every field on
every platform. Do not infer a retail SKU, process node, die size, transistor
count, shader/ROP count or proprietary boost-limit reason from a family name.
Private controller registers, unavailable vendor telemetry and privileged
SMART logs remain outside this inventory. Stored SPD timings, firmware settings
and active controller values remain distinct; see [ADR 0003](0003-memory-timings.md).

## Panel

Keep the six existing sensor tabs. Show inventory as a disclosure in All sensors,
CPU and Graphics so it remains reachable even if a device supplies no live rows.
Validate the bounded section and field lists in the panel model and render
hardware-provided labels and values as plain text. Closing the panel stops its
collector. Inventory does not contribute samples to Min, Max or Avg.
