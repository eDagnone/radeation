"""The section of the Experimental page that removes the shader limits of a BIOS."""
from __future__ import annotations

from PySide6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QLabel

from radeation_cli.shader_limits import DOUBLE, UNIT, Units

from .document import EditorDocument
from .experimental import Section

NOTE = '''The startup code of this BIOS can limit the GPU. The limits below are not part of the chip, so an edited BIOS can \
remove them.'''
UNITS_NOTE = '''The GPU has {engines} with {total} units of {shaders} shaders. At startup, this BIOS turns off a \
working unit in {limited}. It cannot turn on units that fuses in the chip turned off, so the result depends on your \
card. {fuses}'''
EACH = 'Each {engine} counts separately, so the good units come on even if the fuses differ:'
ALL = 'If it finds that the fuses already turned off a unit, it turns off no others. No edit here changes anything then:'
UNITS_RISK = '''<b>Evidence:</b> similar edits worked on several RX 460 and many HD 6950 cards, but not on all HD 6950 \
cards. There is no known report for other cards. Windows drivers reject an edited BIOS on RX 400 and 500 cards unless \
the driver is patched.<br><br><b>Risk:</b> AMD may have turned off a unit because it is faulty. Using it can cause \
wrong colors, crashes, or a black screen when the driver loads. The card also draws more power.'''
PARTIAL = '''If only some of the extra units work, you can keep those. Each one adds {shaders} shaders. The BIOS cannot \
test units, so you have to find the faulty one: allow all units in one {engine} at a time, flash, and test the card \
with games or a benchmark. If errors appear, limit this {engine} again.'''
PICK = '''If the card already has errors with its original BIOS, a unit that it leaves on may be faulty. Try \
each unit below as the one that stays off.{shared} This has no effect if the fuses turned off a unit{where}.'''
DOUBLE_NOTE = '''Double precision is used by scientific software, not by games. If the fuses in the chip set no \
rate, this BIOS sets 1/8 of the single precision speed:'''
DOUBLE_RISK = '''<b>Not known:</b> whether the fuses of your card already set the rate, and whether the Windows driver \
sets it again. In both cases nothing changes. There is no known report of a card where this worked. The FirePro W9100 \
has the same GPU and runs at 1/2.<br><br>\
<b>Risk:</b> low for games. Double precision software draws more power at the higher rate.'''


class ShaderLimits(Section):
    title = 'Shader limits'

    def __init__(self, document: EditorDocument) -> None:
        super().__init__(document)
        self.text(NOTE)
        self.units = document_units(document)
        self.engines: list[QCheckBox] = []
        self.pickers: dict[str, QComboBox] = {}
        self.all_units = self.double = None
        if self.units.engines:
            self.add_units()
        if limits_double(document):
            self.text('Double precision', 16)
            self.text(DOUBLE_NOTE)
            self.table(('Rate set by fuses', 'This BIOS', 'Limit removed'),
                       (('None', '1/8 of single precision', 'Probably 1/2 of single precision'),
                        ('Any', 'The rate of the fuses', 'The rate of the fuses (no gain)')))
            self.text(DOUBLE_RISK)
            stock = document.by_key[DOUBLE].original
            self.double = self.box('Remove the double precision limit', lambda on: self.edit({DOUBLE: 0 if on else stock}))

    def add_units(self) -> None:
        units, count = self.units, len(self.units.engines)
        engine = 'shader array' if units.arrays else 'shader engine'
        limited, gain = units.limited(units.stock), f'+{units.shaders} shaders'
        self.text('Shader units', 16)
        self.text(UNITS_NOTE.format(
            engines=f'{count} {engine}s, each' if count > 1 else f'1 {engine}', total=units.total, shaders=units.shaders,
            limited='none' if not limited else 'it' if count == 1 else 'each' if len(limited) == count else f'{len(limited)} of them',
            fuses=ALL if not units.shared else EACH.format(engine=engine) if count > 1 else ''))
        if units.shared:
            self.table((f'Units turned off by fuses in a {engine}', 'With the limit', 'Limit removed'),
                       (('None', f'{units.total - 1} units', f'{units.total} units ({gain})'),
                        ('1 or more', 'The units that are left', 'The units that are left (no gain)')))
        else:
            self.table(('Units turned off by fuses', 'With the limit', 'Limit removed'),
                       (('None', f'{units.count(range(count))} shaders', f'{units.count(())} shaders'),
                        ('1 or more', 'The units that are left', 'The units that are left (no gain)')))
        self.text(UNITS_RISK)
        self.all_units = self.box(f'Allow all units ({units.count(())} shaders)', lambda on: self.edit(
            units.limit(self.values(), ()) if on else units.stock if limited else units.limit(units.stock, range(count))))

        self.text('Partial unlock', 16)
        if count > 1:
            self.text(PARTIAL.format(shaders=units.shaders, engine=engine))
            self.engines = [self.box(f'{engine.capitalize()} {index}: allow all {units.total} units',
                                     lambda _, index=index: self.edit(units.limit(
                                         self.values(), units.limited(self.values()) ^ {index})))
                            for index in range(count)]
        self.text(PICK.format(where=f' in the same {engine}' if units.shared else '',
                              shared=f' All limited {engine}s use the same choice.' if units.shared and count > 1 else ''))
        for index, key in enumerate(units.pickers):
            row = QHBoxLayout()
            row.addWidget(QLabel('Unit that stays off' if len(units.pickers) == 1 else f'Unit that stays off in {engine} {index}'))
            picker = self.pickers[key] = QComboBox()
            for choice in units.units(key):
                mark = ' (this BIOS)' if choice['value'] == units.stock[key] else ''
                picker.addItem(choice['label'] + mark, choice['value'])
            picker.activated.connect(lambda _, key=key, picker=picker: self.edit({key: picker.currentData()}))
            row.addWidget(picker)
            row.addStretch()
            self.content.addLayout(row)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.content.addWidget(self.status)

    @classmethod
    def applies(cls, document: EditorDocument) -> bool:
        units = document_units(document)
        return bool(units.engines) or limits_double(document)

    def box(self, title: str, change) -> QCheckBox:
        box = QCheckBox(title)
        box.clicked.connect(change)
        self.content.addWidget(box)
        return box

    def values(self) -> dict[str, int]:
        return {key: self.document.by_key[key].value for key in self.units.stock}

    def refresh(self) -> None:
        if self.double:
            self.double.setChecked(not self.document.by_key[DOUBLE].value)
        if not self.all_units:
            return
        units, values = self.units, self.values()
        limited = units.limited(values)
        self.all_units.setChecked(not limited)
        for index, box in enumerate(self.engines):
            box.setChecked(index not in limited)
        for index, (key, picker) in enumerate(self.pickers.items()):
            picker.setEnabled(bool(limited) if key == UNIT else index in limited)
            picker.setCurrentIndex(picker.findData(values[key] or units.stock[key]))
        self.status.setText(f'<b>Now: {units.count(limited)} of {units.count(())} shaders</b>, if the fuses turned off no units. '
                            f'This BIOS allowed {units.count(units.limited(units.stock))}.')


def document_units(document: EditorDocument) -> Units:
    """Return the units that the source BIOS turns off."""
    return Units({binding.key: dict(binding.entry, value=binding.original) for binding in document.bindings})


def limits_double(document: EditorDocument) -> bool:
    return DOUBLE in document.by_key and bool(document.by_key[DOUBLE].original)
