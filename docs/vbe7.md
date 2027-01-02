# VBE7 BIOS edit compatibility

Radeation supports edits recovered from VBE7 0.0.7b. The voltage aliases below require PowerPlay 6.1 with 16-byte clock records and voltage object table 3.1.

## Field mapping

Use [`export --fields`](../README.md#edit-a-bios) to find the keys available for your ROM. Put the full key and new value in the project's `diffs` object. For example, `pp/clocks/0/EngineClock` sets the first record's core clock.

| VBE7 control | Field key | Stored unit |
| --- | --- | --- |
| Core and memory clocks | `pp/clocks/N/EngineClock`, `pp/clocks/N/MemoryClock` | 10 kHz (multiply MHz by 100) |
| Normal and boost voltage | `voltage/vddc_mv`, `voltage/vddc_boost_mv` | mV |
| OverDrive maximum clocks | `pp/extended_header/0/MaxEngineClock`, `pp/extended_header/0/MaxMemoryClock` | 10 kHz |
| Power control percentage | `pp/header/0/TDPODLimit` | percent |
| Maximum and near TDP | `pp/header/0/TDPLimit`, `pp/header/0/NearTDPLimit` | watts |
| Fan hysteresis | `pp/fan/0/THyst` | degrees Celsius |
| Fan temperatures | `pp/fan/0/TMin`, `pp/fan/0/TMed`, `pp/fan/0/THigh`, `pp/fan/0/TMax` | 0.01 degrees Celsius |
| Fan duty cycle | `pp/fan/0/PWMMin`, `pp/fan/0/PWMMed`, `pp/fan/0/PWMHigh` | 0.01 percent |
| Subsystem vendor and device | `board/subsystem_vendor`, `board/subsystem_device` | integer identifier |

An edited subsystem ID also goes to the boot straps, which hold a second copy that the chip loads at reset. VBE7 does not change this copy, so `vbe7` saves keep it. The copies then differ, and later edits change only the ROM header.

VBE7's manual maximum-TDP UI can also update NearTDPLimit. Set both values when translating that operation. The displayed calculated TDP box is not an independent BIOS field.

## Linked voltage and clock edits

The voltage aliases update the selected leakage object's maximum voltage and all its millivolt entries. For non-GPIO controllers they also update controller codes and matching GPIO lookup entries. They preserve the `0xff01` and `0xff02` references in clock records. If all clocks with the boost ID are zero, a normal-voltage change also updates the boost object. This decision uses the final clock edits in the same import.

Supported controller identifiers are 0, 7, 8, 10, 11, 12, and 13. GPIO-only objects preserve their encoded IDs. Other controllers retain their existing raw fields but do not expose semantic voltage fields. Controller codes use VBE7's clamping and rounding; the stored millivolt request itself is not clamped. VBE7's focus-loss display snapping is a frontend operation and is not applied.

Contradictory semantic and raw edits fail. Changing a controller or GPIO lookup key in the same import as a semantic voltage edit also fails. Edit the controller separately and export the resulting BIOS before choosing a semantic voltage.

Raising a clock raises a matching `0xff01` or `0xff02` core-voltage dependency to at least the largest clock using that alias. Lowering a clock does not lower its dependency. An explicitly contradictory dependency edit fails.

## Save modes

The default `lossless` mode preserves an unedited BIOS byte for byte. It preserves EFI image chaining and fractional MHz values. Linked voltage and clock updates occur only when their corresponding values change.

Use explicit compatibility mode to reproduce VBE7's save behavior:

```sh
./radeation-cli export input.rom edit.json
# Set the chosen keys in the "diffs" object in edit.json.
./radeation-cli import edit.json output.rom --save-mode vbe7
```

`vbe7` mode requires a complete ROM of at most 128 KiB, PowerPlay 6.1, 16-byte clock records, a default state, OverDrive limits, voltage dependencies, and voltage object table 3.1. It rounds the first four distinct clocks referenced by default state 1, plus changed clocks, down to whole MHz. It also rounds both OverDrive limits, synchronizes voltage lookup entries and dependencies, and recomputes the checksum over the legacy header length.

When VBE7 detects a following EFI image, this mode sets the legacy image's last-image indicator. The EFI bytes remain in the file but no longer appear in the advertised PCI image chain. Select `lossless` to preserve that chain.

## Verification evidence

Run `python -m unittest tests.test_vbe7 -v` to replay [VBE7 saves](../tests/data/vbe7/oracle.json), check dependency synchronization and reject conflicting edits and invalid table bounds. The tests use compressed ROMs in the repository and do not flash hardware.
