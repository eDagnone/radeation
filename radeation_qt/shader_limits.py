"""Experimental page that removes the shader limits of a BIOS."""
from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QHeaderView, QLabel, QMessageBox, QScrollArea, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from radeation_cli.shader_limits import DOUBLE, UNITS, Limit, limits, shaders

from .document import EditorDocument

NOTE = '''This BIOS limits the GPU each time the card starts. The limits below are not part of the chip, so an edited \
BIOS can remove them. The edits were only checked in an emulator, and there is no known report of a card where they worked.

Before flashing, save the original BIOS and plan how to restore it without a picture, such as a BIOS switch or a \
programmer.'''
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


class ShaderLimitsPage(QWidget):
    def __init__(self, document: EditorDocument) -> None:
        super().__init__()
        self.document = document
        content = QWidget(objectName='shaderLimits')
        content.setStyleSheet('QWidget#shaderLimits {background:#152231}')
        self.content = QVBoxLayout(content)
        self.content.setContentsMargins(22, 18, 22, 18)
        self.content.setSpacing(12)
        self.text('Shader limits  <span style="color:#f0b45a; font-size:14px">Experimental</span>', 21)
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
        self.content.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(scroll)
        document.listeners.append(self.refresh)
        self.refresh()

    def text(self, text: str, size: int = 0) -> None:
        label = QLabel(text)
        label.setWordWrap(True)
        if size:
            label.setTextFormat(Qt.RichText)
            label.setStyleSheet(f'font-size: {size}px; font-weight: bold')
        self.content.addWidget(label)

    def table(self, headers: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
        table = QTableWidget(len(rows), len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.verticalHeader().hide()
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionMode(QAbstractItemView.NoSelection)
        table.setFocusPolicy(Qt.NoFocus)
        table.setStyleSheet('QTableWidget {background:#172637; color:#edf5ff; gridline-color:#314559}'
                            'QHeaderView::section {background:#263c51; color:#edf5ff; border:1px solid #314559;'
                            ' padding:4px}')
        for row, texts in enumerate(rows):
            for column, text in enumerate(texts):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignCenter)
                table.setItem(row, column, item)
        table.setFixedHeight(table.horizontalHeader().sizeHint().height() + 2
                             + sum(table.rowHeight(row) for row in range(len(rows))))
        self.content.addWidget(table)

    def box(self, limit: Limit, title: str) -> None:
        box = self.boxes[limit] = QCheckBox(title)
        box.clicked.connect(lambda remove: self.set_limit(limit, remove))
        self.content.addWidget(box)
        self.content.addSpacing(14)

    def refresh(self) -> None:
        for limit, box in self.boxes.items():
            box.setChecked(self.document.by_key[limit.key].value == limit.unlocked)

    def set_limit(self, limit: Limit, remove: bool) -> None:
        try:
            self.document.set_values({limit.key: limit.unlocked if remove else limit.stock}, 'Shader limits')
        except Exception as error:
            QMessageBox.warning(self, 'Edit rejected', str(error))
        self.refresh()  # The click already changed the box.


def document_limits(document: EditorDocument) -> list[Limit]:
    """Return the limits that the source BIOS sets."""
    entries = {key: dict(binding.entry, value=binding.original) for key in (UNITS, DOUBLE)
               if (binding := document.by_key.get(key))}
    return [limit for limit in limits(entries) if limit.stock != limit.unlocked]
