"""Page that turns off memory channels."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
                               QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from radeation_cli.binary import BiosError
from radeation_cli.memory_channels import NAMES, Layout, MemoryChannels

from .document import EditorDocument

NOTE = '''Runs the card without some of its memory, to avoid a failing chip or to overclock only the best ones. \
Each channel is one GDDR5 chip, or more if the chips are narrower or on both sides of the card.

The GPU supports only a few channel counts, so other channels turn off too. VRAM and bandwidth fall accordingly.'''
EVIDENCE = {
    'TeraScale': 'Untested: no published results exist for this GPU. Its BIOS already contains settings for fewer '
                 'channels. Memory training still uses every chip, so a chip that fails it can still stop the card from '
                 'starting.',
    'Cape Verde': 'Untested: no published results exist for this GPU. Its initialization code matches the HD 7870.',
    'Bonaire': 'Untested: no published results exist for this GPU. Its initialization code is close to the HD 7870.',
    'Tahiti': 'Each column below is a memory controller. With 8 channels, one channel of each controller is off.',
    'Polaris': 'Windows drivers reject an edited BIOS on these cards (error 43) unless the driver is patched. '
               'With only C and D channels, the memory stays at 300 MHz. Some boards use another channel map from the '
               'BIOS, which this page does not change. The channels that stay on may then differ from the green ones.',
}
COLORS = {'on': '#185b38', 'off': '#3a4552', 'avoid': '#8c2f2f'}


class MemoryChannelsPage(QWidget):
    """Lists the layouts without the marked channels. The document changes only on Apply."""

    def __init__(self, document: EditorDocument) -> None:
        super().__init__()
        self.document = document
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)
        heading = QLabel('Memory channels')
        heading.setStyleSheet('font-size: 21px; font-weight: bold')
        layout.addWidget(heading)
        try:
            self.channels = MemoryChannels(document.original_rom, {b.key: b.original for b in document.bindings})
        except BiosError as error:
            self.channels = None
            reason = QLabel(str(error))
            reason.setWordWrap(True)
            layout.addWidget(reason)
            layout.addStretch()
            return
        channels = self.channels
        note = QLabel('\n\n'.join(filter(None, (NOTE, EVIDENCE.get(channels.family)))))
        note.setWordWrap(True)
        layout.addWidget(note)

        layout.addWidget(QLabel(f'Click the channels to avoid ({channels.vram(1)} each). '
                                'Green ones stay on in the layout selected below.'))
        grid = QGridLayout()
        self.buttons = {}
        for column, group in enumerate(channels.groups):
            for row, channel in enumerate(group):
                button = self.buttons[channel] = QPushButton(NAMES[channel])
                button.setCheckable(True)
                button.setFixedSize(64, 34)
                button.clicked.connect(self.list_layouts)
                grid.addWidget(button, row, column)
        grid.setColumnStretch(len(channels.groups), 1)
        layout.addLayout(grid)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(('Channels', 'VRAM', 'Bus', 'Turned off', 'Benchmark'))
        self.table.horizontalHeaderItem(4).setToolTip(
            'Published Superposition score in percent of the stock BIOS, measured on one card of this GPU family.')
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setStyleSheet('QTableWidget {background:#172637; color:#edf5ff; gridline-color:#314559}'
                                 'QHeaderView::section {background:#263c51; color:#edf5ff; border:1px solid #314559;'
                                 ' padding:4px}')
        self.table.itemSelectionChanged.connect(self.show_selection)
        layout.addWidget(self.table, 1)
        self.status = QLabel()
        layout.addWidget(self.status)
        self.apply_button = QPushButton('Apply')
        self.apply_button.clicked.connect(lambda: self.set_values(channels.values(self.selected)))
        self.all_button = QPushButton('Use all channels')
        self.all_button.clicked.connect(lambda: self.set_values({}))
        buttons = QHBoxLayout()
        buttons.addWidget(self.apply_button)
        buttons.addWidget(self.all_button)
        buttons.addStretch()
        layout.addLayout(buttons)
        self.current: Layout | None = None
        document.listeners.append(self.refresh)
        self.list_layouts()

    @property
    def selected(self) -> Layout | None:
        rows = self.table.selectionModel().selectedRows()
        return self.layouts[rows[0].row()] if rows else None

    def list_layouts(self) -> None:
        """Offer the layouts without the marked channels, and select the largest and fastest."""
        channels = self.channels
        self.layouts = channels.without([channel for channel, button in self.buttons.items() if button.isChecked()])
        self.table.setRowCount(len(self.layouts))
        for row, choice in enumerate(self.layouts):
            count = len(choice.channels)
            off = [name for name in NAMES[:channels.total] if name not in choice.names]
            for column, text in enumerate((
                    f'{count} of {channels.total}', channels.vram(count), f'{count * 32}-bit',
                    ' '.join(off), f'{choice.speed:.0f}%' if choice.speed else '–')):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignVCenter | (Qt.AlignLeft if column == 3 else Qt.AlignHCenter))
                self.table.setItem(row, column, item)
        self.table.clearSelection()
        if self.layouts:
            self.table.selectRow(0)
        self.refresh()

    def refresh(self) -> None:
        self.current = self.channels.current({key: self.document.by_key[key].value for key in self.channels.stock})
        if self.current is None:
            self.status.setText('Now: edited in Registers. These values match none of the layouts above.')
        else:
            count = len(self.current.channels)
            self.status.setText(f'Now: {count} of {self.channels.total} channels, {self.channels.vram(count)} '
                                f'({" ".join(self.current.names)})')
        self.show_selection()

    def show_selection(self) -> None:
        chosen = self.selected
        for channel, button in self.buttons.items():
            state = 'avoid' if button.isChecked() else 'on' if chosen and channel in chosen.channels else 'off'
            button.setStyleSheet(f'background: {COLORS[state]}; color: #edf5ff; border: 1px solid #405366')
        same = chosen and self.current and set(chosen.channels) == set(self.current.channels)
        self.apply_button.setEnabled(bool(chosen) and not same)
        self.all_button.setEnabled(self.current is None or len(self.current.channels) < self.channels.total)

    def set_values(self, values: dict[str, int]) -> None:
        """Set the fields of a layout, and restore the others that layouts change."""
        try:
            self.document.set_values({**self.channels.stock, **values}, 'Memory channels')
        except Exception as error:
            QMessageBox.warning(self, 'Edit rejected', str(error))
