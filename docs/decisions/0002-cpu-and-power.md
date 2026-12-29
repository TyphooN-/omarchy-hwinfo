# ADR 0002: Separate socket inventory, live measurements and derived power

Accepted · 2026-12-29

## Context and decision

A logical CPU, a physical core, a die, a cache instance and a power domain
are different things. Counting `/proc/cpuinfo` records as cores doubles the
count on many SMT systems. A package number in a driver label is not always
a physical socket number.

Use [Linux topology](https://docs.kernel.org/admin-guide/cputopology.html)
and online CPU membership to join logical CPUs to packages, dies and cores.
Show vendor, model, family/model/stepping, microcode and reported capabilities
per socket when available. Use the level, type and online sharing set to count
a cache once across siblings, then group equal geometries. Report **instances
× per-instance size**, ways, line size and sharing. Keep instruction and data
caches and different geometries separate. Omit an unknown inventory rather
than constructing a processor from a sensor label.

In CPU and All sensors, join a thermal row and clock only for an unambiguous
core. Keep unmatched clocks visible. Prefer `cpuinfo_cur_freq`; identify
`scaling_cur_freq` as a driver value and mark a policy shared across cores.
Do not imply a requested clock is a hardware measurement. Static `cpuPackages`
metadata is not a time series and does not contribute to sensor counts.

Use readable [powercap](https://docs.kernel.org/power/powercap/powercap.html)
energy deltas over each counter's own interval, or fresh matching sampler
records for protected readings. Keep package, nested core and DRAM values
separate; do not sum overlapping domains. Package watts display one decimal
in current and history columns. Do not treat repeated service timestamps as
independent measurements. Reject power and clock records older than eight
seconds. Missing, sleeping or denied is not zero.

Only the confined RAPL service gets `CAP_DAC_READ_SEARCH`, never an executable
file, desktop process, installer user or memory reader. It publishes selected
watts and timing references locally, not raw counters. A calculated base clock
and an uncore multiplier are distinct from per-core frequencies. Reading an
already accessible clock source does not authorize arbitrary MSR access.

## Consequences

One primary reading per GPU contributes to GPU draw. Prefer a platform meter;
keep ACPI meter scope explicit. Without such a meter, label a complete CPU
package plus GPU sum as an estimate, not wall draw. It can omit fans, drives
and losses and overlap integrated graphics. Limits, negotiated power, VRM
estimates and BMC readings are never additional terms. Verify geometry with
`lscpu -C -B -J`, not by multiplying the number of threads by cache size.

## Implementation and checks

[collector.py](../../collector.py), [Model.js](../../Model.js) and
[SensorPanel.qml](../../SensorPanel.qml) separate inventory, statistics and
layout. [Vendor fixtures](../../tests/test_vendors.py) and the
[panel check](../../tests/PanelSize.qml) cover topology and rendering. See
[CPU package power](../cpu-package-power.md) for the service boundary.
