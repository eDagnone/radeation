# ATOMBIOS source code and display modes

ATOMBIOS is the BIOS of ATI and AMD cards since the X700 and X800. These commands work like the [ones for COMBIOS cards](combios.md#edit-the-source-and-compile-it): they write a whole image as source code, turn a changed source into an image again, add display modes, and compare two images in an emulator.

To only read the command tables, use the [decompiler](rabit.md#atombios-decompilation).

## Edit the source and compile it

```sh
python -m radeation_cli atombios source input.rom bios.txt
python -m radeation_cli atombios compile bios.txt output.rom
```

The source of an image that you did not change compiles to the same bytes, for 107 of the 108 images of the test set. `source` checks this itself, and refuses the last one, a damaged dump. In a changed source, the compiler updates the checksums and the [integrity data](#integrity-data-and-signatures).

The source consists of parts. Each has a kind, a name and usually an address:

```c
command EnableVGA_Render @ 0xd7a8 {
  u16 size = sizeof(EnableVGA_Render);
  u8 format = 0x02;
  u8 revision = 0x01;
  u8 workspace = 0x00;  // 0 registers
  u8 parameters = 0x04;
  set_port_ati(0x0);
  if (REG[0xfc].b0 != PS[0x00].b0) goto L_d7c6;
  REG[0xc0].b2 |= 0x1;
  REG[0xcc].b0 |= 0x1;
  goto L_d7d8;
L_d7c6:
  if (REG[0xfc].b1 != PS[0x00].b0) goto L_d7d8;
  REG[0xc0].b2 |= 0x2;
  REG[0xce].b0 |= 0x1;
L_d7d8:
  REG[0xc1].b2 |= 0x1;
  return;
}
```

| Kind | Contents |
| --- | --- |
| `code` | x86 code, as in the [COMBIOS source](combios.md#edit-the-source-and-compile-it) |
| `command` | A command table, with one statement for each instruction, or for a comparison and the jump after it |
| `table`, `data` | `u8`, `u16`, `u32`, `bytes`, `text`, `base64` and `fill` lines. The name of a line has no effect |
| `free` | Padding of at least 256 bytes, which the compiler can use |

What follows the BIOS in the file, such as the image for UEFI, is in the part `after_the_bios`. The compiler does not change it.

Names, addresses, labels and bytes in braces work like in the COMBIOS source. A part without `@` and an address is new.

### Command tables

| Statement | Meaning |
| --- | --- |
| `REG[0x1524].b3 = 0x92;` | Change one byte of a register. The number is the address divided by 4 |
| `PS[0x00]`, `WS[0x00]` | A parameter, and a register of the workspace. From 0x40, the workspace has special registers, such as the remainder of a division |
| `ID[0x08]` | Data at this offset of the current data block, read-only |
| `PLL[...]`, `MC[...]`, `FB[...]` | Clock registers, memory controller registers and a buffer in the screen memory |
| `.w0`, `.w1`, `.w2`, `.b0` to `.b3` | A part of the 32 bits. `.w1` is the middle one of the three words |
| `=`, `&=`, <code>\|=</code>, `^=`, `+=`, `-=`, `<<=`, `>>=` | Operations. `mul`, `div`, `shl`, `shr` and `clear` look like calls |
| `REG[1] = (REG[1] & 0xff) \| PS[0x00];` | A masked write, which is one instruction |
| `if (PS[0x00].b3 & 0x8) goto L_1234;` | A test and a jump. `compare`, `test` and `if (equal) goto` exist on their own too |
| `switch (PS[0x00].b0);` | Jumps to the matching `case 0x1: goto L_1234;`. It ends with `end_switch;` |
| `SetVoltage();` | Calls another command table. The compiler takes its number from `command_directory` |
| `set_data_block(FirmwareInfo);` | Selects a data table from `data_directory`. `set_data_block(this)` selects the command table itself |
| `delay_us(0xc8);`, `delay_ms(0x1);` | Wait up to 255 units |

Some rules:

- A table begins with its size, format, revision, workspace and parameters. `workspace` is the number of bytes that `WS` needs, and `parameters` is what `PS` needs. A table that calls another one passes its parameters after these bytes. The compiler reports a `WS` number that is too large.
- `sizeof(name)` follows the size of the table.
- Tables can contain data after `process_ds(...)`. They find it with `WS[0x42].w0 += &L_cc65-&SetMemoryClock;`, which is the distance from the start of the table. The compiler updates it.
- To add a table, write a new `command` part, and put its address into an unused line of `command_directory`: `u16 SMC_Init = &SMC_Init;`. Then others can call it.
- The compiler decodes each command table again and checks that every path through it ends.

### Parts that move

A changed part stays at its address if it fits. Otherwise the compiler moves it to free space and updates every `&name`, call and branch. It prints what moved, what it updated, and which plain numbers could be an address in the old place.

Tables and command tables that move also free their old place. If no gap is large enough, the compiler closes the small gaps between all tables, which gives about 100 to 170 bytes. It says how many tables moved, but does not list the numbers that could be their old addresses. `add-mode` prints what moved too.

`data` parts that follow each other move as one block, because the code can read past the end of one into the next. Such a block needs more free space than the part that you changed.

You have to change these yourself:

- Row counts, which are plain numbers in the code or in a table.
- Offsets inside data tables, such as in `PowerPlayInfo`, `VRAM_Info` and `VoltageObjectInfo`. They are plain numbers, except those in `Object_Header`. Add data at the end of these tables, not in the middle.
- Offsets into a data table that a command table or a driver reads with `ID[...]`.

### Integrity data and signatures

| Images | What the compiler does |
| --- | --- |
| 72 images, from the X1000 to the HD 6700 series | It updates the digest in `crc_block`. The line `integrity_key` has the key |
| 12 images, from the HD 6900 to the RX 500 series | The key is not known. The digest no longer matches, and the compiler says so |
| 24 images without a digest: X700 to X850, and since Vega | It updates the two checksums |

Cards since Vega have a [signed image](read-only-fields.md#navi-10-write-support). Nobody but AMD can sign a changed one, so expect such a card to refuse it.

## Add display modes

`add-mode` adds VBE modes, such as widescreen resolutions. DOS programs, boot loaders and old operating systems without a driver for the card can use them. Graphics drivers normally set modes on their own.

```sh
python -m radeation_cli atombios add-mode input.rom output.rom 1920x1080 1600x900@75
```

- The refresh rate is 60 Hz unless you give one.
- The width has to be a multiple of 8, so use 1360x768 for a 1366x768 monitor. The largest size is 2048x1536, because most of these BIOSes only clear 12 MB of the screen memory.
- Each resolution gets a mode for each color depth that the BIOS has: 8, 15, 16 and 32 bits per pixel, or without 15 on the HD 2000 and 3000 series and one HD 4850. `--depths 16,32` adds only some of them.
- The timings are the same as for [COMBIOS cards](combios.md#add-display-modes).
- A BIOS has numbers for up to six more resolutions.
- If the free space is too small, the image grows, up to 64 KB, and the command says so. The flash chip of the card has to be large enough. An image with a part for UEFI cannot grow.
- Most BIOSes of the X700 to X1950 use a smaller resolution on a digital monitor if a mode needs more than 135 MHz. The command raises this limit to the 165 MHz of single-link DVI if a new mode needs it. The old modes then also use the full resolution of such a monitor, instead of a smaller one.
- Modes above 165 MHz need dual-link DVI, DisplayPort or VGA. The command says that too. Some BIOSes refuse them on every digital monitor. The test then prints `SKIPPED`.
- The HD 2400 and HD 2600 only allow a mode that is wider than 1600 pixels if the monitor has it. The test uses a monitor with 1920x1440, so it rejects wider modes there.

BIOSes since the HD 7000 series already make VBE modes with the native resolution of the monitor, so the command refuses them.

The command [tests the new image in an emulator](#test-an-image-in-an-emulator), and writes it only if there is no problem. `--untested` skips the test.

### What it changes

You can do the same in the source. For 1920x1080 at 60 Hz with 32 bits per pixel on a Radeon HD 5870:

1. Add a timing at the end of `StandardVESA_Timing`. `mode` is any unused number.

   ```c
     u16 pixel_clock = 0x3a02;  // 148.5 MHz
     u16 h_active = 0x0780;
     u16 h_blank = 0x0118;
     u16 v_active = 0x0438;
     u16 v_blank = 0x002d;
     u16 h_sync_offset = 0x0058;
     u16 h_sync_width = 0x0030;
     u16 v_sync_offset = 0x0004;
     u16 v_sync_width = 0x0005;
     u16 h_image_size = 0x0000;
     u16 v_image_size = 0x0000;
     u8 h_border = 0x00;
     u8 v_border = 0x00;
     u16 flags = 0x0000;  // 2: negative horizontal sync, 4: negative vertical sync
     u8 mode = 0xf0;
     u8 refresh_rate = 0x3c;
   ```

   The X series and the HD 2400 and 2600 have rows with other fields.

2. Add a row at the end of `VESA_ToInternalModeLUT`:

   ```c
     u16 vbe_mode = 0x01f6;
     u8 depth = 0x0a;  // 32 bpp
     u8 timing_mode = 0xf0;
   ```

3. The code has the row counts of both tables. Search for `si = u16 ds:[si+0xa];`, which finds the timings, and change `cx = 0x26;` after it to `0x27`. After `si = u16 ds:[si+0x1e];`, which finds the modes, change `cx = 0x35;` to `0x36`. The X series has several places of both kinds.

## Test an image in an emulator

`test` runs the original and the changed image on a model of the card and compares them. It needs `pip install unicorn`, unless you use the launchers, and usually takes less than a minute. The [editor](qt-editor.md#test-in-emulator) has a button for it.

```sh
python -m radeation_cli atombios test original.rom changed.rom
```

It makes the [same checks as for COMBIOS cards](combios.md#test-an-image-in-an-emulator): image data, startup, all old VBE modes, four VGA modes, and the size, colors, timing and pixel clock of each new mode. The BIOS runs its own command tables, so their effects count too. The model connects a VGA monitor. For new modes, it also connects a digital monitor with this native resolution, on the cards where the BIOS accepts the simulated one. CrossFire master cards only have a digital monitor.

An edit that changes startup or an old mode on purpose is also reported as a problem, so read the list. One more `delay_us` is enough, because the BIOS writes a register each time it reads its clock.

Two kinds of images give wrong results:

- Navi 2 cards, such as the RX 6700 XT, copy the BIOS to the screen memory at startup. Every change then shows up as `Startup writes other register values`.
- Test versions and damaged dumps can fail without a change.

106 of the 108 images of the test set start in the emulator. The other two are damaged dumps with a wrong checksum. `add-mode` with 1920x1080 passes the test on 91 images. 13 images already have modes with the native resolution. Of the other four, two are the damaged ones, one is a test version that divides by zero in many modes, and one has no space.

The model only knows what the BIOS does to the registers. It has no display, memory chips, voltage regulators or fan, and it answers waits at once. It cannot tell if clocks, voltages and memory timings are stable, or if a monitor accepts a signal. It does not run command tables that only a driver calls, such as `SetVoltage` for a power state. **Nothing that was made with these commands has been tried on a real card.** Keep a way to restore the original BIOS, such as a second graphics card or a flash programmer.
