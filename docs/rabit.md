# Early ATI BIOS support

The independent CLI reads the supplied X1800 XT ATOMBIOS and bounded early COMBIOS images. The original RaBiT coverage includes:

| Image | Format | Editable fields |
| --- | --- | --- |
| `X1800XT.PowerColor.256.051123.rom` | FirmwareInfo 1.3, PowerPlay 2.1 | Boot clocks, PowerPlay clocks, supported voltage indices, device identities, memory timings and size, output switches, fan curve |
| `X550.RV370.256.050809.rom` | RV370 COMBIOS | Boot clocks, TV standard, device identities, memory timings and size, output switches |
| `R9700.R300.021024.rom` | R300 COMBIOS | Boot clocks, TV standard, device identities, memory timings and size, output switches |

Export uses `atombios-rabit-v1`. Clock values use 10 kHz units, so `60500` means 605 MHz. PowerPlay voltage indices select entries in the voltage table. Derived voltages are read-only.

FirmwareInfo 1.3 maximum engine and memory clocks are editable stored values. The separate 3D acceleration clock remains derived from the default PowerPlay state in RaBiT saves. Early PowerPlay minimum temperature, active-state maximum temperature, and recognized PCIe lane counts are editable. Maximum temperature must stay nonzero; zero marks an inactive state. Lane counts accept 1, 2, 4, 8, or 16. See the [read-only field audit](read-only-fields.md).

In the Qt editor, the X1800 graph shows the decoded PowerPlay state clocks. The two COMBIOS images show one core and one memory boot-clock point. Drag a point or edit its value in the sidebar.

The **Other fields** tab, **PCI identity** group exposes Device ID, Subsystem ID, and Subsystem vendor ID. Hexadecimal input such as `0x1234` is accepted. The importer updates matching identity copies, device pipeline configuration, and integrity bytes automatically. Device ID edits must remain within the decoded ASIC class and retain the original high byte. Cross-family device conversions are unsupported. Subsystem identities accept nonzero 16-bit values. The PCI vendor remains read-only as a direct field, but follows a subsystem vendor edit when RaBiT would update that matching copy.

```sh
./radeation export bios/X1800XT.PowerColor.256.051123.rom edited.json
# Edit fields[].value, preserving all other JSON content.
./radeation import edited.json edited.rom --save-mode rabit
./radeation inspect edited.rom
```

The default `lossless` mode preserves an unchanged image exactly. Changed fields require updates to ATI integrity data. COMBIOS clock edits also update the corresponding PLL initialization record and round the changed clock to the value the PLL can generate. Explicit `rabit` mode performs RaBiT save normalization for all clocks, including unchanged ones. It rounds ATOM clocks to 5 MHz and COMBIOS clocks to 0.5 MHz. PLL feedback quantization can change the saved frequency.

RaBiT can change a BIOS even when the user makes no edits. For example, its save converts the supplied RV370 core-clock metadata from 400 MHz to 398.5 MHz. Use `lossless` for an exact no-op round trip.

## RadEdit controls and older Radeon images

COMBIOS header revisions `04 A0`, `07 A0`, and `08 A0` are supported. The supplied Radeon 7200, 8500, 8500LE, 9000 Pro, 9600 Pro, and 9800 Pro images now expose writable boot clocks. Those layouts use RadEdit's reference-divider and feedback calculation. Requested clock metadata remains in 10 kHz units; the stored PLL byte truncates to a representable value. Out-of-range feedback is rejected. The existing R300/RV370 clock calculation remains unchanged.

The following fields appear when their bounded native signatures or script records are present. Legacy timing selections also require a supported device ID and a working RadEdit clock backend.

| Fields | Values and coupling |
| --- | --- |
| `display.font.8x8`, `display.font.8x16` | Hexadecimal byte strings containing 256 glyphs, respectively 2048 and 4096 bytes. Replacing the 8x16 font also copies each listed alternate 9x16 glyph. |
| `display.refresh.640x480`, `.800x600`, `.1024x768`, `.1280x1024` | Native display-refresh encodings. Use the exported `choices` labels and `allowed_values`; writes replace the whole byte, including bit 7. These fields do not control DRAM refresh. |
| `features.crt_enabled` | CRT output bit, independent of `features.tv_enabled`. |
| `radedit.cas` | RadEdit CAS selections 1, 2, or 3. |
| `radedit.ddr_div` | RadEdit DDR selection 1 or SDR selection 2. |

The RadEdit timing selections are available only for the validated Radeon 7200, 8500, 8500LE, and 9000 device IDs. They rewrite active bytes of PLL-register `0x12` writes. They are separate from `memory.timings.tcl`, which edits memory-controller timings. An edit synchronizes both timing nibbles across active records. Zero bytes remain inactive. The labels describe RadEdit's controls; their hardware effect is unverified. RadEdit itself warns that these settings can have no effect on Radeon 8500. R3xx and RV370 images do not expose these selections because the same bits have clock-source semantics.

Clock and RadEdit timing edits must use separate imports. Timing edits also recompute both PLL feedback bytes using the new divider and existing clock values, rounded up to integer MHz as RadEdit initializes its GUI sliders. For example, the supplied 7200 SDR image retains its 160 MHz memory metadata while changing the SDR selection to DDR changes feedback from 71 to 35. Subsequent clock edits remain available. Existing R300/RV370 clock normalization requires memory source encoding 2, and its source bits remain read-only. Fonts, tables, scripts, and derived glyph writes must not overlap unrelated data. Ambiguous signatures and truncated ranges are rejected.

Unchanged exports remain byte-for-byte lossless, including bytes beyond the declared PCI image. Changed imports repair integrity within that image and preserve trailing bytes. Exact older JSON exports are migrated with metadata validation; edited raw operands that now have named owners require a new export.

The malformed X550 dump with inconsistent image lengths and the supplied Rage 128 dumps remain unsupported. RadEdit accepting a file is insufficient evidence of safe hardware support. The comparison tests execute original RadEdit C++ writes against ROM copies; no physical card has been flashed or tested.

Run the synthetic and optional corpus comparisons with:

```sh
python -m unittest discover -s tests -p 'test_radedit_parity.py'
```

The oracle tests require `clang++`, the extracted original source at `tools/external/radedit/radedit11d-src`, and local BIOS files. They reproduce the GUI's timing update followed by clock update and compare payload bytes outside generated integrity data. They also check that standalone decompilation and editor fields have no overlapping editable bits. The 16-test suite passes with the local corpus. Oracle tests skip when their optional inputs are absent. The synthetic controls and CLI tests need no external assets.

## Memory and Features tabs

RaBiT Memory controls appear under **Memory timings** in the Qt editor. Features controls appear under **Other fields**. The CLI exposes the same fields and validates their stored ranges. Editable timings accept integer register encodings. Write latency accepts `0..15`; other timings accept values up to their stored field maximum. Native cycle labels and encoding offsets appear in the description; they do not replace the numeric input. Memory type and bus width remain read-only, as they do in RaBiT.

The X1800 has separate memory-timing profiles selected by its BIOS command program. Each profile has stable field paths, so changing a clock does not redirect an existing timing field to another profile. The supplied image uses the third profile in RaBiT. Its memory-refresh control remains read-only because changing RaBiT's slider does not persist a ROM edit.

The COMBIOS field `memory.timings.trr` is labelled **Refresh interval (tREFI)**. It stores bits 7:0 of `MEM_REFRESH_CNTL` at register `0x178`. Its unit remains **register encoding**. The field controls the interval between refresh commands. `tREFW` describes the full refresh window, and `tRFC` describes the time required for a refresh operation.

Samsung K4D26323RA-GC2A DDR SDRAM was [documented on a Radeon 9700 Pro](https://www.techwarelabs.com/reviews/video/ati_radeon9700p/index_2.shtml). The [Samsung datasheet, AC Characteristics (I)](https://dtsheet.com/doc/303961/samsung-k4d26323ra-gc2a) calls the interval **tREF**, with a value of **7.8 us**. It specifies 4096 refreshes per 32 ms, equivalent to an average interval of 7.8125 us. This identifies a plausible memory family, not the chips fitted to the card that supplied this repository's ROM. The datasheet's 4096 refresh cycles count refresh operations, not clock ticks.

The expanded BIOS investigation supports **64 MCLK cycles per encoding step**. The field description advertises `time_seconds = 64 × (encoding + bias) / actual_MCLK_Hz` and explicitly states that the tool could not determine whether bias is 0 or 1. The R9700 ROM stores an encoding of 32 with a 270 MHz memory PLL, giving **7.585185 us** for zero bias or **7.822222 us** for one bias. These are candidate nominal timer intervals, not measured command spacing.

Use the actual memory PLL clock, not the core clock or DDR transfer rate. Boot clock metadata uses 10 kHz units (`MHz = stored_clock / 100`), but can differ from the initialized PLL. For example, the VGA Museum 9700 Pro ROM says 310 MHz in its clock table but programs 310.5 MHz. See the [refresh investigation](#refresh-encoding-evidence) for the firmware arithmetic and its limits.

COMBIOS **TV standard** accepts numeric encodings `0..8`. Its description lists `0=None`, `1=NTSC`, `2=PAL`, `3=PAL-M`, `4=PAL-60`, `5=NTSC-J`, `6=SCART RGB`, `7=PAL-CN`, and `8=PAL-N`. The **Support NTSC**, **Support PAL**, and other per-standard rows edit bits `0..7` of `TV_Info+10` in that order. Each flag preserves every other bit.

**TV support reserved bits** exposes the numeric high byte at `TV_Info+11`; no standard mapping is known for that byte. Leave it unchanged for individual standard edits. RaBiT's **All TV standards** control writes `0xffff` to the two-byte mask. To reproduce that operation, enable all eight support flags and set the reserved byte to `255`. RaBiT's unchecked state restores the mask from its current editing session; there is no universal disabled mask in the BIOS.

Fan temperature and duty fields appear as eight points under **Other fields**. The first temperature is fixed at zero by the BIOS command. Temperatures accept 0–127 °C. Duty requests accept 0–100% and round to the controller's stored steps. For example, a 75% request saves as 73%, and a 0% request saves the minimum step. The editor retains requested values after export; reopening the ROM shows the stored values.

## Recovered behavior

The implementation follows the supplied RaBiT 2.2.1 executable, SHA-256 `80ad37c77d46358a5b1d31e3bbd6b48a3a9ad0b44e7042490644a3faca434084`. REA with Ghidra 12.2 exported 1,493 function bodies and identified 300 external functions, with no reported decompilation failures. Pseudocode is recovered code, not original source; critical rounding branches were checked against x86 instructions.

| RaBiT address | Behavior |
| --- | --- |
| `0x406590` | ATOM and COMBIOS detection and table lookup |
| `0x406480` | FirmwareInfo or COMBIOS PLL clock table |
| `0x402140` | Early PowerPlay records |
| `0x40cdd0` | Clock edits |
| `0x40b300` | Save-time clock rounding |
| `0x405910` | COMBIOS TV standard |
| `0x401ab0` | Voltage-index conversion |
| `0x40ae00` | SecureVBIOS digest input |
| `0x405370`, `0x4053e0` | DES key derivation and encryption |
| `0x405ae0`, `0x405fb0` | Rotate/XOR checksum and integrity fixup |
| `0x4064f0`, `0x418f90` | Binary write and GUI save sequence |

SecureVBIOS uses a SHA-0 digest with little-endian output words. RaBiT encrypts the first 16 bytes with DES. The implementation validates the original digest before updating it. These historical integrity fields do not authenticate firmware.

COMBIOS has two copies of its rotate/XOR checksum and coupled byte-sum fields. ATOM uses one rotate/XOR checksum and a checksum byte at `0x21`. Neither path is a conventional CRC-32 calculation.

FirmwareInfo 1.3 does not define BootUpVDDC at offset 46. Reusing the newer legacy layout would incorrectly expose padding as a voltage. The early parser therefore has its own bounded layouts and leaves unverified fields read-only.

## ATOMBIOS decompilation

The repository ATOMBIOS decompiler successfully lifts all 3,107 decoded instructions in the X1800 image's 66 command functions. It reports no decode errors or unlifted instructions. The [decompilation summary](../analysis/rabit/atom/decompile-summary.json) records each function. This establishes decoder coverage, not hardware execution.

The two COMBIOS images have no ATOM command directory. The ATOMBIOS decompiler correctly rejects them. Their initialization scripts are a different bytecode format. The early parser decodes the register records needed for clocks, memory settings, and integrity updates. The [COMBIOS disassembler and decompiler](combios.md) expose 31 named script parameters per image, plus 75 editable PLL operand rows on R9700 and 61 on X550. Other operand rows explain why their storage cannot be edited independently.

## Scope

Support covers the fields listed above. Hardware access, real-time register writes, and flashing operations are outside this editor. Other early images require matching validated layouts. Modern signed firmware remains on its existing read-only path. Raw clock values outside RaBiT's GUI range have no native GUI comparison.

## Verification

### Refresh encoding evidence

The November 2026 investigation examined all five additional ROMs, then the older images in `eval-bios/vgamuseum`. Four new images contain COMBIOS register literals. `6288.rom` contains RV410 ATOMBIOS and executable refresh arithmetic. Across both directories, 18 distinct COMBIOS images supplied writes to register `0x178`. Five ATOM images supplied relevant `Gfx_Init` routines. These observations come from offline decoding, not hardware execution.

| Image | Encoding | Initialized MCLK, MHz | `64 * E / MCLK`, us | `64 * (E + 1) / MCLK`, us |
| --- | ---: | ---: | ---: | ---: |
| New `13832.rom` | 36 | 249.75 | 9.225225 | 9.481481 |
| New `32021.rom` | 23 | 195.75 | 7.519796 | 7.846743 |
| New `ATI.8500.64.Hynix_011114.rom` | 23 | 190.125 | 7.742275 | 8.078895 |
| New `ATI.8500LE.64.Hynix36_020426.rom` | 28 | 229.5 | 7.808279 | 8.087146 |
| R9700 sample | 32 | 270 | 7.585185 | 7.822222 |
| VGA Museum 9700 Pro | 37 | 310.5 | 7.626409 | 7.832528 |
| VGA Museum 9800 Pro | 42 | 351 | 7.658120 | 7.840456 |

In `6288.rom`, command table 61 starts at ROM offset `0xd680`. It reads the low byte of MC register `0x72`, multiplies by 421 and the memory feedback divider at PLL `0x0a[15:8]`, divides by the reference divider at `0x0a[7:0]`, then divides by `1024 << MEM_CNTL[5:4]`. It writes the result directly to `0x178[7:0]` at ROM offset `0xd6f4`. Two VGA Museum X700 ROMs contain the same arithmetic. Memory initialization supplies window values of 32 or 64; [ATI's memory-format definition](https://codebrowser.dev/linux/linux/drivers/gpu/drm/radeon/atombios.h.html#6564) expresses the refresh window in milliseconds. The constant 421 is the truncated value of `27000 / 64`, connecting the 27 MHz reference to 64-clock units. For the normal divide-by-two MCLK configuration, this is the programming rule `E = floor(MCLK_Hz * window_seconds / rows / 64)`, subject to the firmware's intermediate truncation.

The X800 GT and X800 GTO ROMs provide counterevidence against declaring the bias resolved. Their table 61 computes `window_ms * 10 * memory_clock_10kHz`, shifts by `16 + MEM_CNTL[5:4]` plus a configuration-dependent bit, and **subtracts one** before writing the same register byte. The X800 GT subtraction is at ROM offset `0xda95`, followed by the write at `0xda99`. The three X700 routines and two X800 routines were each executed through the repository's semantic-IR test interpreter at four declared PLL/clock inputs, for 20 checked executions. This verifies the recovered arithmetic, not the physical refresh interval.

The [older ATI M6 guide, page 2-68](https://vgamuseum.info/index.php/news/item/download/176_a9d8ce570e452e68c23dca09f31ec99b) explicitly uses `(E + 1) * 64 MCLK`, but describes a different controller and register layout. Neither that guide nor later firmware proves R300 counter semantics. The direct-count R300/RV410 programming convention favors zero bias, while the X800 subtraction also admits an inclusive counter. A firmware rounding convention or deliberate margin can explain the difference. The R300 values under the inclusive interpretation exceed 7.8125 us by only 0.12–0.36%, too little to reject that interpretation from BIOS values alone.

The scale and clock source are high-confidence inferences. The exact bias is not established at 95% confidence. A R300-specific register specification or a hardware refresh-command trace at two encodings and a known MCLK would distinguish the candidates. The editor retains the encoded value and explains both conversions. It does not silently choose a bias. Different memory configurations and edited clock values also mean the corpus cannot be fitted to a universal 7.8 us target.

The decompiler currently has no hardware-counter model that can resolve this bias for an individual card. Recognizing a BIOS subtraction, or its absence, is insufficient. A future resolved conversion must be backed by counter semantics for the identified ASIC and register layout; otherwise the description must retain the explicit unknown-bias formula. This prevents a firmware programming convention from being presented as an established hardware conversion.

### Other timing conversions

Timing values remain register encodings. Divide decoded memory-clock cycles by the **actual MCLK in Hz** to get seconds (multiply seconds by `1e9` for ns). DDR transfer rate is twice the physical clock and must not be used as the denominator. Boot clock fields use 10 kHz units and need not describe the clock active later. CAS-relative expressions use the active decoded CAS latency, `CL`, in cycles.

| COMBIOS field | Decoded cycles | Evidence / limit |
| --- | --- | --- |
| tCL | `E` | Linux Radeon driver; RaBiT marks zero reserved |
| tRCDRD, tRP | R300: `E + 1`; RV350/370/380: `E + 3` | Linux driver distinguishes ASIC families |
| tRAS | R300: `E + 4`; RV350/370/380: `E + 6` | Linux driver distinguishes ASIC families |
| tRBS | `CL + 1 + E / 2` | Linux driver and RaBiT; controller read alignment |
| tWL | `E / 2` | RaBiT labels; hardware conversion not independently confirmed |
| tRCDWR, tRRD | `E + 1` | RaBiT labels; consistent with adjacent R350 documentation |
| tR2W | `CL + E + 1` | RaBiT labels; consistent with adjacent R350 documentation |
| tWR | `E + bias`, bias 0 or 1 unresolved | RaBiT says +1; adjacent R350 documentation says +0 |
| tRFC | `E + 13` | RaBiT labels; hardware conversion not independently confirmed |

The [Linux v6.12 Radeon driver, `r100_bandwidth_update`](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/radeon/r100.c#L3170) supplies the family-dependent offsets, CAS lookup and RBS lookup. The exporter selects R300 by PCI identity, not RaBiT class: class 5 also includes RV350 Mobility 9600 (`0x4e50`), as the [driver PCI table](https://chromium.googlesource.com/chromiumos/third_party/drm/+/ee746a83cecd99d4c380fbc5d391399a6d9fde9e/shared-core/drm_pciids.txt) confirms. Shared RaBiT labels alone would overstate three R9700 delays by two clocks.

ATI's [Radeon 9800 databook, tables 8-11 and 8-12](https://device.report/m/d5777445fd154299ffbe56fa0403d36aa680e95669bda14d2f1de0ae1057cdba) corroborates several cycle offsets but disagrees with RaBiT on write recovery. It describes R350, not R300 or RV370, and some listed bit ranges differ from the decoder. It therefore cannot settle those controllers' tWR bias. RAM datasheet timing minima and literal BIOS writes cannot independently establish a controller's encoding offsets; an unknown board's RAM model or timing margin prevents fitting these values to a unique physical delay.

For the validated X1800 ATOM profiles, the existing RaBiT mappings give `E + 2` for tCL, `E + 1` for tRCDRD/tRCDWR/tRP/tRRD/tR2W, and `E` for tRFC. Descriptions now divide these cycle counts by actual MCLK and explicitly identify them as not independently hardware-confirmed. Only the active frequency-selected profile applies. Decompiling a literal register write establishes storage, not timer semantics. The uncertainty labels are intentional; native save parity is not proof of a physical delay.

### Existing save verification

The [differential verifier](../tools/external/rabit_oracle/verify.py) compares entire output files from public CLI export/import commands against actual RaBiT GUI saves. All 138 cases match, including 116 Memory and Features cases. They cover each persistent timing control, memory size, output switches, TV masks and standards, fan points and rounding boundaries, simultaneous edits to shared registers, fresh combined edits on all three reference images, and edits combined with clock changes. The earlier clock, voltage, and Device-tab cases also pass. The three default lossless round trips also match their source files exactly. Results and SHA-256 hashes are in the [verification report](../analysis/rabit/verification/numeric/report.json).

Run against existing reference saves:

```sh
python tools/external/rabit_oracle/verify.py
```

To generate missing references, add `--capture`. The [native runner](../tools/external/rabit_oracle/run_oracle.py) requires Wine with 32-bit Windows libraries and headers, Clang, lld-link, Xvfb, and xdotool. Its build script uses the Wine paths installed on this Linux host. It creates an isolated Wine prefix under the reference directory. For a fresh capture set:

```sh
python tools/external/rabit_oracle/verify.py --capture --reference-dir analysis/rabit/fresh-references
```

The RaBiT executable is unchanged. An injected window-procedure shim suppresses recursive `EM_UNDO` notifications that otherwise crash RaBiT under Wine. It does not intercept BIOS parsing or saves. Both existing and newly initialized Wine prefixes produce identical reference files. The runner records GUI states alongside each output.

The focused RaBiT suite passes all 60 tests, including actual Qt integer entry, undo, save/reopen, numeric timing bounds, independent TV support flags, reserved-bit preservation, combined edits, and malformed command bounds. Run it with the Qt dependencies installed:

```sh
QT_QPA_PLATFORM=offscreen python -m unittest tests.test_rabit tests.test_rabit_integrity tests.test_rabit_memory tests.test_rabit_features tests.test_qt_rabit_curves
```
