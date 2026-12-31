# Hardware Info Tools Comparison

> Comparing **`omarchy-hwinfo`**, **`rusty-hwinfo`**, and **`bloody-hwinfo`** against existing Linux and Windows hardware monitoring tools — with a focus on enthusiast overclocking, hardware review benches, and enterprise/homelab server power telemetry.

## The Suite

All three implementations share the same hardware telemetry model, sensor semantics, verification rules, and read-only least-privilege security boundary:

| Repo | Form Factor & Stack | Target Environment |
| --- | --- | --- |
| **`omarchy-hwinfo`** | Omarchy desktop bar panel (`typhoon.hwinfo`: QML + Python collector + confined static C systemd readers) | Omarchy / Wayland desktop + headless Arch (`--readers-only` / `--sampler-only`) |
| **`rusty-hwinfo`** | Rust TUI + standalone HWiNFO64-style GUI (`rusty-gui-hwinfo` via optional `egui`/`eframe`) + `hwinfo-bmc` CLI | Any Linux desktop, SSH session, or headless server (no Omarchy required) |
| **`bloody-hwinfo`** | Native Blood implementation with full feature parity across sensors, memory timings, DRAM IC ID, power accounting, and inventory | Power users, overclockers, and Linux workstations/servers |

### Design Philosophy (Built for the HWiNFO64 / CPU-Z / GPU-Z / ZenTimings / XtremeSystems Crowd)

Target audience: hardware reviewers, extreme overclockers, memory tuners, and homelab/server operators (the **der8auer, K|NGP|N, Fugger / XtremeSystems, JayzTwoCents** mindset) who need real register-level truth on Linux rather than cosmetic dashboards — including people switching over from Windows who are used to one tool covering the whole machine.

Core rules enforced across the suite:

1. **No fabricated numbers:** Missing, denied, faulted, disabled, or sleeping sensors stay unavailable — never `0 W`, `0 V`, or guesses derived from TDP or utilization.
2. **Strict provenance:** Stored SPD profiles never substitute for active memory controller timings; requested scaling clocks (`scaling_cur_freq`) stay visibly distinct from hardware readings (`cpuinfo_cur_freq`); VID requests and configured power limits stay distinct from measured volts and watts; unmapped motherboard ADC pins stay honestly labeled as raw `inN`.
3. **No double-counted power:** Overlapping RAPL domains (package vs. core/DRAM, MSR vs. MMIO), PMBus VRM estimates, and out-of-band BMC PSU readings are never summed together.
4. **Least privilege by default:** No root GUI, no setuid binaries, no widening `/sys/class/powercap/.../energy_uj` permissions (`0400` stays intact), no raw `/dev/cpu/*/msr` dumps, no unsolicited I²C bus probing, and no third-party kernel driver loading.

---

## Side-by-Side Comparison vs. Available Tools

Legend: **Full** = native/built-in · **Partial** = limited scope or requires manual setup/root · **No** = not supported

| Capability | **Our Suite** (`omarchy` / `rusty` / `bloody`) | `lm-sensors` | `btop` | `nvtop` / `amdgpu_top` | `CPU-X` | `Hardinfo2` | `Mission Center` | `inxi` / `fastfetch` | `CoreFreq` | `ipmitool` / `redfishtool` | **Windows Benchmarks** (`HWiNFO64` + `CPU-Z` + `GPU-Z` + `ZenTimings` + `Thaiphoon`) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Live active RAM timings (primaries + secondaries/turnarounds)** | **Full** (DDR1 K8/i845, Xeon E5 v1/v2/v4, AMD Zen UMC via `ryzen_smu`; CoreFreq fallback DDR2–DDR5) | No | No | No | Partial (limited platforms) | No | No | No (SPD/DMI only) | **Full** (kernel module + daemon) | No | **Full** (across multiple tools; ring-0 drivers) |
| **JEDEC speed-grade minimum timing checks & MR0 readback** | **Full** (Xeon E5 v4 DDR4 by x4/x8/x16 chip width + MR0 tWR/tRTP + scrambling) | No | No | No | No | No | No | No | No | No | Partial (tool-dependent) |
| **Stored SPD decoding (DDR1–DDR5 JEDEC + XMP 1.1–3.0 + EXPO 1.0)** | **Full** (CRC/parity verified, secondary timings included) | No | No | No | Partial | Partial (`decode-dimms`) | No | Partial | Partial | No | **Full** (`Thaiphoon` / `HWiNFO64`) |
| **DRAM IC / die identification + OC confidence tiers** | **Full** (BH-5, D9GMH, B-die, CJR/DJR, DDR5 A/M-die, G.Skill `042` codes) | No | No | No | No | No | No | No | No | No | **Full** (`Thaiphoon` / manual) |
| **Real BCLK & Ring/Uncore scaled by actual BCLK** | **Full** (TSC-derived BCLK Sandy–Broadwell + `intel_uncore_frequency` × real BCLK) | No | No | No | Partial | No | No | No | **Full** | No | **Full** |
| **Per-socket topology & accurate shared cache geometry** | **Full** (`instances × size`, ways, line size, shared threads; L3 counted once) | No | Partial | No | **Full** | Partial | Partial | Partial | **Full** | No | **Full** |
| **CPU RAPL watts out of the box (without root UI or `chmod`)** | **Full** (confined static-PIE `CAP_DAC_READ_SEARCH` sampler: package, core, DRAM at 0.1 W) | Partial (only if hwmon exposed) | Partial (needs root/`chmod`/cap on `energy_uj`) | No | No | No | Partial | No | **Full** (kernel module) | No | **Full** (ring-0 driver) |
| **Multi-GPU & headless compute cards (NVIDIA/AMD/Intel/ARM)** | **Full** (PCI BDF disambiguated, suspend-safe NVIDIA, Navi 21 VID, KFD CUs/bus width, Xe/i915 per-tile clocks) | Partial | Partial | **Full** | No | Partial | Partial | Partial | No | No | **Full** (`GPU-Z` / `HWiNFO64`) |
| **Motherboard Super I/O + PMBus VRMs + transparent board profiles** | **Full** (modern + legacy Super I/O, PMBus VRM `V × A`, replay-verified MS-7883 profile w/ raw mV) | **Full** (raw labels unless `sensors.conf`) | Partial | No | Partial | Partial | No | Partial | Partial | No | **Full** (largest closed board DB) |
| **Total System Power Draw (PSys, ACPI meter, honest `~` CPU+GPU)** | **Full** (anti-double-counting, explicit scope, never fakes wall power) | No | No | No | No | No | No | No | Partial | No | **Full** (platform-dependent) |
| **Server BMC power & sensors (Dell iDRAC, Supermicro IPMI 2.0 & Redfish)** | **Full** (opt-in `hwinfo-bmc`: Local IPMI, LAN+ cipher 17, Redfish PSU AC in / DC out / line V, kept separate from RAPL) | Partial (`ipmisensors` local only) | No | No | No | No | No | Partial | No | **Full** (CLI only, no desktop/TUI fusion) | Partial (HWiNFO IPMI/BMC on Windows) |
| **Shared Min / Max / Avg session statistics** | **Full** (HWiNFO64-style across views) | No | Graphs only | Graphs only | No | No | Graphs only | No | **Full** | No | **Full** |
| **Hardware inventory (DMI/BIOS/EC, PCIe links, EDID, disks, NICs, USB, audio, battery wear)** | **Full** | No | No | Partial (GPU) | Partial | **Full** | Partial | **Full** | Partial | No | **Full** |
| **Read-only least-privilege security boundary** | **Full** (no root UI, no setuid, zero-cap `memory-reader`, no raw MSR/I²C probing) | **Full** (except `sensors-detect`) | Partial (often elevated for RAPL) | **Full** | Partial | Partial | **Full** | Partial (`sudo` for DMI/SPD) | Low (custom ring-0 kernel module) | **Full** (creds management manual) | Low (signed ring-0 drivers required) |
| **Write controls (fan curves, OC sliders, power limits)** | **No** (strictly read-only by design) | No (`pwmconfig` separate) | No | Partial (`LACT`/`CoreCtrl` separate) | No | No | No | No | Partial | Yes (IPMI/Redfish writes) | Partial (separate tools: Afterburner/Ryzen Master) |

---

## Deep Dive: What Our Tools Show That Usual Linux Tools Don't

### 1. Live Active Memory Controller Timings (DDR1 through DDR5)

Usual Linux tools (`dmidecode`, `inxi`, `lshw`, `fastfetch`, `Mission Center`) report firmware-configured transfer rates or stored SPD tables — not what the memory controller actually trained and programmed. Our stack reads active controller registers directly using a strict provider priority order and **never** splices providers or falls back to SPD:

1. **Native DDR1 — AMD K8 (`amd_k8`) & Intel 845 (`intel_845`):** Preserves half-cycle CAS latencies (`CL 1.5 / 2 / 2.5`), K8 `IdleLimit`, `MemClk`, `Tref`, `AsyncLat`, and `RdPreamble`, plus Intel 845/GE/PE `DRT`/`DRC` decoding.
2. **Native DDR3 — Intel Xeon E5 v1/v2 (`xeon_ddr3`):** Sandy Bridge-EP and Ivy Bridge-EP PCI IMC functions (`3cb0`–`3cb5`, `0eb0`–`0eb5`, `0ef0`–`0ef5`), decoding up to **42 fields** including generation-specific refresh encodings, `tCWL` adjustments, rank/DIMM turnarounds (`tRDRDDR`/`DD`, `tWRWRDR`/`DD`, `tWRRDSR`/`DR`/`DD`, `tRDWRSR`/`DR`/`DD`), `tXS`/`tXSDLL`, `tZQCS`/`tZQoper`, and RDIMM `tSTAB`/`tMRD_RDIMM`.
3. **Native DDR4 — Intel Xeon E5 v4 / X99 (`xeon_ddr4`):** Decodes **34 controller timing fields** per channel across up to two controllers/eight channels, cross-checks controller CAS against the DRAM **MR0** shadow register, reports MR0 chip `tWR` and `tRTP` separately, detects **memory scrambling** status (without reading the seed), and automatically flags timings below the **JEDEC DDR4 speed-grade minimum** in cycles for the configured rate and widest chip organization (`x4`, `x8`, `x16`).
4. **Native AMD Zen DDR4 / DDR5 / LPDDR4 / LPDDR5 (`amd_umc`):** Uses the packaged unprivileged `umc-reader` against an existing compatible `/dev/ryzen_smu` read-only SMN interface — decoding up to **12 UMC channels**, the active memory **P-state**, Gear Down Mode (`GDM`), DDR5 read/write preambles & postambles (`tRDPRE`/`tWRPRE`/`tRDPOST`/`tWRPOST`), per-chip-select refresh (`tRFC1`, `tRFC2`, `tRFC4`, `tRFCsb`, `tREFSBRD`), turnaround timings, PHY delays, and **60+ timing fields** total.
5. **CoreFreq Fallback (`corefreq`):** Consumes `/usr/bin/corefreq-cli -M` when a local CoreFreq daemon is already running, covering Legacy (DDR2/DDR3), Intel (with `Gear` and `SG`/`DG`/`DR`/`DD` turnarounds), and Zen (with `BGS`, `BGS_ALT`, `GDM`, `PDM`) tables.

**Security highlight:** On Arch/systemd 253+, `omarchy-hwinfo-memory.service` uses systemd `OpenFile=` to open the fixed PCI config files read-only before dropping privileges, so `memory-reader` executes inside an isolated root with **zero Linux capabilities** (`CapabilityBoundingSet=`).

### 2. Stored SPD Profiles & Enthusiast DRAM IC / Die Identification

- Reads only EEPROMs already bound to Linux drivers (`eeprom`, `at24` `spd`, `ee1004`, `spd5118`), validates checksums/CRCs and separate JEP106 manufacturer odd-parity bits, and exports **no serial numbers**.
- Decodes **DDR1–DDR5 JEDEC**, **DDR3 XMP 1.1–1.3**, **DDR4 XMP 2.0**, **DDR5 XMP 3.0**, and **AMD EXPO 1.0**, including secondary timings.
- Separates the **DRAM chip manufacturer** from the **module brand** and identifies classic and modern enthusiast dies using the offline IC catalog (`dram-ics.tsv` / `--dram-ic CODE`):
  - **DDR1:** Winbond BH-5, BH-6, CH-5; Samsung TCCD
  - **DDR2:** Micron D9GMH, D9GKX
  - **DDR3:** Elpida Hyper, Samsung HYK0, SK hynix MFR
  - **DDR4:** Samsung B-die, Samsung C-die, SK hynix CJR, SK hynix DJR, Micron Rev. E, Micron Rev. B
  - **DDR5:** SK hynix 16 Gbit M-die, SK hynix 16 Gbit A-die
- Supports exact IC markings and G.Skill `042` sticker suffixes (`8810B`, `8810C`, `8821C`, `8821D`), reporting explicit confidence tiers (**Confirmed**, **High**, **Probable**, **Unknown**) alongside historical overclocking notes — never guessing a die from a retail kit name or primary timing string alone.

### 3. Real BCLK, Uncore/Ring Clock & Accurate Per-Socket Topology

- **True Base Clock (BCLK):** On Sandy Bridge through Broadwell Intel CPUs where TSC tracks the nominal ratio × BCLK, the sampler measures TSC against `CLOCK_MONOTONIC_RAW` (with `CLOCK_BOOTTIME` suspend rejection) and divides by the nominal ratio — applying 1/32 MHz step rounding on the MS-7883 profile.
- **Ring / Uncore Clock:** Reads `intel_uncore_frequency` (`current_freq_khz`, kernel MSR `0x621` exposure) and scales by the **measured BCLK** rather than assuming 100.0 MHz.
- **Honest Core Clocks:** Prefers `cpuinfo_cur_freq` over `scaling_cur_freq` (clearly marking driver-requested scaling clocks and shared CPUFreq policies) and pairs unambiguous core clocks directly onto the matching `coretemp` thermal row.
- **Accurate Cache & Socket Geometry:** Joins logical CPUs by Linux `physical_package_id`, `die_id`, and `core_id`; counts shared caches (such as L3) **once per sharing group** rather than multiplying by thread count, reporting `instances × size`, associativity (ways), cache-line size, and thread sharing.

### 4. Motherboard Sensors, Onboard PMBus VRMs & Transparent Calibration

- Driver- and bus-based discovery covering ASUS (EC/WMI/ATK0110/ASB100), Gigabyte/AORUS (`gigabyte_wmi`, ITE IT86/87/IT87952), MSI (Nuvoton NCT66xx/67xx, `msi_mystic_light`), ASRock, EVGA, BIOSTAR, Supermicro, Dell, and retro OC boards (ABIT µGuru/µGuru3, DFI, EPoX, Winbond, Fintek, SMSC, VIA, SiS).
- Recognizes onboard host-SMBus **PMBus VRM regulators** (`isl68137` / Renesas RAA229004, `mp2975`, `mp2856`/`2888`/`2891`, `xdpe12284`/`152c4`, `tps53679`, `ir35221`/`38064`) and computes conservative same-page `V × A` rail power estimates (`vin × iin`, `voutN × ioutN`) when direct watts are absent.
- Supports replay-verified board voltage profiles — starting with the **MSI X99A GODLIKE GAMING (MS-7883 rev. 1.0)** 15-input NCT6792D map (`VCCIN`, `+5V`, `+3.3V`, `+12V`, `CPU SA`, `CPU VCCIO`, `Vcore`, `Ring`, `DRAM CH_A/B`, `DRAM CH_C/D`) — while keeping the raw Linux millivolts and multiplier transparent and refusing to transfer the profile to unverified boards.

### 5. Multi-GPU & Headless Compute Visibility

- Discovers all PCI display and headless 3D/compute controllers (even without a display, X11/Wayland session, or hwmon driver), disambiguating identical cards by full PCI BDF address.
- **NVIDIA:** Uses `nvidia-smi` when available, skips global queries when any NVIDIA GPU is runtime-suspended (so Optimus/dGPUs aren't woken), and falls back from `power.draw` to `power.draw.instant` / `power.draw.average` with backoff.
- **AMD:** Combines `amdgpu` hwmon (edge/hotspot/memory temp, PPT, clocks, fan, VDDGFX/VDDNB) with Navi 21 `gpu_metrics` v1.3 firmware VIDs (GFX/SoC/memory), VRAM / CPU-visible VRAM / GTT allocation pools, active DPM clock states, and ROCm/KFD compute unit count, wavefront size, and VRAM bus width.
- **Intel & ARM:** Reads actual `i915`/`xe` per-tile GT clocks (`act_freq` / `rps_act_freq_mhz`, not requested clocks), ARM `devfreq` GPU clocks (Mali/Adreno/Panfrost/Panthor/V3D), and server Matrox G200 / ASPEED controllers.

---

## Power Draw Architecture: Desktop, Multi-GPU & Servers

Power measurement is where most monitoring utilities either break on modern Linux or silently mislead users by mixing incompatible scopes. Our stack treats power as four distinct, non-overlapping layers:

| Power Layer | Telemetry Sources | Scope & Precision | Included in Local System Total? |
| --- | --- | --- | --- |
| **1. CPU & DRAM Domains** | Linux `powercap` (`intel-rapl`, `intel-rapl-mmio`, `intel-rapl-tpmi`, `amd-rapl`) directly or via confined `rapl-sampler`; `hwmon` `amd_energy` / `fam15h_power` / `power_meter_cpu` | Package, immediate `core` & `dram` domains; 0.1 W service resolution; multi-socket & multi-die separate | Package only (never nested `core`/`dram`, never both MSR & MMIO) |
| **2. GPU Power** | `amdgpu`/`nouveau` `power1_input` / `power1_average` / `energy1_input` delta; NVIDIA `power.draw` / `power.draw.instant` / `power.draw.average` | Board/TBP/PPT per PCI BDF; `Total GPU Power Draw` sums one primary channel per card (unavailable if any card drops out) | Yes, in fallback `~` CPU + GPU estimate only |
| **3. Board VRM & Platform Meters** | Onboard PMBus VRMs (`pin`/`pout` or same-page `V × A`); RAPL platform **`psys`**; server **ACPI Power Meter** (`acpi_power_meter` / `power_meter`) | `psys` = SoC/platform meter; ACPI meter = firmware-defined chassis/node meter (common on rack servers); PMBus = individual VRM rail | **`psys`** becomes `Total System Power Draw`; **ACPI meter** stays under `System` with explicit scope; **PMBus** never added |
| **4. Server Out-of-Band (BMC / PSU)** | Opt-in `hwinfo-bmc`: **Local IPMI** (`ipmitool -I open`), **Remote IPMI 2.0** (LAN+ cipher 17), **Dell iDRAC Redfish** (`Thermal` & `Power`), **Supermicro Redfish** (Chassis `Sensors`) | PSU AC input watts, PSU DC output watts, AC line voltage, redundant PSU rails, chassis fans/thermals | **Never** mixed into local RAPL/GPU totals — shown in dedicated `BMC · <alias>` group |

### How Desktop & Server Power Works Out of the Box

- **Why usual Linux tools lose CPU watts:** Linux made raw RAPL `energy_uj` root-only (`0400`, commit `949dd0104c49`, Platypus side-channel mitigation). Instead of asking users to run their monitor as root or `chmod` sysfs, our confined static-PIE `rapl-sampler` runs every 5 seconds in a minimal root directory with `PrivateNetwork=yes`, read-only powercap bind mount, and **only** `CAP_DAC_READ_SEARCH`, publishing 0.1 W rounded averages (8 s freshness limit, counter-wrap and suspend-aware) while raw `energy_uj` stays `0400`.
- **Total System Power Draw hierarchy:**
  1. **Platform PSys (`powercap` `psys`)** when exposed — reported directly as `Total System Power Draw`.
  2. **ACPI Power Meter (`acpi_power_meter`)** on servers exposing firmware chassis metering — shown under `System` with explicit scope (never relabeled as wall power or summed with RAPL).
  3. **Fallback `~` CPU Package + GPU Estimate** — shown only when neither PSys nor an ACPI meter is present and both CPU package and GPU readings are complete. Marked `~` to make clear that fans, drives, chipset, VRM losses, and PSU conversion efficiency are excluded (and integrated GPU + package telemetry can overlap).
- **Dell iDRAC & Supermicro BMC Server Power (`hwinfo-bmc`):**
  - Strictly opt-in one-shot sampling run as the unprivileged user (never auto-probes the network, never puts passwords in CLI args, enforces `0600` regular credential files, enforces verified HTTPS TLS on Redfish and LAN+ cipher suite 17 with no IPMI 1.5 downgrade).
  - Keeps **PSU AC Input Power**, **PSU DC Output Power**, and **Line Input Voltage** separate so server operators can see real wall-side draw and conversion efficiency without contaminating local RAPL/GPU math.
  - Works on **headless Arch servers** via `bash install.sh --readers-only` (or `--sampler-only`) alongside `rusty-hwinfo` / `bloody-hwinfo` over SSH.

---

## Status: Supported Now, Planned, and Current Gaps

### Supported Today

- Six-view live telemetry (`Electrical`, `Temperature`, `All sensors`, `Memory`, `CPU`, `Graphics`) + shared Min / Max / Avg session statistics + collapsible Hardware Inventory (`I`).
- Active memory controller timings: native DDR1 (AMD K8, Intel 845), DDR3 (Xeon E5 v1/v2), DDR4 (Xeon E5 v4 / X99 + MR0 + scrambling + JEDEC minimum checks), AMD Zen DDR4/DDR5/LPDDR (`umc-reader` / `ryzen_smu`), and CoreFreq fallback (DDR2–DDR5).
- Stored SPD decoding (DDR1–DDR5 JEDEC, XMP 1.1–3.0, EXPO 1.0) + DRAM IC/die identification (`dram-ics.tsv`, G.Skill `042` codes, explicit confidence levels) + DIMM temps (`jc42`, `spd5118`) and DRAM rails.
- Per-socket CPU topology, deduplicated cache geometry, `cpuinfo_cur_freq` vs. `scaling_cur_freq`, TSC-derived BCLK (Sandy–Broadwell), and real-BCLK-scaled Intel ring/uncore frequency.
- Confined RAPL CPU package + core + DRAM watts (`0.1 W`), multi-GPU/headless NVIDIA/AMD/Intel/ARM telemetry, onboard PMBus VRMs, replay-verified MS-7883 voltage profile, PSys/ACPI power meters, honest `~` CPU+GPU system totals, and opt-in Dell iDRAC / Supermicro BMC (Local IPMI, IPMI 2.0, Redfish).
- Live utilization: total/package/physical-core CPU usage (with separate I/O wait & steal), memory (`MemTotal - MemAvailable`) & swap, block disk MiB/s & busy %, NIC RX/TX MiB/s, GPU VRAM/vis_VRAM/GTT allocations, and battery wear.

### Planned

- **Broader CPU-Z / GPU-Z / HWiNFO64 parity** across `omarchy-hwinfo`, `rusty-hwinfo` (TUI + standalone `egui`/`eframe` `rusty-gui-hwinfo`), and `bloody-hwinfo` wherever Linux cleanly exposes the telemetry.
- **Native active memory-controller timing decoders** for modern Intel client and server platforms (DDR4/DDR5, e.g., Alder/Raptor/Arrow Lake & Sapphire/Emerald/Granite Rapids) and DDR2 without requiring a CoreFreq daemon.
- **Additional verified motherboard Super I/O & VRM profiles** (exact DMI + chip + driver match with replay or multimeter validation, preserving raw mV and scaling).
- **Expanded DRAM IC catalog:** 24 Gbit DDR5 M-die / A-die, Micron & Samsung DDR5 dies, and additional vendor label schemes.
- **Expanded enterprise server BMC support:** HPE iLO, Lenovo XCC, Cisco CIMC Redfish adapters, per-PSU efficiency/redundancy summaries, and optional multi-host/continuous BMC polling while preserving strict opt-in boundaries.
- **Hardware power-meter & smart PSU integrations:** USB-HID smart PSUs (Corsair/Seasonic/ASUS where kernel `hwmon` or read-only HID exposes per-rail/wall watts) and bench meters (ElmorLabs PMD, Thermal Grizzly WireView / WireView Pro).

### Current Gaps to Fill

Being upfront about what is **not** solved yet:

1. **True wall power, ATX rails & 12VHPWR / per-rail GPU power:** Linux software can't measure what the motherboard/GPU/PSU does not meter. Without a server BMC PSU meter, USB-HID smart PSU, or external inline meter (WireView / ElmorLabs PMD / NVIDIA PCAT / smart PDU), local software totals exclude PSU losses, fans, storage, and per-connector pin balance.
2. **Effective Clock & Clock Stretching detection:** Modern Ryzen (PBO/Curve Optimizer) and Intel CPUs can report high target/instant clocks while stretching effective clocks under voltage droop. Exposing APERF/MPERF-based effective clocks cleanly without opening unrestricted `/dev/cpu/*/msr` access is a key enthusiast gap.
3. **Boost-limit & throttle reason flags:** Per-limit indicators (`PerfCap`, `PROCHOT`, `IA/GT/Ring` clip reasons, AMD `PPT`/`TDC/EDC` limit percentages) are not yet surfaced under the unprivileged/confined model.
4. **ECC / MCE / WHEA & PCIe AER error counters:** Essential for extreme memory/fabric stability tuning and production servers; EDAC corrected/uncorrected counts and machine-check error telemetry are not integrated yet.
5. **Unprofiled motherboard Super I/O voltage dividers:** Linux `hwmon` does not carry wiring schematics for every retail board revision. Outside boards with explicit kernel driver labels (`asus_ec_sensors`, `gigabyte_wmi`, etc.) or a verified profile (currently MSI MS-7883), raw ADC inputs remain labeled `inN` rather than guessed.
6. **Modern Intel desktop DDR4/DDR5 & DDR2 native active timings:** Still rely on an already-running `CoreFreq` daemon today.
7. **Privileged SMART / NVMe drive health & wear:** Intentionally excluded from unprivileged inventory (`block` sysfs throughput and NVMe hwmon temps work, but SMART health/TBW/media errors require privileged ioctls or a dedicated confined reader).
8. **Server BMC polling model & OEM breadth:** `hwinfo-bmc` is currently one-shot per target (120 s TTL, single active target file) and focused on Dell iDRAC, Supermicro Redfish, and standard IPMI 2.0; multi-rack aggregation and OEM-specific Redfish schemas (HPE iLO / Lenovo XCC / legacy IPMI 1.5-only boards) remain open.
9. **Broader live bench hardware validation:** Several decoders (DDR1 K8/i845, Xeon E5 v1/v2, AMD UMC, Dell iDRAC / Supermicro Redfish, physical AMD RAPL) have thorough synthetic fixture suites but need wider physical hardware verification across real boards and servers.

---

## When to Pair Other Tools With Ours

Our suite is intentionally **read-only and least-privilege**:

- Pair with **`LACT`**, **`CoreCtrl`**, or **`CoolerControl`** if you need write access for GPU overclocking, power-limit changes, or custom fan curves.
- Pair with **`CoreFreq`** if you want its kernel-module frequency histograms or need its daemon as an active timing provider on platforms without a native decoder yet.
- Pair with **`smartctl`** / **`nvme-cli`** for deep SMART logs and self-tests.
- Pair with **ElmorLabs PMD**, **Thermal Grizzly WireView**, a **smart PDU**, or **BMC Redfish PSU telemetry** when you need ground-truth wall or 12VHPWR wattage on a review or LN2 bench.
