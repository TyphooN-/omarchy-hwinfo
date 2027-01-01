# Identifying DRAM chips

A DIMM can carry one company’s name and another company’s chips. In **Memory**,
look under the stored Serial Presence Detect (SPD) profiles for the chip maker,
density, organization and stepping. A blank die name means the evidence did not
identify a chip family. It says nothing about the quality of the memory.

For example, a Samsung `M378A1K43BB2-CRC` with Samsung 8 Gbit chips in a `1Rx8`
layout matches **B-die** with high confidence. `1Rx8` means one rank of x8
chips. The density is per die, not the capacity of the entire DIMM. A different
chip maker or rank count invalidates that match, even if the part number agrees.

## Looking up a marking

Run `--dram-ic CODE` alone with the collector. It searches the [offline catalog](../dram-ics.tsv)
and returns JSON without reading hardware, saving a setting or assigning the
answer to a slot. Use a chip marking or a G.Skill DDR4 label code, not a serial
number. Matching ignores ASCII case but does not search inside arbitrary text.

| Code | Result | What the code identifies |
| --- | --- | --- |
| `W942508BH-5` | Winbond BH-5 | DDR1 chip marking |
| `D9GMH` | Micron D9GMH | DDR2 chip marking |
| `K4A8G085WB-BCRC` | Samsung B-die | DDR4 chip marking |
| `04213X8810B` or `8810B` | Samsung B-die | G.Skill 042 code or its last five characters |
| `8810C` | Samsung C-die | G.Skill label suffix |
| `8821C` | SK hynix CJR | G.Skill label suffix |
| `H5CGD8MGBDX021` | SK hynix 24 Gbit M-die | DDR5 chip marking |
| `D8BNJ` | Micron 16 Gbit Rev. A | DDR5 package code |
| `K4RAH086VB-BCQK` | Samsung 16 Gbit B-die | DDR5 chip marking |
| `B`, `3200 CL14` or a retail kit name | Unknown | Not an exact identifier |

## Reading the confidence level

- **Confirmed** means the supplied IC marking matches an entry. It confirms the
  meaning of the input, not that the chip is installed. There is no automatic
  “confirmed” result from SPD alone.
- **High** means a recognized label code, or an exact cataloged unbuffered DIMM
  part with matching module and chip manufacturers, density, ranks and widths.
  The label convention is community documented, not a JEDEC standard.
- **Probable** means a published G.Skill example matches the assembler, part,
  chip maker, density, `1Rx8` layout and stored 1.35 V XMP rate and primary
  timings. For example, `F4-3466C16-8GTZR` with SK hynix 8 Gbit chips and
  3466 MT/s at 16-18-18-38 suggests CJR. Production runs can differ.
- **Unknown** covers missing, conflicting or unsupported evidence, including
  mixed ranks, stacked packages and unlisted revisions. Firmware names and
  timings by themselves never identify a die. `F4-3600C16-16GTZNC`, for
  example, stays unknown rather than inheriting another kit’s result.

The notes describe historical overclocking results, not recommended voltages,
stable settings or a promised speed. Stored JEDEC, XMP and EXPO profiles are
not active timings. For example, [AnandTech’s BH-5 sample](https://anandtech.lostweb.net/show/1660/9)
was rated for 2-2-2-5 at DDR400, but Auto read 2-3-2-5 from SPD.

## What comes from SPD

Identification reuses the existing read-only inventory from devices already
bound to Linux drivers. It does not scan I²C, change drivers or export chip
contents or module serial numbers. Bus addresses are not firmware slot names.

`spd[].manufacturer` names the module assembler. DDR3 through DDR5 add a
`dram` object with `manufacturer`, `densityMbit`, `organization`, `stepping`,
`die`, `confidence`, `evidence` and `note`. Unavailable text is empty and
unknown density is `null`. DDR1 and DDR2 retain the old SPD fields; use the
marking lookup for those chips. In the catalog, `-` means no rule.

| SPD format | DRAM manufacturer bytes | Chip stepping | Other fields |
| --- | --- | --- | --- |
| [DDR3](https://www.jedec.org/sites/default/files/docs/4_01_02_11R24.pdf) | 148–149 | Not reported | Organization at 7 |
| [DDR4](https://www.jedec.org/sites/default/files/docs/4_01_02_AnnexL-3R25.pdf) | 350–351 | 352 | Module revision at 349; organization at 12 |
| [DDR5](https://www.jedec.org/standards-documents/docs/jesd400-5e) | 552–553 | 554 | Organization at 234; device width at 6 |

Manufacturer IDs have separate parity checks because the base CRC does not
cover all manufacturing fields. DDR4 `moduleRevision` is separate from the
DRAM stepping. Both are raw hexadecimal codes: `0x00` is preserved, `0xFF`
is unspecified, and neither is translated to a die letter.

## DDR5 markings

- [SK hynix H5CGD8MGBDX021](https://www.tomshardware.com/pc-components/ram/corsair-vengeance-rgb-cudimm-ddr5-8400-c40-2x24gb-review) is 24 Gbit M-die. The older 16 Gbit M-die has a different density. A 24 GB DIMM alone does not identify the chip.
- [Micron D8BNJ](https://aphnetworks.com/reviews/kingston-fury-beast-ddr5-5200-2x16gb/2) is the short package code for `MT60B2G8HB-48B:A`. Either exact marking works with `--dram-ic`.
- [Samsung K4RAH086VB-BCQK](https://www.tomshardware.com/reviews/samsung-ddr5-4800-c40-review) is DDR5 B-die, not the DDR4 chip with the same revision letter. The `M323R2GA3BB0-CQKOD` UDIMM also needs matching Samsung manufacturer IDs, 16 Gbit density and `1Rx8` organization for a high-confidence SPD match.

## Further reading

- Module examples: [SK hynix DDR3 MFR](https://www.alldatasheet.com/datasheet-pdf/pdf/533481/HYNIX/HMT451U6MFR8C.html),
  Samsung DDR4 B-die [one rank](https://www.semiconductorsamsung.com/datasheet/semiconductorsamsung/M378A1K43BB2-CRC.pdf)
  and [two ranks](https://www.semiconductorsamsung.com/datasheet/semiconductorsamsung/M378A2K43BB1-CRC.pdf),
  [Samsung C-die](https://www.devicelog.com/memory/dram/ddr4-sdram/samsung-8gb-ddr4-sdram-udimm-1rx8-pc4-21300-pc4-2666v-ua2-11-m378a1k43cb2-ctd).
- [DDR4 OC Guide: ICs and label codes](https://github.com/integralfx/MemTestHelper/blob/oc-guide/DDR4%20OC%20Guide.md),
  [CJR and DJR reports](https://www.hardwareluxx.de/community/threads/hynix-8gbit-ddr4-cjr-c-die-h5an8g8ncjr-djr-jjr-03-2022.1206340)
  and [SK hynix DDR5 A-die and M-die](https://www.igorslab.de/en/second-generation-ddr5-ic-sk-hynix-16-gbit-a-die-2x-16-gb-modules-review-with-overclocking-and-gaming-benchmarks).
- G.Skill sample reports: [3200 CL14](https://oc.jagatreview.com/2018/06/hands-on-overclocking-g-skill-tridentz-rgb-ddr4-3200-cl14-16gb-kit-for-amd),
  [3466 CL16](https://www.hisevilness.com/articles/technology/overclocking-guide-for-ddr4-ram.html?showall=1)
  and [conflicting identifications for a 3600 CL16 kit](https://www.overclock.net/threads/g-skill-neo-64gb-3600-c16-39.1740764).
