"""Add or remove the driver that lets a Mac show a picture before Mac OS X loads. See docs/mac.md for the sources.

The driver is a PCI ROM image after the PC BIOS: Open Firmware code for PowerPC Macs, EFI code for Intel Macs.
"""
from pathlib import Path

from .precombios import mach64
from . import rabit
from .binary import BiosError
from .gcn import pci_images
from .project import firmware_codec
from .rabit_integrity import normalize

KEY = 'mac/driver'
# Values of the field. Any other value is the packed driver of a Mac ROM.
SOURCE, NONE, ENABLE_GOP = 'source', 'none', 'EnableGop'
LIMIT = 0x20000  # Cards map only the first 128 KB of their ROM.


def _word(data: bytes, offset: int, size: int = 2) -> int:
    return int.from_bytes(data[offset:offset + size], 'little')


def _split(data: bytes) -> list[bytes]:
    return [data[item['offset']:item['offset'] + item['size']] for item in pci_images(data)]


def _join(images: list[bytes], card: bytes) -> bytes:
    """Chain images, with the PCI ID of the card."""
    result = b''
    for number, source in enumerate(images, 1):
        image, pcir = bytearray(source), _word(source, 24)
        image[pcir + 4:pcir + 8] = card
        image[pcir + 21] = image[pcir + 21] & 127 | (number == len(images)) << 7
        if not sum(source) % 256:  # Apple's drivers end with a checksum.
            image[-1] = (image[-1] - sum(image)) & 255
        result += image
    return result


def _card(bios: bytes) -> bytes:
    return bios[_word(bios, 24) + 4:_word(bios, 24) + 8]


def _is_mac(image: bytes) -> bool:
    code_type = image[_word(image, 24) + 20]
    return code_type == 1 or code_type == 3 and b'GOP AMD' not in image[:256]  # AMD marks its UEFI driver for PCs.


def drivers(data: bytes) -> list[bytes]:
    return [image for image in _split(data) if _is_mac(image)]


def read_driver(data: bytes) -> str:
    """Return the field value for the Mac drivers of a ROM file."""
    if not (found := drivers(data)):
        raise BiosError('This ROM has no Mac driver. Choose the ROM of a Mac edition card.')
    return firmware_codec.pack(_join(found, _card(found[0])))


def _load(choice: str) -> list[bytes]:
    if choice == NONE:
        return []
    if choice == ENABLE_GOP:
        return _split((Path(__file__).parent / 'enablegop/EnableGop-1.1.rom').read_bytes())
    return _split(firmware_codec.unpack(choice))


def unsupported(data: bytes) -> str:
    """Return why the ROM cannot take a Mac driver, or an empty string."""
    try:
        bios = _split(data)[0]
    except BiosError as error:
        return f'The ROM file has no complete list of PCI images: {error}'
    if bios[_word(bios, 24) + 20] or _card(bios)[:2] != b'\x02\x10':
        return 'The ROM does not start with the PC BIOS of an ATI or AMD card'
    if 0x73a0 <= _word(_card(bios), 2) < 0x9000:
        return 'No Mac driver is known for RX 6000 and newer cards'
    return ''


def apply(data: bytes, choice: str) -> bytes:
    """Return the ROM with the chosen Mac driver in place of any it has."""
    if choice == SOURCE:
        return data
    if reason := unsupported(data):
        raise BiosError(reason)
    bios, *others = _split(data)
    uefi, added = [image for image in others if not _is_mac(image)], _load(choice)
    if not added and uefi == others:
        return data
    if choice == ENABLE_GOP and not uefi:
        raise BiosError('EnableGop needs a ROM with a UEFI driver')
    size = len(bios)
    end = size + sum(map(len, others))
    tail = data[end:LIMIT]
    if tail[:4] == b'\x55\xaa\xff\xff':
        tail = b'\xff\xff' + tail[2:]  # An empty header follows some 64 KB images.
    used = tail.lstrip(b'\0\xff')
    room = free = end + len(tail) - len(used) if used else LIMIT

    # HD 4000 to HD 6000 cards with GDDR5 keep memory controller code after the images. It may move up.
    pointer = bios.find(b'MCuC') - 8
    code = b''
    if pointer >= 0 and size <= (start := _word(bios, pointer, 4)) < LIMIT:
        if added and data[start:start + 4] != b'MCuC':
            raise BiosError(f'This file lacks the memory controller code at {start:#x}. '
                            'Save the whole 128 KB ROM of the card.')
        if start == free:
            code = used.rstrip(b'\xff')
            room = LIMIT - len(code)

    needed = sum(map(len, added))
    if size + needed + sum(map(len, uefi)) > room and needed > 0x8000:
        uefi = []  # Apple's drivers replace it. EnableGop is smaller and needs it.
    images = _join(added + uefi, _card(bios))
    stop = size + len(images)
    if stop > room:
        raise BiosError(f'The driver needs {needed / 1024:g} KB, but this ROM has '
                        f'{max(0, room - stop + needed) // 512 / 2:g} KB free')

    result = bytearray(data.ljust(stop, b'\xff'))
    result[size:max(end, stop)] = images.ljust(end - size, b'\xff')
    if code and stop > free:
        result[stop:stop + len(code)] = code
        result[pointer:pointer + 4] = stop.to_bytes(4, 'little')
    last = _word(bios, 24) + 21
    result[last] = result[last] & 127 | (not images) << 7
    if result[:size] != bios:
        rage = mach64.supports(data)
        if not rage and rabit.supports(data):
            return normalize(bytes(result), data)
        checksum = size - 1 if rage else 0x21
        result[checksum] = (result[checksum] + sum(bios) - sum(result[:size])) & 255
    return bytes(result)
