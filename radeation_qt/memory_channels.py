"""The section of the Unlocking page that turns off memory channels."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QGridLayout, QHeaderView, QPushButton, QTableWidget, QTableWidgetItem

from radeation_cli.binary import BiosError
from radeation_cli.memory_channels import NAMES, Layout, MemoryChannels

from .document import EditorDocument
from .unlocking import Section

COLORS = {'on': '#1d7466', 'off': '#172637', 'avoid': '#8c2f2f'}
ROWS = 8  # Visible rows of the table


class MemoryChannelsSection(Section):
    """Lists the layouts without the marked channels. The document changes only on Apply."""
    title = 'Memory channels'

    def __init__(self, document: EditorDocument) -> None:
        super().__init__(document)
        channels = self.channels = document_channels(document)
        self.label(f'Click the channels to avoid ({channels.vram(1)} each), then select a layout')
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
        self.content.addLayout(grid)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(('Channels', 'VRAM', 'Bus', 'Disabled', 'Benchmark'))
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
        self.content.addWidget(self.table)
        self.apply_button = QPushButton('Apply')
        self.apply_button.clicked.connect(lambda: self.edit({**channels.stock, **channels.values(self.selected)}))
        self.all_button = QPushButton('Use all channels')
        self.all_button.clicked.connect(self.use_all)
        self.row((self.apply_button, self.all_button))
        self.current: Layout | None = None
        self.list_layouts()
        self.table.setFixedHeight(self.table.horizontalHeader().sizeHint().height() + 2
                                  + sum(self.table.rowHeight(row) for row in range(min(ROWS, len(self.layouts)))))

    @classmethod
    def applies(cls, document: EditorDocument) -> bool:
        try:
            return bool(document_channels(document))
        except BiosError:
            return False

    @property
    def selected(self) -> Layout | None:
        rows = self.table.selectionModel().selectedRows()
        return self.layouts[rows[0].row()] if rows else None

    def list_layouts(self) -> None:
        """Offer the layouts without the marked channels. If there are any marks, select the largest and fastest."""
        channels = self.channels
        avoid = [channel for channel, button in self.buttons.items() if button.isChecked()]
        self.layouts = channels.without(avoid)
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
        if avoid and self.layouts:
            self.table.selectRow(0)
        self.refresh()

    def use_all(self) -> None:
        for button in self.buttons.values():
            button.setChecked(False)
        self.list_layouts()
        self.edit(self.channels.stock)

    def refresh(self) -> None:
        self.current = self.channels.current({key: self.document.by_key[key].value for key in self.channels.stock})
        if self.current is None:
            self.status.setText('Edited in Registers. These values match none of the layouts')
        else:
            count = len(self.current.channels)
            self.status.setText(f'{count} of {self.channels.total} on, {self.channels.vram(count)}: {" ".join(self.current.names)}')
        self.show_selection()

    def show_selection(self) -> None:
        chosen = self.selected
        shown = chosen or self.current
        for channel, button in self.buttons.items():
            state = 'avoid' if button.isChecked() else 'on' if shown and channel in shown.channels else 'off'
            button.setStyleSheet(f'background: {COLORS[state]}; color: #edf5ff; border: 1px solid #405366')
        same = chosen and self.current and set(chosen.channels) == set(self.current.channels)
        self.apply_button.setEnabled(bool(chosen) and not same)
        self.all_button.setEnabled(self.current is None or len(self.current.channels) < self.channels.total)


def document_channels(document: EditorDocument) -> MemoryChannels:
    """Return the channels of the source BIOS. Raise BiosError if they cannot be turned off."""
    return MemoryChannels(document.original_rom, {binding.key: binding.original for binding in document.bindings})
