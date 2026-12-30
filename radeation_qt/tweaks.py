from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (QCheckBox, QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout,
                               QWidget)

from radeation_cli import mac

from .document import EditorDocument

TWEAKS = {
    'spread': 'Disable spread spectrum of the core and memory clocks',
    'maximum': 'Raise power and current limits to the highest value they can store, minus one',
    'headroom': 'Raise the maximum for overclocking tools to at least 20% above the highest clock',
}
MAC = '''Mac compatibility

Adds a second driver that shows a picture before Mac OS X loads. The PC BIOS stays, so the card still works in a PC.

EnableGop is for cards with a UEFI driver, such as the RX 480 and RX 580, in 2009 to 2012 Mac Pros and iMacs. \
Older cards need the driver from the ROM of a Mac edition card with the same GPU. If that does not fit beside the \
UEFI driver for PCs, it replaces it, and PCs then need legacy (CSM) boot.'''


class TweaksPage(QWidget):
    def __init__(self, document: EditorDocument) -> None:
        super().__init__()
        self.document = document
        self.mac = document.by_key[mac.KEY]
        self.in_source = self.mac.editable and bool(mac.drivers(document.original_rom))
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('Your first edit also turns these on, unless it is a display, memory channel, shader '
                                'limit or Mac setting. Clear a box to restore the source values and keep them.'))
        self.boxes = {}
        for tweak, title in TWEAKS.items():
            box = self.boxes[tweak] = QCheckBox(title)
            box.clicked.connect(lambda on, tweak=tweak: self.attempt(lambda: document.set_tweak(tweak, on)))
            layout.addWidget(box)
        layout.addSpacing(20)
        text = QLabel(MAC)
        text.setWordWrap(True)
        layout.addWidget(text)
        self.status = QLabel()
        layout.addWidget(self.status)
        self.enable_gop = QPushButton('Add EnableGop')
        self.enable_gop.clicked.connect(lambda: self.set_driver(mac.ENABLE_GOP))
        self.from_rom = QPushButton('Add from Mac ROM…')
        self.from_rom.clicked.connect(self.open_driver)
        self.remove = QPushButton('Remove Mac driver')
        self.remove.clicked.connect(lambda: self.set_driver(mac.NONE if self.in_source else mac.SOURCE))
        buttons = QHBoxLayout()
        for button in (self.enable_gop, self.from_rom, self.remove):
            button.setEnabled(self.mac.editable)
            buttons.addWidget(button)
        buttons.addStretch()
        layout.addLayout(buttons)
        layout.addStretch()
        document.listeners.append(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        for tweak, box in self.boxes.items():
            applied = self.document.tweak_applied(tweak)
            box.setEnabled(applied is not None)
            box.setChecked(bool(applied))
        value = self.mac.value
        present = self.in_source if value == mac.SOURCE else value != mac.NONE
        self.remove.setEnabled(present)
        self.status.setText(self.mac.reason or 'Mac driver: ' + (
            'none' if not present else {mac.SOURCE: 'in the source BIOS', mac.ENABLE_GOP: 'EnableGop'}.get(
                value, 'from a Mac ROM')))

    def attempt(self, action) -> None:
        try:
            action()
        except Exception as error:
            QMessageBox.warning(self, 'Edit rejected', str(error))
        self.refresh()  # The click already changed the box.

    def set_driver(self, value: str) -> None:
        self.attempt(lambda: self.document.set_values({mac.KEY: value}, 'Mac driver'))

    def open_driver(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, 'Choose the ROM of a Mac edition card', '',
                                              'ROM images (*.rom *.bin);;All files (*)')
        if path:
            self.attempt(lambda: self.set_driver(mac.read_driver(Path(path).read_bytes())))
