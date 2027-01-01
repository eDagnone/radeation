# Read-only field audit

The CLI and Qt editor use the same field permissions. The [inventory tool](../tools/audit_readonly.py) lists locked fields, their locations and reasons for the restrictions. It also reports unsupported images. It does not certify firmware authentication or hardware operation.

## Changes

| Family | Editable values | Preserved constraint |
| --- | --- | --- |
| Early ATOM, FirmwareInfo 1.3 | Stored maximum engine and memory clocks | Fixed u32 storage; the separate default-state-derived 3D clock stays locked |
| Early PowerPlay 2.1 | Minimum temperature, nonzero maximum temperature, recognized PCIe lane count | Maximum temperature cannot become zero, which deactivates a state; lane counts remain 1, 2, 4, 8, or 16 |
| Legacy ATOM | Bus Type and Memory Type identification text, Changelist, Build number, Config file | These are descriptive strings, not hardware configuration. Keep capacity and terminators; stop optional text at the chain terminator |
| Legacy ATOM display tables | ACPI enumeration in validated device-tag records | Require the actual kind-4 record, correct count/size, and aligned u32 member. Object IDs and device tags stay locked |
| GCN | All existing bounded identification strings | Space-pad in place without relocating following strings |

## Why other values stay locked

| Fields | Purpose and decision |
| --- | --- |
| Checksums, runtime totals, derived voltage and default-state clock | Generated values. Edit the source controls; a raw write would be overwritten or contradict them |
| Raw register words and whole multimedia arrays with named controls | Overlapping views. Use the named bitfields and controls to preserve reserved bits and signatures |
| Sizes, counts, offsets, revisions, terminators | Define parsing boundaries and storage layout. Use an implemented structural operation where available |
| Display object IDs, tags and graph references | Join records in a display graph. A local scalar replacement can leave dangling or inconsistent references |
| Voltage rail, controller and lookup discriminators | Select the interpretation and consumers of a voltage object. No coordinated object rewrite is implemented |
| Memory type, geometry caches and timing selectors | Select physical configuration and timing interpretation. Changing descriptive text is supported; it does not reconfigure memory |
| Command opcodes, register selectors, structural masks and protected native-code bytes | Determine execution and operand ownership. Their locks preserve the recognized program and coupled controls |
| Identified MOVE literals without established hardware meaning | The operand location is known, but its effect is not. Delay literals and verified named controls remain editable |
| Reserved storage, conjectural MR7 locations, unknown register/access layouts | No reliable independent setting is established. Preserve the original bytes |
| Missing tables, damaged-ROM command fields, native runtime rows outside the image | No valid writable ROM location exists under the selected parser |
| Hardware Clock Limitation “Voltage” rows | The voltage location has not been verified for these revisions |
| Modern firmware data, policy and memory tables | The importer has no authenticated write or redundant-slot update. The fields listed [below](#signed-cards-write-support) are the only exception |

Many retained restrictions reflect missing editing support rather than immutable hardware. Removing them requires evidence for the writer and its coupled fields. A correctly encoded number alone does not establish a valid firmware update.

## Modern generations and MorePowerTool

The [MPT manifest](../tools/gcn_oracle/mpt_field_manifest.json) records selected MorePowerTool reads and writes. The [coverage checker](../tools/gcn_oracle/check_mpt_field_coverage.py) compares them with Navi10, Vega20, Navi22 and shared Navi24 layouts. Field mappings do not establish signature authenticity or how to update a flash container.

### Signed cards: write support

[modern_edit.py](../radeation_cli/modern_edit.py) allows the following edits on PCI device `1002:731f` (RX 5700 series), and only the voltages on `1002:73df` (RX 6700 XT) and `1002:687f` (Vega 64), when the ROM contains one detected instance at offset zero.

| Area | Writable | Evidence for the field |
| --- | --- | --- |
| GDDR6 straps | Named timings, `RLEHF`, `WREHF`, `PwrDownDly` and `ReceiverWait` | Red BIOS Editor 1.0.9 setters |
| Power and current | Socket power (AC and DC), GFX and SoC TDC | MorePowerTool writes |
| Clocks | GFX, SoC and memory frequency entries in use, DC-mode and power-saving limits | MorePowerTool writes |
| Fan | Start and stop temperature, minimum PWM, RPM limits, targets, zero-RPM switch | MorePowerTool writes |
| Overdrive limits | Clock, power and fan-speed limits, voltages of the curve | MorePowerTool writes |
| Voltages | Lowest and highest GFX and SoC voltage, the four VDDCI and MVDD memory voltages. On Vega 64, the core, memory and VDDCI voltage tables | MorePowerTool writes on Navi 10 and Navi 22. On Vega 64, the [Linux structures](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/pm/powerplay/hwmgr/vega10_pptable.h) |

Feature masks, overdrive capabilities, guard-band coefficients and thermal limits stay locked, although MorePowerTool writes some of them. On Navi cards, PowerPlay edits also require a single decoded policy with an `smc_pptable` section and `pplib_pptable_id` set to zero. A nonzero ID selects the driver's table. Edits must preserve ascending frequency tables and ordered pairs such as fan stop and start temperatures. Minimum PWM cannot exceed 100 and the zero-RPM switch accepts 0 or 1. Voltages on Navi cards are stored in 0.25 mV, so `4800` means 1200 mV. They cannot be zero or exceed 1550 mV.

A save changes the edited bits and the checksum byte at `0x21`. The CRC block addressed by the ROM header is not updated because its algorithm was not identified.

**The image is signed.** The PSP directory entry for the signed VBIOS spans every writable field. Its RSA-2048 signature chains to AMD's root key, so Radeation cannot regenerate it. Hashing the entry does not reproduce the signed digest, so the exact coverage is unknown. Saving a ROM does not establish that a card will accept it. Radeation does not flash hardware. On Linux, the PowerPlay edits also work [without a flash](voltages.md#signed-cards).

Users in a [Hive OS thread](https://hiveon.com/forum/t/instructions-to-bios-mod-rx-5700-xt-on-hive-os/23707) report RX 5700 XT cards running with edited memory timings. No equivalent report was found for edited PowerPlay values. This project has not flashed a card.

## Reproduce

Run these checks from the repository root with the [test ROMs](../README.md#tests) in `bios/`. The inventory tool also accepts `--bios-dir` to select another directory.

```sh
python -m tools.audit_readonly --verify-roundtrip --output read-only-fields.json
python tools/gcn_oracle/check_mpt_field_coverage.py
python -m unittest tests.test_readonly_fields tests.test_readonly_early tests.test_modern_edit
```
