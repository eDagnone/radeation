# PowerPlay Python

The built-in legacy PowerPlay module reads and structurally edits legacy ATOMBIOS PowerPlay tables. Python 3.10 or later is required. It uses only the standard library and requires no installation.

## Run

From the repository root:

```sh
python -m radeation_cli.powerplay.legacy read bios/HD6970.ATI.2048.101124.rom powerplay.json
python -m radeation_cli.powerplay.legacy write bios/HD6970.ATI.2048.101124.rom powerplay.json powerplay.bin
python -m radeation_cli.powerplay.legacy format bios/HD6970.ATI.2048.101124.rom canonical.bin
```

The main `./radeation powerplay` command also uses this implementation for legacy v1 writes and `--save-mode ppgen`. Run the same command with `python -m radeation_cli.powerplay`.

Inputs can be complete ROMs or standalone tables. Writes produce standalone tables. To replace a BIOS table:

```sh
./radeation replace-table bios/HD6970.ATI.2048.101124.rom data 15 powerplay.bin edited.rom
```

Existing outputs require `--force`. Output cannot alias the input ROM or JSON, including through hardlinks or symlinks. Failed commands leave existing outputs untouched.

## JSON contract

The `atombios-powerplay-v1` document contains an ASIC name, source-table SHA-256, parameters, and ordered operations. Edit `parameters.<path>.value`. Labels, bounds, masks, units, and decimal scales describe stored integer values. The writer obtains constraints from its own definitions.

A sparse document can omit the source hash and metadata:

```json
{
  "format": "atombios-powerplay-v1",
  "parameters": {"voltageDelay": 1001},
  "operations": []
}
```

When present, `source_sha256` must match the original table. Unchanged out-of-range firmware values remain accepted. New values must satisfy the field's bounds and bit mask. Operations run before parameter edits. Use sparse parameters after changing record counts because exported paths identify the original structure.

| Action | Fields |
| --- | --- |
| `add_state` | `label`: `None`, `Battery`, `Balanced`, or `Performance` |
| `remove_state` | `state`: zero-based index |
| `add_clock`, `remove_clock` | `state`, `index`: zero-based indices |
| `set_asic` | `value`: `R600`, `RS690`, `RV630`, `RS780`, `Kong`, `Evergreen`, `Sumo`, `NI`, `Cayman`, or `SI` |
| `set_thermal_controller` | `value`: `None`, `LM63`, `LM64`, `Internal`, `Internal770`, `ADT7473`, `InternalKong`, `ExternalGPIO`, `Evergreen`, `Sumo`, `Nislands`, `Sislands`, `ADT7473WithInternal`, or `EMC2103WithInternal` |
| `add_thermal_state` | `minimum`, `maximum`, `policy`: unsigned bytes |
| `add_dependency` | `table`: `vddcSCLKTable`, `vddciMCLKTable`, or `vddcMCLKTable`; `clock`: 24-bit; `voltage`: 16-bit |
| `add_clock_voltage_limit` | `sclk`, `mclk`: 24-bit; `vddc`, `vddci`: 16-bit |
| `add_cac_leakage` | `voltage`: 16-bit; `leakage`: 32-bit |
| `remove_records` | `table`: a dependency table name, `customThermalPolicy`, `clockVoltageLimit`, or `cacLeakage`; `indices`: zero-based array |
| `set_fan_enabled` | `enabled`: boolean |

Fixed tables require equal clock counts in every state. The last state and each state's last clock cannot be removed. Serialization requires a boot state. ASIC changes retain existing components, an incompatible combination can fail serialization.

## Compatibility

The standalone CLI always uses canonical serialization. It can grow headers, deduplicate clocks, clear reserved bytes, and change format revisions. An unchanged v1 document therefore need not reproduce the input bytes. The main CLI retains its lossless v2 behavior and uses this module for v1 writes and explicit `--save-mode ppgen` requests.

The current reference serializes 33 supplied BIOS fixtures. Their complete JSON exports and canonical bytes are captured in [reference fixtures](../tests/powerplay/reference). The reference also reads seven malformed or incompatible tables that it cannot serialize. This module rejects incomplete clock records and unknown ASIC identifiers rather than exporting partial objects. Modern fixed-width PowerPlay editing remains in the main CLI.

Compatibility include fan rounding, Sumo clock equality behavior, and 24-bit CAC leakage storage with a reserved sixth byte. Pre-NI fixed tables omit dependency and limit records; variable tables omit dependency, limit, and leakage records. Changes to those records therefore have no serialized effect on those layouts. Cross-family ASIC changes can normalize incompatible nonclock fields to zero. Use `set_asic` only when you intend this canonical conversion. Variable tables retain the reference serializer's three-byte trailer beyond the declared table size. Table-specific settings are instance state, so sequential or concurrent parses cannot change another table's format settings.

The original managed binary and SDK are not required to import, test, or run this module. The former main-CLI `--assembly` option is removed. Local reference tools remain available only for optional development comparisons.

## Verification

Run the portable tests from the repository root:

```sh
python -m unittest discover -s tests/powerplay -v
python -m unittest discover -s tests -p test_python_powerplay.py -v
python tools/powerplay/verify_differential.py
```

The 27 portable tests use captured reference data. Differential replay covers 7,166 edits across 59 real and synthetic sources, including 5,039 accepted outputs. The replay command above prints the current mismatch report. They cover packed integer boundaries, truncated records, component defaults, complete table exports, canonical output, structural changes, and output safety.

PowerPlay runtime code lives in [radeation_cli/powerplay](../radeation_cli/powerplay), including the ATOM parser, early state and fan controls, and modern policy discovery and layouts. The structural backend and its JSON field definitions live in [legacy](../radeation_cli/powerplay/legacy). The verification tool only replays saved reference results; it does not regenerate them or invoke the original implementation.

Reference fixtures belong in version control. A replay report saved as `tests/powerplay/verification.json` is ignored.
