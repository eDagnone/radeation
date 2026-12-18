# Read-only field audit

This audit covers every file in the supplied BIOS directory. The inventory records each locked field, its path, source offset, restriction, and outcome. It also records files that the current parsers cannot recognize. It does not certify flashing, firmware authentication, or hardware operation.

## Changes

| Family | Newly editable values | Preserved constraint |
| --- | --- | --- |
| Early ATOM, FirmwareInfo 1.3 | Stored maximum engine and memory clocks | Fixed u32 storage; the separate default-state-derived 3D clock stays locked |
| Early PowerPlay 2.1 | Minimum temperature, nonzero maximum temperature, recognized PCIe lane count | Maximum temperature cannot become zero, which deactivates a state; lane counts remain 1, 2, 4, 8, or 16 |
| Legacy ATOM | Bus Type and Memory Type identification text, Changelist, Build number, Config file | These are descriptive strings, not hardware configuration. Keep capacity and terminators; stop optional text at the chain terminator |
| Legacy ATOM display tables | ACPI enumeration in validated device-tag records | Require the actual kind-4 record, correct count/size, and aligned u32 member. Object IDs and device tags stay locked |
| GCN | All existing bounded identification strings | Space-pad in place without relocating following strings |

The CLI and Qt editor obtain these permissions from the same backend fields. Historical RaBiT and GCN exports retain their pending values through narrowly scoped upgrades of the previous permission metadata. Source identities, offsets, widths, types, and unrelated metadata remain checked.

## Why other values stay locked

| Fields | Purpose and decision |
| --- | --- |
| Checksums, runtime totals, derived voltage and default-state clock | Generated values. Edit the source controls; a raw write would be overwritten or contradict them |
| Raw register words and whole multimedia arrays with named controls | Overlapping views. Use the named bitfields and controls to preserve reserved bits and signatures |
| Sizes, counts, offsets, revisions, terminators | Define parsing boundaries and storage layout. Use an implemented structural operation where available |
| Display object IDs, tags and graph references | Join records in a display graph. A local scalar replacement can leave dangling or inconsistent references |
| Voltage rail, controller and lookup discriminators | Select the interpretation and consumers of a voltage object. No coordinated object rewrite is implemented |
| Memory type, geometry caches and timing selectors | Select physical configuration and timing interpretation. Changing descriptive text is supported; it does not reconfigure memory |
| Command opcodes, register selectors, masks and protected native-code bytes | Determine execution and operand ownership. Their locks preserve the recognized program and coupled controls |
| Identified MOVE literals without established hardware meaning | The operand location is known, but its effect is not. Delay literals and verified named controls remain editable |
| Reserved storage, conjectural MR7 locations, unknown register/access layouts | No reliable independent setting is established. Preserve the original bytes |
| Missing tables, damaged-ROM command fields, native runtime rows outside the image | No valid writable ROM location exists under the selected parser |
| Seven captured Hardware Clock Limitation “Voltage” rows | No revision-scoped mapping establishes the purported voltage location. Retained as unverified independent setters, not declared inherently immutable |
| Modern firmware data, policy and memory tables | The current importer preserves complete ROM/container bytes but has no verified authenticated write and redundant-slot update contract |

Many retained restrictions reflect missing editing support rather than immutable hardware. Removing them requires evidence for the writer and its coupled fields. A correctly encoded number alone does not establish a valid firmware update.

## Modern generations and MorePowerTool

The audit includes the supplied Vega, Navi10, Navi22, Navi3x and Navi48 BIOSes. Extracted modern policy tests also cover Vega20, Navi21, Navi23 and Navi24 layouts. Unknown policy revisions remain raw.

The [MPT manifest](../tools/gcn_oracle/mpt_field_manifest.json) records selected application reads and writes. The [coverage checker](../tools/gcn_oracle/check_mpt_field_coverage.py) matches all captured spans for Navi10, Vega20, Navi22 and the shared Navi24 layout. This establishes field mapping, not a ROM signing or flash-container update procedure. The PSP decoder explicitly leaves signature authenticity unverified. Modern ROM locks therefore remain; this change does not add research ROM or SoftPowerPlay output.

## Reproduce

Run the inventory from the repository root:

```sh
python -m tools.audit_readonly --verify-roundtrip --output read-only-fields.json
python tools/gcn_oracle/check_mpt_field_coverage.py
python -m unittest tests.test_readonly_fields tests.test_readonly_early
```

The tool reports current locks, including nested legacy PowerPlay values hidden behind Qt permissions and flat BIOS fields. Those nested rows were not included in the initial flat-field count.

The supplied corpus has 146 files, of which 72 decode. All 72 passed unchanged, byte-identical imports. The audit enabled 243 previously locked field instances across 26 ROMs. Unsupported files remain explicitly listed in the report; this work does not add parsers for the older VGA/Mach/Rage families.

Focused tests check actual save/reopen values, unchanged surrounding bytes, fixed string capacity, malformed optional string tails, historical JSON imports, protected fields, invalid values, and Qt permissions/undo. Modern backend tests check continued lossless imports and refusal of unsupported edits. A separate modern Qt test currently fails five fixture assertions because its local “historical” exports already contain `sections`; those failures occur before the import under test.

The broader Qt corpus test also attempts six ROM files that already failed decoding in the initial audit. Those subcases remain errors. The supported-corpus roundtrip check and the focused editing tests pass independently of these fixture assumptions.
