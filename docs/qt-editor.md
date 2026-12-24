# Qt BIOS editor

The Qt editor opens BIOS ROMs and complete Radeation JSON exports. It decodes, validates and exports firmware. It does not flash hardware.

## Run

From the repository root:

```sh
./radeation
# Or open a BIOS immediately:
./radeation bios/RX580.Asus.8192.170328.rom
```

The launcher creates and activates the repository's gitignored `.venv` and installs its dependencies. See [setup](../README.md#run). Run it in a desktop terminal to see startup errors.

Recovered schemas and oracle captures under `bios/json` are not editable documents. Open the corresponding ROM or a complete JSON export from the CLI or editor.

## Edit

Legacy full-document exports use readable field paths and groups for Identification, Clocks, Cooling, Power, Memory, Voltage, Displays, Firmware, Diagnostics, and Output. Memory fields remain under **Memory timings**; clock, cooling, and power fields remain under **PowerPlay**. Every field is retained.

Opening a BIOS runs its decompiler through the shared exporter. Supported ATOM images gain **Decompiled** groups under **Other fields**. Delay literals in fully decoded routines are editable. Other discovered immediate constants remain read-only where their meaning is unknown. These rows support undo, redo, and BIOS export. A malformed command table leaves existing settings available and records the decompiler failure in exported JSON.

Firmware and PowerPlay voltage fields use dropdowns when a supported GPIO voltage table defines their valid values. Imports enforce the same limits. Editing the voltage table refreshes the dropdown choices. An original value outside the table remains visible and can be restored with a blank edit or Delete. Other values outside the table are rejected. Modern BIOS images remain read-only.

The **Registers** tab contains three table subtabs.

- **PowerPlay** exposes decoded fixed-width header, state, dependency, voltage, thermal, fan and power records. Supported legacy BIOSes expose these records alongside recovered Performance fields. Unknown and structural fields stay read-only.
- **Memory timings** exposes decoded memory modules, timing straps, mode registers and individual named register bitfields. Group and text filters help navigate large tables. Reserved bits stay read-only.
- **Other fields** exposes decoded identification, board, display and additional settings.

**Overclocking** opens first with titled tables on one page. Each column shows a record, with its state names where available. Edit the left value in the displayed units. The right value shows the percentage change from the source BIOS. A dash indicates an unavailable percentage.

PowerPlay 7 groups core and memory records by voltage lookup index when they explicitly reference the same table. Multiple references to an index keep separate columns. The **Core voltage / frequency (experimental)** table shows stored base voltages. A shared lookup edit affects every consumer. Virtual IDs at or above `0xff00` appear as hexadecimal IDs without a percentage. Use **Registers** for raw encodings and offsets.

Polaris virtual IDs cannot be resolved from the ROM alone. The [Linux SMU7 driver resolves them using the core clock and a GPU voltage query](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/pm/powerplay/hwmgr/smu7_hwmgr.c#L1886). The [Polaris profiling table includes physical GPU fuse inputs](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/include/atombios.h#L5007). Other lookup entries and profiling fallback voltages are not substitutes for these results.

PowerPlay 6 groups core and memory dependency records when the rail and ordered voltage entries match. The fields remain independent. Reopening the BIOS reevaluates the grouping. Clock record headers list the states referencing each record. Equal frequencies in different records remain separately editable.

For the R7 260X, the [driver constructs core and memory DPM tables independently](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/radeon/ci_dpm.c#L3207), including separate removal of duplicate clocks. Matching virtual voltage IDs therefore do not establish shared runtime DPM levels.

These relationships follow the Linux v6.18 [independent CI dependency loops](https://github.com/torvalds/linux/blob/v6.18/drivers/gpu/drm/radeon/ci_dpm.c#L2549), [SCLK voltage lookup selection](https://github.com/torvalds/linux/blob/v6.18/drivers/gpu/drm/amd/pm/powerplay/hwmgr/smu7_hwmgr.c#L2214), and [VDDGFX control detection](https://github.com/torvalds/linux/blob/v6.18/drivers/gpu/drm/amd/pm/powerplay/hwmgr/smu7_hwmgr.c#L1874).

In **Registers**, select editable Value cells and press Backspace or Delete to reset them to their opened values in one undoable action. Labels and read-only cells are ignored. Typing on a selected cell starts editing as usual. Double-click a Value cell to edit its text; Backspace and Delete inside that editor only remove text. Clear its text and press Enter to reset it to the value from the opened BIOS or JSON. Whitespace-only input and blank pasted cells also reset to that value. Resets are undoable; saving does not redefine the default. Numbers in tables use their displayed firmware storage units. For example, 10 kHz clocks divide by 100 to obtain MHz, and 0.01-degree/percent values divide by 100 for display in **Overclocking**. Unlabelled firmware encodings are not assigned inferred physical units.

Copy a rectangular selection with Ctrl+C. Paste one TSV column into Value with Ctrl+V. A paste is validated as one transaction. Decimal integers, `0x` integers and available enum labels are accepted. The tooltip identifies the binding path and enum choices. Grey text indicates unchanged read-only fields. Dark-green backgrounds with light text indicate direct edits. Orange backgrounds with light text indicate automatic editable adjustments and generated read-only values. The access description and tooltip also identify automatic updates.

Read-only values refresh immediately from the backend's generated ROM. For example, supported boot clock edits refresh PLL initialization operands, and voltage-index edits refresh derived voltage values. These previews remain read-only. Undo, redo, and reset update them together with the edited setting. Returning a value to its opened value clears its highlight. Saving preserves highlights relative to the opened document; reopening establishes a new baseline. Editable cells retain the requested values, which the backend can round to a representable value on export.

Selections throughout the application use the same dark-green highlight and light text.

Double-click a writable value in **Overclocking** to edit it. Validation rejects the entire edit on error. Use Undo, Redo or Review changes in the toolbar. Tables show stored firmware values. Modern firmware is read-only except for [selected Navi 10 fields](read-only-fields.md#navi-10-write-support).

## Automatic edit adjustments

Loading a BIOS changes nothing. Each successful edit that changes a value also applies the supported adjustments below. The editor validates direct edits, automatic adjustments, and generated previews together. A rejected edit changes none of them. Undo and redo restore the exact values and highlight origins for the whole transaction without recalculating adjustments.

- Official core and memory overclock maxima receive at least 20 percent headroom above the highest relevant dependency frequency. Existing higher maxima remain. Each limit uses only its own policy instance and clock domain, and clamps to its storage maximum.
- Supported internal engine and memory spread-spectrum percentages become zero. Decoded engine and memory spread-spectrum capability bits also become zero. Clock IDs 1 and 2 identify memory and engine. Display and DP assignments remain unchanged.
- Supported editable numeric power and current upper limits become their storage maximum minus one. An unsigned 16-bit field becomes 65534. An unsigned 32-bit field becomes 4294967294. Scaling and signed storage apply before conversion to displayed units. This raises numeric limits and does not establish that hardware limiters are disabled.

The numeric allowlist covers decoded legacy header TDP, NearTDP, TDP overdrive, and PowerControlLimit fields; PowerTune TDP, configurable TDP, TDC, battery, small, maximum delivery, EDC, and boost limits; PPM platform TDP/TDC profiles, APU TDP, and discrete GPU TDP; and VQ sustainable SOC power profiles. Temperature limits, time constants, coefficients, minimum limits, flags, and ULV power estimates remain unchanged. Modern policy tables remain read-only.

Fields you explicitly submit take precedence over automatic adjustments in that transaction, including a pasted value or reset. You can edit every supported raw row. A later edit can reapply adjustments to fields you did not submit in that later transaction. Automatic cells remain orange until you edit them directly or return them to their opened value. Direct edits are green. Resetting a direct field clears its highlight; other automatic adjustments remain. Undo the first edit to restore the complete opened BIOS.

Adjustments converge to the same values on repeated edits. Save preserves the requested values and metadata. Reopening establishes a new highlight baseline.

The scope of spread-spectrum identifiers follows AMD's [ATOM BIOS definitions](https://github.com/torvalds/linux/blob/v6.18/drivers/gpu/drm/amd/include/atombios.h#L6641).

## Save and verify

**Save JSON as** preserves the complete document and embedded source ROM. **Export ROM as** asks the backend to produce lossless output bytes. Every output uses a new filename. The opened source and any existing destination are never overwritten. Output is written and flushed to a temporary sibling, then atomically published without clobbering.

Run the focused checks with Qt installed:

```sh
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -p 'test_qt_*.py' -v
```

Run the decompiler and constrained-control checks across 19 BIOS images and save per-image evidence:

```sh
RADEATION_CORPUS_REPORT=analysis/bios-decompile-verification.json QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -p test_qt_decompile_corpus.py -v
```

### Editing clock records

Edit a frequency directly in its column. All states referencing the record use the new value. Equal frequencies in separate records remain independent. Required dependency changes appear in yellow and undo together with the edit. On the Asus HD 7770, raising record 0 from 1020 to 1100 MHz also raises the VDDC core clock ceiling to 1100 MHz.

## Early fan controllers

The verified X1800 SpeedFanControl 1.1 program supplies eight LM63 lookup points. The fan table uses degrees Celsius and percent at scale 1. The first temperature is fixed by a firmware instruction. Duty edits round to the LM63 PWM step, so reopening can show the nearest representable percentage. Registers also exposes lookup hysteresis and numeric spin-up time, duty, and fast-tachometer encodings. Their descriptions give the documented meanings.

The verified HD2400 and HD2600 SpeedFanControl 1.2 program exposes eight temperature bytes, eight raw PWM bytes, and the controller's named duty, spin-up, mode, ramp, and hysteresis fields. PWM values use controller counts. They are not converted to percent or plotted as a percentage curve. Numeric mode and spin-up cells accept their full stored bit range; descriptions identify the known encodings. Existing captured field paths remain unchanged. The decoder checks the command revision, size, instructions, lookup copies, and data framing before exposing additional fields. A BIOS without this command, including the supplied ASUS HD2400 XT evaluation ROM, receives no inferred fan controls.

RV610 and RV630 FirmwareInfo 1.4 ASIC maximum core and memory clocks use 10 kHz storage units. In early FirmwareInfo 1.3 documents, `firmware.asic_max_engine_clock` retains its original path but is correctly labelled **3D acceleration engine clock** and remains derived. The separate ASIC maximum core and memory clock fields are editable. The [read-only field audit](read-only-fields.md) describes permissions across generations.

Earlier complete JSON exports remain readable. Missing newly discovered legacy fields use the source ROM's values. Earlier X1800 exports undergo a narrowly checked metadata upgrade before editing. Unknown fields, duplicate paths, and missing original fields still fail import.

### Overclocking → Memory timings

Each row represents a BIOS memory clock threshold in MHz. Columns show the timings decoded for that ROM, including tCL (CAS latency) and tRAS when available. Values use firmware encodings. Split mode-register fields remain separate.

An edit applies to every module with that timing at exactly that threshold. It creates no records and leaves other thresholds alone. Hover over a cell to inspect individual records. Differing values appear in alphabetical register path order, separated by slashes (for example, `5/6/7`). Identical values appear once. A dash indicates a missing timing. Undo restores the individual values in one step. Use the main Memory timings tab for individual edits.

When only packed MC_SEQ timing words are available, the matrix displays those words in hexadecimal, read-only. ROMs without recognized timing records omit the matrix.
