# Early ATI BIOS support

Radeation supports early ATOMBIOS and COMBIOS layouts. Available edits depend on the image.

| Card | Format | Editable fields |
| --- | --- | --- |
| X1800 XT | FirmwareInfo 1.3, PowerPlay 2.1 | Boot clocks, PowerPlay clocks, [core and memory voltages](#x1800-and-x1900-voltages), device identities, memory timings and size, output switches, fan curve |
| X1900, X1950 XT and XTX | FirmwareInfo 1.3, PowerPlay 3.1 | PowerPlay clocks, [core and memory voltages](#x1800-and-x1900-voltages), memory timings, fan curve |
| X550 and Radeon 9700 | RV370 and R300 COMBIOS | Boot clocks, TV standard, device identities, memory timings and size, output switches |
| Radeon 7200, 8500, 9000 and 9800 | R100, R200, RV250 and R350 COMBIOS | Memory timings, plus the controls listed below |
| Radeon 9600 XT, 9800 XT and X600 | R300 and RV370 COMBIOS | [Overdrive states](combios.md#voltage-and-power-tables), plus the fan curve on the 9800 XT |
| Mobility Radeon | COMBIOS | [PowerPlay states](combios.md#voltage-and-power-tables), including the voltage switch |
| X700, X800, X1300, X1600, X1650, X1800 XL and GTO, X1950 GT and Pro | Early ATOMBIOS | Memory timings on most cards, [core and memory voltages](#x1800-and-x1900-voltages) on the X1800, a [possible voltage pin](voltages.md#x1600) on the X1600, [fan curve](qt-editor.md#early-fan-controllers), delays in commands, boot clocks with FirmwareInfo 1.4; other fields depend on the FirmwareInfo revision |

Clock values use 10 kHz units, so `60500` means 605 MHz. PowerPlay voltage indices select entries in the voltage table. Derived voltages are read-only.

FirmwareInfo 1.3 maximum engine and memory clocks are editable stored values. The separate 3D acceleration clock remains derived from the default PowerPlay state in RaBiT saves. Early PowerPlay minimum temperature, active-state maximum temperature, and recognized PCIe lane counts are editable. Maximum temperature must stay nonzero; zero marks an inactive state. Lane counts accept 1, 2, 4, 8, or 16. See the [read-only field audit](read-only-fields.md).

In the Qt editor, **Overclocking** shows **PowerPlay clock states** on the X1800 XT and X1900 or **Boot clocks** on COMBIOS and FirmwareInfo 1.4 images. Double-click a writable value to edit it.

In **Registers → Other fields**, the **PCI identity** group exposes Device ID, Subsystem ID, and Subsystem vendor ID. Hexadecimal input such as `0x1234` is accepted. The importer updates matching identity copies and integrity bytes automatically. On X1000 cards, a `rabit` save with a new Device ID also clears the count of disabled pixel pipes, as RaBiT does. The default save keeps it. Device ID edits must remain within the decoded ASIC class and retain the original high byte. Cross-family device conversions are unsupported. Subsystem identities accept nonzero 16-bit values. The PCI vendor remains read-only as a direct field, but follows a subsystem vendor edit when RaBiT would update that matching copy.

Use [`export --fields`](../README.md#edit-a-bios) to find keys such as `boot.sclk` and `boot.mclk`. Use `--save-mode rabit` for a RaBiT-compatible save.

```sh
./radeation-cli export input.rom edited.json
# Set the chosen keys in the "diffs" object in edited.json.
./radeation-cli import edited.json edited.rom --save-mode rabit
./radeation-cli inspect edited.rom
```

The default `lossless` mode preserves an unchanged image exactly. Changed fields require updates to ATI integrity data. R300 and RV370 boot clock edits also update the corresponding PLL initialization record. Explicit `rabit` mode can change even unedited clocks. It rounds ATOM clocks to 5 MHz and R300/RV370 COMBIOS clocks to 0.5 MHz. PLL feedback quantization can change the saved frequency. Use `lossless` for ROMs with trailing bytes.

## RadEdit controls and older Radeon images

COMBIOS header revisions `04 A0`, `05 A0`, `07 A0`, and `08 A0` were tested. Other revisions also open. If the clock setup is unknown, the clocks are read-only. Supported Radeon 7200, 8500, 8500LE, 9000 Pro, 9600 Pro and 9800 Pro boot clocks use RadEdit's reference-divider and feedback calculation. Requested clock metadata remains in 10 kHz units; the stored PLL byte truncates to a representable value. Out-of-range feedback is rejected.

The following fields appear when their bounded native signatures or script records are present. Legacy timing selections also require a supported device ID and a working RadEdit clock backend.

| Fields | Values and coupling |
| --- | --- |
| `display.font.8x8`, `display.font.8x16` | Hexadecimal byte strings containing 256 glyphs, respectively 2048 and 4096 bytes. Replacing the 8x16 font also copies each listed alternate 9x16 glyph. |
| `display.refresh.640x480`, `.800x600`, `.1024x768`, `.1280x1024` | Native display-refresh encodings. The Qt tooltip lists the codes and refresh rates. Writes replace the whole byte, including bit 7. These fields do not control DRAM refresh. |
| `display.modes.<number>.<name>` | Total, sync start, sync width, sync polarity and pixel clock of each CRT mode. See [CRT modes](#crt-modes). |
| `features.crt_enabled` | CRT output bit, independent of `features.tv_enabled`. |
| `radedit.cas` | RadEdit CAS selections 1, 2, or 3. |
| `radedit.ddr_div` | RadEdit DDR selection 1 or SDR selection 2. |

The RadEdit timing selections are available only for the validated Radeon 7200, 8500, 8500LE, and 9000 device IDs. They rewrite active bytes of PLL-register `0x12` writes. They are separate from `memory.timings.tcl`, which edits memory-controller timings. An edit synchronizes both timing nibbles across active records. Zero bytes remain inactive. The labels describe RadEdit's controls; their hardware effect is unverified. RadEdit itself warns that these settings can have no effect on Radeon 8500. R3xx and RV370 images do not expose these selections because the same bits have clock-source semantics.

Clock and RadEdit timing edits must use separate imports. Export the resulting ROM as a new project before the second edit. Timing edits recompute both PLL feedback bytes using the new divider and existing clocks rounded up to integer MHz. Fonts, tables, scripts and derived glyph writes must not overlap unrelated data. Ambiguous signatures and truncated ranges are rejected.

### CRT modes

Every Radeon COMBIOS image in the test set has the same mode table as the Rage 128. The BIOS uses these modes until an operating system driver takes over. Units and field names are the same as for [Rage cards](rage.md#display-timings).

- The upper pixel clock limit is the one in the BIOS, 350 or 400 MHz. The lowest pixel clock is 10 MHz on Radeon 7200 and 12.5 MHz on later cards. The BIOS raises anything lower to that limit.
- The 400x600 mode `0xE5` is read-only because the BIOS uses half the width of the selected 800x600 mode instead. Keep the horizontal sync start of the 800x600 modes at 816 or above, or `0xE5` can get a wrong sync position.

Every other record was edited in 20 of the 21 images, and the emulated BIOS set the CRT controller and pixel clock PLL to the new values. The last image, `ATI Radeon X550__ATI Radeon X550.rom`, has no decoded refresh defaults, so only its default refresh rates were checked. Edits have not been checked on real cards.

Run the synthetic tests and optional corpus comparisons from the repository root.

```sh
python -m unittest discover -s tests -p 'test_radedit_parity.py'
```

The optional comparisons require `clang++`, RadEdit source at `tools/external/radedit/radedit11d-src` and local BIOS files. The synthetic controls and CLI tests need no external assets.

## Memory and Features tabs

In **Registers**, look under **Memory timings** for memory controls and **Other fields** for Features. Enter integer register encodings. COMBIOS write latency accepts `0..15`. Memory type and bus width remain read-only.

X700 to X1950 BIOSes have no memory timing table. Their command programs select a set of register constants by memory type, vendor, board strap or memory clock. Radeation follows every path through those programs and lists each set as `memory.sets.<command>_<offset>`. The four X1800 XT Samsung sets keep their RaBiT profile keys, `memory.profiles.0` to `memory.profiles.3`. A card uses only the sets for its own memory. Editing tCL does not change the CAS latency in the memory mode register, which these programs store separately.

The X1800 memory-refresh control remains read-only because changing RaBiT's slider does not persist a ROM edit.

The COMBIOS field `memory.timings.trr` is labelled **Refresh interval (tREFI)**. It stores bits 7:0 of `MEM_REFRESH_CNTL` at register `0x178`. Its unit remains **register encoding**. The field controls the interval between refresh commands. `tREFW` describes the full refresh window, and `tRFC` describes the time required for a refresh operation.

Samsung K4D26323RA-GC2A DDR SDRAM was [documented on a Radeon 9700 Pro](https://www.techwarelabs.com/reviews/video/ati_radeon9700p/index_2.shtml). The [Samsung datasheet, AC Characteristics (I)](https://dtsheet.com/doc/303961/samsung-k4d26323ra-gc2a) calls the interval **tREF**, with a value of **7.8 us**. It specifies 4096 refreshes per 32 ms, equivalent to an average interval of 7.8125 us. The datasheet's 4096 refresh cycles count refresh operations, not clock ticks.

The field description gives `time_seconds = 64 * (value + bias) / MCLK_Hz`. The bias is unknown and may be 0 or 1. Use the actual memory PLL clock. The boot clock can differ from the initialized PLL. See [refresh encoding evidence](#refresh-encoding-evidence).

COMBIOS **TV standard** accepts numeric encodings `0..8`. Its description lists `0=None`, `1=NTSC`, `2=PAL`, `3=PAL-M`, `4=PAL-60`, `5=NTSC-J`, `6=SCART RGB`, `7=PAL-CN`, and `8=PAL-N`. The **Support NTSC**, **Support PAL**, and other per-standard rows edit bits `0..7` of `TV_Info+10` in that order. Each flag preserves every other bit.

**TV support reserved bits** exposes the numeric high byte at `TV_Info+11`; no standard mapping is known for that byte. Leave it unchanged for individual standard edits. RaBiT's **All TV standards** control writes `0xffff` to the two-byte mask. To reproduce that operation, enable all eight support flags and set the reserved byte to `255`. RaBiT's unchecked state restores the mask from its current editing session; there is no universal disabled mask in the BIOS.

The X1800 fan table has eight points. The first temperature is fixed at zero. Other temperatures accept 0–127 °C. Duty requests accept 0–100% and round to the controller's stored steps. Reopen the ROM to see the stored values.

## X1800 and X1900 voltages

These fields select a step in the voltage tables of the BIOS. The BIOS sends the converter code of that step to the voltage converter. All 17 BIOSes of X1800, X1900, X1950 XT and X1950 XTX cards in the test set have them. They have not been checked on real cards. In the Qt editor they are under **Overclocking**.

| Field | Sets | Steps |
| --- | --- | --- |
| `boot.voltage_index` | Core voltage (VDDC) when the card starts | 1050 mV to 1400 or 1425 mV on the X1800, 1050 to 1550 mV on the X1900, 25 mV apart |
| `powerplay.<state>.voltage_index` | Core voltage of a PowerPlay state, on the X1800 XT and X1900 | The same steps |
| `memory.voltage.<vendor>.mvddc`, `.mvddq` | Core and I/O voltage of the memory when the card starts | 1800 to 2200 mV on the X1900 and X1950 XT, 1500 to 1900 mV on the X1950 XTX, 50 mV apart; four steps on the X1800 |

- The PowerPlay states of the X1800 XL and GTO do not set a voltage, so the boot voltage is the only core voltage in the BIOS.
- Memory voltages are listed by the vendor ID that the memory reports, like the memory timings. A card uses only the ones for its own memory. If you do not know the vendor, change them all.
- The X1800 BIOS does not give the voltages of its four memory steps, so the choices show the converter codes. The X1900 BIOS uses the same converter address, and a higher code gives a higher voltage there. In that order the steps are 3, 2, 0 and 1. Measure the voltage on the card.
- Core steps 0 to 7 are not offered. Their codes need six bits, and the LM64 chip that sets the core voltage has [five outputs](https://www.ti.com/lit/ds/symlink/lm64.pdf). The lost bit would raise the voltage instead.
- X1300, X1600, X1650, X1950 GT and X1950 Pro BIOSes contain the same tables, but their cards do not have these converters, so these tables do nothing there. The X1600 has a [possible voltage pin](voltages.md#x1600) instead.

The emulated BIOS sent the changed codes to the converters after edits to an X1800 GTO, X1900 XT and X1950 XTX.

## Recovered behavior

SecureVBIOS uses a SHA-0 digest with little-endian output words. RaBiT encrypts the first 16 bytes with DES. The implementation validates the original digest before updating it. Some modified BIOSes have valid checksums but an old digest, because their editor did not update it. Radeation edits them, updates the checksums and keeps that digest. These historical integrity fields do not authenticate firmware.

COMBIOS has two copies of its rotate/XOR checksum and coupled byte-sum fields. ATOM uses one rotate/XOR checksum and a checksum byte at `0x21`. Neither path is a conventional CRC-32 calculation.

FirmwareInfo 1.3 does not define BootUpVDDC at offset 46. Reusing the newer legacy layout would incorrectly expose padding as a voltage. The early parser therefore has its own bounded layouts and leaves unverified fields read-only.

## ATOMBIOS decompilation

On supported ATOM images, the [Qt editor](qt-editor.md#edit) lists decompiled commands with editable delay literals. COMBIOS images have no ATOM command directory. Their initialization scripts use a different bytecode format. The [COMBIOS disassembler and decompiler](combios.md) expose named script parameters and PLL operands.

To decompile the command tables of an ATOM image or flash dump, run:

```sh
python -m radeation_cli.atombios.decompile input.rom
```

The output ends with the share of command table bytes that are known code or data. Data embedded in a table is listed as typed arrays with the instructions that read each member. To find these, [`payload.py`](../radeation_cli/atombios/payload.py) executes the table and the tables it calls, with unknown inputs. It cannot rule out every impossible path, so these are possible readers.

- **Extent inferred** means that the code bounds the array only by its inputs. The array then runs to the next one, or to the end of the data. The total at the end counts these bytes as known and also lists them separately.
- **No instruction reads** marks leftover data, such as unused record members. It does not count as known.
- Code that no path reaches is listed separately. In damaged dumps, so is code that follows destroyed bytes. The exit status is 1 when any instruction is lost.

To change the command tables, [write the image as source code](atombios.md).

## Scope

Hardware access, real-time register writes and flashing are outside this editor. Other early images require matching validated layouts.

## Verification

### Refresh encoding evidence

X700 firmware computes the encoding in command table 61 as `E = floor(MCLK_Hz * window_seconds / rows / 64)`, using [ATI's refresh window in milliseconds](https://codebrowser.dev/linux/linux/drivers/gpu/drm/radeon/atombios.h.html#6564). This supports the scale of 64 memory clocks and favors zero bias. X800 GT and GTO firmware subtracts one before writing the same register, which suggests a bias of one. BIOS values alone cannot settle it.

The [older ATI M6 guide, page 2-68](https://vgamuseum.info/index.php/news/item/download/176_a9d8ce570e452e68c23dca09f31ec99b) explicitly uses `(E + 1) * 64 MCLK`, but describes a different controller and register layout. Neither that guide nor later firmware proves R300 counter semantics.

### Other timing conversions

In the formulas below, `E` is the stored register encoding. Divide decoded memory-clock cycles by the **actual MCLK in Hz** to get seconds (multiply seconds by `1e9` for ns). DDR transfer rate is twice the physical clock and must not be used as the denominator. Boot clock fields use 10 kHz units and need not describe the clock active later. CAS-relative expressions use the active decoded CAS latency, `CL`, in cycles.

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

Radeon 8500 and 9000 use the driver's R200 formulas: `E` for tCL, `E + 1` for tRCD and tRP, and `E + 4` for tRAS. Radeon 7200 uses the driver's RV100 bit positions and `E + 1`. The driver does not name R100 for that layout. It is inferred from two Radeon 7200 ROMs, whose values are plausible in the RV100 layout and impossible in the R200 layout.

X700, X800 and X1300 share one register layout. RaBiT's X1300 labels and the driver's R4xx formulas agree on `E + 3` for tRCDRD and tRP and `E + 6` for tRAS. For tCL, `E + 3` matches the CAS latency in the memory mode register that the same X700 and X800 programs write. RaBiT applies its X550 layout to X700 and X800 cards. That contradicts the driver and puts tRAS across two fields, so Radeation does not follow it.

For the X1600, X1800 and X1950 ATOM sets, the existing RaBiT mappings give `E + 2` for tCL, `E + 1` for tRCDRD/tRCDWR/tRP/tRRD/tR2W, and `E` for tRFC. The descriptions mark these conversions as unverified. Only the active frequency-selected profile applies. Decompiling a literal register write establishes storage, not timer semantics.

### Existing save verification

Run the focused checks with the [test ROMs](../README.md#tests) and Qt dependencies installed. The original-save comparisons skip missing RaBiT captures.

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest tests.test_rabit tests.test_rabit_integrity tests.test_rabit_memory tests.test_rabit_features tests.test_qt_rabit_curves
```
