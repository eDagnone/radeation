# Qt BIOS editor

The Qt editor opens ROMs and [Radeation JSON projects](../README.md#edit-a-bios). It does not flash hardware. Modern BIOSes are read-only except for [Navi 10 memory timings and selected power, clock and fan limits](read-only-fields.md#navi-10-write-support).

## Run

From the repository root:

```sh
./radeation
# Or open a BIOS immediately:
./radeation path/to/bios.rom
```

See [setup](../README.md#run). Run the launcher in a desktop terminal to see startup errors.

## Edit

**Overclocking** opens first unless only display settings are available. **Display Timings** shows supported refresh defaults, VESA timings, CRT modes of Rage, older and early Radeon cards and TV controls. **Tweaks** controls the [automatic adjustments](#automatic-edit-adjustments) and [Mac compatibility](mac.md).

On supported ATOM images, **Registers → Other fields** includes **Decompiled** groups. Delay literals in fully decoded routines are editable. Constants with unknown effects stay read-only.

Firmware and PowerPlay voltage fields use dropdowns when a supported GPIO voltage table defines their valid values. Imports enforce the same limits. Editing the voltage table refreshes the dropdown choices. An original value outside the table remains visible and can be restored with a blank edit or Delete. Other values outside the table are rejected.

The **Registers** tab contains three table subtabs.

- **PowerPlay** exposes decoded fixed-width header, state, dependency, voltage, thermal, fan and power records. Supported legacy BIOSes expose these records alongside recovered Performance fields. Structural fields stay read-only.
- **Memory timings** exposes decoded memory modules, timing straps, mode registers and individual named register bitfields. Group and text filters help navigate large tables. Reserved bits stay read-only.
- **Other fields** exposes decoded identification, board, display and additional settings.

In **Overclocking → Values**, double-click a writable value to edit it. Each column shows a record, with its state names where available. Edit the left value in the displayed units. The right value shows the percentage change from the source BIOS. A dash indicates an unavailable percentage.

PowerPlay 7 groups core and memory records by voltage lookup index when they explicitly reference the same table. Multiple references to an index keep separate columns. The **Core voltage / frequency (experimental)** table shows stored base voltages. A shared lookup edit affects every consumer. Virtual IDs at or above `0xff00` appear as hexadecimal IDs without a percentage. Use **Registers** for raw encodings.

Polaris virtual IDs cannot be resolved from the ROM alone. The [Linux SMU7 driver resolves them using the core clock and a GPU voltage query](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/pm/powerplay/hwmgr/smu7_hwmgr.c#L1886). The [Polaris profiling table includes physical GPU fuse inputs](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/include/atombios.h#L5007). Other lookup entries and profiling fallback voltages are not substitutes for these results.

PowerPlay 6 groups core and memory dependency records when the rail and ordered voltage entries match. The fields remain independent. Reopening the BIOS reevaluates the grouping. Clock record headers list the states referencing each record. Equal frequencies in different records remain separately editable.

For the R7 260X, the [driver constructs core and memory DPM tables independently](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/radeon/ci_dpm.c#L3207), including separate removal of duplicate clocks. Matching virtual voltage IDs therefore do not establish shared runtime DPM levels.

These relationships follow the Linux v6.18 [independent CI dependency loops](https://github.com/torvalds/linux/blob/v6.18/drivers/gpu/drm/radeon/ci_dpm.c#L2549), [SCLK voltage lookup selection](https://github.com/torvalds/linux/blob/v6.18/drivers/gpu/drm/amd/pm/powerplay/hwmgr/smu7_hwmgr.c#L2214), and [VDDGFX control detection](https://github.com/torvalds/linux/blob/v6.18/drivers/gpu/drm/amd/pm/powerplay/hwmgr/smu7_hwmgr.c#L1874).

In **Registers**, select editable **Value** cells and press Backspace or Delete to reset them in one undoable action. Inside a text editor those keys remove text. Clear the text and press Enter to reset the value. Whitespace-only input and blank pasted cells also reset it. The default is always the source ROM value, even after saving or opening a JSON project.

**Registers** uses firmware storage units. Divide 10 kHz clocks by 100 to obtain MHz. Divide hundredths of a degree or percent by 100 for the values shown in **Overclocking**.

Copy a rectangular selection with Ctrl+C. Paste one TSV column into Value with Ctrl+V. A paste is validated as one transaction. Decimal integers, `0x` integers and available enum labels are accepted. The tooltip identifies the binding path and enum choices. Grey text indicates unchanged read-only fields. Dark-green backgrounds with light text indicate direct edits. Orange backgrounds with light text indicate automatic editable adjustments and generated read-only values. The access description and tooltip also identify automatic updates.

Boot clock edits can update PLL initialization operands, and voltage-index edits can update derived voltages. Undo and redo include these previews. Use **Review changes** to compare values with the source ROM. Saving preserves highlights. Reopening an exported ROM establishes a new baseline. Reopening a project replays its edits against the embedded original.

## Memory channels

**Memory Channels** turns off part of the VRAM of some HD 5000 to RX 500 cards. Click the channels to avoid, select a layout, then press **Apply**. **Use all channels** restores the source values. See [memory channels](memory-channels.md) for the supported cards and limits.

## Experimental

**Experimental** appears if the BIOS has something that the sections below can edit.

**Shader limits** appears only for a BIOS that limits the GPU at startup, such as those of the HD 5850, R9 290, RX 460 and RX 570. Allow all shader units, or only those of some engines if a unit is faulty. Units that fuses turned off stay off. Some RX 460 and HD 6950 owners got all shaders with similar edits. The R9 290X limits only its double precision rate. See [shader limits](shader-limits.md) for the evidence and risks.

**Pixel pipes** appears for the X800 GT, X800 GTO, X1800 GTO, X1900 GT and X1650 XT if the BIOS turns off some of their pixel pipes. Select how many to leave on. Pipes that fuses turned off stay off. Some X800 GTO, X1800 GTO and X1900 GT owners got 16 pipes this way. See [pixel pipes](pixel-pipes.md) for the evidence, how to check a card and the risks.

## Test in emulator

**Test in emulator** starts the source BIOS and your edited BIOS on a simulated card, sets every old display mode, and lists the differences. It works for the Radeon 7200 and later, as soon as a value is changed. It takes from a few seconds to a few minutes, and **Cancel** stops it. Nothing is saved.

- **Startup fails** and **These modes no longer work** mean that the edit broke something.
- **Startup writes other register values** names the registers. It is normal for edits of boot clocks and of the memory timings that the BIOS uses at startup.
- **These modes are different** is normal for edits of display timings.
- No difference does not mean that an edit is safe. The test does not run what the driver does later, such as changing clocks, voltages, memory timings or fan speeds, and it cannot tell if a setting is stable.

For the HD 2000 and later, a note says that the integrity data in the image is out of date. The editor only updates the checksum byte of these images, which the system BIOS checks.

See the details for [COMBIOS](combios.md#test-an-image-in-an-emulator) and [ATOMBIOS](atombios.md#test-an-image-in-an-emulator) images. The launchers install Unicorn, the processor emulator that this needs. If that fails, the editor still opens, and the next start tries again. There is no version of it for Python for ARM on Windows.

## Automatic edit adjustments

Loading a BIOS changes nothing. Changing a value also applies the supported adjustments below, except for display, memory channel, experimental and Mac driver edits. The editor validates direct edits, automatic adjustments, and generated previews together. A rejected edit changes none of them. Undo and redo restore the exact values and highlight origins for the whole transaction without recalculating adjustments.

- Official core and memory overclock maxima receive at least 20 percent headroom above the highest relevant dependency frequency. Existing higher maxima remain. Each limit uses only its own policy instance and clock domain, and clamps to its storage maximum.
- Supported internal engine and memory spread-spectrum percentages become zero. Decoded engine and memory spread-spectrum capability bits also become zero. Clock IDs 1 and 2 identify memory and engine. Display and DP assignments remain unchanged.
- Supported editable numeric power and current upper limits become their storage maximum minus one. An unsigned 16-bit field becomes 65534. An unsigned 32-bit field becomes 4294967294. Scaling and signed storage apply before conversion to displayed units. This does not establish that hardware limiters are disabled.

The [`POWER_LIMITS` list](../radeation_qt/document.py) covers selected legacy header, PowerTune, PPM and VQ fields. These adjustments leave temperature limits, time constants, coefficients, minimum limits and ULV power estimates unchanged.

**Tweaks** has a box for each adjustment. Clear it to restore the source values and keep later edits from changing them. Set it to apply the adjustment without another edit.

Values you submit take precedence in that transaction, including pasted values and resets. A later edit can reapply adjustments that are not cleared in **Tweaks**. Automatic changes appear orange in **Registers** and yellow in **Overclocking**.

The scope of spread-spectrum identifiers follows AMD's [ATOM BIOS definitions](https://github.com/torvalds/linux/blob/v6.18/drivers/gpu/drm/amd/include/atombios.h#L6641).

## Save and verify

**Save JSON as…** stores the compressed ROM in `original`, its digest in `sha256` and changed values in `diffs`. Opening a project checks the digest and applies the stored edits without running new automatic adjustments. Older full-document exports and `export --fields` lists cannot be opened as projects.

**Export ROM as…** writes a BIOS in `lossless` mode. For a BIOS [on two chips](early.md#bioses-on-two-chips), it writes two files. The backend can round a requested value to a representable one. Reopen the ROM to check stored values. Both commands require a new filename.

Run the Qt checks with the [test ROMs](../README.md#tests) available. Set `RADEATION_CORPUS_REPORT` to a filename to save the decompiler test report.

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -p 'test_qt_*.py' -v
```

### Editing clock records

Edit a frequency directly in its column. All states referencing the record use the new value. Required dependency changes appear in yellow and undo together with the edit.

## Early fan controllers

SpeedFanControl 1.1 of X700 to X1950 cards supplies eight lookup points for an LM63 or LM64 fan controller. The BIOS runs it each time the card starts. Some X1300 cards have no fan program. The fan table uses degrees Celsius and percent. The first temperature is fixed on most cards. Duty edits round to the LM63 PWM step. The editor warns before it exports a ROM if your edits make the temperature or duty fall from one point to the next. **Registers** also exposes lookup hysteresis, spin-up time, duty and fast-tachometer encodings.

On supported HD2400 and HD2600 images, SpeedFanControl 1.2 exposes eight temperatures and eight raw PWM values. PWM values use controller counts. **Registers** also exposes duty, spin-up, mode, ramp and hysteresis fields. The decoder checks the command layout before exposing these controls.

### Overclocking → Memory timings

Each row shows a BIOS memory clock threshold in MHz. The upper bound `0xffffff` appears as **Max**. X700 to X1950 rows show the memory type, vendor, strap and clock range that select each set of timings; a card uses only the rows for its own memory. Older ROMs store one set of timings, shown as a single **Boot** row. On Navi 10, mode-register copies of a timing are left out of the matrix. Columns show the timings decoded for that ROM, including tCL (CAS latency) and tRAS when available. Values use firmware encodings. Split mode-register fields remain separate.

An edit applies to every module with that timing at exactly that threshold. It creates no records and leaves other thresholds alone. Hover over a cell to inspect individual records. Differing values appear in alphabetical register path order, separated by slashes (for example, `5/6/7`). Identical values appear once. A dash indicates a missing timing. Undo restores the individual values in one step. Use **Registers → Memory timings** for individual edits.

Select cells, rows or columns and use Ctrl+C and Ctrl+V to copy timings within the table or to and from a spreadsheet. Click a row or column header to select all of it, and hold Shift or Ctrl to select more. A paste starts at the top left selected cell. If the selection is a multiple of the copied size, the paste repeats to fill it. Blank cells and dashes change nothing. The paste is validated as a whole and undone in one step.

If any copied cell has differing values, the whole paste goes by memory module: each module receives its own copied timings, and modules without timings at the copied clock keep theirs. Such cells can only be pasted into the table they came from.

When only packed MC_SEQ timing words are available, the matrix displays those words in hexadecimal, read-only. ROMs without recognized timing records omit the matrix.
