"""Legacy PPGen table ownership, parsing, and canonical serialization."""
from collections.abc import Sequence
from dataclasses import dataclass
import hashlib
from .binary import PowerPlayError, extract_table, pack, put, read, span
from .clocks import Clock
from .components import Fan, NonClock, template_parameters
from .parameters import Parameter, flags_value
from .records import THERMAL, DEPENDENCY, LIMIT, LEAKAGE
from .thermal import Thermal

ASICS = {name: i for i, name in enumerate(('R600', 'RS690', 'RV630', 'RS780', 'Kong', 'Evergreen', 'Sumo', 'NI', 'Cayman', 'SI'), 1)}
SCALARS = {
    'bbDelay': ('BBDELAY', 'Backbias Response Time'),
    'voltageDelay': ('VOLTDELAY', 'Voltage Response Time'),
    'maxSCLK': ('ODMaxSClock', 'OD Max Engine Clock'),
    'maxMCLK': ('ODMaxMClock', 'OD Max Memory Clock'),
    'tdpLimit': ('TDPLimit', 'PowerTune Limit 1'),
    'nearTDPLimit': ('NearTDPLimit', 'PowerTune Limit 2'),
    'sqRampingThreshold': ('SQRampingThreshold', 'SQ Ramping Threshold'),
    'leakageValue': ('LeakageValue', 'CAC Leakage'),
    'tdpODLimit': ('TDPODLimit', 'Power Control Limit'),
}
RECORD_TABLES = {
    'customThermalPolicy': ('thermalPolicy', THERMAL, 'ThermalStateParameters',
                          [('CTPMinTemperature', 'Low Temperature Limit (C)'), ('CTPMaxTemperature', 'High Temperature Limit (C)'), ('CTPAction', 'Action')]),
    'vddcSCLKTable': ('vddcSCLKDependencyTable', DEPENDENCY, 'ClockVoltageParameters', [('CVDTSclk', 'Sclk'), ('CVDTVddc', 'Vddc')]),
    'vddciMCLKTable': ('vddciMCLKDependencyTable', DEPENDENCY, 'ClockVoltageParameters', [('CVDTMclk', 'Mclk'), ('CVDTVddci', 'Vddci')]),
    'vddcMCLKTable': ('vddcMCLKDependencyTable', DEPENDENCY, 'ClockVoltageParameters', [('CVDTMclk', 'Mclk'), ('CVDTVddc', 'Vddc')]),
    'clockVoltageLimit': ('clockVoltageLimitTable', LIMIT, 'ClockVoltageParameters', [('maxSCLK', 'MAX_SCLK'), ('maxMCLK', 'MAX_MCLK'), ('maxVDDC', 'MAX_VDDC'), ('maxVDDCI', 'MAX_VDDCI')]),
    'cacLeakage': ('cacLeakageTable', LEAKAGE, 'CACLeakageParameters', [('CACvoltage', 'CAC Voltage'), ('CACvalue', 'CAC Leakage Power')]),
}


@dataclass
class State:
    clocks: list[Clock]
    nonclock: NonClock
    active_count: int | None = None

    @property
    def count(self) -> int:
        return len(self.clocks) if self.active_count is None else self.active_count


class Table:
    def __init__(self, asic: str, variable: bool = False) -> None:
        if asic not in ASICS:
            raise PowerPlayError(f'Unsupported ASIC {asic}')
        self.asic = asic
        self.variable = variable
        self.parameters = template_parameters(asic, 'Header')
        for path, (name, label) in SCALARS.items():
            if not variable or path in ('bbDelay', 'voltageDelay', 'maxSCLK', 'maxMCLK'):
                self.parameters[path] = Parameter.create(name, label, asic)
        self.thermal = Thermal(asic)
        self.fan = None
        self.fan_revision = 2 if asic == 'SI' else 1
        self.states = []
        self.records = {key: None for key in RECORD_TABLES}
        self.records['customThermalPolicy'] = []
        self.db_id = self.db_revision = 0
        self.source = b''
        self.max_clocks = 16

    def append_record(self, key: str, values: Sequence[int]) -> None:
        _, codec, _, fields = RECORD_TABLES[key]
        codec.encode([values])
        record = [Parameter(name, label, value) for (name, label), value in zip(fields, values)]
        if self.records[key] is None:
            self.records[key] = []
        self.records[key].append(record)

    def all_parameters(self) -> dict[str, Parameter]:
        result = dict(self.parameters)
        result.update({f'thermalController.{key}': p for key, p in self.thermal.parameters.items()})
        if self.fan:
            result.update({f'fanTableConfig.{key}': p for key, p in self.fan.parameters.items()})
        for i, state in enumerate(self.states):
            root = f'stateTable[{i}]'
            result.update({f'{root}.nonClockParameters.{key}': p for key, p in state.nonclock.parameters.items()})
            for j, clock in enumerate(state.clocks):
                result.update({f'{root}.clocks[{j}].{key}': p for key, p in clock.parameters.items()})
        for key, records in self.records.items():
            if records is None:
                continue
            root, _, member, _ = RECORD_TABLES[key]
            array = 'states' if key == 'customThermalPolicy' else 'records'
            for i, record in enumerate(records):
                result.update({f'{root}.{array}[{i}].{member}[{j}]': p for j, p in enumerate(record)})
        return result

    def describe(self) -> dict:
        return {'format': 'atombios-powerplay-v1', 'source_sha256': hashlib.sha256(self.source).hexdigest(),
                'asic': self.asic, 'parameters': {key: p.describe(self.asic) for key, p in self.all_parameters().items()},
                'operations': []}

    def default_clock_count(self) -> int:
        if self.asic == 'Kong':
            return next(p.value for p in self.parameters.values() if p.name == 'NumberOfActiveHardwareLevels')
        if self.asic == 'Sumo':
            return self.max_clocks
        counts = {'R600': 1, 'RS780': 1, 'RV630': 3, 'Evergreen': 3, 'NI': 3, 'Cayman': 3, 'SI': 3}
        if self.asic not in counts:
            raise PowerPlayError(f'Invalid ASIC type {self.asic}')
        return counts[self.asic]

    @classmethod
    def parse(cls, data: bytes | bytearray) -> "Table":
        source = extract_table(data)
        raw = source[:read(source, 0, 2)]
        span(raw, 0, 37)
        variable = raw[3] == 1 and raw[2] >= 6
        header_size = read(raw, 19, 2)
        if variable or header_size > 40:
            asic_id = read(raw, 40, 2)
            asic = next((name for name, value in ASICS.items() if value == asic_id), None)
        else:
            clocks = raw[6] - 1
            asic = 'Kong' if raw[7] == 8 else ('RS780' if raw[7] == 20 else 'R600') if clocks == 1 else 'RV630' if clocks == 3 else None
        if asic is None:
            raise PowerPlayError('Could not determine ASIC type')
        table = cls(asic, variable)
        table.source = source
        for path, offset in (('bbDelay', 15), ('voltageDelay', 17)):
            table.parameters[path].value = read(raw, offset, 2)
        for path, p in table.parameters.items():
            if path.startswith('platformCaps['):
                p.extract(read(raw, 21, 4), asic)
        table.thermal = Thermal(asic, data=span(raw, 25, 8))
        state_start, clock_start, nc_start = [read(raw, o, 2) for o in (9, 11, 13)]
        policy_start = read(raw, 38, 2) if header_size > 37 else read(raw, 0, 2)
        policy_count = read(raw, 37, 1) if header_size > 37 else 0
        for values in THERMAL.decode(span(raw, policy_start, policy_count * 3)):
            table.append_record('customThermalPolicy', values)
        if variable:
            state_count = read(raw, state_start, 1)
            clock_count, clock_size = read(raw, clock_start, 1), read(raw, clock_start + 1, 1)
            nc_count, nc_size = read(raw, nc_start, 1), read(raw, nc_start + 1, 1)
            clock_start += 2
            nc_start += 2
            cursor = state_start + 1
        else:
            state_count, clock_size, nc_size = raw[5], raw[7], raw[8]
            if raw[6] <= 1 or not clock_size or not nc_size:
                raise PowerPlayError('Invalid record size or clock count')
            if clock_start < state_start or nc_start < clock_start or policy_start < nc_start:
                raise PowerPlayError('Invalid PowerPlay section ordering')
            clock_count = (nc_start - clock_start) // clock_size
            nc_count = (policy_start - nc_start) // nc_size
            cursor = state_start
        if not state_count or not clock_count or not nc_count or not clock_size or not nc_size:
            raise PowerPlayError('Empty state, clock, or nonclock array')
        span(raw, clock_start, clock_count * clock_size)
        span(raw, nc_start, nc_count * nc_size)
        for _ in range(state_count):
            count = read(raw, cursor, 1) if variable else raw[6] - 1
            cursor += int(variable)
            indices = span(raw, cursor, count + 1)
            cursor += count + 1
            if not count or indices[0] >= nc_count or any(i >= clock_count for i in indices[1:]):
                raise PowerPlayError('State references a missing clock or nonclock record')
            nonclock = NonClock(asic, span(raw, nc_start + indices[0] * nc_size, nc_size))
            clocks = [Clock(asic, j + 1 if count > 1 else 0, span(raw, clock_start + i * clock_size, clock_size))
                      for j, i in enumerate(indices[1:])]
            table.states.append(State(clocks, nonclock, count if variable else table.default_clock_count()))
        table.max_clocks = max(len(state.clocks) for state in table.states) if variable else 16
        if (variable and header_size == 46) or (not variable and header_size > 40):
            if not variable:
                fan_start = read(raw, 42, 2)
                if fan_start:
                    revision = read(raw, fan_start, 1)
                    table.fan_revision = revision
                    table.fan = Fan(asic, revision, span(raw, fan_start, 16 if revision == 2 else 14))
            extended = read(raw, 44, 2)
            table.parameters['maxSCLK'].value = read(raw, extended + 2, 4)
            table.parameters['maxMCLK'].value = read(raw, extended + 6, 4)
        if not variable and header_size > 46:
            table.db_id, table.db_revision = read(raw, 46, 4), read(raw, 50, 4)
            for key, offset in (('vddcSCLKTable', 54), ('vddciMCLKTable', 56), ('vddcMCLKTable', 58), ('clockVoltageLimit', 60)):
                table._parse_records(raw, key, offset)
        if not variable and header_size == 88:
            for path, offset, size in (('tdpLimit', 66, 4), ('nearTDPLimit', 70, 4), ('sqRampingThreshold', 74, 4), ('leakageValue', 80, 4), ('tdpODLimit', 84, 2)):
                table.parameters[path].value = read(raw, offset, size)
            table._parse_records(raw, 'cacLeakage', 78)
        return table

    def _parse_records(self, raw: bytes, key: str, offset: int) -> None:
        start = read(raw, offset, 2)
        if start:
            count = read(raw, start, 1)
            codec = RECORD_TABLES[key][1]
            for values in codec.decode(span(raw, start + 1, count * codec.size)):
                self.append_record(key, values)

    def _record_bytes(self, key: str) -> bytes:
        records = self.records[key]
        if records is None:
            return b''
        values = [[p.value for p in record] for record in records]
        if key == 'clockVoltageLimit':
            enabled = any(p.name == 'PlatformCapVDDCIControl' and p.value for p in self.parameters.values())
            if not enabled:
                values = [row[:3] + [0] for row in values]
        output = RECORD_TABLES[key][1].encode(values)
        return output if key == 'customThermalPolicy' else pack(len(records), 1) + output

    def encode(self) -> bytes:
        if not self.states or any(not state.clocks or state.count <= 0 or state.count > len(state.clocks) for state in self.states):
            raise PowerPlayError('A table requires states with clocks')
        counts = {state.count for state in self.states}
        if not self.variable and len(counts) != 1:
            raise PowerPlayError('Fixed tables require equal clock counts in every state')
        boots = [i for i, state in enumerate(self.states) if state.nonclock.is_boot]
        if not boots:
            raise PowerPlayError('A boot state is required for serialization')
        header_size = 46 if self.variable else 88 if self.asic in ('Cayman', 'SI') else 66 if self.asic == 'NI' else 46
        output = bytearray(header_size)
        output[2:4] = bytes([6 if self.variable else 5, 1])
        clocks = []
        states = bytearray(pack(len(self.states), 1) if self.variable else b'')
        for i, state in enumerate(self.states):
            if self.variable:
                states.extend(pack(state.count, 1))
            states.extend(pack(i, 1))
            for clock in state.clocks[:state.count]:
                matches = [j for j, existing in enumerate(clocks) if existing.equals(clock, self.asic)]
                if matches:
                    index = matches[-1]
                else:
                    index = len(clocks)
                    clocks.append(clock)
                states.extend(pack(index, 1))
        clock_size = clocks[0].size
        if any(clock.size != clock_size for clock in clocks):
            raise PowerPlayError('Mixed clock sizes cannot be serialized')
        if not self.variable:
            output[5:9] = pack(len(self.states), 1) + pack(self.states[0].count + 1, 1) + pack(clock_size, 1) + bytes([24])
        put(output, 9, 2, len(output))
        output.extend(states)
        put(output, 11, 2, len(output))
        if self.variable:
            output.extend(pack(len(clocks), 1) + pack(clock_size, 1))
        put(output, 33, 2, len(output))
        for clock in clocks:
            output.extend(clock.encode(self.asic))
        put(output, 13, 2, len(output))
        if self.variable:
            output.extend(pack(len(self.states), 1) + bytes([24]))
        put(output, 35, 2, len(output) + boots[-1] * 24)
        for state in self.states:
            output.extend(state.nonclock.encode(self.asic))
        for path, offset in (('bbDelay', 15), ('voltageDelay', 17)):
            put(output, offset, 2, self.parameters[path].value)
        put(output, 19, 2, header_size)
        put(output, 21, 4, flags_value([p for path, p in self.parameters.items() if path.startswith('platformCaps[')], self.asic))
        output[25:33] = self.thermal.encode(self.asic)
        policy = self.records['customThermalPolicy']
        put(output, 37, 1, len(policy))
        policy_start = len(output)
        put(output, 38, 2, policy_start)
        output.extend(self._record_bytes('customThermalPolicy'))
        put(output, 40, 2, ASICS[self.asic])
        if self.fan:
            put(output, 42, 2, len(output))
            self.fan.revision = self.fan_revision
            output.extend(self.fan.encode(self.asic))
        put(output, 44, 2, len(output))
        output.extend(pack(10, 2) + pack(self.parameters['maxSCLK'].value, 4) + pack(self.parameters['maxMCLK'].value, 4))
        if header_size >= 66:
            put(output, 46, 4, self.db_id)
            put(output, 50, 4, self.db_revision)
            for key, offset in (('vddcSCLKTable', 54), ('vddciMCLKTable', 56), ('vddcMCLKTable', 58), ('clockVoltageLimit', 60)):
                if self.records[key] is not None:
                    put(output, offset, 2, len(output))
                    output.extend(self._record_bytes(key))
        if header_size == 88:
            for path, offset, size in (('tdpLimit', 66, 4), ('nearTDPLimit', 70, 4), ('sqRampingThreshold', 74, 4), ('leakageValue', 80, 4), ('tdpODLimit', 84, 2)):
                put(output, offset, size, self.parameters[path].value)
            if self.records['cacLeakage'] is not None:
                put(output, 78, 2, len(output))
                output.extend(self._record_bytes('cacLeakage'))
        put(output, 0, 2, len(output))
        if self.variable:
            output.extend(pack(len(policy), 1) + pack(policy_start, 2))
        return bytes(output)
