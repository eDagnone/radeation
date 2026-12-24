"""Source-bound v1 JSON edits and ordered structural operations."""
from .binary import PowerPlayError, unsigned
from .clocks import Clock
from .components import Fan, NonClock
from .records import remove_records
from .table import ASICS, State, Table
from .thermal import Thermal

LABELS = {'None': 0, 'Battery': 1, 'Balanced': 3, 'Performance': 5}
DEFAULT_CLOCKS = {'R600': 1, 'RV630': 3, 'RS780': 1, 'Kong': 8, 'Evergreen': 3, 'NI': 3, 'Cayman': 3, 'SI': 3}


def index(value: object, count: int, name: str = 'index') -> int:
    if type(value) is not int or not 0 <= value < count:
        raise PowerPlayError(f'Invalid {name}')
    return value


def operate(table: Table, operation: dict) -> None:
    if not isinstance(operation, dict):
        raise PowerPlayError('Each operation must be an object')
    action = operation.get('action')
    asic = table.asic
    if action == 'add_state':
        label = operation.get('label', 'None')
        if label not in LABELS:
            raise PowerPlayError('Unknown state label')
        count = table.max_clocks if asic == 'Sumo' else DEFAULT_CLOCKS.get(asic)
        if count is None:
            return
        nonclock = NonClock(asic)
        nonclock.by_name('UILabel').value = LABELS[label]
        table.states.append(State([Clock(asic, i + 1 if count > 1 else 0) for i in range(count)], nonclock, table.default_clock_count()))
    elif action == 'remove_state':
        i = index(operation['state'], len(table.states), 'state')
        if len(table.states) == 1:
            raise PowerPlayError('Cannot remove the last state')
        del table.states[i]
    elif action in ('add_clock', 'remove_clock'):
        state = table.states[index(operation['state'], len(table.states), 'state')]
        if state.count > len(state.clocks):
            raise PowerPlayError('Active clock count exceeds the available clocks')
        adding = action == 'add_clock'
        i = index(operation['index'], state.count + int(adding))
        if not adding and state.count == 1:
            raise PowerPlayError('Cannot remove the final clock')
        clocks = list(state.clocks[:state.count])
        if adding:
            clocks.insert(i, clocks[0])
        else:
            del clocks[i]
        state.clocks = [Clock(asic, j + 1, clock.encode(asic)) for j, clock in enumerate(clocks)]
        state.active_count = len(clocks)
        table.max_clocks = max(table.max_clocks, len(clocks))
    elif action == 'set_asic':
        value = operation['value']
        if value not in ASICS:
            raise PowerPlayError('Unknown ASIC')
        table.asic = value
        if value == 'SI':
            table.fan_revision = 2
    elif action == 'set_thermal_controller':
        table.thermal = Thermal(asic, operation['value'])
    elif action == 'set_fan_enabled':
        enabled = operation['enabled']
        if type(enabled) is not bool:
            raise PowerPlayError('enabled must be boolean')
        if enabled and table.fan is None:
            table.fan_revision = 2 if asic in ('Cayman', 'SI') else 1
            table.fan = Fan(asic, table.fan_revision)
        elif not enabled:
            table.fan = None
    elif action in ('add_thermal_state', 'add_dependency', 'add_clock_voltage_limit', 'add_cac_leakage'):
        if action == 'add_thermal_state':
            key, fields = 'customThermalPolicy', [('minimum', 8), ('maximum', 8), ('policy', 8)]
        elif action == 'add_dependency':
            key = operation['table']
            if key not in ('vddcSCLKTable', 'vddciMCLKTable', 'vddcMCLKTable'):
                raise PowerPlayError('Unknown dependency table')
            fields = [('clock', 24), ('voltage', 16)]
        elif action == 'add_clock_voltage_limit':
            key, fields = 'clockVoltageLimit', [('sclk', 24), ('mclk', 24), ('vddc', 16), ('vddci', 16)]
        else:
            key, fields = 'cacLeakage', [('voltage', 16), ('leakage', 32)]
        table.append_record(key, [unsigned(operation[name], bits, name) for name, bits in fields])
    elif action == 'remove_records':
        key = operation['table']
        if key not in table.records or table.records[key] is None:
            raise PowerPlayError('Unknown or absent record table')
        table.records[key] = remove_records(table.records[key], operation['indices'])
    else:
        raise PowerPlayError(f'Unknown operation: {action}')


def read_document(data: bytes | bytearray) -> dict:
    return Table.parse(data).describe()


def write_table(data: bytes | bytearray, document: dict) -> bytes:
    if not isinstance(document, dict) or document.get('format') != 'atombios-powerplay-v1':
        raise PowerPlayError('Unknown JSON format')
    table = Table.parse(data)
    if 'source_sha256' in document and document['source_sha256'] != table.describe()['source_sha256']:
        raise PowerPlayError('JSON belongs to a different source PowerPlay table')
    operations = document.get('operations', [])
    edits = document.get('parameters', {})
    if not isinstance(operations, list) or not isinstance(edits, dict):
        raise PowerPlayError('operations must be a list and parameters must be an object')
    try:
        for operation in operations:
            operate(table, operation)
        parameters = table.all_parameters()
        for path, entry in edits.items():
            if path not in parameters:
                raise PowerPlayError(f'Unknown parameter path: {path}')
            parameters[path].edit(entry['value'] if isinstance(entry, dict) else entry, table.asic)
        return table.encode()
    except (KeyError, TypeError) as error:
        raise PowerPlayError(f'Malformed PowerPlay edit: {error}') from error


def canonicalize_table(data: bytes | bytearray) -> bytes:
    return Table.parse(data).encode()
