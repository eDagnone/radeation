# COMBIOS analysis and editing

The COMBIOS decompiler reads early Radeon BIOS images, from the Radeon 7200 to the X600. It turns the initialization scripts into register assignments, delays and waits, shows the order in which the BIOS runs them, decodes the data tables, and can list the x86 code as pseudocode. Every line keeps its ROM offset.

## Run the analysis

Run these commands from the repository root with your own COMBIOS image.

```sh
python -m radeation_cli combios disasm input.rom
python -m radeation_cli combios decompile input.rom
python -m radeation_cli combios decompile input.rom --json
python -m radeation_cli combios decompile input.rom --native
```

`--native` also lists the x86 code. It works with `disasm` too, which then shows the instructions instead of pseudocode.

Disassembly includes raw instruction bytes, operand addresses and separate MMIO, I/O and PLL spaces. JSON includes the source SHA-256 and matched native interpreter profile.

`decompile` prints these parts:

| Part | Contents |
| --- | --- |
| Startup | The scripts in the order in which the BIOS code runs them |
| Scripts | Register writes with register names, delays in microseconds, and waits |
| x86 code | With `--native`, one function for each routine |
| Tables | Every table that the header or the code points to |
| Panel library | On ThinkPads, the settings of each panel and the alternative scripts |
| Power | [Voltage and power tables](#voltage-and-power-tables) |
| Parameters | Values that the editor can change |
| Coverage | How many bytes of the file are code, scripts, tables and so on |

JSON has the same parts, the known bits of each register after each script, and the location of every region. For example, the R9700 PLL initialization contains:

```c
/* ROM 0x0521 */ pll[MCLK_MISC] = 0x00003000;
```

Some registers are reached through an index and a data register. Decompilation names the selected register, so a data write appears as `pll[...]` or as `mc[...]` for a memory controller register.

The `mc_dynamic_enable` parameter comes from bit 14 of the four-byte operand at ROM offset `0x0522`. Its field key is `combios.pll_init.001f.mc_dynamic_enable`. The corresponding X550 operand is at `0x0613`.

## Edit the source and compile it

`source` writes a whole image as source code, and `compile` turns the source back into an image.

```sh
python -m radeation_cli combios source input.rom bios.txt
python -m radeation_cli combios compile bios.txt output.rom
```

The source of an image that you did not change compiles to the same bytes, for all 108 images of the test set. `source` checks this itself, and refuses an image with code that would not. In a changed source, the compiler updates the checksum and the [RaBiT integrity data](rabit.md). It refuses this if the integrity data of the original image was already invalid, which is so for one image of the test set. The JSON project format does not contain changes made this way.

The source consists of parts. Each has a kind, a name and usually an address:

```c
code io_base @ 0x5a9d {
  pushf();
  dx = u16 cs:[&combios_header+0x1a];
  if (!dx) goto L_5aaa;
  sub_5aac();
L_5aaa:
  popf();
  return;
}
```

| Kind | Contents |
| --- | --- |
| `code` | One statement for each x86 instruction, or for a comparison and the branch after it |
| `script mmio`, `pll`, `ram`, `mmio_records`, `pll_records`, `mc_records` | Script commands, with the register names of `decompile` |
| `table`, `data` | `u8`, `u16`, `u24`, `u32`, `bytes`, `text` and `fill` lines. The name of a line has no effect |
| `free` | Padding of at least 256 bytes, which the compiler can use. It lies in the part of the image that the system loads, which ends at the smallest of the file size and the two sizes in `rom_header` and `pci_data` |

- `&name` is the address of a part or a label, and `&name+0x2` is two bytes after it. A plain number stays as it is.
- A number in the code becomes `&name` if the instructions after it use it as an address in the image, such as to read memory or to compare a pointer with the end of a table. Other numbers can look the same: `0xb108` is a routine in one BIOS and the number of a PCI function in all of them. This is a good guess, not a proof, because the code does not always show which segment it uses.
- In a script, `L_1234:` marks a byte that the code reads or changes, and `raw(e0);` is a byte that is not a command.
- Instructions without a sign of their own look like calls: `push(ax);` or `rep_movsb(ds);`. A routine call has no arguments, because routines use the registers.
- `goto near` asks for the long form of a branch that also has a short one.
- Bytes in braces after a statement, such as `if (bx >= 0x40) goto L_1619; {81fb4000}`, choose one of several encodings. Remove them if you change the statement.
- A part without `@` and an address is new. The compiler puts it into free space.

Parts keep their addresses. If a part no longer fits its place, the compiler moves it to free space, updates every `&name`, branch and call, and leaves a jump at the old place of a routine. It prints what moved and what it updated. It also lists plain numbers that could be an address in the old place. Most of them are something else, such as a register offset, but check them: the compiler cannot know.

Some data cannot move, and the compiler then says so. Examples are tables that the code finds by their distance from another table, and `ram_reset`, which drivers look for right behind `mem_config`. Keep the size of both.

You have to change these yourself:

- Sizes and row counts of tables in the code, which are plain numbers.
- Offsets such as `&crtc+0x2`, if you insert something before that place. Adding rows at the end is safer.

The compiler refuses script commands that the BIOS would read as something else, such as a register write with the value that marks a delay or the end of the script.

### Example: 1920x1080 on a Radeon 9700

[`add-mode`](#add-display-modes) does this for you. This example shows what it changes, and how to work with the source. The VBE modes of this BIOS (`R9700.R300.021024.rom`) end at 1280x1024. These changes add 1920x1080 at 60 Hz with 32 bits per pixel, as mode `0x1d6`:

1. Add `d6 01` before the `ff ff` at the end of `mode_list`.
2. Add a row before the `end` line of `vbe_modes`:

   ```c
     u16 vbe_mode = 0x01d6;
     u16 controls = 0xa037;
     u8 depth = 0x06;  // 32 bpp
     u8 crtc_mode = 0xeb;  // The row in crtc
     u8 last_row = 0x86;
     u8 columns = 0xf0;  // 1920 pixels
     u8 character_height = 0x08;
   ```

3. Add the timing at the end of `crtc`:

   ```c
     u8 mode = 0xeb;
     bytes zeros = 00;
     u8 refresh_mask = 0x80;
     bytes zeros = 00 00 00;
     u8 h_total = 0x12;  // 2200 pixels, with h_high_bits
     u8 h_active = 0xef;  // 1920 pixels
     u8 h_sync_start = 0xfa;
     u8 h_sync_width = 0x06;
     u16 v_total = 0x0464;
     u16 v_active = 0x0437;  // 1080 lines
     u16 v_sync_start = 0x043b;
     u8 v_sync_width = 0x05;
     u8 h_high_bits = 0x01;
     u16 pixel_clock = 0x3a02;  // 148.5 MHz
     bytes borders = 00 00 00 00 00 00 00 00 00 00;
   ```

4. Two routines search `crtc` and have its size as a number. Change `bx = 0x1c2;` and `dx = 0x1c2;` to `0x1d1`.

The three tables move to free space.

## Add display modes

`add-mode` adds VBE modes, such as widescreen resolutions. DOS programs, boot loaders and old operating systems without a driver for the card can use them. Graphics drivers normally set modes on their own.

```sh
python -m radeation_cli combios add-mode input.rom output.rom 1920x1080 1600x900@75
```

- The refresh rate is 60 Hz unless you give one.
- The width has to be a multiple of 8, so use 1360x768 for a 1366x768 monitor. The largest size is 2040x1536.
- Each resolution gets a mode for 8, 15, 16, 24 and 32 bits per pixel. `--depths 16,32` adds only some of them, which saves space.
- Common modes use the timings of the VESA and CEA standards, and others the CVT formula of VESA. The BIOS counts 8 pixels at a time, so 1280x720 runs at 60.07 Hz.
- A BIOS has numbers for three to five more resolutions.
- If the free space is too small, the image grows, usually by 4 KB or more, up to 64 KB. The command says so. The flash chip of the card has to be large enough.
- Modes above 165 MHz need a VGA monitor, because single-link DVI cannot transfer them. The command says that too.

The command [tests the new image in an emulator](#test-an-image-in-an-emulator), and writes it only if there is no problem. `--untested` skips the test. `add-mode` has its own checks for the tables that it moves, so it prints what moved, but not the numbers that `compile` would list.

## Test an image in an emulator

`test` runs the original and the changed image on a model of a Radeon and compares them. It needs `pip install unicorn`, unless you use the launchers, and takes from a few seconds to a few minutes. The [editor](qt-editor.md#test-in-emulator) has a button for it.

```sh
python -m radeation_cli combios test original.rom changed.rom
```

It checks that:

- The new image has a valid signature, checksum, PCI structure and integrity data, and the same device ID.
- Startup ends, writes the same register values and shows the same message.
- All old VBE modes and four VGA modes return the same result and mode information, and write the same register values and BIOS variables. To save time, only one of the old VBE modes is also set with clearing of the screen memory.
- Each new VBE mode is accepted and reported as the current mode. Its size, color depth, color format, line length and frame buffer address have to be right, and its refresh rate and sync pulses have to be possible. `add-mode` also compares them with the timing that you asked for. If the BIOS has a table for the timing of a digital panel, this is repeated with a simulated panel of the same size.

An edit that changes startup, a text or an old mode on purpose is also reported as a problem, so read the list. Even one more `delay` counts on older cards, because the BIOS writes to a counter register to measure it. Lines that begin with `SKIPPED` name what the test could not check, such as old modes that both images refuse on the simulated monitor.

The model has no display, memory chips or analog parts. It cannot tell if clocks and memory timings are stable, or if a monitor accepts a signal. It also shows only one VGA monitor, no TV and no laptop panel. **Nothing that was made with these commands has been tried on a real card.** Keep a way to restore the original BIOS, such as a second graphics card or a flash programmer.

All 108 images of the test set start in the emulator. 18 of them refuse three to five of their old modes there. `add-mode` with 1920x1080 passes the test on 106 of them. One of the others has invalid integrity data, and one has no space.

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

## Startup order

The output starts with a list like this one from the X550:

```c
void startup_scripts() {  /* The order in which the BIOS code runs scripts. */
  asic_init_1();  /* called at 0x083d */
  pll_init();  /* called at 0x0851 */
  asic_init_2();  /* called at 0x088e */
```

The order comes from following the x86 code from the entry point. `on some branches only` marks a script that the code can skip, and `in a loop` one that it can run again. The BIOS of some cards runs the RAM reset once for each memory size that it tries.

Scripts named `mmio_native_...` or `ram_native_...` have no directory entry. Only the code points to them. `mmio_header_56` is a script that only the header points to, for drivers.

Three images in the test set were read from memory after startup. Their code had already removed calls that run once, so scripts are missing from the list. A message says so. The editor and the CLI [warn about such images](#values-that-the-bios-replaces) too.

## Tables

The decompiler decodes every table that the header points to, such as connectors, monitor timings, PLL limits, TV and panel data. It also decodes tables that only the code points to: the VBE information blocks, TV encoder modes, GPIO lines for monitor detection, and the INT 10h state tables.

Small tables lie between the routines of the code, and only the code that reads them says what they are. The decompiler finds more than 50 kinds by their first bytes or by the code that uses them. Examples are the palettes, the save area pointers, lists of registers to save or clear, DPMS settings, monitors that need special handling, and the signal delays of the TV encoder in picoseconds. The code also keeps variables and a stack inside the image. The `stack` table of an image that was read from memory shows what was left on it.

Some tables have fields that no instruction reads. Examples are the TV picture scale and the line ratios of a panel, which have the layout of the `VERT_STRETCHING` register of the older Rage LCD chips. Their names come from their values, which match the formula in all images or nearly all. A few small tables have no reader at all, and their names are inferred the same way. This includes the block that Gigabyte adds to its images.

A field is called `unknown` if its meaning is not known, and `zeros` if it is not decoded and only holds zeros.

Most layouts of the tables in the header come from Linux's `radeon_combios.c`. The others come from the instructions that read the table.

## Panel library of ThinkPads

ThinkPad images continue after 64 KB with a panel library. The BIOS code uses it in two ways:

- It asks the system BIOS for the number of the panel, and copies the settings of that panel over its own LCD table.
- It picks one of up to 16 script sets. Strap pins of the chip, the system BIOS or both decide which one. It then copies the set over its own clocks and initialization scripts.

So the scripts at the start of these images are not always the ones that run. The decompiler shows each set with its core and memory clock, and lists only the scripts that differ from earlier ones. The editor does not change the library, but it [marks the values that a set replaces](#values-that-the-bios-replaces). One Mobility Radeon 9000 image keeps its two script sets in the first 64 KB instead.

## Values that the BIOS replaces

Some BIOSes replace their own values at startup, so an edit can have no effect. The editor shows a warning above the tabs for these images. The description of each such field says what replaces it. The CLI prints the warning when it exports or imports a project, and names the edited fields that it applies to.

| Fields | Images | Replaced |
| --- | --- | --- |
| `memory.timings.*` | FireGL T2 and X600 ThinkPads | If a script set matches the laptop |
| Clocks of `powerplay.1` | FireGL T2 and X600 ThinkPads | Always, with the clocks of the script set |
| `powerplay.0`, and `powerplay.2` on the X600 | All ThinkPads | If the system BIOS asks for it |
| `tv.standard` | 23 desktop images from the Radeon 8500 LE to the X550 | Always, with NTSC or PAL, as a pin of the board says |

The descriptions list the values in each script set. The fields stay editable, because the values in the main image apply if no set matches.

The editor and the CLI also warn about images that were read from memory after startup, including those of Rage 128 cards. There are two signs of this. The warning does not prevent saving.

- The BIOS replaces some calls with NOPs after it ran them once. An image that already has the NOPs lacks these calls, so a card may not start with it.
- The BIOS changes the marker in the TV table from `N` to `T` when it sets up the TV output. It skips the setup if the marker is already `T`, so TV-out may not work. This code also selects the TV standard on some cards, so an edit of `tv.standard` can work in such an image.

## Supported analysis

The decoder follows directory pointers and bounds every stream by the next known table or the PCI image end. Missing streams are omitted. Truncation produces an explicit incomplete result.

The expression pass propagates known bits through full and masked writes. It discards facts when unknown effects or register-bank changes invalidate them. Parameter recovery requires a complete stream and one literal that determines the entire field. It excludes existing field overlaps and opaque scripts.

The meaning of delays and special commands comes from the interpreter code of each image. `pit_delay` counts ticks of the PC timer, and `clock_delay` counts ticks of a test clock on the card. The times in the comments assume 27 MHz for the test clock, which makes both kinds of delay agree. The PLL interpreter's 999-command limit is enforced.

Named parameters and raw operands require a [recognized native interpreter](../radeation_cli/combios/profiles.json), including its helper routines. There are two: `R300`, in Radeon 9500, 9600, 9700 and 9800 images, and `RV370`, in X300, X550 and X600 images. Every such desktop image in the test set has one of them, as do the FireGL X1 and Z1. Images with other interpreters, such as Radeon 7200, 8500, 9000 and Mobility images, are decompiled too, but have no recovered parameters or operand rows.

Early MMIO interpreters use six bytes for a delay and later ones four. The decoder reads this size from the interpreter's code, because the header revision does not determine it. If it cannot find the code, the MMIO streams stay undecoded. Incomplete streams and streams with opaque special effects have no editable additions. The editor also checks the device class before exposing these fields.

## Limits and evidence

The test set has 108 COMBIOS images. In all of them, every script decodes completely and every script command has a known effect. Averaged over the images, the bytes of a file are:

| Kind | Share |
| --- | --- |
| x86 code that the decompiler follows | 56.5% |
| x86 code that nothing in the image calls | 2.3% |
| Tables, palettes, timings and variables | 19.9% |
| Fonts | 11.9% |
| Padding and text | 6.6% |
| Scripts | 2.8% |

What is left is 72 bytes in all 108 images together, at most 10 in one file. The decoded tables have another 1,834 bytes in `unknown` fields. The largest groups are three bytes at the end of `hw_config`, two at the start of `pll_info`, and one in each row of the panel color depths. No instruction was found that reads them, neither in the code nor in emulated startup and INT 10h calls, which covered only part of the code.

- The pseudocode translates instructions one by one. It has register, routine and BIOS data names where they are known, but no variables or loops. Most routines are named after their address.
- Code that nothing in the image calls is counted, but not listed.
- Seven registers that scripts or code use have no public name. They appear as numbers.
- The startup order ignores the values that conditions depend on.
- One Radeon VE image has a script call outside startup whose address the caller calculates. That script is not listed.

In emulation, all 15 recognized images made every MMIO and PLL script register write as decoded, before and after changing every editable value. The older interpreters were checked the same way without edits, on 57 images with header revisions 4, 5, 7 and 8. In emulated startup, 12 images ran the scripts in the listed order, some only until the emulator's instruction limit. Three of them repeated the RAM reset, which the list marks as a loop. Emulating the copy of each of the 114 script sets on ThinkPads gave the same bytes as the decompiler. Edits have not been checked on real cards.

Run `python -m tests test_combios test_combios_code test_combios_source test_combios_modes` with the test ROMs to check edits, decompilation and compilation. The tests do not flash hardware.

## Controls recovered from RadEdit

Decompilation JSON includes `controls`, with the same bounded offsets and values used by the importer for boot clocks, VGA fonts, four display-refresh selections, CRT output, and RadEdit PLL timing selections. Text output lists these controls with their ROM offsets. See [early ATI editing](rabit.md#radedit-controls-and-older-radeon-images) for values and coupling rules.

The decoder also discovers PLL streams referenced by the bounded native interpreter/call signatures used by RadEdit. Recovered editor writes do not establish hardware behavior.

A native interpreter fingerprint covers the MMIO and PLL script interpreters and every routine they call, about 700 bytes in total. The routines can be at any address. Radeation follows the calls between them and checks that each one leads to the expected routine, then hashes the code without call distances and variable addresses. The fingerprint contains no tables, fonts or display settings, so editing those keeps it valid. Any change to the interpreter code invalidates it. Script operands anywhere in the native code area, ROM offsets `0x1000` to `0xBFFF`, stay read-only.
