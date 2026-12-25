# 3D Rage II, IIC, Pro and LT Pro

These BIOSes have no COMBIOS or ATOMBIOS tables. Radeation edits the constants that the power-on code writes to the chip. Edits have been checked by comparing ROMs and by emulating the BIOS code, not on real cards.

## Supported fields

| BIOS | Clocks | Memory timings |
| --- | --- | --- |
| Rage Pro (AGP and PCI) | Core and memory, extended memory range | All, plus tR2W, output drive and output delay |
| Rage LT Pro | Core and memory | As Rage Pro |
| Rage IIC | Core and memory. Some BIOSes run both from one clock and show only the memory clock as editable. The extended memory range depends on the BIOS | All except tCL |
| Rage II+DVD 113-40109, Rage II 109-37900 and 113-38500 | One shared clock, shown as the memory clock | All except tCL |
| Rage II ARS2D | Memory. The core runs at 3/4 of the memory clock | All except tCL |

tCL is read-only on Rage II and IIC because the location of the matching memory mode register setting is unknown. On Rage Pro, an edit changes both.

The original 3D Rage, Rage XL, 264VT and older mach64 cards are not supported. Their register layouts or clock code differ. Rage 128 is a different chip family and is not supported either.

## Clocks

The BIOS sets the clocks at power-on and again after some power and mode changes. It also keeps copies in its frequency table and in the display FIFO setup of VGA modes. An edit updates every copy. The PLL then rounds the clock to steps of about 0.5 MHz.

The standard memory PLL setup divides its output by 2, and its 8-bit feedback divider overflows just above 118 MHz. For higher memory clocks, set **Memory clock range** to **Extended** before raising the memory clock. In JSON, set `boot.mclk_divider` to `0` in the same `diffs` object as `boot.mclk`. This removes the divider and adds a 23-byte routine in the padding at the end of the ROM. It needs separate core and memory clocks and a 32 KB BIOS.

The extended range reproduces the "118MHzFix" BIOS in the [Rage Pro overclocking archive on Vogons](https://www.vogons.org/download/file.php?id=251407). Applying the same edits to the other BIOS in that archive gives an identical file.

The ARS2D BIOS runs the core at 1/4 and the memory at 1/3 of one PLL output. At power-on it sets 62 and 83 MHz. After a power-state change it passes the memory clock to a routine that expects the core clock, which raises them to 83 and 110 MHz. Editing the memory clock also corrects this, so the BIOS keeps the requested clocks.

## Memory timings

The timings are fields of the `MEM_CNTL` and `EXT_MEM_CNTL` registers. Most cycle counts are the stored value plus 1. The layout comes from ATI's *3D RAGE LT PRO Register Reference Guide* (RRG-G03300). [X.org's mach64 driver](https://gitlab.freedesktop.org/xorg/driver/xf86-video-mach64/-/blob/master/src/atiregs.h) marks the same fields as valid for Rage II and Pro.
