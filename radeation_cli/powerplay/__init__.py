"""Independent, bounds-checked readers for ATOM PowerPlay formats 3.1 through 7.1.

The descriptors describe packed on-disk fields. Values are deliberately raw;
voltage IDs such as 0xff01 are not converted into physical voltages. Every
section and the complete table retain their bytes, including unknown revisions.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import marshal

from ..binary import BiosError, Image
from .legacy import document as legacy_backend

SCHEMA = 'atombios-powerplay-v2'


@dataclass(frozen=True)
class Field:
    name: str
    width: int
    unit: str | None = None
    signed: bool = False
    description: str | None = None


@lru_cache(maxsize=256)
def layout(spec: str) -> tuple:
    """name:byte-width[:unit[:signed]] descriptors in disk order."""
    result = []
    for item in spec.split():
        parts = item.split(':')
        result.append(Field(parts[0], int(parts[1]), parts[2] if len(parts) > 2 and parts[2] else None,
                            len(parts) > 3 and parts[3] == 'signed'))
    return tuple(result)


COMMON = layout('StructureSize:2 FormatRevision:1 ContentRevision:1')
THERMAL = layout('Type:1 I2cLine:1 I2cAddress:1 FanParameters:1 FanMinRPM:1:100rpm FanMaxRPM:1:100rpm Reserved:1 Flags:1')
PPLIB_HEADER = COMMON + layout('DataRevision:1 NumStates:1 StateEntrySize:1 ClockInfoSize:1 NonClockSize:1 StateArrayOffset:2 ClockInfoArrayOffset:2 NonClockInfoArrayOffset:2 BackbiasTime:2:us VoltageTime:2:us TableSize:2 PlatformCaps:4') + THERMAL + layout('BootClockInfoOffset:2 BootNonClockInfoOffset:2 NumCustomThermalPolicy:1 CustomThermalPolicyArrayOffset:2 FormatID:2 FanTableOffset:2 ExtendedHeaderOffset:2 GoldenPPID:4 GoldenRevision:4 VddcDependencyOnSCLKOffset:2 VddciDependencyOnMCLKOffset:2 VddcDependencyOnMCLKOffset:2 MaxClockVoltageOnDCOffset:2 VddcPhaseShedLimitsTableOffset:2 MvddDependencyOnMCLKOffset:2 TDPLimit:4 NearTDPLimit:4 SQRampingThreshold:4 CACLeakageTableOffset:2 CACLeakage:4 TDPODLimit:2 LoadLineSlope:2:0.01mOhm')
PPTABLE_HEADER = COMMON + layout('TableRevision:1 TableSize:2 GoldenPPID:4 GoldenRevision:4 FormatID:2 VoltageTime:2:us PlatformCaps:4 MaxODEngineClock:4:10kHz MaxODMemoryClock:4:10kHz PowerControlLimit:2 UlvVoltageOffset:2:mV StateArrayOffset:2 FanTableOffset:2 ThermalControllerOffset:2 Reserved0:2 MclkDependencyTableOffset:2 SclkDependencyTableOffset:2 VddcLookupTableOffset:2 VddgfxLookupTableOffset:2 MMDependencyTableOffset:2 VCEStateTableOffset:2 PPMTableOffset:2 PowerTuneTableOffset:2 HardLimitTableOffset:2 PCIETableOffset:2 GPIOTableOffset:2 Reserved1_0:2 Reserved1_1:2 Reserved1_2:2 Reserved1_3:2 Reserved1_4:2 Reserved1_5:2')
EXTENDED = layout('Size:2 MaxEngineClock:4:10kHz MaxMemoryClock:4:10kHz VCETableOffset:2 UVDTableOffset:2 SAMUTableOffset:2 PPMTableOffset:2 ACPTableOffset:2 PowerTuneTableOffset:2 SclkVddgfxTableOffset:2 VQBudgetingTableOffset:2')
FAN_BASE = layout('RevId:1 THyst:1:degC TMin:2:0.01degC TMed:2:0.01degC THigh:2:0.01degC PWMMin:2:0.01% PWMMed:2:0.01% PWMHigh:2:0.01%')
FAN_MAX = layout('TMax:2:0.01degC')
FAN_CONTROL = layout('FanControlMode:1 FanPWMMax:2:% FanOutputSensitivity:2')
FAN_RPM = layout('FanRPMMax:2:rpm')
FAN_ACOUSTIC = layout('MinFanSCLKAcousticLimit:4:10kHz TargetTemperature:1:degC MinimumPWMLimit:1:%')
FAN_GAINS = layout('FanGainEdge:2 FanGainHotspot:2 FanGainLiquid:2 FanGainVrVddc:2 FanGainVrMvdd:2 FanGainPlx:2 FanGainHbm:2')
TUNE_BASE = layout('RevId:1 TDP:2:W ConfigurableTDP:2:W TDC:2:A BatteryPowerLimit:2:W SmallPowerLimit:2:W LowCACLeakage:2 HighCACLeakage:2')
TUNE_LIMIT = layout('MaximumPowerDeliveryLimit:2:W TjMax:2:degC')
TUNE_7 = layout('PowerTuneDataSetID:2 EDCLimit:2:A SoftwareShutdownTemp:2:degC ClockStretchAmount:2')
TUNE_FIJI = layout('TemperatureLimitHotspot:2:degC TemperatureLimitLiquid1:2:degC TemperatureLimitLiquid2:2:degC TemperatureLimitVrVddc:2:degC TemperatureLimitVrMvdd:2:degC TemperatureLimitPlx:2:degC Liquid1_I2C_address:1 Liquid2_I2C_address:1 Liquid_I2C_Line:1 Vr_I2C_address:1 Vr_I2C_Line:1 Plx_I2C_address:1 Plx_I2C_Line:1')

RECORDS = {
    'r600_clock': layout('EngineClock:3:10kHz MemoryClock:3:10kHz VDDC:2 Reserved0:2 Reserved1:2 Flags:4'),
    'evergreen_clock': layout('EngineClock:3:10kHz MemoryClock:3:10kHz VDDC:2 VDDCI:2 Reserved:2 Flags:4'),
    'si_clock': layout('EngineClock:3:10kHz MemoryClock:3:10kHz VDDC:2 VDDCI:2 PCIEGen:1 Unused1:1 Flags:4'),
    'ci_clock': layout('EngineClock:3:10kHz MemoryClock:3:10kHz PCIEGen:1 PCIELane:2'),
    'nonclock12': layout('Classification:2 MinTemperature:1:degC MaxTemperature:1:degC CapsAndSettings:4 RequiredPower:1 Classification2:2 Unused:1'),
    'nonclock24': layout('Classification:2 MinTemperature:1:degC MaxTemperature:1:degC CapsAndSettings:4 RequiredPower:1 Classification2:2 VCLK:4:10kHz DCLK:4:10kHz Unused0:1 Unused1:1 Unused2:1 Unused3:1 Unused4:1'),
    'dependency': layout('Clock:3:10kHz Voltage:2'),
    'dc_limit': layout('Sclk:3:10kHz Mclk:3:10kHz Vddc:2 Vddci:2'),
    'phase': layout('Voltage:2 Sclk:3:10kHz Mclk:3:10kHz'),
    'cac': layout('Vddc:2 LeakageValue:4'),
    # Linux radeon/ci_dpm.c: ci_populate_cac_table, for the CI/Hawaii consumer.
    'cac_evv': tuple(Field(name, 2, description=(
        f'EVV CAC leakage voltage. The Linux CI/Hawaii driver uses this value for {role} '
        f'({target}), converting it to a voltage ID with integer division: '
        '(6200 - value * 4) / 25. The JSON value is the stored voltage, not the converted ID.'
    )) for name, role, target in (
        ('Vddc1', 'the low-leakage SIDD entry', 'BapmVddCVidLoSidd'),
        ('Vddc2', 'the high-leakage SIDD entry', 'BapmVddCVidHiSidd'),
        ('Vddc3', 'the second high-leakage SIDD entry', 'BapmVddCVidHiSidd2'),
    )),
    'thermal_policy': layout('MinTemperature:1:degC MaxTemperature:1:degC ThermalAction:1'),
    'vce_clock': layout('EVClk:3:10kHz ECClk:3:10kHz'),
    'uvd_clock': layout('VClk:3:10kHz DClk:3:10kHz'),
    'vce_limit': layout('Voltage:2 VCEClockInfoIndex:1'),
    'uvd_limit': layout('Voltage:2 UVDClockInfoIndex:1'),
    'vce_state': layout('VCEClockInfoIndex:1 ClockInfoIndex:1'),
    'samu': layout('Voltage:2 SAMClock:3:10kHz'),
    'acp': layout('Voltage:2 ACPClock:3:10kHz'),
    'vq': layout('DeviceID:4 SustainableSOCPowerLimitLow:4:mW SustainableSOCPowerLimitHigh:4:mW DClk:4:10kHz EClk:4:10kHz DispSclk:4:10kHz DispConfig:1'),
    'state7': layout('EngineClockIndexHigh:1 EngineClockIndexLow:1 MemoryClockIndexHigh:1 MemoryClockIndexLow:1 PCIEGenLow:1 PCIEGenHigh:1 PCIELaneLow:1 PCIELaneHigh:1 Classification:2 CapsAndSettings:4 Classification2:2 Unused0:1 Unused1:1 Unused2:1 Unused3:1'),
    'mclk7': layout('VddcInd:1 Vddci:2 VddgfxOffset:2:mV:signed Mvdd:2:mV Mclk:4:10kHz Reserved:2'),
    'sclk7': layout('VddInd:1 VddcOffset:2:mV:signed Sclk:4:10kHz EdcCurrent:2 ReliabilityTemperature:1:degC CKSVOffsetandDisable:1'),
    'mm7': layout('VddcInd:1 VddgfxOffset:2:mV:signed DClk:4:10kHz VClk:4:10kHz EClk:4:10kHz AClk:4:10kHz SAMUClk:4:10kHz'),
    'voltage7': layout('Vdd:2 CACLow:2 CACMid:2 CACHigh:2'),
    'vce_state7': layout('VCEClockIndex:1 Flag:1 SCLKIndex:1 MCLKIndex:1'),
    'hard_limit7': layout('SCLKLimit:4:10kHz MCLKLimit:4:10kHz VddcLimit:2 VddciLimit:2 VddgfxLimit:2'),
    'pcie7': layout('PCIEGenSpeed:1 PCIELaneWidth:1 Reserved0:1 Reserved1:1'),
}


def width(fields):
    return sum(field.width for field in fields)


class Span:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def get(self, offset: int, size: int) -> bytes:
        if offset < 0 or size < 0 or offset + size > len(self.data):
            raise BiosError(f'PowerPlay range {offset:#x}+{size:#x} exceeds table size {len(self.data):#x}')
        return self.data[offset:offset + size]

    def integer(self, offset, size):
        return int.from_bytes(self.get(offset, size), 'little')


def extract_table(data: bytes) -> tuple[bytes, int]:
    if data[:2] == b'\x55\xaa':
        image = Image(data, strict=False)
        table = image.table('data', 15)
        return image.span(table['offset'], table['size']), table['offset']
    span = Span(data)
    size = span.integer(0, 2)
    if size < 4 or size != len(data):
        raise BiosError('Raw PowerPlay table length must match StructureSize')
    span.get(0, size)
    return data, 0


class Parser:
    def __init__(self, data) -> None:
        self.span = Span(data)
        self.sections = {}
        self.starts = {len(data)}
        self.header_size = 0

    def register(self, values) -> None:
        for name, value in values.items():
            if name.endswith('Offset') and name not in ('BootClockInfoOffset', 'BootNonClockInfoOffset', 'UlvVoltageOffset') and value:
                if value < self.header_size:
                    raise BiosError(f'{name} points inside the PowerPlay header')
                self.span.get(value, 0 if name == 'CustomThermalPolicyArrayOffset' and not values.get('NumCustomThermalPolicy') else 1)
                self.starts.add(value)

    def limit(self, offset, size) -> None:
        self.span.get(offset, size)
        end = min((start for start in self.starts if start > offset), default=len(self.span.data))
        if offset + size > end:
            raise BiosError(f'PowerPlay section at {offset:#x} overlaps next section at {end:#x}')

    def record(self, offset, size, fields):
        raw = self.span.get(offset, size)
        if width(fields) > size:
            raise BiosError(f'PowerPlay record size {size} is shorter than its layout ({width(fields)})')
        result = {'offset': offset, 'size': size, 'raw_hex': raw.hex(), 'fields': {}}
        cursor = offset
        for field in fields:
            value = int.from_bytes(self.span.get(cursor, field.width), 'little', signed=field.signed)
            item = {'offset': cursor, 'bits': field.width * 8, 'value': value}
            if field.unit:
                item['unit'] = field.unit
            if field.signed:
                item['signed'] = True
            if field.description:
                item['description'] = field.description
            result['fields'][field.name] = item
            cursor += field.width
        return result

    def fixed(self, name, offset, fields, size=None) -> dict:
        size = width(fields) if size is None else size
        self.limit(offset, size)
        record = self.record(offset, size, fields)
        self.sections[name] = {'offset': offset, 'size': size, 'raw_hex': record['raw_hex'], 'records': [record]}
        return {key: field['value'] for key, field in record['fields'].items()}

    def unknown(self, name, offset, revision=None) -> None:
        end = min(start for start in self.starts if start > offset)
        section = {'offset': offset, 'size': end - offset, 'raw_hex': self.span.get(offset, end - offset).hex(), 'decoded': False, 'records': []}
        if revision is not None:
            section['revision'] = revision
        self.sections[name] = section

    def array(self, name, offset, fields, *, revision: bool = False, sized: bool = False, count=None):
        start = offset
        rev = self.span.integer(offset, 1) if revision else None
        offset += int(revision)
        prefix = []
        if revision:
            prefix.append(Field('RevId', 1))
        if count is None:
            count = self.span.integer(offset, 1)
            offset += 1
            prefix.append(Field('NumEntries', 1))
        entry_size = width(fields)
        if sized:
            entry_size = self.span.integer(offset, 1)
            offset += 1
            prefix.append(Field('EntrySize', 1))
        if entry_size == 0 and count:
            raise BiosError(f'{name} has zero-sized records')
        size = offset - start + count * entry_size
        self.limit(start, size)
        result = {'offset': start, 'size': size, 'raw_hex': self.span.get(start, size).hex(),
                  'count': count, 'entry_size': entry_size,
                  'header': self.record(start, offset - start, prefix),
                  'records': [self.record(offset + index * entry_size, entry_size, fields) for index in range(count)]}
        if revision:
            result['revision'] = rev
        self.sections[name] = result
        return start + size

    def revisioned_fixed(self, name, offset, layouts) -> None:
        revision = self.span.integer(offset, 1)
        if revision not in layouts:
            self.unknown(name, offset, revision)
            return
        fields = layouts[revision]
        available = min(start for start in self.starts if start > offset) - offset
        while width(fields) > available and fields[-1].name.startswith('Reserved'):
            fields = fields[:-1]
        self.fixed(name, offset, fields)
        self.sections[name]['revision'] = revision

    def parse_legacy(self) -> None:
        self.parse_pplib(legacy=True)

    def parse6(self) -> None:
        self.parse_pplib(legacy=False)

    def legacy_arrays(self, h) -> None:
        state, clock, nonclock = (h[key] for key in
                                 ('StateArrayOffset', 'ClockInfoArrayOffset', 'NonClockInfoArrayOffset'))
        if not self.header_size <= state < clock < nonclock < len(self.span.data):
            raise BiosError('Invalid fixed PowerPlay array ordering')
        state_size = h['StateEntrySize']
        if state_size < 2 or not h['NumStates']:
            raise BiosError('Fixed PowerPlay states require at least one clock and one state')
        if state + state_size * h['NumStates'] != clock:
            raise BiosError('Fixed PowerPlay state count does not match clock array offset')
        state_fields = (Field('NonClockInfoIndex', 1),) + tuple(
            Field(f'ClockInfoIndex{i}', 1) for i in range(state_size - 1))
        self.array('states', state, state_fields, count=h['NumStates'])
        # PPGen uses FormatID when present; older headers infer the discrete
        # R600/RV630 layout from one or three clock indices per state.
        asic = h.get('FormatID')
        if asic is None and state_size in (2, 4) and h['ClockInfoSize'] == 16:
            asic = 1
        clock_fields = RECORDS.get({1: 'r600_clock', 3: 'r600_clock',
                                   6: 'evergreen_clock', 8: 'evergreen_clock',
                                   9: 'evergreen_clock', 10: 'si_clock'}.get(asic, ''), ())
        for name, offset, end, size, fields in (
            ('clocks', clock, nonclock, h['ClockInfoSize'], clock_fields),
            ('nonclock', nonclock, min(start for start in self.starts if start > nonclock),
             h['NonClockSize'], RECORDS.get({12: 'nonclock12', 24: 'nonclock24'}.get(h['NonClockSize'], ''), ())),
        ):
            if not size or (end - offset) % size:
                raise BiosError(f'Invalid fixed PowerPlay {name} record size or array length')
            if width(fields) != size:
                fields = ()
            # These arrays have no count/size prefix; their extent is delimited
            # by the next table pointer, unlike format 6 arrays.
            count = (end - offset) // size
            self.limit(offset, end - offset)
            self.sections[name] = {
                'offset': offset, 'size': end - offset,
                'raw_hex': self.span.get(offset, end - offset).hex(),
                'count': count, 'entry_size': size,
                'records': [self.record(offset + i * size, size, fields) for i in range(count)],
            }
            if not fields:
                self.sections[name]['decoded'] = False

    def parse_pplib(self, *, legacy) -> None:
        self.header_size = self.span.integer(19, 2)
        if legacy and self.header_size == 0:
            self.header_size = 37
        if self.header_size < 37:
            raise BiosError('PPLIB header is shorter than 37 bytes')
        if legacy and self.header_size not in (37, 40, 46, 66, 88):
            raise BiosError(f'Unsupported fixed PowerPlay header size {self.header_size}')
        selected = []
        for field in PPLIB_HEADER:
            if width(selected) + field.width > self.header_size:
                break
            selected.append(field)
        self.span.get(0, self.header_size)
        h = self.fixed('header', 0, selected, self.header_size)
        self.register(h)
        ext = h.get('ExtendedHeaderOffset', 0)
        x = {}
        if ext:
            size = self.span.integer(ext, 2)
            if size < 10 or size % 2:
                raise BiosError('Invalid PPLIB extended header size')
            fields = EXTENDED[:3 + min((size - 10) // 2, 8)]
            x = self.fixed('extended_header', ext, fields, size)
            self.register(x)
        state_offset = h['StateArrayOffset']
        if legacy:
            self.legacy_arrays(h)
        if state_offset and not legacy:
            count = self.span.integer(state_offset, 1)
            cursor = state_offset + 1
            records = []
            for _ in range(count):
                levels = self.span.integer(cursor, 1)
                fields = layout('NumDPMLevels:1 NonClockInfoIndex:1') + tuple(Field(f'ClockInfoIndex{i}', 1) for i in range(levels))
                self.limit(state_offset, cursor - state_offset + width(fields))
                records.append(self.record(cursor, width(fields), fields))
                cursor += width(fields)
            self.sections['states'] = {'offset': state_offset, 'size': cursor - state_offset,
                'raw_hex': self.span.get(state_offset, cursor - state_offset).hex(), 'count': count,
                'header': self.record(state_offset, 1, layout('NumEntries:1')), 'records': records}
        clock = h['ClockInfoArrayOffset']
        if clock and not legacy:
            size = self.span.integer(clock + 1, 1)
            fields = RECORDS.get({16: 'si_clock', 9: 'ci_clock'}.get(size, ''), ())
            self.array('clocks', clock, fields, sized=True)
            if not fields:
                self.sections['clocks']['decoded'] = False
        nonclock = h['NonClockInfoArrayOffset']
        if nonclock and not legacy:
            size = self.span.integer(nonclock + 1, 1)
            fields = RECORDS.get({12: 'nonclock12', 24: 'nonclock24'}.get(size, ''), ())
            self.array('nonclock', nonclock, fields, sized=True)
            if not fields:
                self.sections['nonclock']['decoded'] = False
        for record in self.sections.get('states', {}).get('records', []):
            fields = record['fields']
            if fields['NonClockInfoIndex']['value'] >= self.sections.get('nonclock', {}).get('count', 0):
                raise BiosError('State references a missing nonclock record')
            for name, field in fields.items():
                if name.startswith('ClockInfoIndex') and field['value'] >= self.sections.get('clocks', {}).get('count', 0):
                    raise BiosError('State references a missing clock record')
        for pointer, name, kind in (
            ('VddcDependencyOnSCLKOffset', 'vddc_sclk_dependency', 'dependency'),
            ('VddciDependencyOnMCLKOffset', 'vddci_mclk_dependency', 'dependency'),
            ('VddcDependencyOnMCLKOffset', 'vddc_mclk_dependency', 'dependency'),
            ('MvddDependencyOnMCLKOffset', 'mvdd_mclk_dependency', 'dependency'),
            ('MaxClockVoltageOnDCOffset', 'dc_limits', 'dc_limit'),
            ('VddcPhaseShedLimitsTableOffset', 'phase_shedding', 'phase'),
            ('CACLeakageTableOffset', 'cac_leakage', 'cac_evv' if h['PlatformCaps'] & (1 << 23) else 'cac')):
            if h.get(pointer):
                self.array(name, h[pointer], RECORDS[kind])
        if h.get('CustomThermalPolicyArrayOffset'):
            self.array('thermal_policy', h['CustomThermalPolicyArrayOffset'], RECORDS['thermal_policy'], count=h['NumCustomThermalPolicy'])
        if h.get('FanTableOffset'):
            self.revisioned_fixed('fan', h['FanTableOffset'], {
                1: FAN_BASE, 2: FAN_BASE + FAN_MAX, 3: FAN_BASE + FAN_MAX + FAN_CONTROL,
                4: FAN_BASE + FAN_MAX + FAN_CONTROL, 5: FAN_BASE + FAN_MAX + FAN_CONTROL,
                6: FAN_BASE + FAN_MAX + FAN_CONTROL + FAN_RPM,
                7: FAN_BASE + FAN_MAX + FAN_CONTROL + FAN_RPM + layout('FanCurrentLow:2 FanCurrentHigh:2 FanRPMLow:2:rpm FanRPMHigh:2:rpm')})
        for pointer, prefix, kinds in [('VCETableOffset', 'vce', ('vce_clock', 'vce_limit', 'vce_state')),
                                        ('UVDTableOffset', 'uvd', ('uvd_clock', 'uvd_limit'))]:
            if x.get(pointer):
                offset = x[pointer]
                revision = self.span.integer(offset, 1)
                if revision != 0:
                    self.unknown(prefix, offset, revision)
                    continue
                self.fixed(prefix, offset, layout('RevId:1'))
                cursor = offset + 1
                for suffix, kind in zip(('clocks', 'limits', 'states'), kinds):
                    cursor = self.array(prefix + '_' + suffix, cursor, RECORDS[kind])
        for pointer, name, kind in [('SAMUTableOffset', 'samu', 'samu'), ('ACPTableOffset', 'acp', 'acp'),
                                     ('SclkVddgfxTableOffset', 'sclk_vddgfx_dependency', 'dependency'),
                                     ('VQBudgetingTableOffset', 'vq_budgeting', 'vq')]:
            if x.get(pointer):
                if self.span.integer(x[pointer], 1) == 0:
                    self.array(name, x[pointer], RECORDS[kind], revision=True)
                else:
                    self.unknown(name, x[pointer], self.span.integer(x[pointer], 1))
        if x.get('PowerTuneTableOffset'):
            self.revisioned_fixed('powertune', x['PowerTuneTableOffset'], {
                0: TUNE_BASE, 1: TUNE_BASE + TUNE_LIMIT + tuple(Field(f'Reserved{i}', 2) for i in range(6))})
        if x.get('PPMTableOffset'):
            self.revisioned_fixed('ppm', x['PPMTableOffset'], {0: layout('RevId:1 PpmDesign:1 CpuCoreNumber:2 PlatformTDP:4 SmallACPlatformTDP:4 PlatformTDC:4 SmallACPlatformTDC:4 ApuTDP:4 DGpuTDP:4 DGpuUlvPower:4 Tjmax:4')})

    def parse7(self) -> None:
        self.header_size = self.span.integer(5, 2)
        if self.header_size < width(PPTABLE_HEADER):
            raise BiosError('PPTABLE header is shorter than 77 bytes')
        h = self.fixed('header', 0, PPTABLE_HEADER, self.header_size)
        self.register(h)
        for pointer, name, kind in (
            ('StateArrayOffset', 'states', 'state7'), ('MclkDependencyTableOffset', 'mclk_dependency', 'mclk7'),
            ('SclkDependencyTableOffset', 'sclk_dependency', 'sclk7'), ('VddcLookupTableOffset', 'vddc_lookup', 'voltage7'),
            ('VddgfxLookupTableOffset', 'vddgfx_lookup', 'voltage7'), ('MMDependencyTableOffset', 'mm_dependency', 'mm7'),
            ('VCEStateTableOffset', 'vce_states', 'vce_state7'), ('HardLimitTableOffset', 'hard_limits', 'hard_limit7'),
            ('PCIETableOffset', 'pcie', 'pcie7')):
            if not h[pointer]:
                continue
            offset = h[pointer]
            revision = self.span.integer(offset, 1)
            fields = RECORDS[kind]
            if revision == 1 and kind in ('sclk7', 'pcie7'):
                fields += layout('SclkOffset:4:10kHz' if kind == 'sclk7' else 'PCIE_Sclk:4:10kHz')
            elif revision not in ((0, 1) if kind in ('state7', 'vce_state7') else (0,)):
                self.unknown(name, offset, revision)
                continue
            self.array(name, offset, fields, revision=True)
        if h['ThermalControllerOffset']:
            self.revisioned_fixed('thermal_controller', h['ThermalControllerOffset'], {0: layout('RevId:1') + THERMAL, 1: layout('RevId:1') + THERMAL})
        fan = FAN_BASE + FAN_MAX + FAN_CONTROL + FAN_RPM + FAN_ACOUSTIC
        if h['FanTableOffset']:
            self.revisioned_fixed('fan', h['FanTableOffset'], {
                **{revision: fan + layout('Reserved:2') for revision in range(8)},
                8: fan + FAN_GAINS + layout('Reserved:2'),
                9: fan + FAN_GAINS + layout('EnableZeroRPM:1 FanStopTemperature:1:degC FanStartTemperature:1:degC Reserved:2')})
        tune = TUNE_BASE + TUNE_LIMIT + TUNE_7
        if h['PowerTuneTableOffset']:
            self.revisioned_fixed('powertune', h['PowerTuneTableOffset'], {
                **{revision: tune + layout('Reserved0:2 Reserved1:2') for revision in range(3)},
                3: tune + TUNE_FIJI + layout('Reserved:2'),
                4: tune + TUNE_FIJI + layout('BoostPowerLimit:2:W CKS_LDO_REFSEL:1 HotSpotOnly:1 Reserved0:1 Reserved1:2')})
        if h['GPIOTableOffset']:
            self.revisioned_fixed('gpio', h['GPIOTableOffset'], {0: layout('RevId:1 VRHotTriggeredSclkDpmIndex:1 Reserved0:1 Reserved1:1 Reserved2:1 Reserved3:1 Reserved4:1')})
        if h['PPMTableOffset']:
            self.revisioned_fixed('ppm', h['PPMTableOffset'], {0: layout('RevId:1 PpmDesign:1 CpuCoreNumber:2 PlatformTDP:4 SmallACPlatformTDP:4 PlatformTDC:4 SmallACPlatformTDC:4 ApuTDP:4 DGpuTDP:4 DGpuUlvPower:4 Tjmax:4')})
        for record in self.sections.get('states', {}).get('records', []):
            for name, field in record['fields'].items():
                target = ('sclk_dependency' if name.startswith('EngineClockIndex') else
                          'mclk_dependency' if name.startswith('MemoryClockIndex') else None)
                if target and self.sections.get(target, {}).get('decoded', True):
                    if field['value'] >= self.sections.get(target, {}).get('count', 0):
                        raise BiosError(f'State {name} references a missing dependency record')


def read_document(data: bytes) -> dict:
    raw, offset = extract_table(data)
    span = Span(raw)
    version = (span.integer(2, 1), span.integer(3, 1))
    if version not in ((3, 1), (4, 1), (5, 1), (6, 1), (7, 1)):
        raise BiosError(f'Independent PowerPlay reader does not support format {version[0]}.{version[1]}')
    parser = Parser(raw)
    (parser.parse_legacy if version[0] < 6 else parser.parse6 if version[0] == 6 else parser.parse7)()
    if offset:
        constrain_powerplay(data, parser.sections)
    return {'format': SCHEMA,
            'diagnostics': Image(data, strict=False).diagnostics if offset else [],
            'source': {'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data), 'table_offset': offset},
            'table': {'sha256': hashlib.sha256(raw).hexdigest(), 'size': len(raw), 'format_revision': version[0],
                      'content_revision': version[1], 'raw_hex': raw.hex()},
            'sections': parser.sections}



REFERENCE_TARGETS = {
    ('mclk_dependency', 'VddcInd'): 'vddc_lookup',
    ('mm_dependency', 'VddcInd'): 'vddc_lookup',
    ('vce_states', 'VCEClockIndex'): 'mm_dependency',
    ('vce_states', 'SCLKIndex'): 'sclk_dependency',
    ('vce_states', 'MCLKIndex'): 'mclk_dependency',
    ('vce_limits', 'VCEClockInfoIndex'): 'vce_clocks',
    ('vce_states', 'VCEClockInfoIndex'): 'vce_clocks',
    ('uvd_limits', 'UVDClockInfoIndex'): 'uvd_clocks',
    ('gpio', 'VRHotTriggeredSclkDpmIndex'): 'sclk_dependency',
}


def validate_reference_edit(document, section_name, name, original, value) -> None:
    if value == original:
        return
    if section_name == 'sclk_dependency' and name == 'VddInd':
        raise BiosError('Editing SCLK voltage lookup indices is unsupported')
    target = REFERENCE_TARGETS.get((section_name, name))
    if section_name == 'states':
        if name == 'NonClockInfoIndex':
            target = 'nonclock'
        elif name.startswith('ClockInfoIndex'):
            target = 'clocks'
        elif name.startswith('EngineClockIndex'):
            target = 'sclk_dependency'
        elif name.startswith('MemoryClockIndex'):
            target = 'mclk_dependency'
    if section_name == 'vce_states' and name == 'ClockInfoIndex':
        if (value ^ original) & 0xc0:
            raise BiosError('Editing VCE memory P-state bits is unsupported')
        target = 'clocks'
        value &= 0x3f
    if target:
        section = document['sections'].get(target)
        if not section or not section.get('decoded', True) or 'count' not in section:
            raise BiosError(f'{name} reference target {target} is not decoded; editing is unsupported')
        if value >= section['count']:
            raise BiosError(f'{name} references a missing {target} record')


def identical(value: object, expected: object) -> bool:
    """Whether two JSON values serialize to the same bytes, which marshal does much faster than JSON.

    Types count: 1, True and 1.0 differ. So does key order, so False does not prove different JSON.
    """
    try:
        return marshal.dumps(value, 2) == marshal.dumps(expected, 2)
    except ValueError:
        return False


def write_table(data: bytes, document: dict, *, voltage_data: bytes | None = None,
                original: dict | None = None) -> bytes:
    """Apply fixed-width values, requiring all layout and source metadata intact.

    original is read_document(data), for callers that already hold it. Never take it from the document.
    """
    if original is None:
        original = read_document(data)
    if not isinstance(document, dict) or not isinstance(document.get('sections'), dict):
        raise BiosError('Malformed PowerPlay JSON document')
    proposed = dict(document, sections=dict(document['sections']))
    proposed.setdefault('diagnostics', original['diagnostics'])
    expected = dict(original, sections=dict(original['sections']))
    output = bytearray.fromhex(original['table']['raw_hex'])
    if proposed.get('format') != SCHEMA:
        raise BiosError('PowerPlay writes require an atombios-powerplay-v2 document')
    for section_name, section in original['sections'].items():
        edited = proposed['sections'].get(section_name, {})
        if identical(edited, section):
            del proposed['sections'][section_name], expected['sections'][section_name]
            continue
        # Only changed sections are copied, checked and compared below.
        edited = proposed['sections'][section_name] = copy.deepcopy(edited)
        voltage_section = copy.deepcopy(section)
        if original['source']['table_offset']:
            constrain_powerplay(data if voltage_data is None else voltage_data, {section_name: voltage_section})
        if not isinstance(edited, dict):
            raise BiosError('Malformed PowerPlay section')
        pairs = [(section.get('header'), edited.get('header'))]
        records = edited.get('records', [])
        if not isinstance(records, list) or len(records) != len(section['records']):
            raise BiosError('PowerPlay structural edits are unsupported')
        pairs.extend(zip(section['records'], records))
        for record, candidate in pairs:
            if record is None:
                continue
            if not isinstance(candidate, dict) or not isinstance(candidate.get('fields'), dict):
                raise BiosError('Malformed PowerPlay record')
            constraints = (voltage_section['records'][section['records'].index(record)]['fields']
                           if record in section['records'] else {})
            for name, field in record['fields'].items():
                entry = candidate['fields'].get(name)
                if not isinstance(entry, dict) or 'value' not in entry:
                    raise BiosError(f'Missing PowerPlay field {name}')
                value = entry['value']
                structural = (section_name in ('header', 'extended_header') and name.endswith('Offset') and name != 'UlvVoltageOffset') or name in {
                    'StructureSize', 'FormatRevision', 'ContentRevision', 'DataRevision', 'TableRevision',
                    'TableSize', 'FormatID', 'Size', 'RevId', 'NumEntries', 'EntrySize', 'NumStates', 'NumDPMLevels',
                    'StateEntrySize', 'ClockInfoSize', 'NonClockSize', 'NumCustomThermalPolicy'}
                if structural and value != field['value']:
                    raise BiosError(f'Structural field {name} cannot be edited')
                bits = field['bits']
                signed = field.get('signed', False)
                minimum = -(1 << (bits - 1)) if signed else 0
                maximum = (1 << (bits - int(signed))) - 1
                if type(value) is not int or not minimum <= value <= maximum:
                    raise BiosError(f'{name} must be an integer in {minimum}..{maximum}')
                if (section_name == 'header' and name == 'PlatformCaps' and
                        original['table']['format_revision'] == 6 and (value ^ field['value']) & (1 << 23)):
                    raise BiosError('PlatformCaps EVV discriminator cannot be edited')
                allowed = constraints.get(name, {}).get('allowed_values')
                if value != field['value'] and allowed is not None and value not in allowed:
                    raise BiosError(f'{name} must be one of {allowed}')
                validate_reference_edit(original, section_name, name, field['value'], value)
                output[field['offset']:field['offset'] + bits // 8] = value.to_bytes(bits // 8, 'little', signed=signed)
                entry['value'] = field['value']
                if 'description' in field:
                    entry.setdefault('description', field['description'])
                for key in ('choices', 'allowed_values'):
                    if key in field:
                        entry[key] = field[key]
                    else:
                        entry.pop(key, None)
    if (not identical(proposed, expected)
            and json.dumps(proposed, sort_keys=True) != json.dumps(expected, sort_keys=True)):
        raise BiosError('PowerPlay source or layout metadata changed; structural edits are unsupported')
    if expected['sections']:
        read_document(bytes(output))
    return bytes(output)


def canonicalize_table(data: bytes) -> bytes:
    """Serialize with PPGen-compatible layout rules in Python."""
    try:
        return legacy_backend.canonicalize_table(data)
    except ValueError as error:
        raise BiosError(str(error)) from error


def constrain_powerplay(data, sections) -> None:
    from ..atom_command_fields import constrain, gpio_voltage_domains

    domains = gpio_voltage_domains(data)
    for section, shape in sections.items():
        for record in shape['records']:
            for name, field in record['fields'].items():
                rail = {'Vddci': 4, 'Mvdd': 3}.get(name)
                if name == 'Voltage':
                    rail = {'vddci_mclk_dependency': 4, 'mvdd_mclk_dependency': 3}.get(section)
                if rail:
                    constrain(field, domains.get(rail))


def cli(argv, atomic_write):
    """Dispatch native fixed-width and Python legacy structural operations."""
    import argparse
    import json
    from pathlib import Path
    import sys
    if '--assembly' in argv:
        print('powerplay: --assembly is no longer supported; use the Python backend', file=sys.stderr)
        return 2
    parser = argparse.ArgumentParser(prog='radeation powerplay', description='Read PowerPlay JSON or apply fixed-width values; formats 3.1 through 7.1 use the independent parser')
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('read', 'write', 'format'):
        sub = commands.add_parser(name)
        sub.add_argument('input', type=Path)
        if name == 'write':
            sub.add_argument('document', type=Path)
        sub.add_argument('output', type=Path)
        sub.add_argument('--force', action='store_true')
        if name != 'read':
            sub.add_argument('--save-mode', choices=('lossless', 'ppgen'), default='lossless',
                             help='ppgen reproduces PPGen serialization using Python')
    args = parser.parse_args(argv)
    try:
        sources = [args.input] + ([args.document] if args.command == 'write' else [])
        if any(path.resolve() == args.output.resolve() or
               (args.output.exists() and path.samefile(args.output)) for path in sources):
            raise BiosError('Output must differ from input BIOS and JSON paths')
        data = args.input.read_bytes()
        raw, _ = extract_table(data)
        if data[:2] == b'\x55\xaa':
            for diagnostic in Image(data, strict=False).diagnostics:
                print(f'powerplay: {diagnostic}', file=sys.stderr)
        document = json.loads(args.document.read_text()) if args.command == 'write' else None
        legacy_document = isinstance(document, dict) and document.get('format') == 'atombios-powerplay-v1'
        if legacy_document or raw[2] not in (3, 4, 5, 6, 7):
            backend = legacy_backend
            if args.command == 'write':
                output = backend.write_table(data, document)
            elif args.command == 'read':
                output = (json.dumps(backend.read_document(data), indent=2) + '\n').encode()
            else:
                output = backend.canonicalize_table(data)
            atomic_write(args.output, output, args.force)
            return 0
        if args.command == 'read':
            output = (json.dumps(read_document(data), indent=2) + '\n').encode()
        elif args.command == 'write':
            output = write_table(data, json.loads(args.document.read_text()))
        else:
            read_document(data)
            output = raw
        if args.command != 'read' and args.save_mode == 'ppgen':
            output = canonicalize_table(output)
        atomic_write(args.output, output, args.force)
        return 0
    except (BiosError, ValueError, OSError, KeyError, TypeError, IndexError) as error:
        print(f'powerplay: {error}', file=sys.stderr)
        return 2
