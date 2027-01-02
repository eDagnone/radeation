"""The Unlocking page: switches that disable or enable parts of the GPU. Each kind of part has a section."""
from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtWidgets import QHBoxLayout, QLabel, QMessageBox, QPushButton, QScrollArea, QVBoxLayout, QWidget

from .document import EditorDocument

STYLE = '''QWidget#unlocking {background:#152231}
QPushButton {background:#263c51; color:#edf5ff; border:1px solid #3d566e; border-radius:4px; padding:6px 14px}
QPushButton:hover {border-color:#75dfcd}
QPushButton[part="true"] {background:#172637; color:#8fa3b7; min-width:56px; padding:6px}
QPushButton[part="true"]:checked {background:#1d7466; color:#ffffff; border-color:#35a894}'''


class Section(QWidget):
    """One kind of part. The constructor adds the contents, and refresh shows the values of the document."""
    title: str

    def __init__(self, document: EditorDocument) -> None:
        super().__init__()
        self.document = document
        self.content = QVBoxLayout(self)
        self.content.setContentsMargins(0, 8, 0, 8)
        self.content.setSpacing(8)
        self.label(self.title, 18)
        self.status = self.label()

    @classmethod
    def applies(cls, document: EditorDocument) -> bool:
        """Check if the source BIOS has something that this section can edit."""
        raise NotImplementedError

    def refresh(self) -> None:
        raise NotImplementedError

    def label(self, text: str = '', size: int = 13) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet(f'font-size: {size}px' + ('; font-weight: bold' if text else ''))
        self.content.addWidget(label)
        return label

    def row(self, buttons: Sequence[QPushButton]) -> None:
        row = QHBoxLayout()
        row.setSpacing(6)
        for button in buttons:
            row.addWidget(button)
        row.addStretch()
        self.content.addLayout(row)

    def edit(self, values: dict[str, object]) -> None:
        """Set fields by key, as one step for undo."""
        try:
            self.document.set_values(values, self.title)
        except Exception as error:
            QMessageBox.warning(self, 'Edit rejected', str(error))
        self.refresh()  # The click already changed the switch.


class SwitchSection(Section):
    """Switches for the bits of some fields. A set bit is a disabled part, and a checked switch is an enabled one."""

    def __init__(self, document: EditorDocument) -> None:
        super().__init__(document)
        self.switches: dict[str, list[QPushButton]] = {}

    def values(self, masks: dict[str, int]) -> dict[str, int]:
        """Return the field values for these disabled parts."""
        return masks

    def summary(self, masks: dict[str, int]) -> str:
        raise NotImplementedError

    def masks(self) -> dict[str, int]:
        return {key: self.document.by_key[key].value for key in self.switches}

    def add_all(self) -> None:
        """Add buttons that change every switch."""
        enable, original = QPushButton('Enable all'), QPushButton('Original')
        enable.clicked.connect(lambda: self.edit(self.values(dict.fromkeys(self.switches, 0))))
        original.clicked.connect(lambda: self.edit({key: self.document.by_key[key].original for key in self.values(self.masks())}))
        self.row((enable, original))

    def add_switches(self, key: str, names: Sequence[str]) -> None:
        self.switches[key] = [switch(name, lambda _, bit=bit: self.toggle(key, bit)) for bit, name in enumerate(names)]
        self.row(self.switches[key])

    def toggle(self, key: str, bit: int) -> None:
        masks = self.masks()
        masks[key] ^= 1 << bit
        self.edit(self.values(masks))

    def refresh(self) -> None:
        masks = self.masks()
        for key, buttons in self.switches.items():
            on = len(buttons) - masks[key].bit_count()
            for bit, button in enumerate(buttons):
                show(button, not masks[key] >> bit & 1)
                button.setEnabled(on > 1 or not button.isChecked())  # One must stay on.
        if masks:
            self.status.setText(self.summary(masks))


def switch(name: str, change: Callable) -> QPushButton:
    button = QPushButton()
    button.setProperty('part', True)
    button.setCheckable(True)
    button.setAccessibleName(name)
    button.clicked.connect(change)
    return button


def show(button: QPushButton, on: bool) -> None:
    button.setChecked(on)
    button.setText(f'{button.accessibleName()}\n{"On" if on else "Disabled"}')


class UnlockingPage(QWidget):
    def __init__(self, document: EditorDocument) -> None:
        super().__init__()
        content = QWidget(objectName='unlocking')
        content.setStyleSheet(STYLE)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(22, 18, 22, 18)
        self.sections = [section(document) for section in sections(document)]
        for section in self.sections:
            layout.addWidget(section)
        layout.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        document.listeners.append(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        for section in self.sections:
            section.refresh()


def sections(document: EditorDocument) -> list[type[Section]]:
    """Return the sections that apply to a BIOS."""
    from .memory_channels import MemoryChannelsSection
    from .pixel_pipes import PixelPipes
    from .shader_limits import ShaderLimits
    return [section for section in (ShaderLimits, PixelPipes, MemoryChannelsSection) if section.applies(document)]
