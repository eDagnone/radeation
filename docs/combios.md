# COMBIOS analysis and editing

The COMBIOS decoder reads the initialization streams in the supplied Radeon 9700 and X550 BIOS images. The decompiler lifts their operations into ordered register assignments, masked updates, delays and waits. Every operation retains its ROM offset.

## Run the analysis

From the repository root:

```sh
python -m radeation_cli combios disasm bios/R9700.R300.021024.rom
python -m radeation_cli combios decompile bios/R9700.R300.021024.rom
python -m radeation_cli combios decompile bios/X550.RV370.256.050809.rom --json
```

Disassembly includes raw instruction bytes, operand addresses and separate MMIO, I/O and PLL spaces. JSON includes the source SHA-256 and matched native interpreter profile.

Decompilation includes source-mapped pseudocode, per-script known register bits and recovered literal parameters. For example, the R9700 PLL initialization contains:

```c
/* ROM 0x0521 */ pll[MCLK_MISC] = 0x00003000;
```

The `mc_dynamic_enable` parameter comes from bit 14 of the four-byte operand at ROM offset `0x0522`. Its exported field path is `combios.pll_init.001f.mc_dynamic_enable`. The corresponding X550 operand is at `0x0613`.

## Edit recovered parameters

The editor retains the 31 named script fields below. Both supplied images had 30 editable fields before script extraction.

| Register | Recovered fields | Count |
| --- | --- | --- |
| SCLK_CNTL | Dynamic stop latency encoding and individual force-on bits | 18 |
| MCLK_CNTL | Force-on controls for MCLKA, MCLKB, YCLKA, YCLKB and MC | 5 |
| MCLK_MISC | MC and I/O dynamic enables and maximum stop latency bits | 4 |
| SCLK_MORE_CNTL | Maximum stop latency and force-on encodings | 2 |
| MC_INIT_MISC_LAT_TIMER | Display 0 and display 1 initial read latency encodings | 2 |

Open either ROM in the Qt editor. The additions appear under **Other fields**, in the **COMBIOS pll_init** and **COMBIOS asic_init_2** groups. The existing [document model](../radeation_qt/document.py) discovers these fields from the backend. No separate UI mode is required.

### PLL instruction operands

The **COMBIOS pll_init operands** and **COMBIOS dyn_clk_1 operands** groups expose the remaining PLL script storage. The rows cover every full-write literal, masked-write AND byte, and masked-write OR byte. Existing named fields cover their own operand bits. Raw rows split around those bits, so no two rows edit the same storage.

| Image | Added operand rows | Editable operand rows | Read-only operand rows | Total editable fields, including named fields |
| --- | ---: | ---: | ---: | ---: |
| R9700 | 186 | 75 | 111 | 143 |
| X550 | 148 | 61 | 87 | 129 |

These counts include opcode and selector rows in the read-only column. They cover all 248 bytes of the R9700 PLL streams and all 221 bytes of the X550 streams, together with the existing named fields. Verify each storage bit with `python -m unittest tests.test_combios -v`. The research archive's `python tools/external/COMBIOS-decomp/verify.py` regenerates the counts in [verification.json](../tools/external/COMBIOS-decomp/verification.json).

Each row names its instruction's offset relative to the stream, register, operand kind, and storage bit range. Its description includes the absolute ROM instruction offset and operand storage width. JSON rows also carry `script`, `instruction_offset`, `instruction_relative_offset`, `operand_kind`, and `register_low`. Their paths start with `combios.operands.`. Unknown register addresses, including `0x0024` and `0x0025`, remain raw addresses.

Raw operands describe the bytes executed at that instruction. An earlier write can be overwritten later in the same script. An AND or OR operand is not the resulting register value. The editor does not infer a hardware meaning for reserved bits or unknown registers.

Read-only rows explain their restriction in **Access / description**:

- Opcodes, register selectors, and masked byte selectors determine script structure. Waits and delays encoded as one-byte special instructions have no separate literal storage. Their implicit PIT counts remain in the decompilation.
- The PLL `0x0a` reference-divider byte stays 4 for the existing clock backend. The two feedback bytes belong to **Boot clocks**, which updates the PLL metadata and feedback together. The Qt editor immediately previews generated feedback operands in orange when they differ from the opened values. Exported ROMs contain those generated operands. The upper byte remains editable.
- Raw SCLK and MCLK source bits remain restricted. The R300/RV370 clock backend requires source encoding 2. RadEdit legacy CAS and SDR/DDR selections are absent on these devices because their PLL bits have different meanings.
- AND mask bits that determine named parameter recovery remain fixed. OR bits that could replace the source of a preserved named parameter also remain fixed. Other mask bits remain editable.
- If a directory pointer places a decoded script inside a verified native-code region, its operand storage remains read-only. Changing those bytes would invalidate the interpreter fingerprint.
- Operand storage inside the ROM's Integrity table remains read-only to preserve generated integrity data during save normalization.

In these two decoded ROMs, **Boot clocks** changes the feedback bytes at fixed instruction and operand locations. The supported path has no frequency-selected operand offset. This finding does not cover other COMBIOS revisions or every RaBiT clock-editing path.

These are editor and recovery dependencies. The restrictions do not establish that another editor or a broader clock backend could never support those changes. New raw rows cover only `pll_init` and `dyn_clk_1`. Other streams retain the existing named parameter recovery and structural analysis.

The normal JSON export/import commands also expose them:

```sh
./radeation export bios/R9700.R300.021024.rom edited.json
# Change only the chosen fields[].value.
./radeation import edited.json edited.rom
```

The importer preserves unrelated operand bits and applies the existing ATI integrity updates. Exact complete exports from before operand rows, including the 31 named fields, migrate with their edits retained. Exact complete exports from before named fields also migrate. Arbitrary missing fields or changed metadata remain invalid.

A parameter describes the value at the end of its named script. Later scripts, firmware callers and drivers can change that value. For example, the R9700 dynamic-clock script later modifies SCLK_MORE fields. These controls are not claims about stable runtime clocks or safe hardware settings.

## Supported analysis

The decoder follows directory pointers and bounds every stream by the next known table or the PCI image end. It decodes ASIC initialization streams 1 through 4, PLL initialization, dynamic-clock stream 1 and RAM reset streams. Missing streams are omitted. Truncation produces an explicit incomplete result.

The expression pass propagates known bits through full and masked writes. It discards facts when unknown effects or register-bank changes invalidate them. Parameter recovery requires a complete stream and one literal that determines the entire field. It excludes existing field overlaps and opaque scripts.

The native interpreters differ from their Linux reimplementations. The decoder preserves direct I/O operations and native PLL selector behavior. Delay operands remain PIT counts; they are not labeled microseconds. Uncertain specials remain opaque. The PLL interpreter's 999-command limit is enforced.

Editable additions require fingerprints of the two reviewed native code revisions, including their helper routines. Unrecognized revisions still receive structural analysis and a diagnostic, but no recovered parameters or operand rows. Incomplete streams and streams with opaque special effects have no editable additions. A separate device-class check selects the R300 register names.

## Limits and evidence

This is a COMBIOS initialization-script decompiler, not a general decompiler for the whole x86 option ROM. It does not reconstruct all BIOS routines, caller conditions, indirect register banks, or cross-script final hardware state. The native RAM caller also executes setup and post-stream operations outside the returned stream.

Sources and downloaded OEM utilities are in the [research archive](../tools/external/COMBIOS-decomp/README.md). [Native evidence](../tools/external/COMBIOS-decomp/native-evidence/README.md) records the interpreter addresses and discrepancies with Linux and RadEdit. The [verification report](../tools/external/COMBIOS-decomp/verification.json) records named and raw operand edits across both images. The tests save and reopen each editable range at its minimum and maximum, check exact operand bits plus integrity updates, and verify source coverage and read-only reasons. Qt model checks run when PySide6 is available. Verification uses temporary ROM files. It does not flash a card.

## Controls recovered from RadEdit

Decompilation JSON now includes `controls`, with the same bounded offsets and values used by the importer for boot clocks, VGA fonts, four display-refresh selections, CRT output, and RadEdit PLL timing selections. Text output lists these controls with their ROM offsets. See [early ATI editing](rabit.md#radedit-controls-and-older-radeon-images) for values and coupling rules.

The decoder also discovers PLL streams referenced by the bounded native interpreter/call signatures used by RadEdit. Early header revisions retain opaque native effects instead of inheriting R300 register semantics. Recovered editor writes do not establish hardware behavior.

Native interpreter fingerprints use fixed, profile-owned exclusions for verified font payloads, alternate glyph pixels, and display-refresh immediate bytes. Editing those controls preserves the profile. Changes to nearby opcodes, helper code, or pointer bytes invalidate it. Discovered pointers cannot expand these exclusions.
