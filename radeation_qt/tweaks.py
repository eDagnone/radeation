from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QGroupBox, QHBoxLayout, QLabel, QMessageBox, QPushButton,
                               QVBoxLayout, QWidget)

from radeation_cli import mac

from .document import EditorDocument

TWEAKS = {
    'spread': ('Disable spread spectrum', 'Core and memory clocks only. Display clocks keep it.'),
    'power': ('Raise power limits', 'Sets each editable power and current limit to the highest value it can store, minus one.'),
    'clocks': ('Raise maximum overclock', 'Lets overclocking tools go at least 20% above the highest clock in the BIOS.'),
}
STATES = {
    'unavailable': 'This BIOS has no editable field for it.',
    'met': 'Already so in the source BIOS.',
    'source': '',
    'partial': 'Some fields have other values.',
    'applied': '',
}
POWERPC = ('PowerPC Macs need the Open Firmware driver from the ROM of a Mac edition card with the same GPU. '
           'With the PC BIOS it rarely fits a 64 KB ROM chip.')
INTEL = ('Intel Macs need the EFI driver from the ROM of a Mac edition card with the same GPU, such as the HD 3870, '
         'HD 4870, HD 5770, HD 5870 or HD 7950. The one of the HD 7950 also runs the HD 7970, R9 280 and R9 280X.')
GUIDES = {'atombios-mach64-v1': POWERPC, 'atombios-rabit-v1': POWERPC}
ENABLE_GOP = ('EnableGop shows the startup screen of 2009 to 2012 Mac Pros and iMacs through the UEFI driver already '
              'in this ROM. The card must also work in Mac OS X.')


class TweaksPage(QWidget):
    def __init__(self, document: EditorDocument) -> None:
        super().__init__()
        self.document = document
        self.setStyleSheet('QCheckBox:enabled, QGroupBox { color: #e1ebf4; } QCheckBox:disabled { color: #8793a2; }')
        layout = QVBoxLayout(self)
        limits = QGroupBox('Limits and clocks')
        rows = QVBoxLayout(limits)
        rows.addWidget(self.text('Your first edit of anything but display settings also turns these on. '
                                 'Clear a box to go back to the source values and keep them.'))
        self.boxes, self.states = {}, {}
        for tweak, (title, description) in TWEAKS.items():
            box = self.boxes[tweak] = QCheckBox(title)
            box.clicked.connect(lambda _, tweak=tweak: self.switch(tweak))
            state = self.states[tweak] = self.text('')
            state.setIndent(26)
            state.setProperty('description', description)
            rows.addWidget(box)
            rows.addWidget(state)
        layout.addWidget(limits)

        group = QGroupBox('Mac compatibility')
        rows = QVBoxLayout(group)
        rows.addWidget(self.text('Adds a second driver to the ROM that shows a picture before Mac OS X loads. '
                                 'The PC BIOS stays, so the card still works in a PC.'))
        self.current = self.text('')
        self.current.setTextInteractionFlags(Qt.TextSelectableByMouse)
        rows.addWidget(self.current)
        self.guide = self.text('')
        rows.addWidget(self.guide)
        buttons = QHBoxLayout()
        self.enable_gop = QPushButton('Add EnableGop')
        self.enable_gop.clicked.connect(lambda: self.choose(mac.ENABLE_GOP))
        self.from_rom = QPushButton('Add from Mac ROM…')
        self.from_rom.clicked.connect(self.open_driver)
        self.remove = QPushButton('Remove Mac driver')
        self.remove.clicked.connect(self.remove_driver)
        for button in (self.enable_gop, self.from_rom, self.remove):
            buttons.addWidget(button)
        buttons.addStretch()
        rows.addLayout(buttons)
        layout.addWidget(group)
        layout.addStretch()

        source = document.original_rom
        self.source_drivers = mac.drivers(source)
        self.show_guide(source)
        document.listeners.append(self.refresh)
        self.refresh()

    @staticmethod
    def text(content: str) -> QLabel:
        label = QLabel(content)
        label.setWordWrap(True)
        return label

    def show_guide(self, source: bytes) -> None:
        editable = self.document.mac.editable
        self.gop_fits = True
        self.from_rom.setEnabled(editable)
        self.enable_gop.setVisible(editable and mac.has_pc_uefi(source))
        if not editable:
            self.guide.setText(self.document.mac.reason + '.')
            return
        guide = [GUIDES.get(self.document.data.get('format'), INTEL)]
        if mac.has_pc_uefi(source):
            guide = [ENABLE_GOP]
            try:
                mac.apply(source, mac.ENABLE_GOP)
            except ValueError as error:
                self.gop_fits = False
                guide.append(f'It does not fit here. {error}.')
        self.guide.setText('\n'.join(guide))

    def refresh(self) -> None:
        for tweak, box in self.boxes.items():
            state = self.document.tweak_state(tweak)
            box.setCheckState({'applied': Qt.Checked, 'met': Qt.Checked, 'partial': Qt.PartiallyChecked}.get(
                state, Qt.Unchecked))
            box.setEnabled(state not in ('unavailable', 'met'))
            label = self.states[tweak]
            label.setText(' '.join(filter(None, (label.property('description'), STATES[state]))))
        choice = self.document.mac.value
        drivers = self.source_drivers if choice == mac.SOURCE else [] if choice == mac.NONE else [mac.label(choice)]
        lines = ['Mac driver: ' + ('; '.join(drivers) or 'none')]
        if choice not in (mac.SOURCE, mac.NONE):
            size = len(mac.apply(self.document.original_rom, choice))
            if size > max(0x10000, len(self.document.original_rom)):
                lines.append(f'The exported ROM is {size / 1024:g} KB, so the card needs a 128 KB ROM chip.')
        self.current.setText('\n'.join(lines))
        self.enable_gop.setEnabled(self.gop_fits and choice != mac.ENABLE_GOP)
        self.remove.setEnabled(self.document.mac.editable and bool(drivers))

    def switch(self, tweak: str) -> None:
        try:
            self.document.set_tweak(tweak, self.document.tweak_state(tweak) != 'applied')
        except Exception as error:
            QMessageBox.warning(self, 'Edit rejected', str(error))
        self.refresh()  # The click already changed the box.

    def open_driver(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, 'Choose the ROM of a Mac edition card', '',
                                              'ROM images (*.rom *.bin *.efi);;All files (*)')
        if not path:
            return
        try:
            choice = mac.read_driver(Path(path).read_bytes())
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, 'No Mac driver', str(error))
            return
        self.choose(choice)

    def choose(self, choice: str) -> None:
        source, warnings = self.document.original_rom, []
        try:
            if others := mac.other_cards(source, choice):
                warnings.append(f"The driver is from a card with PCI ID {', '.join(others)}. Radeation sets the ID of this "
                                'card, but the driver must support its GPU.')
            if mac.replaces_uefi(source, choice):
                warnings.append('There is no room for both drivers, so this one replaces the UEFI driver for PCs. '
                                'PCs then need legacy (CSM) boot to use the card at startup.')
            if warnings and QMessageBox.question(self, 'Add this Mac driver?', '\n\n'.join(warnings),
                                                 QMessageBox.Ok | QMessageBox.Cancel) != QMessageBox.Ok:
                return
            self.document.set_values({mac.KEY: choice}, 'Mac driver')
        except Exception as error:
            QMessageBox.warning(self, 'Edit rejected', str(error))

    def remove_driver(self) -> None:
        self.choose(mac.NONE if self.source_drivers else mac.SOURCE)
