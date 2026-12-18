# VBE7 BIOS edit compatibility

`radeation` supports the BIOS edits recovered from VBE7 0.0.7b through the existing `atombios-bios-v2` JSON document. PowerPlay 6.1 with 16-byte clock records and voltage object table 3.1 provides the voltage aliases described here. Other BIOS backends retain their existing behavior.

## Field mapping

Edit only each field's `value`. PowerPlay paths below are relative to `powerplay.sections`; `records.N.fields.NAME.value` selects a value.

| VBE7 control | JSON location | Stored unit |
| --- | --- | --- |
| Core and memory clocks | `clocks.records.N.fields.EngineClock` and `MemoryClock` | 10 kHz; multiply MHz by 100 |
| Normal and boost voltage | `fields` entries `voltage/vddc_mv` and `voltage/vddc_boost_mv` | mV |
| OverDrive maximum clocks | `extended_header.records.0.fields.MaxEngineClock` and `MaxMemoryClock` | 10 kHz |
| Power control percentage | `header.records.0.fields.TDPODLimit` | percent |
| Maximum and near TDP | `header.records.0.fields.TDPLimit` and `NearTDPLimit` | watts |
| Fan hysteresis | `fan.records.0.fields.THyst` | degrees Celsius |
| Fan temperatures | `fan.records.0.fields.TMin`, `TMed`, `THigh`, `TMax` | 0.01 degrees Celsius |
| Fan duty cycle | `fan.records.0.fields.PWMMin`, `PWMMed`, `PWMHigh` | 0.01 percent |
| Subsystem vendor and device | `fields` entries `board/subsystem_vendor` and `board/subsystem_device` | integer identifier |

The VBE7 fan graph changes these same fan values. Its temperature points cannot cross their adjacent points; apply that clamp when translating a graph gesture to JSON. Its fourth point changes temperature only. A 16-byte `.fpr` profile contains the fan revision, hysteresis, three temperatures, three duty cycles, and maximum temperature in this order. The existing fan fields express these bytes without adding a second profile format to the CLI.

VBE7's manual maximum-TDP UI can also update NearTDPLimit. Set both values when translating that operation. The displayed calculated TDP box is not an independent BIOS field.

## Linked voltage and clock edits

The semantic voltage fields update the selected leakage object's maximum voltage, all its millivolt entries, its controller codes, and the corresponding GPIO lookup entries. They preserve the `0xff01` and `0xff02` references in clock records. If no nonzero boost clock remains, a normal-voltage change also updates the boost object. This decision uses the final clock edits in the same import.

Supported controller identifiers are 0, 7, 8, 10, 11, 12, and 13. GPIO-only objects preserve their encoded IDs. Other controllers retain their existing raw fields but do not expose semantic voltage fields. Controller codes use VBE7's clamping and rounding; the stored millivolt request itself is not clamped. VBE7's focus-loss display snapping is a frontend operation and is not applied.

Contradictory semantic and raw edits fail. Changing a controller or GPIO lookup key in the same import as a semantic voltage edit also fails. Edit the controller separately and export the resulting BIOS before choosing a semantic voltage. All field metadata remains validated. Older exports without semantic fields remain importable.

Raising a clock raises a matching `0xff01` or `0xff02` core-voltage dependency to at least the largest clock using that alias. Lowering a clock does not lower its dependency. An explicitly contradictory dependency edit fails.

## Save modes

The default `lossless` mode preserves an unedited BIOS byte for byte. It preserves EFI image chaining and fractional MHz values. Linked voltage and clock updates occur only when their corresponding values change.

Use explicit compatibility mode to reproduce VBE7's save behavior:

```sh
./radeation export input.rom edit.json
# Edit the relevant value entries in edit.json.
./radeation import edit.json output.rom --save-mode vbe7
```

`vbe7` mode requires a complete ROM of at most 128 KiB, PowerPlay 6.1, 16-byte clock records, a default state, OverDrive limits, voltage dependencies, and voltage object table 3.1. It rounds the first four distinct clocks referenced by default state 1, plus changed clocks, down to whole MHz. It also rounds both OverDrive limits, synchronizes voltage lookup entries and dependencies, and recomputes the checksum over the legacy header length.

When VBE7 detects a following EFI image, this mode sets the legacy image's last-image indicator. The EFI bytes remain in the file but no longer appear in the advertised PCI image chain. Select `lossless` to preserve that chain.

## Verification evidence

[The regression corpus](../tests/data/vbe7/oracle.json) records 95 original-executable output SHA-256 hashes with their input identities and recovered edit requests. Compressed input ROMs make the tests independent of the ignored reverse-engineering directory. The executable SHA-256 is `bc333fd626656a455bd2f41a32cd8ab5d3ed017bfee612e8a93875049928776b`.

Run `python -m unittest tests.test_vbe7 -v` to replay the saves, check lossless behavior and old documents, reject metadata conflicts, and drive export/import through the real CLI. These tests verify BIOS file transformations. They do not flash hardware.
