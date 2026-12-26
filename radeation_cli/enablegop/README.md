`EnableGop-1.1.rom` is `Utilities/EnableGop/EnableGop.efi` from [OpenCore 0.9.0](https://github.com/acidanthera/OpenCorePkg/releases/tag/0.9.0) as a compressed PCI ROM image. Later versions do not fit most RX 400 and RX 500 ROMs. To rebuild it, use `EfiRom` from [EDK II](https://github.com/tianocore/edk2/tree/master/BaseTools/Source/C/EfiRom):

```sh
EfiRom -o EnableGop-1.1.rom -ec EnableGop.efi -f 0x1002 -i 0xBBBB -l 0x30000 -p
```
