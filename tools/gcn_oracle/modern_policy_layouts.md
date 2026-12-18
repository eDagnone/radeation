# Modern PowerPlay layout reference

[generate_policy_layouts.py](generate_policy_layouts.py) generates [the runtime registry](../../radeation_cli/powerplay/modern_policy_layouts.json). Clang supplies scalar paths. Compiled `offsetof` and `sizeof` probes supply offsets and widths. Runtime decoding needs neither Clang nor an external editor.

## Pinned inputs

The generator's `HEADER_SHA256` rejects modified inputs. Each header comes from Linux v6.18 unless listed otherwise.

| Input | Linux directory under `drivers/gpu/drm/amd/` |
| --- | --- |
| `atom-types.h`, `atomfirmware.h`, `atomfirmwareid.h` | `include/` |
| `vega10_pptable.h`, `vega20_pptable.h` | `pm/powerplay/hwmgr/` |
| `smu11_driver_if.h` | `pm/powerplay/inc/` |
| `smu_v11_0_pptable.h`, `smu_v11_0_7_pptable.h`, `smu_v13_0_7_pptable.h`, `smu_v14_0_2_pptable.h` | `pm/swsmu/inc/` |
| `smu11_driver_if_navi10.h`, `smu13_driver_if_v13_0_7.h`, `smu14_driver_if_v14_0.h` | `pm/swsmu/inc/pmfw_if/` |
| `smu11_driver_if_sienna_cichlid.h` | **v5.10**, `pm/inc/` |
| `smu11_driver_if_sienna_cichlid_v6_18.h` | v6.18, `pm/swsmu/inc/pmfw_if/smu11_driver_if_sienna_cichlid.h`, saved under the listed local name |

With these files in one directory, regeneration and capture verification use:

```sh
python tools/gcn_oracle/generate_policy_layouts.py /directory/with/headers radeation_cli/powerplay/modern_policy_layouts.json
python tools/gcn_oracle/check_mpt_field_coverage.py
python -m unittest tests.test_modern_policy_coverage
```

## Version boundaries

Vega20 uses ATOM 11.0, wrapper 2, nested revisions 1, SMU 3, and 1730 total bytes. Its `usTableSize` stores the total length. The SMU section begins at 474 and occupies 1256 bytes.

The shared Sienna layout accepts the observed ATOM revisions 15.0, 16.0, and 18.0 as Navi21, Navi22, and Navi23. It requires wrapper 2, power-saving revision 1, overdrive revision 129, SMU 6, and 2470 total bytes. Twenty MPT-proven PerPartDroop leaves supplement the older header's omitted padding. Their names, types, and offsets come from the newer compiled header, and their definitions link to that source. Existing named fields retain the older definitions.

Navi24 uses ATOM 19.0 and a distinct 2690-byte layout. Its 1888-byte SMU section starts at 802. The common wrapper's member type is replaced with `PPTable_beige_goby_t` during preprocessing. The source files remain unmodified. Stock ASUS fixtures establish SMU versions 5 and 6. The header's Sienna macro 7 does not license decoding Navi24 version 7.

Unknown ATOM and wrapper revisions retain the whole table raw. Unknown nested revisions retain that nested payload raw. SMU decoding requires the exact accepted version, total size, and wrapper offsets. All fields remain read-only.

## Numeric presentation

Scalar `value` retains its original integer interpretation, including signed integer fields. Proven IEEE binary32 fields also expose `encoding: "float32"` and `decoded_value`. Finite values are JSON numbers, including negative zero. Nonfinite values are the strings `"NaN"`, `"+Infinity"`, and `"-Infinity"`. The original bits remain in `value` and `raw_hex`.

Native C `float` and declaration-specific IEEE comments establish source encodings. MPT's explicit floating-point operations establish four additional Vega20 encodings. A coefficient's name alone does not establish its encoding. `QuadraticFixedPoint_t` exists in the headers but has no scalar member in the generated policy roots.

The two `FeaturesToRun` words retain their raw integers and expose the captured `bit_names`. Metadata exported by one document cannot mutate the pinned registry. Unchanged historical modern exports remain importable through their exact previous PowerPlay view. Edited values and metadata remain rejected.

## Capture scope

[mpt_field_manifest.json](mpt_field_manifest.json) records the MPT binary identity, decompiler source hashes, machine addresses, bounded array reads, feature labels, and resolution evidence. [check_mpt_field_coverage.py](check_mpt_field_coverage.py) checks the captured spans and labels without the editor binary. Navi24 reuse requires identical compiled member names, offsets, widths, and types for every captured span.

A Vega20 four-byte access at `0x10a` spans adjacent overdrive settings. The checker reports `split` only when nonoverlapping named fields cover the complete range. Partial reads remain explicit. Negative controls remove fields, shorten fields, remove encodings and labels, and introduce gaps and overlaps.

Coverage of captured scalar accesses does not prove every MPT UI control or every callback. This work adds no MPT profile import, profile export, live driver actions, or registry tuning.

The compact [policy fixtures](../../tests/powerplay/reference/modern/provenance.json) record source identities and extraction ranges. The Vega20 fixture comes from third-party modified PRO VII firmware. Navi21 comes from a community hardware dump. Navi23 comes from UPP's MPT test profile. Navi24 comes from a vendor-authenticated ASUS update package. None of these classifications makes the stored policy an active runtime measurement.
