"""Early ATOM PowerPlay 2.1 and 3.1 states and RaBiT clock normalization."""
from ..atombios.voltages import lowest_core_step
from ..binary import BiosError


def parse_states(data, image, add, table, device_class):
    records = []
    voltage = next((item for item in image.tables
                    if (item['kind'], item['index']) == ('data', 25)), None)
    voltage_count = None
    voltage_base = voltage_step = None
    if voltage:
        base = table('ASIC_VDDC_Info', voltage['offset'], voltage['size'],
                     format=voltage['format'], revision=voltage['revision'])
        if (voltage['format'], voltage['revision']) == (1, 1) and voltage['size'] >= 11:
            voltage_count = data[base + 8]
            if data[base + 9] != 1 or not voltage_count:
                voltage_count = None
            else:
                voltage_base, voltage_step = int.from_bytes(data[base + 4:base + 6], 'little') * 50, data[base + 10]
    pp = next((item for item in image.tables
               if (item['kind'], item['index']) == ('data', 15)), None)
    if pp:
        if (pp['format'], pp['revision']) not in ((2, 1), (3, 1)) or pp['size'] < 10:
            raise BiosError('Only early PowerPlay 2.1 and 3.1 are supported by the RaBiT parser')
        base = table('PowerPlayInfo', pp['offset'], pp['size'], format=pp['format'], revision=1)
        stride, count = data[base + 8:base + 10]
        if pp['format'] == 3 and pp['size'] == 10 + 22 * count:
            stride = 22  # The header gives 21, without the VDDCI step at the end of each record.
        if stride < 21 or 10 + stride * count > pp['size']:
            raise BiosError('PowerPlay records exceed their containing table')
        for index in range(count):
            record = base + 10 + index * stride
            records.append(record)
            group = f'PowerPlay state {index}'
            path = f'powerplay.{index}.'
            add(path + 'misc', group, 'Miscellaneous flags', record, 4, editable=False,
                reason='Flags select the default state and voltage interpretation; independent edits require state validation.')
            active = bool(data[record + 19])
            for name, relative in (('sclk', 8), ('mclk', 12)):
                add(path + name, group, name.upper(), record + relative, 4,
                    unit='10 kHz', editable=active,
                    description='State clock, rounded to the nearest 5 MHz.')
            index_field = add(path + 'voltage_index', group, 'Voltage index',
                              record + 16, 1,
                              editable=active and voltage_count is not None
                              and bool(data[record] & 0x80))
            if voltage_count is not None:
                index_field['maximum'] = voltage_count - 1
                if lowest := lowest_core_step(image, device_class):
                    index_field['minimum'] = min(lowest, index_field['value'])
                if index_field['value'] >= voltage_count:
                    raise BiosError('PowerPlay voltage index exceeds the voltage table')
                derived = add(path + 'voltage_mv', group, 'Core voltage',
                              record + 16, 1, unit='mV', editable=False,
                              reason='Derived from voltage table and voltage index; edit voltage_index.',
                              description='Derived from the voltage table and voltage index')
                derived['value'] = voltage_base + index_field['value'] * voltage_step
            add(path + 'minimum_temperature', group, 'Minimum Temperature',
                record + 18, 1)
            temperature = add(path + 'maximum_temperature', group, 'Maximum Temperature',
                              record + 19, 1, editable=active)
            if active:
                temperature['allowed_values'] = list(range(1, 256))
            else:
                temperature['reason'] = 'Zero marks an inactive state and terminates RaBiT clock normalization; state activation requires coordinated edits.'
            lanes = add(path + 'pcie_lanes', group, 'Pcie Lanes', record + 20, 1,
                        editable=data[record + 20] in (1, 2, 4, 8, 16))
            lanes['allowed_values'] = [1, 2, 4, 8, 16]
            if not lanes['editable']:
                lanes['reason'] = 'Unknown or inactive PCIe lane count encoding; preserve it until its interpretation is known.'
    return records


def normalize_clocks(result, records, clock) -> None:
    default = None
    for record in records:
        if not result[record + 19]:
            break
        for relative in (8, 12):
            offset = record + relative
            value = int.from_bytes(result[offset:offset + 4], 'little')
            rounded = (value + 250) // 500 * 500
            if rounded > 0xffffffff:
                raise BiosError('RaBiT PowerPlay clock rounding exceeds its storage width')
            result[offset:offset + 4] = rounded.to_bytes(4, 'little')
        if int.from_bytes(result[record:record + 4], 'little') & 0x08000000:
            default = record
    if default is not None:
        result[clock + 52:clock + 56] = result[default + 8:default + 12]
