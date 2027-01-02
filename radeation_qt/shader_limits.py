"""The section of the Experimental page that removes the shader limits of a BIOS."""
from __future__ import annotations

from PySide6.QtWidgets import QCheckBox

from radeation_cli.shader_limits import DOUBLE, UNITS, Limit, limits, shaders

from .document import EditorDocument
from .experimental import Section

NOTE = '''This BIOS limits the GPU each time the card starts. The limits below are not part of the chip, so an edited \
BIOS can remove them. There is no known report of a card where these edits worked.'''
UNITS_NOTE = '''The GPU has {total} compute units in each of its 4 shader engines. At startup, this BIOS turns off \
working units until {limit} are left in each engine. It cannot turn on units that fuses in the chip turned off, so the \
result depends on your card:'''
UNITS_RISK = '''<b>Check your card first.</b> The CUINFO tool lists hardware and software locks. Only software locks \
can be removed. At least one R9 285 owner found 4 hardware locks, which is the "no gain" row.<br><br>\
<b>Risk:</b> AMD may have turned off a unit because it is faulty. Using it can cause wrong colors, crashes, or a black \
screen when the driver loads. The card also draws more power.'''
DOUBLE_NOTE = '''Double precision is used by scientific software, not by games. If the fuses in the chip set no \
rate, this BIOS sets 1/8 of the single precision speed:'''
DOUBLE_RISK = '''<b>Not known:</b> whether the fuses of your card already set the rate, and whether the Windows driver \
sets it again. In both cases nothing changes. The FirePro W9100 has the same GPU and runs at 1/2.<br><br>\
<b>Risk:</b> low for games. Double precision software draws more power at the higher rate.'''


class ShaderLimits(Section):
    title = 'Shader limits'

    def __init__(self, document: EditorDocument) -> None:
        super().__init__(document)
        self.text(NOTE)
        self.boxes: dict[Limit, QCheckBox] = {}
        for limit in document_limits(document):
            if limit.key == UNITS:
                total = limit.unlocked
                self.text('Compute units', 16)
                self.text(UNITS_NOTE.format(total=total, limit=limit.stock))
                rows = []
                for fused in range(total - limit.stock + 1):
                    now, after = (shaders(value, total, fused) for value in (limit.stock, total))
                    rows.append((f'{fused} per engine' if fused else 'None', f'{now} shaders',
                                 f'{after} shaders ' + (f'(+{(after - now) / now:.0%})' if after > now else '(no gain)')))
                self.table(('Units turned off by fuses', 'This BIOS', 'Limit removed'), rows)
                self.text(UNITS_RISK)
                self.box(limit, f'Allow all {total} units in each engine')
            elif limit.key == DOUBLE:
                self.text('Double precision', 16)
                self.text(DOUBLE_NOTE)
                self.table(('Rate set by fuses', 'This BIOS', 'Limit removed'),
                           (('None', '1/8 of single precision', 'Probably 1/2 of single precision'),
                            ('Any', 'The rate of the fuses', 'The rate of the fuses (no gain)')))
                self.text(DOUBLE_RISK)
                self.box(limit, 'Remove the double precision limit')

    @classmethod
    def applies(cls, document: EditorDocument) -> bool:
        return bool(document_limits(document))

    def box(self, limit: Limit, title: str) -> None:
        box = self.boxes[limit] = QCheckBox(title)
        box.clicked.connect(lambda remove: self.edit({limit.key: limit.unlocked if remove else limit.stock}))
        self.content.addWidget(box)
        self.content.addSpacing(14)

    def refresh(self) -> None:
        for limit, box in self.boxes.items():
            box.setChecked(self.document.by_key[limit.key].value == limit.unlocked)


def document_limits(document: EditorDocument) -> list[Limit]:
    """Return the limits that the source BIOS sets."""
    entries = {key: dict(binding.entry, value=binding.original) for key in (UNITS, DOUBLE)
               if (binding := document.by_key.get(key))}
    return [limit for limit in limits(entries) if limit.stock != limit.unlocked]
