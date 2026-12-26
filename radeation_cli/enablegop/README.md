# EnableGop 1.1

`EnableGop-1.1.rom` is the EnableGop driver of [OpenCorePkg](https://github.com/acidanthera/OpenCorePkg) as a compressed PCI ROM image. Version 1.1 needs 12 KB. Version 1.4 needs 14 KB, which does not fit most RX 400 and RX 500 ROMs.

To rebuild it, take `Utilities/EnableGop/EnableGop.efi` from [OpenCore-0.9.0-RELEASE.zip](https://github.com/acidanthera/OpenCorePkg/releases/tag/0.9.0) and run `EfiRom` from [EDK II](https://github.com/tianocore/edk2/tree/master/BaseTools/Source/C/EfiRom):

```sh
EfiRom -o EnableGop-1.1.rom -ec EnableGop.efi -f 0x1002 -i 0xBBBB -l 0x30000 -p
```

| File | SHA-256 |
| --- | --- |
| `EnableGop.efi` | `b45080c7a2689033bfcf5d57f9717af5402b1dcdbfd594629ade7292f2722e0e` |
| `EnableGop-1.1.rom` | `c20a17eb82e120bb3fbffc93dc6786412f104d10a62e83fddd686851d015ec93` |
