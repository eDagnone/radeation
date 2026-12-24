"""Read-only TV evidence from the opened ROM, separate from proposed edits."""

from collections.abc import Iterable, Mapping

from .document import FieldBinding

CAP = 'other/multimedia_capability_info_table/'
CONFIG = 'other/multimedia_config_info_table/'
OUTPUTS = ('features.tv_enabled', 'displays/support/tv1_support', 'displays/support/tv2_support')
DEFAULTS = ('tv.standard', 'displays/tv/standard', 'other/tv_standard/bootup_tv_standard')


def choice(binding: FieldBinding, value: object) -> str:
    return next((c['label'].strip() for c in binding.entry.get('choices', [])
                 if c['value'] == value), f'Unknown ({value})')


def hardware_report(fields: Mapping[str, FieldBinding], flags: Iterable[FieldBinding],
                    legacy: Mapping[str, str] | None = None
                    ) -> tuple[list[tuple[str, str]], dict[str, list[str]], list[str]]:
    def original(key: str) -> object:
        b = fields.get(key)
        return b.original if b else None

    def label(key: str) -> str:
        return choice(fields[key], original(key)) if original(key) is not None else 'Unknown'

    outputs = [fields[k] for k in OUTPUTS if original(k) is not None]
    enabled = any(b.original for b in outputs)
    encoder = original(CAP + 'tv_out_info')
    crystal = original(CAP + 'video_out_crystal_frequency')
    dac = label('displays/devices/tv1_encoder_1')
    connector = label('displays/devices/tv1_connector')
    route = [label(CAP + 'tv_out_info')]
    if not dac.lower().startswith('unknown'):
        route.append(dac)
    details = [('Output encoder', ' · '.join(route)), ('Connector', connector),
               ('Output clock', label(CAP + 'video_out_crystal_frequency'))]
    if original('features.vivo_enabled') is not None and (
            original('features.vivo_enabled') or fields['features.vivo_enabled'].editable):
        details.append(('VIVO', label('features.vivo_enabled')))
    for key, title in [('tuner_type', 'Tuner'), ('video_decoder_type', 'Video decoder')]:
        if original(CONFIG + key) is not None:
            details.append((title, label(CONFIG + key)))
    if original(CONFIG + 'video_decoder_type'):
        details.append(('Decoder crystal', label(CONFIG + 'video_standard_crystal')))
    for i in range(4):
        key = CONFIG + f'video_input{i}_type'
        if original(key):
            details.append((f'Input {i}', label(key)))

    if legacy:
        details = list((dict(details) | legacy).items())

    # Linux radeon/atombios_encoders.c maps these to explicit TVEncoderControl
    # requests. A programmable route is evidence of possibility, not board testing.
    programmable = (enabled and encoder == 5 and crystal != 0 and
                    dac.upper().endswith(('DAC1', 'DAC2')) and
                    not connector.lower().startswith('unknown') and
                    original('firmware/tables/commands/tvencodercontrol') == 'Enabled')
    candidates = {'NTSC', 'NTSC-J', 'PAL', 'PAL-M', 'PAL-60', 'PAL-CN', 'SECAM'}
    conflict = encoder == 0 or crystal == 0
    groups = {}
    warnings = []
    if legacy and legacy.get('TV table') == 'No TV marker (N)':
        warnings.append('The TV table lacks the T marker used by Radeon drivers to detect an output.')
    if conflict:
        warnings.append('Hardware conflict — the BIOS reports no TV output or no installed TV clock.')
    if outputs and not enabled:
        warnings.append('TV output was disabled in the opened BIOS. Check the physical connector and routing.')
    elif outputs and not any(b.value for b in outputs):
        warnings.append('TV output is disabled. Changing the standard alone may have no effect.')
    default = next((fields[k] for k in DEFAULTS if k in fields and fields[k].value is not None), None)
    selected = choice(default, default.value).replace('-', '') if default else ''
    for b in flags:
        name = b.name.removeprefix('Support ')
        if b.original:
            status = 'Factory supported'
        elif conflict:
            status = 'Hardware conflict'
        elif programmable and name in candidates:
            status = 'Potentially supported'
        else:
            status = 'Unknown'
        groups.setdefault(status, []).append(name)
        is_default = selected == name.replace('-', '')
        if is_default and not b.value:
            warnings.append(f'{name} is the default but its support box is clear.')
        if not b.original and (b.value or is_default):
            warnings.append(f'{name} was absent from the original support list. Verify it on the card.')
    return details, groups, warnings
