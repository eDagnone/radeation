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

Some registers are reached through an index and a data register. Decompilation names the selected register, so a data write appears as `pll[...]` or as `mc[...]` for a memory controller register.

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

## Voltage and power tables

`combios decompile` ends with a **Power** section. `--json` has the same data under `power`. For a ThinkPad with a FireGL T2 it contains:

```
Voltage: GPIOPAD bit 15 selects it, and 1 is the lower level. The BIOS does not store the voltages.
Voltage: asic_init_1 selects the higher level
PowerPlay state 0: core 105 MHz, memory 105 MHz, low voltage
PowerPlay state 1: core 270 MHz, memory 202.5 MHz, full voltage
```

| Table | Found in | Contents |
| --- | --- | --- |
| PowerPlay | Mobility images | Clocks, the voltage pin and its polarity, and PCIe lanes of each state |
| GPIO defaults | Mobility images | AND mask and OR value for each pin register, in JSON only |
| Memory clock | Mobility images | Clock ranges, each with PLL, MMIO, memory controller and RAM reset scripts |
| Overdrive | 9600 XT, 9800 XT, X600 | Clocks for each temperature range, and the thermal controller |
| Fan | 9800 XT | Register values for the LM63 fan controller, including its fan curve |

A COMBIOS image can only select a voltage with a pin. It does not store voltages in volts or name a regulator chip. No desktop image that was checked describes a voltage switch, and the output says so. It lists the general purpose pins that the initialization scripts leave driven, since a board can connect a regulator to one of them. The BIOS does not say what they do.

These fields are editable in **Registers → PowerPlay**, unless noted:

- `powerplay.<state>.sclk`, `.mclk`, `.low_voltage` and `.pcie_lanes`. Low voltage is read-only if the state names no pin. The BIOS code of some laptops changes stored states at startup.
- `overdrive.<state>.sclk`, `.mclk`, `.minimum_temperature` and `.maximum_temperature`. The temperature meaning comes from the stored values, not from driver source.
- `features.fan.*` on the 9800 XT, in **Other fields**. They work like the [X1800 fan curve](rabit.md).

The PowerPlay, thermal controller and pin polarity layouts follow Linux's `radeon_combios.c`. The memory clock layout comes from comparing its values with the registers that the initialization scripts of the same images write. None of these edits have been checked on a real card.

## Supported analysis

The decoder follows directory pointers and bounds every stream by the next known table or the PCI image end. It decodes ASIC initialization streams 1 through 4, PLL initialization, dynamic-clock stream 1, RAM reset streams and memory clock scripts. Missing streams are omitted. Truncation produces an explicit incomplete result.

The expression pass propagates known bits through full and masked writes. It discards facts when unknown effects or register-bank changes invalidate them. Parameter recovery requires a complete stream and one literal that determines the entire field. It excludes existing field overlaps and opaque scripts.

The native interpreters differ from their Linux reimplementations. The decoder preserves direct I/O operations and native PLL selector behavior. Delay operands remain PIT counts; they are not labeled microseconds. Uncertain specials remain opaque. The PLL interpreter's 999-command limit is enforced.

Named parameters and raw operands require a [recognized native interpreter](../radeation_cli/combios_profiles.json), including its helper routines. There are two: `R300`, in Radeon 9500, 9600, 9700 and 9800 images, and `RV370`, in X300, X550 and X600 images. Every such desktop image in the test set has one of them, as do the FireGL X1 and Z1. Images with other interpreters, such as Radeon 7200, 8500, 9000 and Mobility images, are decompiled too, but have no recovered parameters or operand rows. Their delays have no known unit.

Early MMIO interpreters use six bytes for a delay and later ones four. The decoder reads this size from the interpreter's code, because the header revision does not determine it. If it cannot find the code, the MMIO streams stay undecoded. Incomplete streams and streams with opaque special effects have no editable additions. The editor also checks the device class before exposing these fields.

## Limits and evidence

This is a COMBIOS initialization-script decompiler, not a general decompiler for the whole x86 option ROM. It does not reconstruct all BIOS routines, caller conditions, or cross-script final hardware state. The native RAM caller also executes setup and post-stream operations outside the returned stream.

In emulation, all 15 recognized images made every MMIO and PLL script register write as decoded, before and after changing every editable value. The older interpreters were checked the same way without edits, on 57 images with header revisions 4, 5, 7 and 8. Edits have not been checked on real cards.

Run `python -m unittest tests.test_combios -v` with the R9700 and X550 test ROMs to check operand edits, integrity updates and read-only restrictions. The tests do not flash hardware.

## Controls recovered from RadEdit

Decompilation JSON includes `controls`, with the same bounded offsets and values used by the importer for boot clocks, VGA fonts, four display-refresh selections, CRT output, and RadEdit PLL timing selections. Text output lists these controls with their ROM offsets. See [early ATI editing](rabit.md#radedit-controls-and-older-radeon-images) for values and coupling rules.

The decoder also discovers PLL streams referenced by the bounded native interpreter/call signatures used by RadEdit. Recovered editor writes do not establish hardware behavior.

A native interpreter fingerprint covers the MMIO and PLL script interpreters and every routine they call, about 700 bytes in total. The routines can be at any address. Radeation follows the calls between them and checks that each one leads to the expected routine, then hashes the code without call distances and variable addresses. The fingerprint contains no tables, fonts or display settings, so editing those keeps it valid. Any change to the interpreter code invalidates it. Script operands anywhere in the native code area, ROM offsets `0x1000` to `0xBFFF`, stay read-only.
