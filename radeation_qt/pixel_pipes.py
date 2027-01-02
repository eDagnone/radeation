"""The section of the Unlocking page that disables or enables groups of pixel pipes."""
from __future__ import annotations

from radeation_cli.pixel_pipes import KEY

from .document import EditorDocument
from .unlocking import SwitchSection


class PixelPipes(SwitchSection):
    title = 'Pixel pipes'

    def __init__(self, document: EditorDocument) -> None:
        super().__init__(document)
        self.groups = document.by_key[KEY].entry['bits']
        self.add_all()
        self.add_switches(KEY, [f'Pipes {4 * group}–{4 * group + 3}' for group in range(self.groups)])

    @classmethod
    def applies(cls, document: EditorDocument) -> bool:
        return KEY in document.by_key

    def summary(self, masks: dict[str, int]) -> str:
        return f'{4 * (self.groups - masks[KEY].bit_count())} of {4 * self.groups} on'
