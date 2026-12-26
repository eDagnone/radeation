"""Add or remove the driver that lets a Mac show a picture before Mac OS X loads.

Macs ignore the PC BIOS at startup. They run a driver from another PCI ROM image after it: Open Firmware code on
PowerPC Macs, an EFI driver on Intel Macs. The PC BIOS stays in place, so the card keeps working in a PC.

This does what earlier tools and guides did, without fixed offsets:

* netkas.org: "make your own radeon HD 5770/5870/6870/6850 Mac ROM!" and fixrom.py, also used by Zeus.
* https://gist.github.com/b23prodtm/6c3815ad668e50082de590bcf8af8169 (makerom.sh for HD 7000 cards).
* https://github.com/acidanthera/OpenCorePkg/tree/master/Staging/EnableGop (vBiosInsert.sh).
* https://github.com/lyons88/rdn-fcode (mkrom.py for Open Firmware).
"""
from functools import lru_cache
from pathlib import Path

from .binary import BiosError
from .efi_compression import decompress
from .gcn import pci_images
from .project import firmware_codec

KEY = 'mac/driver'
# Values of the field. Any other value is the packed driver of a Mac ROM.
SOURCE, NONE, ENABLE_GOP = 'source', 'none', 'EnableGop'

LIMIT = 0x20000  # Cards map only the first 128 KB of their ROM for option ROM images.
OPEN_FIRMWARE, EFI = 1, 3
MACHINES = {0x14c: '32-bit EFI', 0x8664: '64-bit EFI', 0xebc: 'EFI byte code for 32-bit and 64-bit Macs'}


def _word(data, offset: int, size: int = 2) -> int:
    return int.from_bytes(data[offset:offset + size], 'little')


def _split(data: bytes) -> list[bytes]:
    return [data[item['offset']:item['offset'] + item['size']] for item in pci_images(data)]


@lru_cache(maxsize=16)
def _kind(image: bytes) -> str:
    """Return who an image is for: 'pc', 'forth', 'apple', 'helper' (another Mac driver) or 'unknown'."""
    code_type = image[_word(image, 24) + 20]
    if code_type == OPEN_FIRMWARE:
        return 'forth'
    if code_type != EFI:
        return 'pc'
    program = image[_word(image, 22):]
    try:
        program = decompress(program) if _word(image, 12) else program
    except BiosError:
        return 'unknown'
    if 'AMD GOP'.encode('utf-16le') in program:
        return 'pc'
    if 'ATY,'.encode('utf-16le') in program:
        return 'apple'
    return 'helper' if program[:2] == b'MZ' else 'unknown'


def _is_mac(image: bytes) -> bool:
    return _kind(image) in ('forth', 'apple', 'helper')


def _pci_id(image: bytes) -> str:
    pcir = _word(image, 24)
    return f'{_word(image, pcir + 4):04x}:{_word(image, pcir + 6):04x}'


def _describe(image: bytes) -> str:
    kind = _kind(image)
    name = 'Open Firmware driver' if kind == 'forth' else (
        ('Apple' if kind == 'apple' else 'Mac') + f" driver, {MACHINES.get(_word(image, 10), 'unknown EFI type')}")
    return f'{name}, {len(image) / 1024:g} KB'


def drivers(data: bytes) -> list[str]:
    """Describe the Mac drivers of a ROM."""
    try:
        return [_describe(image) for image in _split(data) if _is_mac(image)]
    except BiosError:
        return []


def label(choice: str) -> str:
    """Describe a value of the field."""
    names = {SOURCE: 'As in source BIOS', NONE: 'None', ENABLE_GOP: 'EnableGop 1.1'}
    return names.get(choice) or '; '.join(map(_describe, _load(choice)))


def other_cards(data: bytes, choice: str) -> list[str]:
    """Return the PCI IDs of a Mac ROM's drivers that differ from the card's."""
    if choice in (SOURCE, NONE, ENABLE_GOP):
        return []
    return sorted({_pci_id(image) for image in _load(choice)} - {_pci_id(data)})


def has_pc_uefi(data: bytes) -> bool:
    """Return whether the ROM has AMD's UEFI driver, which EnableGop needs."""
    try:
        return any(image[_word(image, 24) + 20] == EFI and _kind(image) == 'pc' for image in _split(data))
    except BiosError:
        return False


def read_driver(data: bytes) -> str:
    """Return the field value for the Mac drivers of a ROM file."""
    if data[:2] == b'MZ':
        raise BiosError('This is a bare EFI program. Convert it to a ROM image with EfiRom -ec first.')
    try:
        found = [image for image in _split(data) if _is_mac(image)]
    except BiosError as error:
        raise BiosError(f'This is not a ROM file: {error}') from error
    if not found:
        raise BiosError('This ROM has no Mac driver. Choose the ROM of a Mac edition card.')
    return firmware_codec.pack(b''.join(found))


def _load(choice: str) -> list[bytes]:
    if choice == ENABLE_GOP:
        return [(Path(__file__).parent / 'enablegop/EnableGop-1.1.rom').read_bytes()]
    data, images, offset = firmware_codec.unpack(choice), [], 0
    while offset < len(data):
        # The images may come from different places in a ROM, so ignore their last-image flags.
        size = _word(data, offset + _word(data, offset + 24) + 16) * 512
        images.append(data[offset:offset + size])
        if not size or len(images[-1]) != size or not _is_mac(images[-1]):
            raise BiosError('Invalid Mac driver')
        offset += size
    return images


def _link(image: bytes, card: bytes, last: bool) -> bytes:
    """Set the PCI ID and the last-image flag of an image."""
    result, pcir = bytearray(image), _word(image, 24)
    result[pcir + 4:pcir + 8] = card
    result[pcir + 21] = result[pcir + 21] & 127 | last << 7
    # Apple's images add up to zero. Keep that if the last byte is padding.
    program = _word(image, 22)
    end = (len(image) if not _word(image, 12) else program + 8 + _word(image, program, 4)
           ) if image[pcir + 20] == EFI else 0
    if not sum(image) % 256 and end < len(image):
        result[-1] = (result[-1] - sum(result)) & 255
    return bytes(result)


def _seal(data: bytearray, source: bytes, size: int) -> bytes:
    """Update the checksum of the PC BIOS after changes to its header."""
    from . import mach64, rabit
    if mach64.supports(source):
        checksum = size - 1
    elif rabit.supports(source):
        from .rabit_integrity import normalize
        return normalize(bytes(data), source)
    else:
        checksum = 0x21
    data[checksum] = (data[checksum] + sum(source[:size]) - sum(data[:size])) & 255
    return bytes(data)


def _memory_pointer(data: bytes, size: int) -> int | None:
    """Find the pointer to the GDDR5 controller code, which HD 4000 to HD 6000 ROMs keep after their images."""
    pointer = data.find(b'MCuC', 0, size) - 8
    if pointer < 0 or not size <= _word(data, pointer, 4) < LIMIT:
        return None
    if data[_word(data, pointer, 4):][:4] != b'MCuC':
        raise BiosError(f'This file lacks the memory controller code at {_word(data, pointer, 4):#x}. '
                        'Save the whole 128 KB ROM of the card.')
    return pointer


def _free_until(data: bytes, offset: int) -> int:
    """Return where erased space ends."""
    tail = data[offset:LIMIT]
    if tail[:4] == b'\x55\xaa\xff\xff':
        tail = b'\xff\xff' + tail[2:]  # An empty header follows some 64 KB images.
    rest = tail.lstrip(b'\0\xff')
    return offset + len(tail) - len(rest) if rest else LIMIT


def unsupported(data: bytes) -> str:
    """Return why the ROM cannot take a Mac driver, or an empty string."""
    try:
        first = pci_images(data)[0]
    except BiosError as error:
        return f'The ROM file has no complete list of PCI images: {error}'
    if first['code_type'] != 0 or data[first['pcir'] + 4:first['pcir'] + 6] != b'\x02\x10':
        return 'The ROM does not start with the PC BIOS of an ATI or AMD card'
    if 0x73a0 <= _word(data, first['pcir'] + 6) < 0x9000:
        return 'No Mac driver is known for RX 6000 and newer cards'
    return ''


def replaces_uefi(data: bytes, choice: str) -> bool:
    """Return whether adding a driver removes the PC UEFI driver for lack of space."""
    return has_pc_uefi(data) and not has_pc_uefi(apply(data, choice))


def apply(data: bytes, choice: str) -> bytes:
    """Return the ROM with the chosen Mac driver in place of any it has."""
    if choice == SOURCE:
        return data
    if reason := unsupported(data):
        raise BiosError(reason)
    images = pci_images(data)
    size, pcir, end = images[0]['size'], images[0]['pcir'], images[-1]['offset'] + images[-1]['size']
    card = data[pcir + 4:pcir + 8]
    others = _split(data)[1:]
    kept = [image for image in others if not _is_mac(image)]
    added = [] if choice == NONE else _load(choice)
    if not added and len(kept) == len(others):
        return data
    if choice == ENABLE_GOP and not has_pc_uefi(data):
        raise BiosError('EnableGop needs a ROM with a UEFI driver')

    free = _free_until(data, end)
    pointer = _memory_pointer(data, size) if added else None
    movable = pointer is not None and free == _word(data, pointer, 4)
    memory = data[free:len(data[:LIMIT].rstrip(b'\xff'))] if movable else b''
    space = free - size + ((LIMIT - free - len(memory)) // 512 * 512 if movable else 0)
    if sum(map(len, added + kept)) > space and all(_kind(image) == 'apple' for image in added):
        kept = []  # Apple's driver does not need the PC one. makerom.sh always replaces it.
    placed = added + kept
    stop = size + sum(map(len, placed))
    if stop - size > space:
        raise BiosError(f'The driver needs {sum(map(len, added)) / 1024:g} KB, but this ROM has '
                        f'{max(0, space - sum(map(len, kept))) / 1024:g} KB free')

    result = bytearray(data.ljust(stop, b'\xff'))
    if movable and stop > free:
        # Make room as the netkas.org guide does: move the controller code up and update its pointer.
        result[free:stop + len(memory)] = b'\xff' * (stop - free) + memory
        result[pointer:pointer + 4] = stop.to_bytes(4, 'little')
    result[size:max(end, stop)] = b''.join(
        _link(image, card, index == len(placed)) for index, image in enumerate(placed, 1)).ljust(max(end, stop) - size, b'\xff')
    result[pcir + 21] = result[pcir + 21] & 127 | (not placed) << 7
    return _seal(result, data, size)
