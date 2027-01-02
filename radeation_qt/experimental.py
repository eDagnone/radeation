"""The Experimental page: edits that nobody, or few people, checked on a real card. Each kind has a section."""
from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QHeaderView, QLabel, QMessageBox, QScrollArea, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from .document import EditorDocument

NOTE = '''We only checked these edits in an emulator or by comparing BIOSes. What they do on your card is not certain.

Before flashing, save the original BIOS and plan how to restore it without a picture, such as a BIOS switch or a \
programmer.'''


class Section(QWidget):
    """One kind of edit. The constructor adds the contents, and refresh shows the values of the document."""
    title: str

    def __init__(self, document: EditorDocument) -> None:
        super().__init__()
        self.document = document
        self.content = QVBoxLayout(self)
        self.content.setContentsMargins(0, 8, 0, 8)
        self.content.setSpacing(12)
        self.text(self.title, 18)

    @classmethod
    def applies(cls, document: EditorDocument) -> bool:
        """Check if the source BIOS has something that this section can edit."""
        raise NotImplementedError

    def refresh(self) -> None:
        raise NotImplementedError

    def edit(self, values: dict[str, object]) -> None:
        """Set fields by key, as one step for undo."""
        try:
            self.document.set_values(values, self.title)
        except Exception as error:
            QMessageBox.warning(self, 'Edit rejected', str(error))
        self.refresh()  # The click already changed the control.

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


class ExperimentalPage(QWidget):
    def __init__(self, document: EditorDocument) -> None:
        super().__init__()
        content = QWidget(objectName='experimental')
        content.setStyleSheet('QWidget#experimental {background:#152231}')
        layout = QVBoxLayout(content)
        layout.setContentsMargins(22, 18, 22, 18)
        note = QLabel(NOTE)
        note.setWordWrap(True)
        layout.addWidget(note)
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
    from .pixel_pipes import PixelPipes
    from .shader_limits import ShaderLimits
    return [section for section in (ShaderLimits, PixelPipes) if section.applies(document)]
