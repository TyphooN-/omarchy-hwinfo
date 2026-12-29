# ADR 0003: Report verified memory settings without merging sources

Accepted · 2026-12-29

## Problem

Firmware can report a configured transfer rate and a DIMM can advertise
several JEDEC or overclocking profiles even when Linux exposes no active
timing registers. DDR generation, chipset name and retail CPU model do not
identify those registers. One X99 layout cannot safely decode Ivy Bridge-EP
or a Ryzen unified memory controller (UMC).

## Decision

Expose every supported field that passes the provider's validation, not just
CL–tRCD–tRP–tRAS. Keep the following independent in Memory and inventory JSON:

1. **Firmware**: populated slots, part, rank, size, voltage and speed when
   reported by udev/SMBIOS. Half the configured DDR rate is a clock equivalent,
   not a live measurement. Part-number matches are inferences.
2. **SPD**: read only EEPROMs already bound as `eeprom`, `at24` with name
   `spd`, `ee1004` or `spd5118`. Check size and the applicable checksum or CRC.
   Report by bus address; an address is not a slot. Decode JEDEC DDR1–DDR5,
   DDR3 XMP 1.1–1.3, DDR4 XMP 2.0, DDR5 XMP 3.0 and EXPO 1.0 where valid.
   DDR1 uses half-cycle CAS steps and distinct period encodings. A bound
   device can fail to read; count unreadable EEPROMs separately. Never probe
   more addresses to fill gaps. Do not export serial numbers or EEPROM dumps.
3. **Active controller**: a single provider per snapshot, selected below.
   Preserve sparse channel and chip-select identifiers, split read/write,
   refresh, secondary, turnaround, PHY and power-state fields when reported.
   Group channels only when their settings agree. Keep chip programming in
   `chips`, non-cycle modes in `modes`, and supported minimum comparisons in
   `below`. A minimum violation is not a stability test.

### Active sources in priority order

| Provider | Admission and limits |
| --- | --- |
| Native DDR1 `amd_k8` | AMD family 15 models 04h–2Fh **and** `1022:1102` at `00:18.2`–`00:1f.2`. Check controller state before decoding F2x88/8C/90/94. The ID alone also occurs with DDR2. Direct read or matching service data. Preserve CL2.5, clock/refresh mode and node identity. |
| Native DDR1 `intel_845` | `8086:1a30` or `8086:2560` at `00:00.0`; read DRT/DRC at 78h/7Ch only with existing access. Require initialized DDR, not SDR, and decode by layout. These values describe the controller, not individual DIMMs. |
| Native DDR3 `xeon_ddr3` | Selected E5 v1/v2 functions. V1 channel order is 4,5,0,1; v2 uses a different refresh encoding (implicit zero low bit). Accept the original three-word and supported seven/eleven-word layouts only. Do not read undocumented tail registers on the second controller. |
| Native DDR4 | Allowlisted E5 v4 functions, including the X99 configuration. Preserve the original JSON layout. Require controller/MR0 CAS agreement and plausible refresh. Separate MR0 tWR/tRTP and the scrambling-enable indication. Never read or export the seed. No assumption that v3 has this layout. |
| AMD `amd_umc` | If no native set is usable, try the packaged unprivileged `umc-reader`. An existing compatible `ryzen_smu` must permit fixed SMN read requests. Decode DDR4/DDR5 and supported low-power layouts, the active P-state, up to twelve controllers and four chip selects per controller. Keep per-CS refresh and meaningful zero delays. No arbitrary address, mailbox write or module loading. |
| `corefreq` | Last fallback: an existing `/usr/bin/corefreq-cli -M` with its daemon. Match complete C-locale legacy, Intel or Zen headings for DDR2–DDR5, including two-digit channels. Reject inconsistent or unidentified tables. The JSON report can omit Zen fields. Some CLI versions open shared memory read-write even for this report; this is not a read-only mapping guarantee. |

The widget uses the packaged snapshot for Xeon. Rust first tries existing
read access to the fixed PCI fields, then the snapshot. A timing service on
x86-64 Arch uses systemd 253+ `OpenFile=` with fixed read-only descriptors,
an isolated root and **no capabilities**. It matches exact identities, not
just candidate addresses. The timer can be skipped outside those layouts.
Version 1 `memory.json` is sampled once a minute; reject records older than
150 seconds, future timestamps, mismatched PCI functions and malformed data.
Do not patch a partial set with another provider, SPD or a guessed safe value.
Missing or undecodable data leaves the other views usable.

## Evidence and consequences

The MS-7883/X99 host exposed four channels, eight DIMMs and 34 controller
fields. DDR1, E5 v1/v2, AMD UMC and other CoreFreq layouts have synthetic
coverage; physical access on other boards remains dependent on firmware,
drivers and permissions. In particular, DDR2 SPD does not guarantee a
CoreFreq report, and a BMC cannot substitute for a memory controller.

Decoder references: JEDEC 21-C §4.1.2.4 Appendix D, AMD 26094 rev 3.30
§§3.5.9–11, Intel 82845 DDR §§3.5.17–18 and 82845GE/PE §§3.5.1.18–19,
Intel 326509 table 4-14 and §4.4.11, Intel 329188 §2.6, Linux
[sb_edac](https://github.com/torvalds/linux/blob/v6.18/drivers/edac/sb_edac.c),
[CoreFreq](https://github.com/cyring/CoreFreq/tree/fb9fdb59616e16fdf1722594035b2d0708a59a03),
[ryzen_smu](https://github.com/brauliobo/ryzen_smu) and
[ZenSMU](https://github.com/brauliobo/zensmu/tree/fcd3de4d42fdd683957270088903a93608862113).

## Implementation and checks

[Memory reader](../../packaging/memory-reader.c), [unit](../../packaging/omarchy-hwinfo-memory.service),
[UMC helper](../../packaging/umc-reader.c), [collector](../../collector.py) and
[model](../../Model.js) share the allowlists and presentation contract. Exercise
[DDR1](../../tests/test_ddr1.py), [native snapshots](../../tests/test_memory_reader.py),
[UMC](../../tests/test_umc_reader.py), [CoreFreq](../../tests/test_corefreq.py)
and [rendering data](../../tests/model.test.cjs).
