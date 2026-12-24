"""Writable Navi 10 fields and the checks applied to their edits.

The scope is deliberately narrow. A field is writable when an existing Navi 10
tool writes the same bytes and the value is a plain limit or timing:

* GDDR6 straps: Red BIOS Editor 1.0.9 setters (tools/external/gcn_oracle/rbe.md).
* PowerPlay: MorePowerTool writes (tools/gcn_oracle/mpt_field_manifest.json).

Voltages, feature masks, overdrive capabilities, guard-band coefficients and
thermal limits stay locked, as does every other GPU generation.

These images carry an AMD RSA signature: PSP directory entry 5, for the VBIOS
image in entry 4. It cannot be regenerated. Its exact coverage and enforcement
are not established here, so a writable field is not a promise that a card boots.
"""
from collections.abc import Iterable
import re

from .binary import BiosError

DEVICE = 0x731f
SIGNATURE_NOTE = ('Edits update the legacy image checksum only. The AMD signature stored for the VBIOS image cannot be '
                  'regenerated, and whether a card accepts an edited image is not established by this tool.')

# Non-timing controls that differ between stock straps. Copying a strap needs them.
STRAP_CONTROLS = {'RLEHF', 'WREHF', 'PwrDownDly', 'ReceiverWait'}
_STRAP = re.compile(r'roms/0/memory_timings/straps/\d+/registers/\d+/gddr6/(\w+)')

_POLICY = {
    'smc_pptable/' + name for name in (
        'SocketPowerLimitAc/0', 'SocketPowerLimitDc/0', 'TdcLimitGfx', 'TdcLimitSoc',
        'FreqTableGfx/0', 'FreqTableGfx/1', 'FreqTableSocclk/0', 'FreqTableSocclk/1',
        'FreqTableUclk/0', 'FreqTableUclk/1', 'FreqTableUclk/2', 'FreqTableUclk/3',
        'DcModeMaxFreq/0', 'DcModeMaxFreq/1', 'DcModeMaxFreq/2',
        'FanStopTemp', 'FanStartTemp', 'FanPwmMin', 'FanAcousticLimitRpm', 'FanThrottlingRpm',
        'FanMaximumRpm', 'FanTargetTemperature', 'FanTargetGfxclk', 'FanZeroRpmEnable')
} | {
    f'power_saving_clock/{name}' for name in ('max/0', 'max/1', 'max/5', 'min/0', 'min/5')
} | {
    # Clock, power and fan limits. Entries 3, 5 and 7 are curve voltages.
    f'overdrive_table/{name}' for name in (
        'max/0', 'max/1', 'max/2', 'max/4', 'max/6', 'max/8', 'max/9', 'max/10', 'max/11',
        'min/9', 'min/10', 'min/11')
}

# Each group must stay in ascending order.
_ORDER = [
    ['smc_pptable/FreqTableGfx/0', 'smc_pptable/FreqTableGfx/1'],
    ['smc_pptable/FreqTableSocclk/0', 'smc_pptable/FreqTableSocclk/1'],
    [f'smc_pptable/FreqTableUclk/{i}' for i in range(4)],
    ['smc_pptable/FanStopTemp', 'smc_pptable/FanStartTemp'],
    ['smc_pptable/FanAcousticLimitRpm', 'smc_pptable/FanMaximumRpm'],
    ['smc_pptable/FanThrottlingRpm', 'smc_pptable/FanMaximumRpm'],
    *([f'power_saving_clock/min/{i}', f'power_saving_clock/max/{i}'] for i in (0, 1, 5)),
    *([f'overdrive_table/min/{i}', f'overdrive_table/max/{i}'] for i in (0, 1, 2, 4, 6, 8, 9, 10, 11)),
]
_MAXIMUM = {'smc_pptable/FanPwmMin': 100, 'smc_pptable/FanZeroRpmEnable': 1}
_ZERO_ALLOWED = {'smc_pptable/FanPwmMin', 'smc_pptable/FanZeroRpmEnable',
                 'smc_pptable/FanStopTemp', 'smc_pptable/FanStartTemp'}


def _policy_name(field: dict) -> str | None:
    parts = field['path'].split('/', 2)
    return parts[2] if parts[0] == 'powerplay' else None


def unlock(data: bytes | bytearray, instances: list, policies: list[dict], fields: Iterable[dict]) -> bool:
    """Mark the supported fields writable. Return whether there are any."""
    if len(instances) != 1:
        return False
    base, image, _ = instances[0]
    if base or image.u16(image.pcir + 4) != 0x1002 or image.u16(image.pcir + 6) != DEVICE:
        return False
    fields = list(fields)
    # A nonzero ID makes the driver use its own PowerPlay table, so ROM edits would do nothing.
    driver_table = next((f['value'] for f in fields if f['path'] == 'roms/0/FirmwareInfo/pplib_pptable_id'), None)
    policy = (driver_table == 0 and len(policies) == 1 and policies[0].get('family') == 'navi10'
              and 'smc_pptable' in policies[0]['decoded_sections'])
    found = False
    for field in fields:
        strap = _STRAP.fullmatch(field['path'])
        if strap:
            name = strap[1]
            writable = field['name'].startswith('t') or name in STRAP_CONTROLS
        else:
            writable = policy and _policy_name(field) in _POLICY
        if writable:
            field['editable'] = True
            field.pop('reason', None)
            found = True
    return found


def validate(fields: Iterable[dict], edits: dict[str, int]) -> None:
    """Reject edited PowerPlay values that contradict each other."""
    before = {name: f for f in fields if (name := _policy_name(f)) is not None}
    after = {name: edits.get(f['path'], f['value']) for name, f in before.items()}
    changed = {name for name, f in before.items() if f['path'] in edits}
    for name in changed:
        if not after[name] and before[name]['value'] and name not in _ZERO_ALLOWED:
            raise BiosError(f'{name} cannot be zero')
        if after[name] > _MAXIMUM.get(name, after[name]):
            raise BiosError(f'{name} must be at most {_MAXIMUM[name]}')
    for group in _ORDER:
        if changed.intersection(group):
            stock = [before[name]['value'] for name in group]
            values = [after[name] for name in group]
            if stock == sorted(stock) and values != sorted(values):
                raise BiosError(f"{' <= '.join(group)} must hold, got {values}")
