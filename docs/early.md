# ATI cards from before the Rage

Radeation reads the BIOSes of ATI cards from the EGA Wonder of 1987 to the mach64 GX. This includes ISA, EISA, VLB, MCA and PCI versions. ATI's signature and the family in the header identify a BIOS, so a card with an unknown PCI ID or chip opens too. Edits have been checked by comparing ROMs and by emulating the BIOS code, not on real cards. The 264CT shares its code with the Rage and is part of [Rage support](rage.md).

## Supported fields

| Card | Clocks | Memory timings |
| --- | --- | --- |
| mach64 GX and CX | Memory and drawing engine, 14 pixel clock sources | tRC, read latch, serial port latch, latch pulse |
| Mach32 | None | tRC, tCP, read delay and latches for each memory type. Some BIOSes replace part of them later, so those are read-only |
| Mach8 (Graphics Ultra), VGA Wonder, EGA Wonder 800+ | None | None |
| EGA Wonder, EGA Wonder 800, EGA Wonder 480, VIP | None | None |
| 8514/Ultra | None | None |

All of them except the 8514/Ultra also have:

- **CRT modes**: total, sync start, sync width, sync polarity and pixel clock selection of the VGA modes and ATI's extended modes.
- **Fonts**, 8x8 and 8x16. The EGA Wonder, 800, 480 and VIP have 8x8 and 8x14.

Only the mach64 has a programmable memory clock. On older cards, an oscillator or a fixed output of the clock chip drives the memory, and the BIOS cannot change it. **Registers** shows the 40 or 45 MHz that a VGA Wonder or Mach8 BIOS lists for its board.

The 8514/Ultra has no VGA part and keeps its display settings in an EEPROM. Radeation shows its BIOS, but it has nothing to edit.

No BIOS of a mach64 CX was available. Radeation opens one like a mach64 GX and shows only the settings whose code it recognizes. The same applies to BIOS versions of the EGA Wonder family other than EGA Wonder 3.06 and 4.03, EGA Wonder 800 1.03, EGA Wonder 480 4.01 and VIP 1.03.

The cards before the EGA Wonder, such as the Graphics Solution and the Small Wonder, have no BIOS. Their only ROM holds the characters, and the BIOS of the PC sets their modes.

The accelerator modes that Windows drivers of the Mach8, Mach32 and mach64 GX use are not supported. ATI's INSTALL program stores the settings for them in an EEPROM on the card.

## Clocks of the mach64 GX

The BIOS loads 16 frequencies into the clock chip at power-on. One of them drives the memory and the drawing engine. Some BIOSes have one memory clock for VRAM and one for DRAM, and select the one for the memory on the board. The clock chip rounds each clock to steps of 0.16 MHz. The BIOS limits them to 10 to 159.38 MHz, which is far above what the memory of these cards can reach.

The other 14 are the sources for the pixel clocks of VGA modes. Editing a source changes every mode that uses it.

## CRT modes

The older cards cannot generate any frequency. Each mode selects one of the clocks on the board, divided by 1 to 4. The mode editor lists the possible pixel clocks. Choose one, then set the totals for the refresh rate. In JSON, the selection is `display.modes.<number>.clock_select`, with the value `4 × source + divider - 1`. `inspect` lists the frequencies of the sources in units of 10 kHz.

- Horizontal values must be divisible by the width of a character clock. This is 8 or 9 pixels, or 16 in 1024x768 with 16 colors.
- The horizontal frequency must stay at or above 30 kHz.
- The frequencies come from ATI's clock chip 18811-1 or, on the first VGA Wonder, from its crystals. Cards with the 18811-0 have a few other frequencies for some sources, so the shown rate can be wrong there.
- The BIOS has more tables for digital EGA, CGA and monochrome monitors. These are not shown.

A BIOS has a record for each mode, monitor type and text size, so the same resolution appears several times. **Mode** shows the number of the standard VGA modes and a dash for ATI's extended modes.

## Modes of the EGA Wonder

These cards drive CGA, EGA, multisync and monochrome monitors, and the VIP also VGA monitors. The BIOS has records for each of them, and the switches on the card select the monitor. The mode list shows all records, with horizontal frequencies of 15.7, 18.4, 21.9 and 25 to 33 kHz.

> **Warning:** A monitor with a fixed frequency can be damaged by another horizontal frequency. Keep the line rate of a mode unless the monitor is a multisync one. The editor only requires 15 kHz.

- The cards have crystals of 14.318, 48.771 and 54 MHz (EGA Wonder) or 14.318, 16.257, 25.175, 32.514 and 56.644 MHz (800, 480 and VIP). The BIOS divides some of them by 2 or 3. The frequencies were read from photos of the cards. Boards with other crystals have other clocks than shown.
- The vertical total is at most 513 lines, or 1026 in interlaced and double-scanned modes.
- The horizontal sync pulse must start within the line, but can end up to 7 characters after the start of the next one, as in ATI's own modes.
- Modes that show 350 lines on a CGA monitor are interlaced.

## BIOSes on two chips

Many 16-bit ISA cards have one chip with the even bytes and one with the odd bytes of the BIOS. Keep both files in one folder and open either one. **Export ROM as…** then writes two files, whose names end in `-even` and `-odd`. A JSON project holds the joined BIOS. To convert files on the command line:

```sh
./radeation-cli join even.bin odd.bin bios.bin
./radeation-cli split bios.bin even.bin odd.bin
```

Some cards use chips that are larger than the BIOS, with the BIOS in the upper part. Radeation finds it there and keeps the rest of the file. The listed ROM offsets count from the start of the BIOS.

## Incomplete dumps

Some VGA Wonder and Mach32 cards have a 64 KB BIOS and show parts of it in a 4 KB window. A copy of the memory from C000 to C7FF, as DOS tools make it, lacks the other parts. Radeation opens such files read-only. Read the ROM chips instead.

## Sources

- *mach64 BIOS Kit* (BIO-C012XX1-05) and *mach64 Register Reference Guide* (RRG-S00700-05): mode records, clocks and memory registers of the mach64 GX.
- *Programmer's Guide to the mach32 Registers* (REG688000-15): memory registers of the Mach32.
- [XFree86's guide for ATI adapters](https://www.x.org/pub/X11R6.8.0/doc/ati5.html): frequencies of ATI's clock chips.
- VGADOC's `ATI.TXT`: BIOS header of the VGA Wonder and Mach32.
- ATI's manual of the EGA Wonder: monitors and interlaced modes.
- The BIOSes themselves: clock selection, memory types and checksums.

[Bitsavers](https://bitsavers.org/components/ati/) hosts the ATI guides.
