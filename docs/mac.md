# Mac compatibility

A Mac shows nothing before Mac OS X loads if the card's ROM has only a PC BIOS. **Tweaks → Mac compatibility** adds a driver for the Mac's own firmware, or removes one. The PC BIOS stays, so the card still works in a PC.

No card has been flashed with a ROM from this feature. Keep the original ROM and a way to flash it back without a picture.

## Choose a driver

| Cards | Macs | Driver |
| --- | --- | --- |
| Rage II to Rage Pro, Radeon 7000 to X1950 | PowerPC | Open Firmware driver from the ROM of a Mac edition card with the same GPU |
| HD 2000 to HD 6000 | Intel | EFI driver from the ROM of a Mac edition card with the same GPU, such as the HD 3870, HD 4870, HD 5770 or HD 5870 |
| HD 7950, HD 7970, R9 280, R9 280X | Intel | EFI driver of the HD 7950 Mac Edition |
| Cards with a UEFI driver for PCs, such as the RX 480, RX 580, RX Vega and RX 5700 XT | Mac Pro and iMac from 2009 to 2012 | EnableGop, included with Radeation |
| RX 6000 and newer | | None known |

Apple's drivers belong to Apple and AMD, so Radeation includes none. **Add from Mac ROM…** reads them from a dump of a Mac edition card or from an EFI or Open Firmware ROM image. The driver must support the card's GPU. Radeation sets its PCI ID but cannot check the rest.

[EnableGop](../radeation_cli/enablegop/README.md) shows the Mac startup screen through the UEFI driver that the ROM already has. It needs 12 KB. In the test ROMs it fits the RX 480, RX 580, RX Vega 64 and RX 5700 XT, but not the HD 7000 to R9 300 cards.

The first three tweaks on the page are described in the [editor guide](qt-editor.md#automatic-edit-adjustments).

## Space

A card shows only the first 128 KB of its ROM to the computer. The PC BIOS and all drivers must fit there.

- Many cards up to the X1950 have a 64 KB ROM chip. The page says when the exported ROM needs a 128 KB chip.
- HD 4000 to HD 6000 cards with GDDR5 keep memory controller code near the end of the 128 KB. If the driver needs the room, the code moves up and the BIOS pointer to it changes. A dump without this code is rejected. Save the whole 128 KB of such a card.
- If an Apple driver does not fit beside the UEFI driver for PCs, it replaces it after a confirmation. PCs then need legacy (CSM) boot to use the card at startup.

Other data in the way is never overwritten. The driver is then rejected.

## What changes in the ROM

1. The driver goes right after the PC BIOS, before any UEFI driver, with the PCI ID of the card.
2. Only the last image has the last-image flag.
3. The PC BIOS gets a new checksum if its header changed. Cards up to the X1950 also get a new integrity table.

Removing a driver reverses this. It does not bring back a UEFI driver that was replaced, or move memory controller code back.

## JSON projects

The `mac/driver` key in `diffs` is `EnableGop`, `none` or the packed driver of a Mac ROM. You can write the first two by hand:

```json
"diffs": {"mac/driver": "EnableGop"}
```

## Sources

- [Make your own Radeon HD 5770/5870/6870/6850 Mac ROM](https://web.archive.org/web/20161005091830/http://netkas.org/forum/index.php?topic=692.0), the guide to combining a PC BIOS with an EFI driver, including the memory controller code
- [makerom.sh and fixrom.py](https://gist.github.com/b23prodtm/6c3815ad668e50082de590bcf8af8169) for HD 7000 cards
- [vBiosInsert.sh](https://github.com/acidanthera/OpenCorePkg/tree/master/Staging/EnableGop) for EnableGop. For the RX 480, RX Vega 64 and RX 5700 XT test ROMs, Radeation writes the same bytes. For the RX 580 it also keeps the data at `0x1ff00` in place.
- [mkrom.py](https://github.com/lyons88/rdn-fcode) for Open Firmware drivers
