# MSI MS-7883 voltage profile

The profile matches the SMBIOS board vendor `MSI`, name `X99A GODLIKE GAMING (MS-7883)`, and revision `1.0` exactly. It requires one distinct `nct6792` hwmon device bound to the Linux `nct6775` platform driver. An explicit driver label takes precedence. Other boards, ambiguous devices, non-instantaneous readings, and values outside the expected 8-bit ADC step or range keep the ordinary hwmon display.

## What was tested

HWiNFO64 8.60-6120 ran in an offline Windows Validation OS guest with an emulated Nuvoton NCT6792D and the matching SMBIOS identity. For each of the 15 inputs, only that input changed: first 10 ADC codes below baseline, then 13 codes above, then back to baseline. The corresponding HWiNFO Current cell changed at both points and returned to baseline; the other voltage cells did not change. A separate offline Linux guest with an unmodified `nct6775` driver read back the same code points and restoration through sysfs.

The multiplier is the HWiNFO slope divided by the Linux slope, **not** the HWiNFO slope in mV/code. Linux already accounts for the fixed inputs with a 16 mV/code step. A multiplier of 1 keeps the Linux value unchanged but does not validate the rail name on real hardware.

| Linux input | HWiNFO label | HWiNFO mV/code | Linux mV/code | Multiplier on Linux mV |
| --- | --- | ---: | ---: | ---: |
| `in0_input` | VCCIN | 16 | 8 | 2 |
| `in1_input` | +5V | 40 | 8 | 5 |
| `in2_input` | +3.3V (AVCC) | 16 | 16 | 1 |
| `in3_input` | +3.3V (3VCC) | 16 | 16 | 1 |
| `in4_input` | +12V | 96 | 8 | 12 |
| `in5_input` | CPU SA | 8 | 8 | 1 |
| `in6_input` | CPU VCCIO | 8 | 8 | 1 |
| `in7_input` | 3VSB | 16 | 16 | 1 |
| `in8_input` | VBAT | 16 | 16 | 1 |
| `in9_input` | VTT | 8 | 8 | 1 |
| `in10_input` | Vcore | 8 | 8 | 1 |
| `in11_input` | Ring | 8 | 8 | 1 |
| `in12_input` | DRAM CH_C/D | 16 | 8 | 2 |
| `in13_input` | DRAM CH_A/B | 16 | 8 | 2 |
| `in14_input` | VIN7 | 8 | 8 | 1 |

On the synthetic baseline, Linux `in0_input` was 1,200 mV and HWiNFO showed 2.400 V as VCCIN. HWiNFO's Vcore was a different channel, `in10_input`. The collector keeps the Linux input in `rawMv`, the multiplier in `scale`, and the result in `value` (volts). Unreadable inputs are null, not zero.

The two profiled DRAM rails appear under **Memory / DIMMs**. Their labels describe shared channel pairs, not measurements of individual modules. `VTT` stays on the motherboard because this profile does not identify which circuit it supplies.

## Limits

These are software-profile estimates, not verified physical wire labels, calibrated rail measurements, or CPU VID. `VIN7` is left as HWiNFO's generic label. The estimates do not imply current or wattage on any rail. [Package watts](cpu-package-power.md) are independent: the collector uses a readable powercap source directly, or a fresh sampler reading for a protected package counter. No host sensor passthrough, physical multimeter calibration, or native Windows comparison was performed.
