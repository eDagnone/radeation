# Mac compatibility

A Mac shows nothing before Mac OS X loads if the card's ROM has only a PC BIOS. **Tweaks → Mac compatibility** adds a driver for the Mac's own firmware after the PC BIOS, or removes one.

No card has been flashed with a ROM from this feature. Keep the original ROM and a way to flash it back without a picture.

| Cards | Macs | Driver |
| --- | --- | --- |
| Rage II to Rage Pro, Radeon 7000 to X1950 | PowerPC | Open Firmware driver from the ROM of a Mac edition card with the same GPU |
| HD 2000 to HD 6000 | Intel | EFI driver from the ROM of a Mac edition card with the same GPU, such as the HD 3870, HD 4870, HD 5770 or HD 5870 |
| HD 7950, HD 7970, R9 280, R9 280X | Intel | EFI driver of the HD 7950 Mac Edition |
| Cards with a UEFI driver, such as the RX 480, RX 580, RX Vega and RX 5700 XT | Mac Pro and iMac from 2009 to 2012 | [EnableGop](../radeation_cli/enablegop/README.md), included with Radeation |

Apple's drivers belong to Apple and AMD, so Radeation includes none. It sets the PCI ID of an added driver, but cannot check that the driver supports the GPU.

The PC BIOS and all drivers must fit in the first 128 KB. Many cards up to the X1950 have a 64 KB chip and need a larger one. HD 4000 to HD 6000 cards with GDDR5 also keep memory controller code there, which moves up if needed. An Apple driver replaces the UEFI driver for PCs if both do not fit. PCs then need legacy (CSM) boot.

In JSON projects, the `mac/driver` key in `diffs` is `EnableGop`, `none` or the packed driver of a Mac ROM.

Sources: [netkas.org guide](https://web.archive.org/web/20161005091830/http://netkas.org/forum/index.php?topic=692.0), [makerom.sh and fixrom.py](https://gist.github.com/b23prodtm/6c3815ad668e50082de590bcf8af8169), [vBiosInsert.sh](https://github.com/acidanthera/OpenCorePkg/tree/master/Staging/EnableGop), [mkrom.py](https://github.com/lyons88/rdn-fcode).
