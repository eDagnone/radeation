"""Command repair for damaged ATOMBIOS images and compatibility saves.

The repair retains each command's sequential instruction prefix and packs
commands in directory order when damaged commands force a rebuild.
Unknown instructions other than the observed erased bytes are not repaired.
"""
from .atombios.disasm import decode_instruction
from .binary import BiosError, Image


def repair_commands(data: bytes) -> tuple[bytes, int]:
    image = Image(data, strict=False)
    if any(t['kind'] != 'command' for t in image.invalid_tables):
        raise BiosError('Cannot repair invalid data tables')
    master = image.u16(image.header + 30)
    slots = range(master + 4, master + image.u16(master), 2)
    commands = [(slot, image.u16(slot)) for slot in slots if image.u16(slot)]
    if not commands:
        raise BiosError('No commands to repair')
    start = min(offset for _, offset in commands)
    protected = [(image.header, image.u16(image.header)), (image.pcir, 24)]
    for displacement in (30, 32):
        directory = image.u16(image.header + displacement)
        if directory:
            protected.append((directory, image.u16(directory)))
    protected.extend((t['offset'], t['size']) for t in image.tables if t['kind'] == 'data')
    if any(offset + size > start for offset, size in protected):
        raise BiosError('Command repair requires commands after the data tables and directories')
    result = bytearray(data)
    cursor = start
    relocated = {}
    for slot, offset in commands:
        if offset in relocated:
            result[slot:slot + 2] = relocated[offset].to_bytes(2, 'little')
            continue
        header = image.span(offset, 6)
        declared = int.from_bytes(header[:2], 'little')
        raw = data[offset:min(offset + max(declared, 6), image.image_size)]
        length = 6
        while length < len(raw):
            if raw[length] in (0, 255):
                break
            try:
                length += decode_instruction(raw, length)['size']
            except (BiosError, IndexError) as exc:
                raise BiosError(f'Unverified command repair at {offset + length:#x}: {exc}') from exc
        payload = bytearray(raw[:length])
        payload[:2] = length.to_bytes(2, 'little')
        payload[5] &= 0x7f
        if cursor + length > min(image.image_size, 65536):
            raise BiosError('Repaired commands exceed the legacy image')
        relocated[offset] = cursor
        result[slot:slot + 2] = cursor.to_bytes(2, 'little')
        result[cursor:cursor + length] = payload
        cursor += length
    used_length = (cursor + 511) // 512 * 512
    if used_length > image.image_size:
        raise BiosError('Repaired command padding exceeds the legacy image')
    result[cursor:used_length] = b'\xff' * (used_length - cursor)
    return bytes(result), used_length
