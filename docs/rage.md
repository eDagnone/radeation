# 3D Rage, Rage II, Pro, XL and Rage 128

These BIOSes predate the COMBIOS tables of Radeon cards. Radeation edits their display tables and the constants that the power-on code writes to the chip. Edits have been checked by comparing ROMs and by emulating the BIOS code, not on real cards.

## Supported fields

| BIOS | Clocks | Memory timings |
| --- | --- | --- |
| Rage 128, Rage 128 Pro and Rage Fury MAXX | Core and memory | tCL, tRP, tRCD, tRAS, tRRD, tR2W, tWR, tR2R, tREFI |
| Rage XL | Memory. The core runs at 4/3 of the memory clock | All except tCL |
| Rage Pro (AGP and PCI) | Core and memory, extended memory range | All, plus tR2W, output drive and output delay |
| Rage LT Pro | Core and memory | As Rage Pro |
| Rage IIC | Core and memory. Some BIOSes run both from one clock and show only the memory clock as editable. The extended memory range depends on the BIOS | All except tCL |
| Rage II+DVD 113-40109, Rage II 109-37900 and 113-38500 | One shared clock, shown as the memory clock | All except tCL |
| Rage II ARS2D | Memory. The core runs at 3/4 of the memory clock | All except tCL |
| Original 3D Rage, 264VT | One shared clock, shown as the memory clock | tRP, tRCD, tRAS, tRFC, tREFI |
| 264CT | Read-only | None |

tCL is read-only on Rage II, IIC and XL because the location of the matching memory mode register setting is unknown. On Rage Pro and Rage 128, an edit changes both.

All of them also have:

- **CRT modes**: total, sync start, sync width, sync polarity and pixel clock of each resolution and refresh rate.
- **Refresh defaults** for 640x480 to 1280x1024, except on some 264CT BIOSes.
- **VGA fonts**, 8x8 and 8x16.
- **Subsystem IDs**, except on Rage II 109-37900 and 113-38500 and older chips, whose header has none. Some BIOSes write these to the card if the board does not set its own.

Older mach64 cards without a PCI BIOS image, such as VLB cards, are not supported. Of the Rage 128 BIOSes in the test set, only the Rage 128 Pro GL has TV output settings. No mach64 BIOS in the set has TV settings that its code uses.

## Display timings

The BIOS uses these modes until an operating system driver takes over, for example in MS-DOS games that use VESA modes. **Display Timings** in the editor shows the refresh defaults and the mode table. A refresh default selects the mode with that rate, so its row shows the timing from the mode table. Double-click a mode to edit it. **Calculate clock** sets the pixel clock that gives the listed refresh rate with the new totals.

In JSON, the fields are `display.refresh.1024x768` and `display.modes.<number>.<name>`. Horizontal values are in pixels and must be divisible by 8. The pixel clock is in 10 kHz units. The active size and the scan type are read-only because the mode number defines them.

The pixel clock limit is the one in the BIOS (235 MHz on Rage Pro and XL), or 250 MHz on Rage 128. The lowest pixel clock on Rage 128 is 10.42 MHz. The low-resolution modes `0xE2`, `0xE3` and `0xE5` are double-scanned and list the scanned lines.

The 400x600 mode `0xE5`, which displays 400x300, is read-only. The BIOS ignores its record and uses the selected 800x600 mode with half the horizontal values and pixel clock. Keep the horizontal sync start of the 800x600 modes at 816 or above, or this mode can get a wrong sync position.

Emulation shows a few differences between the table and the registers:

- The BIOS adds 16 pixels to the horizontal sync start.
- Interlaced modes always get an odd number of total lines.
- The LT Pro BIOS always selects positive horizontal sync.

## Clocks

The BIOS sets the clocks at power-on and again after some power and mode changes. It also keeps copies in its frequency table and in the display FIFO setup of VGA modes. An edit updates every copy. The PLL then rounds the clock to steps of about 0.5 MHz, or up to 2 MHz on Rage 128.

The standard memory PLL setup of the Rage Pro and IIC divides its output by 2, and its 8-bit feedback divider overflows just above 118 MHz. For higher memory clocks, use the [Memory PLL page](#memory-pll-page). In JSON, set `boot.mclk_divider` to `0` in the same `diffs` object as `boot.mclk`. This removes the divider and adds a 23-byte routine in the padding at the end of the ROM. It needs separate core and memory clocks and a 32 KB BIOS.

The extended range reproduces the "118MHzFix" BIOS in the [Rage Pro overclocking archive on Vogons](https://www.vogons.org/download/file.php?id=251407). Applying the same edits to the other BIOS in that archive gives an identical file.

The ARS2D BIOS runs the core at 1/4 and the memory at 1/3 of one PLL output. At power-on it sets 62 and 83 MHz. After a power-state change it passes the memory clock to a routine that expects the core clock, which raises them to 83 and 110 MHz. Editing the memory clock also corrects this, so the BIOS keeps the requested clocks.

The Rage XL BIOS lists a core clock of 80 MHz but sets 84 MHz, which is 4/3 of its 63 MHz memory clock. A memory clock edit updates the listed core clock to that ratio.

### Memory PLL page

**Overclocking → Memory PLL** appears if the output divider limits the memory clock and Radeation can change it. This covers the supported Rage Pro BIOSes and the Rage IIC BIOSes with separate core and memory clocks. LT Pro and single-clock BIOSes keep their limit of about 118 MHz. Entering a higher memory clock in **Overclocking → Values** opens the page with that clock filled in.

Set the memory clock in MHz, as a change from the source BIOS in percent, or through the feedback divider. The other inputs follow. **Automatic** uses an output divider of 2 up to its limit and 1 above it. The table compares the current settings with the new ones, including the clock after rounding. **Apply** changes the clock and the divider in one undo step.

`Memory clock = 2 × reference clock × feedback divider ÷ reference divider ÷ output divider`

The page warns below a feedback divider of 128, the lowest value that ATI's *RAGE PRO and Derivatives Programmer's Guide* suggests. The reference divider is read-only. The pixel clocks share it, and changing it would not raise the limit because the BIOS also caps the PLL at 235 MHz.

## Memory timings

The timings are fields of the memory control registers. Most cycle counts are the stored value plus 1. On Rage 128, tRRD, tR2W, tWR and tR2R are plain cycle counts. After raising the memory clock, also select the matching tREFI range.

The Rage XL layout comes only from X.org's driver, so its tWR and tREFI encodings are unconfirmed.

## Dumps of a running card

The Rage 128 BIOS replaces some of its own setup calls with empty instructions after their first use. The three "zerostate" Rage 128 files in the test set are in that state, so they appear to be copies from memory rather than from the ROM chip. In the Xpert 128 file, nothing calls the memory setup at power-on. Radeation can edit such files, but do not flash them. Use a dump of the ROM chip instead.

## Sources

- *RAGE PRO and Derivatives Programmer's Guide* (PRG-215R3): BIOS header, frequency table and mode table.
- *3D RAGE LT PRO Register Reference Guide* (RRG-G03300): Rage II, IIC, Pro and LT Pro timings.
- *mach64 Register Reference Guide, ATI-264VT and 3D RAGE* (RRG-G02700): 3D Rage and 264VT timings.
- *RAGE 128 VR/GL Register Reference Manual*: Rage 128 timings.
- [X.org's mach64 driver](https://gitlab.freedesktop.org/xorg/driver/xf86-video-mach64/-/blob/master/src/atiregs.h): Rage XL timings, and which fields exist on each chip.

[Bitsavers](https://bitsavers.org/components/ati/) hosts the ATI guides.
