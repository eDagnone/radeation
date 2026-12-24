# PowerPlay Python

The built-in legacy PowerPlay module reads and structurally edits legacy ATOMBIOS PowerPlay tables. Python 3.10 or later is required. It uses only the standard library and requires no installation.

## Run

From the repository root:

```sh
python -m radeation_cli.powerplay.legacy read input.rom powerplay.json
python -m radeation_cli.powerplay.legacy write input.rom powerplay.json powerplay.bin
python -m radeation_cli.powerplay.legacy format input.rom canonical.bin
```

The main PowerPlay command is `./radeation-cli powerplay` or `python -m radeation_cli.powerplay`.

Inputs can be complete ROMs or standalone tables. Writes produce standalone tables. Use `replace-table` to put a table back into a BIOS.

```sh
./radeation-cli replace-table input.rom data 15 powerplay.bin edited.rom
```

Existing outputs require `--force`. The PowerPlay commands reject outputs that alias the input ROM or JSON, including hardlinks and symlinks.

## JSON contract

The standalone module uses a separate format from [BIOS projects](../README.md#edit-a-bios). Its `atombios-powerplay-v1` document contains an ASIC name, source-table SHA-256, parameters, and ordered operations. Edit `parameters.<path>.value`. Labels, bounds, masks, units, and decimal scales describe stored integer values. The writer obtains constraints from its own definitions.

A sparse document can omit the source hash and metadata:

```json
{
  "format": "atombios-powerplay-v1",
  "parameters": {"voltageDelay": 1001},
  "operations": []
}
```

When present, `source_sha256` must match the original table. Unchanged out-of-range firmware values remain accepted. New values must satisfy the field's bounds and bit mask. Each operation names its `action` and runs before parameter edits. Use sparse parameters after changing record counts because exported paths identify the original structure.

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

Fixed tables require equal clock counts in every state. The last state and each state's last clock cannot be removed. Serialization requires a boot state. ASIC changes retain existing components. An incompatible combination can fail serialization.

## Compatibility

The standalone CLI always uses canonical serialization. It can grow headers, deduplicate clocks, clear reserved bytes, and change format revisions. An unchanged v1 document therefore need not reproduce the input bytes. The main PowerPlay command defaults to lossless writes for `atombios-powerplay-v2` documents. It uses canonical serialization for v1 writes and explicit `--save-mode ppgen` requests.

The module rejects incomplete clock records and unknown ASIC identifiers.

Only the low 24 bits of CAC leakage are stored. Fixed tables store dependency and limit records only for NI, Cayman and SI. Only fixed Cayman and SI tables store leakage records. Edits to omitted records have no effect. Cross-family ASIC changes can normalize incompatible nonclock fields to zero. Use `set_asic` only when you intend this canonical conversion. Variable tables retain the reference serializer's three-byte trailer beyond the declared table size.

## Verification

Run the portable tests from the repository root:

```sh
python -m unittest discover -s tests/powerplay -v
python -m unittest discover -s tests -p test_python_powerplay.py -v
python tools/powerplay/verify_differential.py
```

The tests use [captured reference data](../tests/powerplay/reference). The differential verifier replays saved results and reports mismatches.

The [PowerPlay module](../radeation_cli/powerplay) includes the ATOM parser, early state and fan controls and modern policy layouts. The structural editor and its JSON field definitions live in [legacy](../radeation_cli/powerplay/legacy).
