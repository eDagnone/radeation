"""Bounds-checked ATOM ROM containers and compatibility save normalization."""
from __future__ import annotations

import datetime as dt
from functools import cached_property
import hashlib
import struct

DATA_TABLE_NAMES = (
    'UtilityPipeLine', 'MultimediaCapabilityInfo', 'MultimediaConfigInfo',
    'StandardVESA_Timing', 'FirmwareInfo', 'PaletteData', 'LCD_Info',
    'DIGTransmitterInfo', 'AnalogTV_Info', 'SupportedDevicesInfo', 'GPIO_I2C_Info',
    'VRAM_UsageByFirmware', 'GPIO_Pin_LUT', 'VESA_ToInternalModeLUT',
    'ComponentVideoInfo', 'PowerPlayInfo', 'CompassionateData', 'SaveRestoreInfo',
    'PPLL_SS_Info', 'OemInfo', 'XTMDS_Info', 'MclkSS_Info', 'Object_Header',
    'IndirectIOAccess', 'MC_InitParameter', 'ASIC_VDDC_Info', 'ASIC_InternalSS_Info',
    'TV_VideoMode', 'VRAM_Info', 'MemoryTrainingInfo', 'IntegratedSystemInfo',
    'ASIC_ProfilingInfo', 'VoltageObjectInfo', 'PowerSourceInfo',
)


class BiosError(ValueError):
    pass


class Image:
    def __init__(self, data: bytes, *, strict: bool = True) -> None:
        self.data = bytes(data)
        if len(data) < 512 or len(data) > 16 * 1024 * 1024:
            raise BiosError('ROM length must be between 512 bytes and 16 MiB')
        if data[:2] != b'\x55\xaa':
            raise BiosError('missing option ROM signature 55 AA')
        self.image_size = len(data)
        self.pcir = self.u16(0x18)
        if self.span(self.pcir, 4) != b'PCIR':
            raise BiosError('missing PCIR signature')
        self.image_size = self.u16(self.pcir + 0x10) * 512
        if not self.image_size:
            raise BiosError('declared PCI image size is zero')
        if self.image_size > len(data):
            self.image_size = len(data)
        self.span(self.pcir, 0x16)
        self.header = self.u16(0x48)
        header_size = self.u16(self.header)
        if header_size < 36:
            raise BiosError('invalid ATOM ROM header length')
        self.span(self.header, header_size)
        if data[self.header + 4:self.header + 8] not in (b'ATOM', b'MOTA'):
            raise BiosError('missing ATOM ROM header')
        self.invalid_tables = []
        self.tables = []
        for kind, slot in (('command', 30), ('data', 32)):
            master = self.u16(self.header + slot)
            if not master:
                continue
            size = self.u16(master)
            self.span(master, size)
            if size < 4 or size % 2:
                raise BiosError(f'invalid {kind} master table length')
            for index in range((size - 4) // 2):
                offset = self.u16(master + 4 + index * 2)
                if not offset:
                    continue
                length = None
                try:
                    length = self.u16(offset)
                    if length < 4:
                        raise BiosError('length is smaller than the table header')
                    self.span(offset, length)
                except BiosError as exc:
                    reason = f'invalid {kind} table {index}: {exc}'
                    if strict:
                        raise BiosError(reason) from exc
                    self.invalid_tables.append(dict(kind=kind, index=index, offset=offset,
                                                    size=length, reason=reason))
                    continue
                self.tables.append(dict(kind=kind, index=index, offset=offset,
                    size=length, format=data[offset + 2], revision=data[offset + 3],
                    name=DATA_TABLE_NAMES[index] if kind == 'data' and index < len(DATA_TABLE_NAMES) else f'{kind}_{index}'))

    @cached_property
    def diagnostics(self) -> list[str]:
        """Found on demand, since summing the ROM costs more than reading its directories."""
        result = []
        declared = self.u16(self.pcir + 0x10) * 512
        if declared > len(self.data):
            result.append(f'declared PCI image size {declared:#x} exceeds ROM length {len(self.data):#x}')
        checksum = sum(self.data[:self.image_size]) & 255
        if checksum:
            result.append(f'option ROM checksum mismatch: {checksum:#04x}')
        return result + [table['reason'] for table in self.invalid_tables]

    def span(self, offset: int, size: int) -> bytes:
        if offset < 0 or size < 0 or offset + size > self.image_size:
            raise BiosError(f'ROM range {offset:#x}+{size:#x} is outside the legacy PCI image')
        return self.data[offset:offset + size]

    def command(self, index: int) -> tuple[int, bytes]:
        """Return the offset and bytes of a command table, or 0 and no bytes if it is absent."""
        table = next((t for t in self.tables if (t['kind'], t['index']) == ('command', index)), None)
        return (table['offset'], self.span(table['offset'], table['size'])) if table else (0, b'')

    def u16(self, offset: int) -> int:
        return int.from_bytes(self.span(offset, 2), 'little')

    def layout(self) -> str:
        """Identity of table placement, lengths and revisions, excluding values."""
        import json
        shape = [self.header, self.pcir, self.tables]
        return hashlib.sha256(json.dumps(shape, sort_keys=True).encode()).hexdigest()

    def table(self, kind: str, index: int) -> dict:
        for table in self.tables:
            if table['kind'] == kind and table['index'] == index:
                return table
        for table in self.invalid_tables:
            if table['kind'] == kind and table['index'] == index:
                raise BiosError(table['reason'])
        raise BiosError(f'{kind} table {index} is absent')


def normalize_save(data: bytes, timestamp: dt.datetime, *, output_size: int | None = None,
                   firmware_revision: int | None = None, used_length: int | None = None) -> bytes:
    """Normalize the legacy image size and checksum before saving."""
    image = Image(data, strict=False)
    size = output_size if output_size is not None else len(data)
    if size <= 0 or size > 65536 or size % 512:
        raise BiosError('Compatibility save size must be a multiple of 512 up to 64 KiB')
    declared_size = ((used_length + 511) // 512 * 512) if used_length is not None else data[2] * 512
    if not declared_size or declared_size > len(data):
        raise BiosError('Declared ROM size lies outside the input')
    result = bytearray(data[:min(size, declared_size)].ljust(size, b'\0'))
    result[0x50:0x50 + 18] = timestamp.strftime('%m/%d/%y,%H:%M:%S').encode('ascii') + b'\0'
    result[2] = (size // 512) & 255
    struct.pack_into('<H', result, image.pcir + 0x10, size // 512)
    config = image.u16(image.header + 14)
    if config + 28 >= size:
        raise BiosError('configuration checksum lies outside output image')
    result[config + 28] = 0
    fw = image.table('data', 4)
    if fw['format'] > 1:
        if firmware_revision is None:
            raise BiosError('Firmware revision seed is required for compatibility saves')
        # MSVCRT srand(time(NULL)); first rand(), masked to four bits.
        epoch = int(timestamp.timestamp())
        nibble = (((epoch * 214013 + 2531011) & 0xffffffff) >> 16) & 15
        base = firmware_revision.to_bytes(4, 'little')
        n = nibble << 4
        result[fw['offset'] + 36:fw['offset'] + 40] = bytes((
            (base[0] - n // 8) & 255, (base[1] + n // 4) & 255,
            (base[2] - n // 2) & 255, base[3] | n))
    result[0x21] = 0
    result[0x21] = -sum(result) & 255
    return bytes(result)
