# COMBIOS analysis and editing

The COMBIOS decoder reads the initialization streams in supported early Radeon BIOS images. The decompiler lifts their operations into ordered register assignments, masked updates, delays and waits. Every operation retains its ROM offset.

## Run the analysis

Run these commands from the repository root with your own COMBIOS image.

```sh
python -m radeation_cli combios disasm input.rom
python -m radeation_cli combios decompile input.rom
python -m radeation_cli combios decompile input.rom --json
```

Disassembly includes raw instruction bytes, operand addresses and separate MMIO, I/O and PLL spaces. JSON includes the source SHA-256 and matched native interpreter profile.

Decompilation includes source-mapped pseudocode, per-script known register bits and recovered literal parameters. For example, the R9700 PLL initialization contains:

```c
/* ROM 0x0521 */ pll[MCLK_MISC] = 0x00003000;
```

The `mc_dynamic_enable` parameter comes from bit 14 of the four-byte operand at ROM offset `0x0522`. Its field key is `combios.pll_init.001f.mc_dynamic_enable`. The corresponding X550 operand is at `0x0613`.

## Edit recovered parameters

In **Registers → Other fields**, the **COMBIOS pll_init** and **COMBIOS asic_init_2** groups expose named parameters on Radeon 9500 to 9800, X300, X550 and X600 images with a [recognized script interpreter](#supported-analysis).

| Register | Recovered fields |
| --- | --- |
| SCLK_CNTL | Dynamic stop latency encoding and individual force-on bits |
| MCLK_CNTL | Force-on controls for MCLKA, MCLKB, YCLKA, YCLKB and MC |
| MCLK_MISC | MC and I/O dynamic enables and maximum stop latency bits |
| SCLK_MORE_CNTL | Maximum stop latency and force-on encodings |
| MC_INIT_MISC_LAT_TIMER | Display 0 and display 1 initial read latency encodings |

### PLL instruction operands

The **COMBIOS pll_init operands** and **COMBIOS dyn_clk_1 operands** groups expose the remaining PLL script storage. The rows cover every full-write literal, masked-write AND byte, and masked-write OR byte. Existing named fields cover their own operand bits. Raw rows split around those bits, so no two rows edit the same storage.

Each row names its instruction's offset relative to the stream, register, operand kind and storage bit range. Field keys start with `combios.operands.`. The `operands` array in `combios decompile --json` also gives absolute instruction and operand offsets.

Raw operands describe the bytes executed at that instruction. An earlier write can be overwritten later in the same script. An AND or OR operand is not the resulting register value. The editor does not infer a hardware meaning for reserved bits or unknown registers.

Read-only rows explain their restriction in **Access / description**:

- Opcodes, register selectors, and masked byte selectors determine script structure. Waits and delays encoded as one-byte special instructions have no separate literal storage. Their implicit PIT counts remain in the decompilation.
- The PLL `0x0a` reference-divider byte stays 4 for the existing clock backend. The two feedback bytes belong to **Boot clocks**, which updates the PLL metadata and feedback together. The Qt editor immediately previews generated feedback operands in orange when they differ from the source ROM. Exported ROMs contain those generated operands. The upper byte remains editable.
- On Radeon 9600 Pro and 9800 Pro, the low two bytes of both `MCLK_CNTL` writes are read-only because the RadEdit clock calculation uses them.
- Raw SCLK and MCLK source bits remain restricted. The R300/RV370 clock backend requires source encoding 2. RadEdit legacy CAS and SDR/DDR selections are absent on these devices because their PLL bits have different meanings.
- AND mask bits that determine named parameter recovery remain fixed. OR bits that could replace the source of a preserved named parameter also remain fixed. Other mask bits remain editable.
- If a directory pointer places a decoded script inside a verified native-code region, its operand storage remains read-only. Changing those bytes would invalidate the interpreter fingerprint.
- Operand storage inside the ROM's Integrity table remains read-only to preserve generated integrity data during save normalization.

Use the [CLI project workflow](../README.md#edit-a-bios) to edit these fields. For example, set `"combios.pll_init.001f.mc_dynamic_enable": 1` in `diffs` if that key appears in `export --fields`. The importer preserves unrelated operand bits and updates ATI integrity data. The disassembly and decompilation JSON files are for analysis only.

A parameter describes the value at the end of its named script. Later scripts, firmware callers and drivers can change that value. For example, the R9700 dynamic-clock script later modifies SCLK_MORE fields. These controls are not claims about stable runtime clocks or safe hardware settings.

## Supported analysis

The decoder follows directory pointers and bounds every stream by the next known table or the PCI image end. It decodes ASIC initialization streams 1 through 4, PLL initialization, dynamic-clock stream 1 and RAM reset streams. Missing streams are omitted. Truncation produces an explicit incomplete result.

The expression pass propagates known bits through full and masked writes. It discards facts when unknown effects or register-bank changes invalidate them. Parameter recovery requires a complete stream and one literal that determines the entire field. It excludes existing field overlaps and opaque scripts.

The native interpreters differ from their Linux reimplementations. The decoder preserves direct I/O operations and native PLL selector behavior. Delay operands remain PIT counts; they are not labeled microseconds. Uncertain specials remain opaque. The PLL interpreter's 999-command limit is enforced.

Named parameters and raw operands require a [recognized native interpreter](../radeation_cli/combios_profiles.json), including its helper routines. There are two: `R300`, in Radeon 9500, 9600, 9700 and 9800 images, and `RV370`, in X300, X550 and X600 images. All 15 such images in the test set have one of them. Radeon 7200, 8500 and 9000 images have older interpreters that are not supported. Unrecognized revisions still receive structural analysis and a diagnostic, but no recovered parameters or operand rows. Incomplete streams and streams with opaque special effects have no editable additions. The editor also checks the device class before exposing these fields.

## Limits and evidence

This is a COMBIOS initialization-script decompiler, not a general decompiler for the whole x86 option ROM. It does not reconstruct all BIOS routines, caller conditions, indirect register banks, or cross-script final hardware state. The native RAM caller also executes setup and post-stream operations outside the returned stream.

In emulation, all 15 recognized images made every MMIO and PLL script register write as decoded, before and after changing every editable value. Edits have not been checked on real cards.

Run `python -m unittest tests.test_combios -v` with the R9700 and X550 test ROMs to check operand edits, integrity updates and read-only restrictions. The tests do not flash hardware.

## Controls recovered from RadEdit

Decompilation JSON includes `controls`, with the same bounded offsets and values used by the importer for boot clocks, VGA fonts, four display-refresh selections, CRT output, and RadEdit PLL timing selections. Text output lists these controls with their ROM offsets. See [early ATI editing](rabit.md#radedit-controls-and-older-radeon-images) for values and coupling rules.

The decoder also discovers PLL streams referenced by the bounded native interpreter/call signatures used by RadEdit. Early header revisions retain opaque native effects instead of inheriting R300 register semantics. Recovered editor writes do not establish hardware behavior.

A native interpreter fingerprint covers the MMIO and PLL script interpreters and every routine they call, about 700 bytes in total. The routines can be at any address. Radeation follows the calls between them and checks that each one leads to the expected routine, then hashes the code without call distances and variable addresses. The fingerprint contains no tables, fonts or display settings, so editing those keeps it valid. Any change to the interpreter code invalidates it. Script operands anywhere in the native code area, ROM offsets `0x1000` to `0xBFFF`, stay read-only.
