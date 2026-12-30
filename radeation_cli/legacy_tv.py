"""Read-only display and capture evidence for early ATI ROMs."""

# xf86-video-ati 6.9.0, src/pcidb/ati_pciids.csv (Nointtvout).
INTERNAL_DAC = {0x4966, 0x4150, 0x4e44, 0x4e45, 0x4e48, 0x5b60, 0x5b62, 0x5b63}
EXTERNAL = {0x5144, 0x514c, 0x4242}
TV_CLOCKS = ('29.49893 MHz', '28.63636 MHz', '14.31818 MHz', '27 MHz')
INPUTS = ('Unused', 'Tuner', 'Composite', 'S-Video')


def legacy_hardware(data: bytes, layout: dict) -> dict[str, str]:
    """Use validated directory locations and ignore absent or unfamiliar records."""
    size = min(len(data), layout['pci_images'][0]['size'])
    header = layout['header']
    pcir = layout['pci_images'][0]['pcir']
    details = {}

    def word(offset: int) -> int:
        return int.from_bytes(data[offset:offset + 2], 'little')

    def record(offset: int, width: int) -> bytes:
        return data[offset:offset + width] if 0 < offset <= size - width else b''

    if layout['kind'] in ('COMBIOS', 'RAGE128'):
        tv = record(word(header + 0x32), 12)
        if tv[:3] != b'$TV' or tv[3:6] not in (b'\x01\x0c\0', b'\x03\x11\0'):
            return details
        # radeon_combios_get_tv_info reads bits 3:2 when the TV marker is T.
        # The BIOS changes N to T at startup, so N only means that this did not happen yet.
        if tv[6] in b'TN':
            details['Output clock'] = TV_CLOCKS[(tv[9] >> 2) & 3]
            details['TV table'] = 'TV set up (T)' if tv[6] == ord('T') else 'Set up at startup (N)'
        device = word(pcir + 6)
        if device in INTERNAL_DAC:
            details['Output encoder'] = 'Internal TV DAC'
        elif device in EXTERNAL:
            details['Output encoder'] = 'External encoder required'
        if layout['header_size'] < 0x3a:
            return details
        # X.Org RADEONPreInitInt10 / MM_TABLE: pointer addresses the payload,
        # with the revision and payload length immediately before it.
        target = word(header + 0x38)
        table = record(target - 2, 14)
        if table[:2] != b'\x01\x0c':
            return details
        config = table[2:]
    else:
        # ATOM_MULTIMEDIA_CAPABILITY_INFO and ATOM_MULTIMEDIA_CONFIG_INFO.
        master = word(header + 0x20)
        if word(master) < 10:
            return details
        cap = record(word(master + 6), 12)
        if cap[:4] in (b'\x0c\0\x01\x01', b'\x0c\0\x02\x01') and cap[4:8] == b'$ATI':
            encoder = cap[9] & 15
            details['Output encoder'] = {0: 'No TV output', 4: 'Rage Theater', 5: 'Built-in encoder'}.get(
                encoder, f'Unknown (code {encoder})')
            clock = (cap[9] >> 4) & 7
            details['Output clock'] = {0: 'Not installed', 1: '28.63636 MHz', 2: '29.49893 MHz',
                                       3: '27 MHz', 4: '14.31818 MHz'}.get(clock, f'Unknown (code {clock})')
        table = record(word(master + 8), 20)
        if table[:8] != b'\x14\0\x01\x01$MMT':
            return details
        config = table[8:]

    # xf86-video-ati radeon_mm_i2c.c tuner IDs and radeon_video.c port types.
    tuner = config[0] & 31
    decoder = config[5] & 15
    crystal = config[5] >> 4
    details['Tuner'] = {0: 'None declared', 29: 'Microtuner MT2032', 30: 'Microtuner MT2032'}.get(
        tuner, f'Unknown (code {tuner})')
    details['Video decoder'] = {0: 'None declared', 6: 'Rage Theater family'}.get(
        decoder, f'Unknown (code {decoder})')
    if decoder:
        details['Decoder crystal'] = {4: '28.63636 MHz', 5: '29.49893 MHz', 6: '27 MHz'}.get(
            crystal, f'Unknown (code {crystal})')
    for index, port in enumerate(config[7:12]):
        if port & 3:
            details[f'Input {index}'] = INPUTS[port & 3]
    return details
