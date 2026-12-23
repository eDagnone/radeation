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

Firmware and PowerPlay voltage fields use dropdowns when a supported GPIO voltage table defines their valid values. Graph drags snap to the nearest supported voltage. Imports enforce the same limits. Editing the voltage table refreshes the dropdown choices. An original value outside the table remains visible and can be restored with a blank edit or Delete. Other values outside the table are rejected. Modern BIOS images remain read-only.

The **Registers** tab contains three table subtabs.

- **PowerPlay** exposes decoded fixed-width header, state, dependency, voltage, thermal, fan and power records. Supported legacy BIOSes expose these records alongside recovered Performance fields. Unknown and structural fields stay read-only.
- **Memory timings** exposes decoded memory modules, timing straps, mode registers and individual named register bitfields. Group and text filters help navigate large tables. Reserved bits stay read-only.
- **Other fields** exposes decoded identification, board, display and additional settings.

**Curves** opens first. Each graph has an editable label/value table on its right, with exact source paths and firmware storage units. By default, frequency in MHz is on the left axis and voltage in mV is on the right. The experimental core voltage graph uses voltage on the horizontal axis. Legend entries for the left axis appear first. Each plotted point shows its converted vertical-axis value next to it, including during a drag preview. Point labels use up to two decimal places and omit trailing zeros; the axis title supplies the units. Each active axis has an adjacent title and units. Inactive vertical axes have no line, title, ticks or tick labels. Index axes use integer tick positions and labels. Dragging selects the topmost editable point when points overlap. Axes keep their scale through ordinary edits, expand only when a value exceeds the displayed range, and contract when the data occupies 50% or less of that range. Each axis scales independently, with 20% headroom after a range change; fan duty stays at 0–100%. Scale remains fixed during a drag, and dragging beyond the plot border can extend the range on release.

PowerPlay 7 dependency points share a graph when they explicitly reference the same voltage lookup table. The horizontal axis is that lookup index. SCLK selects VDDGFX only when the PlatformCaps VDDGFX-control bit and decoded VDDGFX SVID2 voltage object both qualify; otherwise a decoded voltage-object layout establishes VDDC. MCLK references VDDC directly. Different rails stay separate even when their numeric indices match. MCLK's stored VDDCI and MVDD are included. Voltage traces show stored/base values, with offsets available in the sidebar; they do not claim to show live effective voltage.

The additional **Core voltage / frequency (experimental)** graph puts the referenced stored/base voltage in mV on X and core frequency in MHz on Y. It preserves each core state's actual lookup reference. It does not pair lookup entries 8–15 with states 0–7. The supplied RX 480 initially shows state 0 at 800 mV and 300 MHz. The RX 580 shows state 0 at 750 mV and 300 MHz. Both show states 1–7 as unresolved, with their lookup indices and virtual IDs listed above the plot.

Polaris virtual IDs cannot be resolved from the ROM alone. The [Linux SMU7 driver resolves them using the core clock and a GPU voltage query](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/pm/powerplay/hwmgr/smu7_hwmgr.c#L1886). The [Polaris profiling table includes physical GPU fuse inputs](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/include/atombios.h#L5007). Other lookup entries and profiling fallback voltages are not substitutes for these results.

Enter a verified literal mV value in the referenced lookup `Vdd` sidebar row to add an unresolved state to the plot. This replaces the virtual ID in exported firmware. Drag a plotted point horizontally to edit its lookup voltage and vertically to edit its core clock. One undo restores the complete drag transaction, including normal automatic adjustments. Shared lookup edits affect every consumer. Core lookup references remain read-only, and voltage offsets remain unchanged. The graph shows stored/base values, not effective or measured rail voltage. The existing index graph remains available to inspect shared consumers.

PowerPlay 6 VDDC/SCLK and VDDC/MCLK each qualify as a paired clock/voltage graph because both fields occur in the same dependency record. Their tables have independent indices. Tables on the same rail with identical complete ordered voltage values are overlaid on one row-index graph when opened, with separate core and memory legend entries. Matching row counts alone do not qualify. Every point keeps its own editable field, and edits never synchronize the other table. When voltage points overlap, dragging selects the last drawn trace; both fields remain editable in the sidebar. The overlay remains in place for the open graph if values diverge after editing; reopening checks alignment again. VDDCI/MCLK and MVDD/MCLK receive the same treatment where decoded. PPLib clock records in formats 3 through 6 appear first, with record index on the horizontal axis. Records with equal frequencies remain separate.

PowerPlay 3.1–6.1 clock records use record index on the horizontal axis, with separate core-frequency, memory-frequency and VDDC traces. Evergreen and Cayman records also show VDDCI. The supplied HD 3450, HD 5870 and HD 6970 ROMs are verified through graph drawing, mouse dragging, undo/redo and save/reopen. Older complete JSON exports gain decoded PowerPlay records when opened. Some layouts, including the supplied R7 260X, store no voltage fields in the clock records; their dependency tables contain the voltage values or virtual IDs. Virtual voltage IDs remain gaps in the voltage trace. Dependency and fan graphs also appear where the BIOS supplies their tables.

Voltage values at or above `0xff00` are virtual IDs. They stay editable and explicitly marked in the table, but leave gaps in the physical mV trace. Changing an ID to a physical voltage updates the graph. An unresolved SCLK rail keeps its clock graph and lists candidate lookup values without inventing a voltage relationship.

PowerPlay state indices point back to existing clock records or dependency entries. The sidebar lists them rather than drawing duplicate clock traces. Official overclock maxima also appear as policy context, not additional operating points. Power/current limits remain in PowerPlay because they use different units. Fan curves retain temperature versus PWM and receive the same sidebar.

For the R7 260X, the [driver constructs core and memory DPM tables independently](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/radeon/ci_dpm.c#L3207), including separate removal of duplicate clocks. Matching virtual voltage IDs therefore do not establish shared runtime DPM levels.

These relationships follow the Linux v6.18 [independent CI dependency loops](https://github.com/torvalds/linux/blob/v6.18/drivers/gpu/drm/radeon/ci_dpm.c#L2549), [SCLK voltage lookup selection](https://github.com/torvalds/linux/blob/v6.18/drivers/gpu/drm/amd/pm/powerplay/hwmgr/smu7_hwmgr.c#L2214), and [VDDGFX control detection](https://github.com/torvalds/linux/blob/v6.18/drivers/gpu/drm/amd/pm/powerplay/hwmgr/smu7_hwmgr.c#L1874).

Select editable Value cells and press Backspace or Delete to reset them to their opened values in one undoable action. Labels and read-only cells are ignored. Typing on a selected cell starts editing as usual. Double-click a Value cell to edit its text; Backspace and Delete inside that editor only remove text. Clear its text and press Enter to reset it to the value from the opened BIOS or JSON. Whitespace-only input and blank pasted cells also reset to that value. Resets are undoable; saving does not redefine the default. Numbers in tables use their displayed firmware storage units. For example, 10 kHz clocks divide by 100 to obtain MHz, and 0.01-degree/percent values divide by 100 for graph display. Unlabelled firmware encodings are not assigned inferred physical units.

Copy a rectangular selection with Ctrl+C. Paste one TSV column into Value with Ctrl+V. A paste is validated as one transaction. Decimal integers, `0x` integers and available enum labels are accepted. The tooltip identifies the binding path and enum choices. Grey text indicates unchanged read-only fields. Dark-green backgrounds with light text indicate direct edits. Orange backgrounds with light text indicate automatic editable adjustments and generated read-only values. The access description and tooltip also identify automatic updates.

Read-only values refresh immediately from the backend's generated ROM. For example, supported boot clock edits refresh PLL initialization operands, and voltage-index edits refresh derived voltage values. These previews remain read-only. Undo, redo, and reset update them together with the edited setting. Returning a value to its opened value clears its highlight. Saving preserves highlights relative to the opened document; reopening establishes a new baseline. Editable cells retain the requested values, which the backend can round to a representable value on export.

Selections throughout the application use the same dark-green highlight and light text.

Drag a curve point to preview its position. Release to validate and apply one undoable edit. Dependency curves move vertically; fan points move in both dimensions while preserving temperature order. The tables and graphs share the same values. A backend validation error rejects the whole edit. Use Undo/Redo or Review changes from the toolbar.

Graphs represent firmware records, not measured operating behavior. Unsupported layouts show an explanation and keep their available named fields in the tables. Modern signed firmware remains read-only where required by the backend.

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

The suite checks converted point labels, minimal decimal formatting, drag-preview labels, left-axis-first legends with preserved trace colors, blank-cell resets in full sheets and graph sidebars, blank-row pastes, reset undo/redo, integer index ticks, drawable-axis titles and visibility, dark-green selections and edited values, linked lookup references, virtual-ID gaps, both-axis mouse drags, sidebar edits, Curves-first selection, and supplied ROM no-op roundtrips, edit/save/reopen, permissions, rejected bounds/references, undo/redo, automatic adjustment idempotence, preservation of display spread-spectrum settings, modern read-only documents, Qt models and a real mouse drag. It also checks topmost-point dragging, retained axis ranges, the 50% contraction threshold, and expansion beyond a plot border. Without PySide6, the document tests run and Qt checks are skipped.

### Coordinated clock editing

Select a point or choose a record in **Selected record**. The panel shows its state consumers, stored voltages, unresolved virtual IDs, and independent dependency candidates. VCE references retain their memory P-state bits. Duplicate thresholds remain separate rows. Threshold matches and ceilings describe the stored tables, not the effective runtime voltage.

1. Choose **Coordinated edit** and enter core and memory frequencies in MHz.
2. Choose **Preview changes** to see exact field paths, before and after values, and shared consumers.
3. Select each dependency change you want. Leave all dependency rows unchecked to edit only the clock record.
4. Choose **Apply**. Undo and redo treat the selected changes as one operation.

Raising a clock offers matching thresholds and exceeded ceilings from supported dependency tables. Lowering a clock preserves shared thresholds. Voltage values, virtual IDs, duplicate records, and unselected fields remain unchanged. A document change invalidates an open preview. Cancel and preview do not modify the BIOS.

For the supplied Asus HD 7770, raising record 0 core frequency from 1020 to 1100 MHz offers the core ceiling change. Raising its memory frequency from 1150 to 1200 MHz offers both VDDC thresholds at 1150 MHz and the VDDCI threshold separately. These candidates can affect other states; none is selected automatically. The raw dependency graphs and tables remain available. Direct graph dragging always edits only the selected stored record.

## Early fan controllers

The verified X1800 SpeedFanControl 1.1 program supplies eight LM63 lookup points. The fan graph uses degrees Celsius and percent at scale 1. The first temperature is fixed by a firmware instruction. Duty edits round to the LM63 PWM step, so reopening can show the nearest representable percentage. The sidebar also exposes lookup hysteresis and numeric spin-up time, duty, and fast-tachometer encodings. Their descriptions give the documented meanings.

The verified HD2400 and HD2600 SpeedFanControl 1.2 program exposes eight temperature bytes, eight raw PWM bytes, and the controller's named duty, spin-up, mode, ramp, and hysteresis fields. PWM values use controller counts. They are not converted to percent or plotted as a percentage curve. Numeric mode and spin-up cells accept their full stored bit range; descriptions identify the known encodings. Existing captured field paths remain unchanged. The decoder checks the command revision, size, instructions, lookup copies, and data framing before exposing additional fields. A BIOS without this command, including the supplied ASUS HD2400 XT evaluation ROM, receives no inferred fan controls.

RV610 and RV630 FirmwareInfo 1.4 ASIC maximum core and memory clocks use 10 kHz storage units. In early FirmwareInfo 1.3 documents, `firmware.asic_max_engine_clock` retains its original path but is correctly labelled **3D acceleration engine clock** and remains derived. The separate ASIC maximum core and memory clock fields are editable. The [read-only field audit](read-only-fields.md) describes permissions across generations.

Earlier complete JSON exports remain readable. Missing newly discovered legacy fields use the source ROM's values. Earlier X1800 exports undergo a narrowly checked metadata upgrade before editing. Unknown fields, duplicate paths, and missing original fields still fail import.

### Curves → Memory timings

Each row represents a BIOS memory clock threshold in MHz. Columns show the timings decoded for that ROM, including tCL (CAS latency) and tRAS when available. Values use firmware encodings. Split mode-register fields remain separate.

An edit applies to every module with that timing at exactly that threshold. It creates no records and leaves other thresholds alone. Hover over a cell to inspect individual records. Differing values appear in alphabetical register path order, separated by slashes (for example, `5/6/7`). Identical values appear once. A dash indicates a missing timing. Undo restores the individual values in one step. Use the main Memory timings tab for individual edits.

When only packed MC_SEQ timing words are available, the matrix displays those words in hexadecimal, read-only. ROMs without recognized timing records omit the matrix.
