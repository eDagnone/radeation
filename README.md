# Radeation - Splitting the ATOMBIOS!

Radeation reads and edits ATOMBIOS firmware through a Python CLI and Qt (GUI) editor. It can read and write all bioses from the Radeon 7200 (Released in 2000) to the RX 590 (Released 2018). BIOS files for cards made after this (including the 9070 XT) are read-only.

THis is effectively a collection of the functionality of the following tools:

- [Radedit](https://sourceforge.net/projects/radedit/)
- [RaBiT 2.2.1](https://www.techpowerup.com/download/rabit-bios-editor/)
- [Radeon Bios Editor (RBE)](https://www.techpowerup.com/download/techpowerup-radeon-bios-editor/)
- [VBE7](https://www.techpowerup.com/forums/threads/vbe7-vbios-editor-for-radeon-hd-7000-series-cards.189089/)
- [Tonga Bios Reader](https://github.com/Hedzin/TongaBiosReader)
- [Hawaii Bios Reader](https://github.com/OneB1t/HawaiiBiosReader)
- [Red Bios Editor](https://www.igorslab.de/en/download-area-new-version-of-morepowertool-mpt-and-final-release-of-redbioseditor-rbe/)
- [More Power Tool](https://www.igorslab.de/en/download-area-new-version-of-morepowertool-mpt-and-final-release-of-redbioseditor-rbe/)
- [More Clock Tool](https://www.igorslab.de/en/download-area-new-version-of-morepowertool-mpt-and-final-release-of-redbioseditor-rbe/)
- [YAABE](https://github.com/netblock/yaabe)

Plus some more added on, including the ability to edit more constants, and partial ATOMBIOS / COMBIOS decompilers.

## Run

Requires Bash and Python 3 with `venv` support. From the repository root:

```sh
./radeation             # Open the Qt GUI editor. Recommended.
./radeation-cli --help  # List CLI commands.
```

Both launchers create and activate `.venv` beside the scripts and install the dependencies in `requirements-qt.txt`. Initial installation requires internet access.

## Qt desktop editor

The optional Qt frontend provides editable PowerPlay and memory timing tables, draggable clock and fan graphs, undo/redo, change review, and BIOS/JSON export. See the [Qt editor guide](docs/qt-editor.md) for setup, supported layouts, and automatic edit adjustments.

## Read and edit a BIOS

Run from this directory:

```sh
./radeation-cli export bios/HD6970.ATI.2048.101124.rom edited.json
# Change entries in fields[].value, leaving the rest of the document intact.
./radeation-cli import edited.json edited.rom
./radeation-cli inspect edited.rom
```

Legacy full-document exports use `atombios-json`. Each field has a readable `path`, a `group` for navigation, a Qt `category`, its original `name`, typed `value`, enum `choices`, and `editable` flag. The complete `fields` array retains every field, including unavailable and read-only entries. The source ROM, SHA-256, and nested PowerPlay document are preserved.

| Group | Example path |
| --- | --- |
| Identification / BIOS | `identification/bios/bios_part_number` |
| Clocks / Boot | `clocks/boot/engine_clock` |
| Memory / Modules / Module 0 | `memory/modules/module_0/number_of_channel` |
| Displays / Connectors | `displays/connectors/connector_dp_1` |
| Firmware / Tables / Data | `firmware/tables/data/powerplayinfo` |

Other groups cover cooling, voltage objects, memory timings, output settings, diagnostics, and decompiled commands. Repeated field names receive distinct `~1`, `~2` suffixes; no field is merged or discarded. Paths identify fields within the embedded source image and should be copied from the export rather than constructed by hand. After structural edits, export the resulting ROM again.

GCN, modern, and RaBiT document formats are unchanged. Numeric values retain their firmware units, and enum labels remain accepted where choices exist. The writer derives bounds, offsets, and permissions from the embedded source ROM; editing presentation metadata cannot bypass them. Unsupported fields retain their reason.

For scalar edits, the default `lossless` save preserves every byte outside the edited fields and their required side effects. Structural edits also relocate tables and normalize their padding. A no-op round trip reproduces the source exactly. `atombios` save mode applies timestamp, output-size, firmware revision, and checksum rules for supported layouts:

```sh
./radeation-cli import edited.json edited-normalized.rom --save-mode atombios
./radeation-cli import edited.json reproducible.rom --save-mode atombios \
  --timestamp 2026-11-26T01:02:03
```

The `BIOS size adjustment` field accepts `0` (`Original size`) or `64` (`64K`) in ATOMBIOS compatibility save mode. A timestamp is local time. This mode writes 64 KiB by default, including for the supplied 128 KiB inputs. Use `lossless` to preserve the input length. Existing outputs require `--force`, and output must differ from input. Errors leave the output untouched.

Legacy ATOM identification fields include editable date, controller name, BIOS revision, and copyright when the bounded ATI string chain is recognized. The date occupies exactly 14 bytes. Other strings retain their original capacity and terminator; oversized strings and embedded NUL bytes are rejected. Part-number expansion refreshes the following string locations. PCI Device ID edits update both the validated PCIR word and its captured ROM strap copy. Either alias can be edited; conflicting alias values are rejected.

The recognized HD 4870 SpeedFanControl program exposes packed fan controls, minimum and maximum temperatures, and all eight lookup points. Duty and ramp values retain their stored controller units, with PWM counts labelled separately from percentages. Lossless saves apply no RBE percentage round trips, dependent slope updates, or checksum normalization. Altered command instructions disable these controls.

Display support, connector, and encoder changes rebuild the object table. Apply one structural display-graph or table-status change per import, then export the saved ROM before the next structural change. Multiple ordinary scalar edits can be combined. Part-number expansion uses available boot-message padding and rejects values that do not fit.

## Modern firmware JSON documents

The supplied Vega 64, RX 5700 XT, RX 6700 XT, RX 7700 XT, and RX 9070 XT ROMs export automatically with the same command:

```sh
./radeation-cli export bios/RX6700XT.Biostar.12288.210125.rom rx6700xt.json
```

These `atombios-bios-v3` documents are read-only. They embed the complete source image and its SHA-256, retain every discovered table as hexadecimal bytes, and decode supported revisions of FirmwareInfo, VRAM_Info, UMC_Info, SMU_Info, GFX_Info, and DCE_Info. Fields include absolute source offsets, descriptions, and stored units where defined by [AMD's atomfirmware interface](https://github.com/torvalds/linux/blob/v6.18/drivers/gpu/drm/amd/include/atomfirmware.h). Unknown revisions and reserved bytes remain raw. Scalar layouts can be regenerated with `python3 tools/external/gcn_oracle/generate_modern_layouts.py HEADER_DIRECTORY OUTPUT`; the header directory must contain the pinned Linux `atomfirmware.h` and `atomfirmwareid.h`.

The RX 7700 XT and RX 9070 XT samples contain two validated embedded option ROM chains. Both appear in `roms`; the exporter does not infer which instance the card selects. Offsets refer to the complete flash image. The repository decompiler supplies instruction coverage and bounded conditional ROM-read evidence; overlapping fields list their command consumers. These reads describe possible firmware accesses, not hardware execution or complete SMU policy.

Modern exports include the BIOS part number and boot message when their pointers identify bounded, NUL-terminated strings. VoltageObject_Info 4.2 exposes each SVID2 record's rail identity, `offset_trim`, and `loadline_slope`. The trim values are stored encodings, not millivolts. These fields remain read-only. Older exports that omit these newly decoded fields still import without changing the source bytes.

Importing an unchanged document reproduces the original bytes. Changes to values or metadata are rejected because modern firmware signatures and flash-container updates are not implemented. PowerPlay payloads retain their original bytes alongside decoded fields. A nonzero `pplib_pptable_id` can select a driver-supplied policy; stored firmware values do not establish the active runtime configuration. Boot clocks and voltages are exposed only on revisions that define them; FirmwareInfo 3.5 reserves those positions.

PowerPlay decoding covers the supplied Vega10, Vega20, Navi10, Navi21, Navi22, Navi23, Navi24, Navi32, and Navi48 tables. Navi32 currently exposes the wrapper and overdrive fields; its unmatched SMU revision remains raw. Navi48 exposes the matching SMU policy, while its unmatched overdrive revision remains raw. The two newer flash containers locate policy packets through checksum-validated PSP slot directories and preserve both physical copies. Layouts come from version-matched AMD Linux headers; [the tracked generator](tools/gcn_oracle/generate_policy_layouts.py) records source hashes and generates offsets with Clang. [Layout and MPT coverage evidence](tools/gcn_oracle/modern_policy_layouts.md) describes exact version gates, float32 presentation, captured feature labels, and compact real policy fixtures. [UPP](https://github.com/sibradzic/upp) independently matched 3,196 decoded values, offsets, and types across the five first policy copies.

Memory timing records appear under each option ROM's `memory_timings`, with scalar values in `fields`. The Vega sample exposes five HBM2 straps with named timings verified against [AMD Memory Tweak](https://github.com/Eliovp/amdmemorytweak). The RX 5700 XT exposes twelve straps with 96 named GDDR6 bitfields per strap, raw UMC register values, and module mode registers. Named fields are gated to the validated Navi 10 device and memory type. The RX 6700 XT exposes twelve GDDR6 AC timing records, including RL, WL, tRAS, tRCDRD, and tRFC. RX 7700 XT timing framing remains unsupported; the RX 9070 XT sample has no VRAM_Info table. These are stored timing profiles, not measurements of current memory settings.

External-tool research also checked the [official RBE/MorePowerTool support matrix](https://www.igorslab.de/en/download-area-new-version-of-morepowertool-mpt-and-final-release-of-redbioseditor-rbe/): RBE targets Polaris/Navi1 and MPT extends through Navi2, so neither documents Navi3 BIOS editing. The downloaded RBE 1.0.9 executable supplies the Navi 10 register definitions, with [rerunnable binary verification](tools/external/gcn_oracle/rbe.md). Captured MPT scalar accesses now have a tracked layout coverage check. Its scope is the captured reads and writes, not every UI callback. MoreClockTool and MCT-Slim use live ADLX settings and supply no corresponding ROM layout. AMD Memory Tweak reads live registers rather than parsing BIOS tables; its HBM2 register definitions were applied only to matching Vega firmware. No external editor or hardware driver is required by the exporter.

Each modern `powerplay` instance also exposes `sections`, with a `records` list in each section and a `fields` mapping in each record. The original flat `fields` and their paths remain available, with identical field metadata. The first array index selects the record. Dotted names preserve nested sections and the remaining member or array suffix. Scalar arrays use the field name `value`. Singleton structures use record `0`, with root scalars in `wrapper`. The Qt editor binds these fields once as `pp/<policy-offset-hex>/<section>/<record>/<field>`, keeping physical policy copies separate. Older modern JSON exports without `sections` still import unchanged and gain the section view when opened in Qt. Modern fields remain read-only. The Curves view plots Vega clock dependency and base-voltage lookup tables, and Navi10, Navi22, and Navi48 frequency tables. Navi plots use the clock descriptor to distinguish discrete entries from frequency-range endpoints and exclude unused slots. Each physical policy copy has separate graphs. The sidebar retains raw fields and descriptors. These read-only plots show stored BIOS values, not measured operating curves or inferred voltage/frequency relationships. Unsupported SMU layouts, including the RX 7700 XT sample, remain unavailable. Legacy graph interpretation is unchanged.

## Full GCN BIOS documents

The CLI also supports the supplied X1800 XT, RV370, R300, Radeon 7200, 8500/8500LE, 9000 Pro, 9600 Pro, and 9800 Pro images. Early COMBIOS editing includes VGA fonts, display refresh encodings, CRT output, and RadEdit PLL timing selections where bounded controls are found. See [early ATI BIOS support](docs/rabit.md) for editable fields, RaBiT-compatible saves, and byte-for-byte verification.

The CLI supports full-image export and fixed-width import for the supplied HD 7000 and R7/R9 200-series samples. The same parser handles the supplied R9 285/380X and RX 480/580 samples:

```sh
./radeation-cli export bios/HD7770.Asus.2048.130410.rom hd7770.json
# Edit fields[].value or powerplay.sections.<section>.records[<index>].fields.<field>.value.
./radeation-cli import hd7770.json hd7770-edited.rom
```

Full `.json` exports are saved beside all ten ROMs; `.powerplay.json` files contain only the standalone PowerPlay document. The `atombios-bios-v2` document embeds the original ROM and includes board identification, FirmwareInfo, voltage objects, display records, GPIO/I2C assignments, memory modules, memory timing register bitfields, and nested PowerPlay values. Recognized fan and clock-source command operands are also exposed. Fields have semantic string paths, absolute byte offsets, and an `editable` flag. Keep metadata intact and edit values only.

Imports preserve the complete ROM, including EFI images and trailing data. Unchanged imports reproduce every source byte. Edits update the legacy-image checksum. The writer checks bounds, overlapping writes, I2C references, and selected display GPIO references. The default `lossless` mode preserves EFI chaining and fractional clock values. For supported PowerPlay 6.1 boards, `--save-mode vbe7` reproduces VBE7 save normalization, including its EFI chain termination. [VBE7 edit compatibility](docs/vbe7.md) maps its controls to existing JSON fields and describes linked normal/boost voltage edits. The legacy structural operations described elsewhere on this page do not apply to this schema.

Supported layouts include PowerPlay 6.1/7.1, VRAM_Info 2.1/2.2, and their observed subordinate layouts. Unknown data is preserved as raw bytes. Reserved fields, uncertain register interpretations, pointers, record counts and structural object identifiers are read-only. Imports cannot add or remove records, relocate tables, expand strings beyond capacity, edit arbitrary command bytecode, or decode boot straps. All ten samples use GDDR5. Other memory types and boards in these product series are untested.

Command fields include descriptions for the observed HD 7000/R9 280X fan and oscillator initialization operands. The supplied R7 260X, R9 290X, R9 285/380X, and RX 480/580 also expose 14 clock-pin controls per ROM, including crystal input division, XCLK source selection, and reference-clock enables. These fields require a recognized PCI device, complete audited indirect-I/O methods, and a proven SMC selector in the command prefix. Raw operands remain read-only. Each editable field changes fixed bits in an initialization operand; later firmware writes can replace the resulting register value.

## PowerPlay

The CLI reads PowerPlay 3.1 through 7.1 directly with Python. Fixed-state formats 4.1 and 5.1 are verified on the supplied HD 3450, HD 5870 and HD 6970 ROMs; format 3.1 has synthetic coverage. Formats 6.1 and 7.1 cover the supported GCN cards:

```sh
./radeation-cli powerplay read bios/HD7970.XFX.3072.120715.rom hd7970-powerplay.json
./radeation-cli powerplay read bios/HD3450.Asus.512.080905.rom hd3450-powerplay.json
./radeation-cli powerplay read bios/HD5870.Asus.1024.090914.rom hd5870-powerplay.json
./radeation-cli powerplay read bios/R9290X.Asus.4096.140805.rom r9290x-powerplay.json
# Change only sections.<section>.records[<index>].fields.<field>.value.
./radeation-cli powerplay write bios/HD7970.XFX.3072.120715.rom hd7970-powerplay.json powerplay.bin
```

The `atombios-powerplay-v2` JSON contains states, clock and voltage dependencies, fan settings, power limits and multimedia tables. Values retain firmware units. Divide clocks stored in `10kHz` units by 100 to obtain MHz. Virtual voltage IDs remain IDs. Offsets are relative to the PowerPlay table; unknown subtable revisions retain raw bytes with `decoded: false`.

Writes produce a PowerPlay table and preserve unknown bytes. Only fixed-width value edits are supported. Keep all source and layout metadata intact. Reference edits must target decoded records; SCLK voltage-lookup index edits and packed VCE memory-state bit changes are currently rejected. A no-op write is byte-identical. Use the full GCN document above to apply these edits to a complete ROM. Tested families are Cape Verde, Pitcairn, Tahiti, Bonaire, Hawaii, and Tonga. Support for older rebrands and mobile/OEM layouts requires separate verification.

Legacy fixed-state JSON retains clock-record indices and state classifications. R600 records expose SCLK, MCLK and VDDC; Evergreen records also expose VDDCI. Unsupported clock layouts remain undecoded. Full legacy BIOS exports include supported PowerPlay records, and the Qt editor plots their clocks and voltages together against clock-record index. Older complete JSON exports gain these records when opened in the editor.

The supplied HD 2600 XT, HD 3850, HD 3870, and HD 3870 X2 BIOS layouts are supported. Both `.rom` and `.bin` samples open in the CLI and Qt editor. Their early PowerPlay tables store `TableSize=0`, which selects the 37-byte base header. Exports and no-op saves preserve that zero and the complete source image. The HD 2600 XT has seven identical clock records, so its graph is flat. The other four samples retain ten separate clock records and their state references.

The Qt regression is `python -m unittest discover -s tests -p test_qt_rv6xx_curves.py` with PySide6 installed.

PPGen structural operations and `atombios-powerplay-v1` JSON are built into the repository. Run the legacy module below from the repository root; no package installation is needed. It requires Python 3.10 or later and uses only the standard library. Legacy v1 writes and `--save-mode ppgen` in the main CLI use the same implementation. The former `--assembly` option is no longer supported.

```sh
python -m radeation_cli.powerplay.legacy read bios/HD6970.ATI.2048.101124.rom powerplay.json
# Edit parameters.*.value or supply a sparse parameter document.
python -m radeation_cli.powerplay.legacy write bios/HD6970.ATI.2048.101124.rom powerplay.json powerplay.bin
./radeation-cli replace-table bios/HD6970.ATI.2048.101124.rom data 15 powerplay.bin edited-powerplay.rom
```

The [PowerPlay guide](docs/powerplay.md) describes clock, voltage, thermal, fan, dependency, state, and other structural operations. Its serializer follows PPGen's canonical output, so even an unchanged PowerPlay document can normalize table bytes.

## Binary tables

```sh
./radeation-cli extract-table bios/HD6970.ATI.2048.101124.rom data 15 original-powerplay.bin
./radeation-cli replace-table bios/HD6970.ATI.2048.101124.rom data 15 powerplay.bin replaced.rom
```

Table replacement updates directory pointers, aliases, and following tables. The JSON `Tables On/Off` fields also accept `Disabled`. Once a table is absent, restore it with an explicit binary table replacement. Removing a table disables fields that depend on it. Out-of-directory entries are read-only.

## Damaged legacy ROMs and editor compatibility

`HD6770.172721.rom` has erased command bytes and a bad option-ROM checksum. Inspection and data extraction retain invalid directory entries as diagnostics. Valid PowerPlay and data fields remain readable. Commands cannot extend into trailing file data beyond the declared PCI image. Structural edits and command fields are unavailable on this damaged input.

Default `lossless` imports preserve the source exactly when unchanged. Scalar edits change only their storage bytes. `--save-mode atombios` applies compatible command repair for the captured layout, then normalizes the output size, firmware revision, timestamp, and checksum. The repair discards damaged command suffixes and repacks commands; it cannot restore missing firmware instructions.

PPGen also changes table layouts when saving. Use its explicit compatibility mode when comparing output with PPGen. This mode uses the Python canonical serializer; the default remains lossless.

```sh
./radeation-cli powerplay read bios/HD6770.172721.rom powerplay.json
# Edit values in powerplay.json.
./radeation-cli powerplay write bios/HD6770.172721.rom powerplay.json powerplay.bin --save-mode ppgen
./radeation-cli replace-table bios/HD6770.172721.rom data 15 powerplay.bin edited.rom
```

`replace-table` performs an ATOMBIOS compatibility save. It repairs this captured command layout before replacing the table, using the supported layout rules. Revision-only fallback layouts cannot perform compatibility saves because their native normalization metadata is unknown.

## Symbolic command analysis

For older COMBIOS images, use `python -m radeation_cli combios disasm ROM` or
`python -m radeation_cli combios decompile ROM --json`. The [COMBIOS guide](docs/combios.md)
describes the initialization-script analysis and 31 additional editable parameters
recovered in each supplied R9700 and X550 image.

Analyze ATOM command bytecode without executing it on a GPU:

```sh
python3 -m radeation_cli.atom_symbolic bios/R9290X.Asus.4096.140805.rom --table 71 --profile hawaii --format text
python3 -m radeation_cli.atom_symbolic bios/R9290X.Asus.4096.140805.rom --table 0 --profile hawaii --format json > symbolic.json
```

The analyzer tracks parameter and workspace words, calls, branch joins, framebuffer scratch, and indirect IO methods. `--parameter 0=0x1234` supplies a known input word. The Hawaii profile resolves SMC index/data accesses and names registers and fields using Linux v6.12 SMU 7.0.1 definitions; it is scoped to PCI `1002:67b0`. Omit the profile for generic ATOM analysis.

Each effect describes a possible instruction read or write. `known_mask` identifies determined bits and `known_value` gives their values; `constant` is null unless every bit is known. Field values remain null when only some field bits are known. Hardware reads stay unknown except for explicitly modeled selector latches. Joins discard correlations, so reports can include infeasible paths. They do not establish execution order or the GPU's final state. Unknown shift counts model defined C executions only. Bounds and unsupported operations produce an incomplete report and exit status 1. These reports are separate from editable ROM dumps.

The [symbolic tests](tests/test_atom_symbolic.py) cover transfer semantics, calls, branches, indirect access, and supplied R9 290X entries. For an independent concrete check, download Linux v6.12 `drivers/gpu/drm/amd/amdgpu/atom.c` and `atom.h`, then run:

```sh
python3 tools/gcn_/build_atom_interpreter.py /path/to/atom.c /path/to/atom.h analysis/atom-
python3 -m analysis.tools.gcn_.verify_atom_symbolic bios/R9290X.Asus.4096.140805.rom --oracle analysis/atom-oracle/atom_oracle --profile radeation_cli/hawaii_registers.json
```

This harness compiles the Linux opcode handlers with mock IO and checks observed writes against the symbolic constraints. It requires a C compiler, uses trusted ROM fixtures, and includes a corrupted-write rejection control. Mock IO checks interpreter semantics, not physical hardware behavior. The recorded [clock-source check](analysis/atom-symbolic/concrete-verification.json) passed eight mock runs with 879 writes and rejected a corrupted write. The broader [ASIC-init check](analysis/atom-symbolic/asic-init-concrete-verification.json) is inconclusive: mock inputs triggered undefined shifts in the Linux interpreter.

## Firmware decompilation

The ATOM decompiler lifts command bytecode into [typed operations and control-flow blocks](radeation_cli/atom_ir.py), then renders source-mapped pseudocode. Explicit reads and writes preserve volatile access order. Calls retain shared interpreter state and fresh workspace frames. Recoverable diamonds and loops become structured control flow; other transfers retain labels and gotos. The output documents its interpreter intrinsics and reports undecoded bytes separately.

```sh
python3 -m radeation_cli.atom_decompile bios/R9290X.Asus.4096.140805.rom --profile hawaii > decompiled.c
python3 -m radeation_cli.atom_decompile bios/R9290X.Asus.4096.140805.rom --format json > decompiled.json
```

The text is pseudocode with explicit intrinsic contracts, not a flashable firmware image. JSON contains the typed IR, source locations, call graph, coverage and optional symbolic annotations; it is separate from the editable ROM JSON format. Use `--table N` to select a command table. The Hawaii profile adds register/field explanations from bounded symbolic analysis of entry 71 by default; `--symbolic-entry N` selects another entry. These may-effects do not establish final hardware state.

For the supplied R9 290X, [ATOM pseudocode with call explanations](analysis/atom-decompiler/r9290x-atom.c) covers all 58 present command tables and 3,460 decoded instructions. [Machine-readable IR](analysis/atom-decompiler/r9290x-atom.json) classifies the previously unknown 1,993 bytes as 17 length-framed `PROCESS_DS` containers. The [classification report](analysis/atom-rom-data/classification.json) retains offsets, raw bytes and structural confidence. These contain 51 framing bytes and 1,942 payload bytes whose structures remain undecoded. Framing does not prove that alternate execution entries are impossible. Malformed frames and unrecognized suffixes remain unknown.

Add `--explain` to infer routine inputs, outputs, caller values and simplified expressions without changing executable operations. Calls share parameters and interpreter context while allocating fresh workspace. Facts carry source references, known-bit masks and bounds; loop joins discard unsupported precision. Unknown effects and recursion invalidate affected facts. An incomplete explanation remains separate from complete bytecode lifting. Parameter facts assume the reported minimum caller storage, and must-write claims apply only to modeled returning paths.

Explanations resolve ROM reads and data-directory offsets when the address is known and the full read fits the supplied ROM. The ROM hash must match the lifted program. [ROM read evidence](analysis/atom-rom-data/meaning.json) records source instructions, byte ranges, raw bytes and intersecting containers; derived values and call outputs retain references to this evidence. Hardware and scratch reads remain unknown. The [before/after comparison](analysis/atom-rom-data/comparison.json) records 242 resolved reads, of which 41 intersect containers. Constant expression facts increase from 890 to 1,051. Complete routine summaries increase from 40 to 42, including [GetVoltageInfo](analysis/atom-rom-data/voltage-info.c) and `VRAM_BlockDetectionByStrap`. The remaining 16 summaries retain their limitations.

```sh
python3 -m radeation_cli.atom_decompile bios/R9290X.Asus.4096.140805.rom --table 27 --explain --format json
python3 -m radeation_cli.atom_decompile bios/R9290X.Asus.4096.140805.rom --table 71 --explain-public-entry --profile hawaii
```

Generic explanations inherit unknown entry context. `--explain-public-entry` requires `--table` and explicitly supplies Linux's six public-entry resets; shift, IO attributes and flags remain inherited. The [clock-source explanation](analysis/atom-rom-data/clock-source.c) resolves field writes including `GENERAL_PWRMGT.GPU_COUNTER_OFF=0` and `ROM_CNTL.SCK_OVERWRITE=1`. These are possible writes with definition sources, not promises of execution or final hardware state.

[Full-state verification](analysis/atom-rom-data/verification.json) compares Linux's original handlers, independently executed IR and compiled, syntax-adapted pseudocode. All 209 completed runs match ordered writes, parameters, shared context, scratch memory, selector state, each returned workspace frame and instruction visits. This comprises 157 baseline runs and 52 targeted cases. The original 17 failures remain inconclusive. An executed IR corruption changes interpreter state without changing hardware writes, and the comparator rejects it.

The [failure investigation](analysis/atom-decompiler-next/inconclusive-investigation.json) separates invalid descriptor selections, undefined signed-mask shifts and a standalone data-context loop. Different-input successes do not turn failed baseline cases into passes. Targeted inputs add 107 conditional edges not observed in any baseline prefix, including failed prefixes, and fully verify 155 edges absent from completed baseline runs. Inputs are synthetic; hardware plausibility is not established. [Output-fact verification](analysis/atom-rom-data/output-verification.json) checks retained inferred parameter/context bits against saved Linux return frames. [Expression verification](analysis/atom-rom-data/expression-verification.json) checks known intermediate bits during IR executions whose full state and instruction visits match those frames. These checks cover observed values, not all paths, input-role claims, termination or hardware behavior.

Reproduce this check after building the Linux reference harness described above:

```sh
python3 -m tools.gcn_oracle.build_atom_interpreter analysis/atom-symbolic/reference/atom.c analysis/atom-symbolic/reference/atom.h analysis/atom-decompiler-next/oracle
python3 -m tools.gcn_oracle.build_decompiled_atom bios/R9290X.Asus.4096.140805.rom analysis/atom-decompiler-next/oracle/atom_oracle.c analysis/atom-decompiler-next/compiled
python3 -m tools.gcn_oracle.verify_atom_decompile bios/R9290X.Asus.4096.140805.rom --oracle analysis/atom-decompiler-next/oracle/atom_oracle --compiled analysis/atom-decompiler-next/compiled/decompiled_atom --seed 0 --seed 1 --seed 7 --output analysis/atom-decompiler-next/baseline.json --artifacts analysis/atom-decompiler-next/runs
python3 -m analysis.tools.gcn_oracle.generate_atom_state_cases bios/R9290X.Asus.4096.140805.rom analysis/atom-decompiler-next/baseline.json analysis/atom-decompiler-next/targeted-cases.json
python3 -m tools.gcn_oracle.verify_atom_decompile bios/R9290X.Asus.4096.140805.rom --oracle analysis/atom-decompiler-next/oracle/atom_oracle --compiled analysis/atom-decompiler-next/compiled/decompiled_atom --seed 0 --seed 1 --seed 7 --cases analysis/atom-decompiler-next/targeted-cases.json --output analysis/atom-rom-data/verification.json --artifacts analysis/atom-rom-data/runs
python3 -m tools.gcn_oracle.verify_atom_meaning bios/R9290X.Asus.4096.140805.rom --profile hawaii --execution-report analysis/atom-rom-data/verification.json --output analysis/atom-rom-data/output-verification.json
python3 -m tools.gcn_oracle.verify_atom_expressions bios/R9290X.Asus.4096.140805.rom --profile hawaii --execution-report analysis/atom-rom-data/verification.json --output analysis/atom-rom-data/expression-verification.json
```

Descriptor decoding turns the implicated ROM ranges into [typed records and entry requirements](radeation_cli/atom_descriptors.py). The original Hawaii [descriptor report](analysis/atom-descriptors/descriptors.json) identifies three VRAM modules, five named profiling/efuse records, and two register-initialization blocks containing 2 and 20 setting records. Each record preserves raw bytes, offsets, hashes and schema/consumer evidence. Undecoded payload stays raw.

Consumer support is checked independently for each capability. Audited structural templates check command revisions, parameter/workspace metadata, typed operands, local instruction layout and control-flow edges. Moving a command within the ROM or adding unreachable trailing bytes does not invalidate its contract; changing a consumed register, data offset or branch does. Unsupported variants retain explicit reasons. A missing profiling routine does not disable valid memory-setting explanations.

The decoder supports the supplied R9 290X and R9 280X VRAM_Info 2.1/module V7 layouts and R9 285 VRAM_Info 2.2/module V8 layout. V8 modules use their declared lengths; the tuning-set ID is distinct from the module ordinal and external memory ID. Tonga's memory-adjust caller also selects six per-tile records, reading the module again for each selection. Its clock modes 0/1 program the selected record and restore saved register bits; mode 2 uses the nine conversion operations. Register names remain restricted to the matching chip profile, so unsupported register fields on other chips stay numeric and explicit.

The [case generator](tools/gcn_oracle/generate_atom_descriptor_cases.py) emits 60 deterministic cases. They cover every decoded module and profiling selector, signed-mask and efuse boundaries, and real caller paths into table 18. It checks that register-programming instructions execute in the requested invocation. Pointer queries still require descriptor context because table 18 reads descriptor lengths and keys before testing the query flag. Generated cases are bound to the ROM hash and explicitly label synthetic IO assumptions.

The [expanded verification](analysis/atom-descriptors/verification.json) retains the original 226 requests and adds these 60 cases. [Results](analysis/atom-descriptors/summary.json) are 262 semantic matches, 24 inconclusive runs and zero mismatches. Every original result is unchanged. The 17 original failures now have evidenced unsupported-input assessments; their stops remain 14 reference undefined-behavior cases and three execution limits. Seven new boundary cases add undefined-behavior stops. Three other unsupported inputs return and compare equally, so semantic equality is recorded separately from satisfying observed entry requirements. These checks do not establish physical hardware support or complete input contracts.

Each run reports `input_assessment`, `reference_stop` and `supported_input_match` separately from `status`. Observed differences before a reference stop remain mismatches. Required caller paths are checked in all three executors. Reproduce the new cases after building the original and compiled executors above:

```sh
python3 -m tools.gcn_oracle.generate_atom_descriptor_cases bios/R9290X.Asus.4096.140805.rom --report descriptors.json --cases descriptor-cases.json
python3 -m tools.gcn_oracle.verify_atom_decompile bios/R9290X.Asus.4096.140805.rom --oracle analysis/atom-decompiler-next/oracle/atom_oracle --compiled analysis/atom-rom-data/compiled/decompiled_atom --seed 0 --seed 1 --seed 7 --cases descriptor-cases.json --output descriptor-verification.json
```

The saved combined [case file](analysis/atom-descriptors/cases.json) also includes the earlier 52 targeted inputs; pass it as `--cases` to reproduce the 286-run report.

The [setting decoder](radeation_cli/atom_settings.py) maps index controls and setting words to ordered register writes. Its 22 conditional record summaries retain exact module/clock selection ranges, fallback conditions, skipped controls, ROM offsets, raw bytes and hashes. The separate [Hawaii memory profile](radeation_cli/hawaii_memory_registers.json) supplies Linux GMC 7.1 register names and fields. MMIO dword indices and memory-sequencer debug selectors remain separate address spaces. Missing definitions and uncovered bits stay explicit.

The [clock-setting explanation](analysis/atom-clock-settings/clock-settings.c) and [caller JSON](analysis/atom-clock-settings/caller-settings.json) include conditional caller paths and payload meanings. Table 18 selects a clock record; table 63 applies its words directly or combines them with existing register bits. Mode 2 models nine table-38 conversions, byte truncation, whole-word subtraction and the final clamp. Its selection clock comes from entry PS1; its conversion clock comes from entry PS0. Static expressions preserve ROM offsets and keep each volatile read independent. Named register fields expose partial known bits without claiming the entire field is known.

Static caller summaries are built without running a test case. They propagate the audited root initialization and table-11 parameter transfers, distinguish selection from conversion inputs, and retain the table-48 return as an unresolved conversion clock. Call reachability remains conditional, propagation is bounded to 16 tables, and mode 3 remains unsupported. [Concrete caller explanations](analysis/atom-clock-settings/caller-settings.c) explicitly label observed entry parameters and volatile inputs used to evaluate those static expressions.

The [expanded settings verification](analysis/atom-clock-settings/settings-verification.json) checks 221 generated cases against Linux's original handlers, the IR executor and compiled pseudocode. All match full interpreter state, instruction visits, selected query pointers and predicted write addresses, values and ordering. This includes 227 static caller-selection checks and 1,422 modeled table-38 conversions, with all 20 clock records covered in modes 0 and 2. Six mode-3 invocations remain explicitly unsupported. The verifier rejects missing or duplicate selecting-call explanations, missing conversions, and missing or mismatched source-callsite summaries. Separate value, address and ordering corruptions are rejected. The [regression report](analysis/atom-clock-settings/regression-verification.json) preserves all 286 earlier outcomes: 262 matches and 24 inconclusive cases, including the original 17 failures. The earlier [66-case report](analysis/atom-settings/verification.json) remains available. These results use synthetic hardware reads and do not establish physical GPU behavior.

The subsequent [structural-support verification](analysis/atom-structural-settings/summary.json) expands this to 637 generated cases: [R9 290X](analysis/atom-structural-settings/hawaii/settings.json) 281, [R9 280X](analysis/atom-structural-settings/tahiti/settings.json) 186 and [R9 285](analysis/atom-structural-settings/tonga/settings.json) 170. All three executors match, with each ROM compiled separately. Every decoded clock record is covered in modes 0, 1 and 2. Checks include 661 static caller selections, 3,618 conversions, and the combined ordering of descriptor and caller writes. All address, value and ordering negative controls are rejected. Two additional Tonga cases vary successive module/register reads; two cases on a ROM with optional command 11 removed still verify the supported callers. All 236 Python tests pass. The new [286-run regression](analysis/atom-structural-settings/hawaii/regression.json) preserves every earlier status, including the original 17 inconclusive runs.

The [Tonga static caller JSON](analysis/atom-structural-settings/tonga/caller-static.json) and [clock explanation](analysis/atom-structural-settings/tonga/clock-static.c) are generated without executing test inputs. Those reports predate the mode 3 support below. Unsupported caller transfers, nonzero register-block assumptions and unknown routine variants remain explicit limits. Whole-routine matching is conservative; it does not infer support for an unrecognized routine merely because some instructions match.

The [clock return and mode 3 verification](analysis/atom-clock-return/summary.json) covers 799 cases across the same three ROMs. Table 48 now has a source-linked return expression, including its volatile reads, ROM lookup rows, arithmetic widths and modified interpreter state. Table 11 uses that expression for mode 2's conversion clock while preserving the caller's separate selection clock. The [static caller JSON](analysis/atom-clock-return/hawaii/caller-static.json) exposes this dependency without executing inputs. The matching Hawaii and Tonga lookup routines and Tahiti's distinct conditional-read routine are supported. Lookup selectors above 127 remain unresolved.

The [mode 3 explanation](analysis/atom-clock-return/hawaii/mode3-static.c) includes both branches, six direct writes, eighteen physical indirect writes and three synchronization writes through table 59. It preserves fresh reads, repeated selector writes, exact source offsets and caller conditions. The Hawaii profile names the affected command QDR, address-delay, FIFO synchronization and PHY QDR fields. Unknown fields remain explicit. Verification checks every mode 3 caller contract, including source identity and parameter transport, before comparing its ordered effects.

All 799 cases match the original interpreter, IR executor and separately compiled pseudocode. This includes all 637 earlier cases, 159 table 48 return checks per executor and 84 mode 3 invocations. The six Hawaii invocations previously lacking explanations are now covered. Two additional modified-ROM cases verify zero division and 16-bit row arithmetic wraparound. All 247 tests pass without skips. The [286-case regression](analysis/atom-clock-return/hawaii/regression.json) preserves every previous status, including the original 17 inconclusive runs. These checks use deterministic mock hardware and do not establish physical GPU behavior. Missing or corrupt caller summaries fail verification; malformed lookup or indirect-I/O schemas remain explicitly unsupported.

`--explain` also builds [reusable routine summaries from typed IR](radeation_cli/atom_routine_summary.py), without matching command layouts or using the audited formulas. Each guarded return records parameter outputs, shared interpreter state, root workspace, and ordered reads, writes and calls. Calls shift parameter storage, allocate fresh callee workspace and preserve caller workspace. Fresh reads retain distinct identities across repeated calls. ROM reads and indirect-I/O effects retain exact byte ranges and source references. The existing audited explanations remain separately labeled.

The selected `--table` is the summary entry. Without a table selection, the CLI queries tables 48, 59 and 63 when present. These queries declare `reg_block=0` and `io_mode=0`; table 63 additionally assumes parameter 0's high byte is mode 3, leaving its other bytes symbolic. Use `--summary-parameter INDEX=VALUE` to replace the parameter specialization and `--summary-context NAME=VALUE` to override context facts. The Python `summarize_routine` API accepts any lifted entry, symbolic entry expressions and explicit budgets; it assumes no entry context values by default. JSON exposes `meaning.ir_routine_summaries`; text prints the same conditions, outputs and ordered effects. See the [table 48 JSON](analysis/atom-ir-summaries/hawaii/return-static.json) and [mode 3 text](analysis/atom-ir-summaries/hawaii/mode3-static.c).

The [IR-summary verification report](analysis/atom-ir-summaries/summary.json) records 3,531 successful comparisons against the original interpreter, IR executor and separately compiled pseudocode. The three-ROM sweep covers all 128 supported lookup selectors, both mode-3 branches and Tahiti's conditional fresh-read and zero-divisor paths. Four additional encoded-ROM fixtures insert a NOP and rebase branches, renumber a routine, change an arithmetic constant, and call through shifted parameter storage. The old layout recognizer rejects the changed lookup routine while its IR-derived summary still predicts behavior. Predictions use entry facts and raw reads from the IR observer; observed output values never construct them. All three executors check predicted parameter, context, workspace, call and ordered-write results. Those saved original and compiled executables did not expose raw reads, so that report checked read sequences through the IR observer. The independent tracing described below supersedes this limitation.

Routine summaries now retain guarded polling iterations, including optional fresh reads, ordered effects and the state of the last iteration. A separate residual records possible nontermination. Calls instantiate cached callee contracts with substituted parameters, shared state and scratch memory; read identities remain distinct across invocations. Bounded ROM propagation includes declared data tables and `PROCESS_DS` payloads. Known scratch writes propagate to later reads; unknown aliases and reference-undefined boundaries remain explicit residuals.

Hardware assumptions are query inputs. `--summary-read DOMAIN:ADDRESS=MASK:VALUE` declares a physical-read fact, while `--summary-steps` and `--summary-paths` set finite analysis budgets. JSON and text retain those assumptions. Predictions reject observations that violate them, including reads inside loops or callees. A conditional clock-path explanation does not establish arbitrary-hardware coverage or eventual readiness.

The [routine contract verifier](tools/gcn_oracle/verify_routine_contract.py) binds predictions separately to each executor's own physical reads. Newly built Linux and compiled executors declare `raw-hardware-events-v1` and record every MMIO/PLL/MC callback, including selector reads and mixed read/write order. Older executables remain usable for legacy state comparison but fail checks requiring independent reads. A truncated-case result establishes matching execution prefixes and rejection of a completed prediction; it does not verify a completed routine.

The [bounded inventory tool](tools/external/gcn_oracle/inventory_ir_summaries.py) records returning paths and residual reasons for each routine with explicit entry facts and budgets. Its counts are diagnostic, not firmware coverage percentages. Unknown addresses, unsupported loop-carried state, recursion, alias uncertainty and exhausted budgets retain conservative fallbacks.

The [completion report](analysis/atom-completion/summary.json) records 285 passing tests, 3,531 routine-summary comparisons and 799 preserved settings cases. The conditional clock queries on Hawaii, Tahiti and Tonga pass 27 completed predictions across the three executors; nine additional checks preserve matching never-ready truncations as incomplete. Symbolic shift fixtures cover 24 defined predictions and 21 explicitly undefined cases. The 286-case regression retains its original 262 matches and 24 inconclusive results.

Small acyclic branches can reconverge into guarded expressions and effects. Symbolic shifts retain their defined-input conditions, and inactive conditional arms do not impose undefined behavior. Reconvergence resolves the declared Tonga clock query but can lose branch-specific address precision elsewhere. The fixed-budget inventory reports 29 complete routines and 98 with returning paths out of 179 entries, compared with 25 and 89 before this work. These counts are diagnostics, not firmware coverage: dynamic addresses, general loop-carried state, nontermination and analysis limits remain explicit.

Rebuild the independent read-capable executors and verify a declared clock query:

```sh
python3 -m tools.gcn_oracle.build_atom_interpreter analysis/atom-symbolic/reference/atom.c analysis/atom-symbolic/reference/atom.h analysis/atom-completion/oracle
python3 -m tools.gcn_oracle.build_decompiled_atom bios/R9290X.Asus.4096.140805.rom analysis/atom-completion/oracle/atom_oracle.c analysis/atom-completion/compiled-asus
python3 -m tools.gcn_oracle.verify_routine_contract bios/R9290X.Asus.4096.140805.rom --query analysis/atom-completion/clock-query.json --oracle analysis/atom-completion/oracle/atom_oracle --compiled analysis/atom-completion/compiled-asus/decompiled_atom --report clock-verification.json --text clock-summary.c
```

Reproduce the summary checks with the ROM-specific compiled executor built below:

```sh
python3 -m tools.gcn_oracle.verify_ir_summaries bios/R9290X.Asus.4096.140805.rom --oracle analysis/atom-completion/oracle/atom_oracle --compiled analysis/atom-completion/compiled-asus/decompiled_atom --report ir-summary-verification.json
python3 -m radeation_cli.atom_decompile bios/R9290X.Asus.4096.140805.rom --table 63 --explain --summary-parameter 0=0x03012345 --format json
```

```sh
python3 -m radeation_cli.atom_decompile bios/R9290X.Asus.4096.140805.rom --table 63 --explain --profile hawaii-memory
python3 -m radeation_cli.atom_decompile bios/R9290X.Asus.4096.140805.rom --table 63 --explain --profile hawaii-memory --format json
python3 -m tools.gcn_oracle.verify_atom_settings bios/R9290X.Asus.4096.140805.rom --oracle analysis/atom-decompiler-next/oracle/atom_oracle --compiled analysis/atom-rom-data/compiled/decompiled_atom --profile radeation_cli/hawaii_memory_registers.json --report settings-verification.json --text caller-settings.c
python3 tools/external/gcn_oracle/generate_hawaii_memory_registers.py analysis/atom-symbolic/reference memory-registers.json
```

Reproduce the cross-ROM sweep using a distinct compiled executor for each ROM:

```sh
for rom in R9290X.Asus.4096.140805 R9280X.Sapphire.3072.140727 R9285.Gigabyte.2048.F4; do
  out="analysis/recheck-settings/$rom"
  python3 -m tools.gcn_oracle.build_decompiled_atom "bios/$rom.rom" analysis/atom-decompiler-next/oracle/atom_oracle.c "$out/compiled"
  python3 -m tools.gcn_oracle.verify_atom_settings "bios/$rom.rom" --oracle analysis/atom-decompiler-next/oracle/atom_oracle --compiled "$out/compiled/decompiled_atom" --report "$out/settings.json"
done
```

The profile generator requires the two source headers named in its [input contract](tools/external/gcn_oracle/generate_hawaii_memory_registers.py). Their exact URLs, hashes and license are recorded in the profile. The existing `hawaii` profile retains its SMU definitions; `hawaii-memory` selects the memory-controller definitions.

The compile adapter preserves rendered branches, loops, expressions and operation ordering. It adds C declarations and intrinsic helpers, reusing the reference's indirect-IO helper and deterministic mock hardware. Neither harness accesses a GPU.

The ROM also contains native firmware. [Carrier inventory](analysis/atom-decompiler/native/carriers/inventory.json) records the legacy x86 image, decompressed x86-64 EFI image and trailing bytes. Offline Ghidra analysis produced [legacy pseudocode](analysis/atom-decompiler/native/legacy/pseudocode.c) for 195 discovered functions and [EFI pseudocode](analysis/atom-decompiler/native/efi/pseudocode.c) for 243. Discovery is partial: inferred types, unresolved indirect calls and decompiler warnings remain. Two legacy and 16 EFI functions have warnings, recorded alongside address ranges in their function inventories. Native code was not executed or behaviorally verified.

The [extractor](tools/external/gcn_oracle/extract_option_rom.py) requires `uefi_firmware` for compressed EFI images. The [Ghidra scripts](tools/external/gcn_oracle/ghidra/) export discovered functions and seed the legacy entry at `c000:0003`. Recorded [tool versions and hashes](analysis/atom-decompiler/native/tools.json) identify the native analysis environment. This is a decompilation of the recovered code, not a claim that every firmware byte or hardware-dependent path is understood.

## Verification

Run the Python boundary tests and PowerPlay checks:

```sh
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s tests/powerplay -v
```

The Python PowerPlay reader was compared with [YAABE v0.10.0](tools/external/gcn_oracle/yaabe.md): 2,845 of 3,123 decoded fields match by location, width, semantic name and value across ten ROMs, with zero mismatches. The remaining 278 fields are explicitly unverified: reserved byte arrays and CAC leakage records that YAABE does not expose correctly. The [field-by-field report](analysis/gcn-powerplay/yaabe-comparison.json) lists those fields. Numeric and semantic corruption controls verify that the comparator rejects disagreements. All ten tables pass byte-identical no-op writes.

[Hawaii BIOS Reader runtime captures](tools/external/gcn_oracle/hawaii_README.md) independently expose the original application's values under Wine. The [comparison report](tools/external/gcn_oracle/hawaii_verification.json) matches 240 observations across R7 260X and R9 290X with zero mismatches. Two extra fan rows emitted by the original tool on the R7 260X lie beyond its fan-table revision and remain unmatched. [REA evidence](analysis/gcn-powerplay/rea-evidence.json) records inspection of its original managed methods and YAABE binary metadata. The Python runtime does not load either tool.

These are serialization checks, not hardware or flashing validation. They establish parity for the recorded cases, not every possible field combination or every ASIC family.

## Scope

The CLI does not flash hardware. Unknown layouts and unsupported operations fail explicitly instead of writing guessed offsets.

Additional HD 7970 through RX 580 research samples and measured firmware-format milestones are documented in [bios/generations/README.md](bios/generations/README.md).
