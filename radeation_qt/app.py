import sys
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtGui import QAction, QCloseEvent, QColor, QKeySequence, QPalette
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMainWindow,
    QMessageBox, QScrollArea, QSplitter, QTabWidget, QTextEdit, QVBoxLayout, QWidget)

from .document import EditorDocument, FieldBinding, curves
from .display import DisplayPage
from .timing_matrix import timing_page
from .clock_editor import ClockContextPanel
from .clock_context import supported as combined_clocks_supported
from .widgets import CurveWidget, CurveValueModel, EditableTable, FieldModel, Spreadsheet, HIGHLIGHT, HIGHLIGHT_TEXT


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.document = None
        self.setWindowTitle('Radeation BIOS Editor')
        self.resize(1280, 820)
        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)
        self.welcome = QLabel('Open a BIOS ROM or a complete Radeation JSON export.\n\nEdit PowerPlay, memory timings and supported curves.\nChanges are validated against the embedded source BIOS.\nSave to a new file to preserve your source.')
        self.welcome.setAlignment(Qt.AlignCenter)
        self.tabs.addTab(self.welcome, 'Start')
        bar = self.addToolBar('Document')
        self.actions = {}
        for title, callback, shortcut in [('Open…', self.open_dialog, QKeySequence.Open),
                ('Save JSON as…', lambda: self.save(False), QKeySequence.SaveAs),
                ('Export ROM as…', lambda: self.save(True), None),
                ('Undo', self.undo, QKeySequence.Undo), ('Redo', self.redo, QKeySequence.Redo),
                ('Review changes', self.review, None)]:
            action = QAction(title, self)
            action.triggered.connect(callback)
            if shortcut:
                action.setShortcut(shortcut)
            bar.addAction(action)
            self.actions[title] = action
        self.statusBar().showMessage('Ready. Source files are never overwritten.')
        self.refresh()

    def confirm_discard(self) -> bool:
        return not self.document or not self.document.dirty or QMessageBox.question(
            self, 'Unsaved edits', 'Discard edits made since the last save?',
            QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Cancel) == QMessageBox.Discard

    def closeEvent(self, event: QCloseEvent) -> None:
        event.accept() if self.confirm_discard() else event.ignore()

    def open_dialog(self) -> None:
        if not self.confirm_discard():
            return
        path, _ = QFileDialog.getOpenFileName(self, 'Open BIOS / JSON', str(Path.cwd() / 'bios'), 'BIOS and JSON (*.rom *.bin *.json);;All files (*)')
        if path:
            self.open_path(path)

    def open_path(self, path: str | Path) -> bool:
        try:
            document = EditorDocument.load(path)
        except Exception as error:
            QMessageBox.critical(self, 'Open failed', str(error))
            return False
        self.document = document
        while self.tabs.count():
            old_page = self.tabs.widget(0)
            self.tabs.removeTab(0)
            old_page.deleteLater()
        self.tabs.addTab(self.curves_page(document), 'Curves')
        self.register_tabs = QTabWidget()
        for category in ('PowerPlay', 'Memory timings', 'Other fields'):
            bindings = [b for b in document.bindings if b.category == category]
            self.register_tabs.addTab(self.table_page(bindings, category), category)
        self.tabs.addTab(self.register_tabs, 'Registers')
        self.tabs.addTab(DisplayPage(document), 'Display Timings')
        display_only = document.data.get('bios', {}).get('display_only', False)
        self.tabs.setTabEnabled(0, not display_only)
        self.tabs.setCurrentIndex(2 if display_only else 0)
        info = QTextEdit()
        info.setReadOnly(True)
        info.setPlainText(f"Source: {path}\nFormat: {document.data.get('format')}\nFields: {len(document.bindings)}\nWritable fields: {sum(b.editable for b in document.bindings)}\n\nAll numbers in the tables use firmware storage units. For example, 10kHz clocks divide by 100 to obtain MHz, and 0.01degC / 0.01% values divide by 100. Graph axes use human units.\n\nMemory timings expose each decoded register bitfield separately, grouped by memory module / timing record / register. Reserved bits and unknown layouts remain read-only. Search by path, register, name or value.\n\nCopy selections with Ctrl+C. Paste a single column of values into Value with Ctrl+V; the whole paste is validated and undone together. Named enum labels and hexadecimal integer input are accepted.\n\nModern signed BIOSes remain read-only where the backend requires it. This editor does not flash devices. Exporting bytes does not establish hardware stability.\n\nExcept for display-only edits, successful edits also apply 20 percent clock headroom and disable supported engine/memory spread spectrum. Supported editable numeric power/current upper limits become their storage maximum minus one. Orange cells show automatic changes. Explicitly edited fields take precedence in that transaction. Undo restores the whole transaction.")
        self.tabs.addTab(info, 'BIOS details / help')
        document.listeners.append(self.refresh)
        self.refresh()
        return True

    def curves_page(self, document: EditorDocument) -> QWidget:
        for callback in getattr(self, 'curve_callbacks', []):
            if callback in document.listeners:
                document.listeners.remove(callback)
        before = list(document.listeners)
        self.curve_signature = document.by_key.get('pp/header/0/PlatformCaps').value if 'pp/header/0/PlatformCaps' in document.by_key else None
        page = QWidget()
        layout = QVBoxLayout(page)
        description = QLabel('Graphs show stored BIOS records and lookup tables, not measured operating curves. Axis titles identify each value and its units. Modern policy tables are read-only; their notes identify frequency ranges and declared entries. Supported legacy points can be dragged or edited in the sidebar. Overlaid legacy dependency tables keep their fields independent.')
        description.setWordWrap(True)
        layout.addWidget(description)
        self.curve_tabs = QTabWidget()
        layout.addWidget(self.curve_tabs, 1)
        for series in curves(document):
            graph_page = QWidget()
            graph_layout = QVBoxLayout(graph_page)
            note = QLabel(series.note)
            note.setWordWrap(True)
            graph_layout.addWidget(note)
            split = QSplitter(Qt.Horizontal)
            graph = CurveWidget(document, series)
            if series.clock_record_axis:
                scroll = QScrollArea()
                scroll.setWidgetResizable(True)
                scroll.setWidget(graph)
                split.addWidget(scroll)
            else:
                split.addWidget(graph)
            values = EditableTable()
            values.setAlternatingRowColors(True)
            values.setModel(CurveValueModel(document, series, values))
            values.setColumnWidth(0, 350)
            values.setColumnWidth(1, 100)
            values.horizontalHeader().setStretchLastSection(True)
            if series.clock_record_axis and combined_clocks_supported(document):
                side = QTabWidget()
                side.addTab(ClockContextPanel(document, graph), 'Selected record')
                side.addTab(values, 'Raw fields')
                split.addWidget(side)
            else:
                split.addWidget(values)
            split.setSizes([700, 470])
            graph_layout.addWidget(split, 1)
            self.curve_tabs.addTab(graph_page, series.title)
        timings = timing_page(document)
        if timings is not None:
            self.curve_tabs.addTab(timings, "Memory timings")
        if not self.curve_tabs.count():
            self.curve_tabs.addTab(QLabel('No supported PowerPlay dependency or fan curve layout is decoded for this BIOS.\nAvailable named clocks and fan fields remain in the tables.'), 'Unavailable')
        self.curve_callbacks = [callback for callback in document.listeners if callback not in before]
        return page

    def table_page(self, bindings: list[FieldBinding], category: str) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        controls = QHBoxLayout()
        search = QLineEdit()
        search.setPlaceholderText('Search names, groups, values and descriptions…')
        controls.addWidget(search, 1)
        group = QComboBox()
        group.addItem('All groups')
        group.addItems(sorted({b.group for b in bindings}))
        controls.addWidget(group)
        layout.addLayout(controls)
        label = QLabel(f'{len(bindings)} decoded fields · double-click Value to edit · green direct edits · orange automatic updates · grey unchanged read-only')
        label.setWordWrap(True)
        layout.addWidget(label)
        if not bindings:
            layout.addWidget(QLabel('This BIOS has no supported decoded fields in this category. Check Other fields for recovered legacy names.'))
        model = FieldModel(self.document, bindings)
        class Filter(QSortFilterProxyModel):
            def filterAcceptsRow(self, row: int, parent: QModelIndex) -> bool:
                b = model.bindings[row]
                return (group.currentIndex() == 0 or b.group == group.currentText()) and search.text().lower() in ' '.join((b.key, b.group, b.name, str(b.value), b.entry.get('description', ''))).lower()
        proxy = Filter(page)
        proxy.setSourceModel(model)
        proxy.setSortRole(Qt.DisplayRole)
        search.textChanged.connect(proxy.invalidateFilter)
        group.currentIndexChanged.connect(proxy.invalidateFilter)
        view = Spreadsheet()
        view.setModel(proxy)
        view.setColumnWidth(0, 240)
        view.setColumnWidth(1, 240)
        view.setColumnWidth(2, 150)
        view.setColumnWidth(3, 100)
        view.setColumnWidth(4, 150)
        view.horizontalHeader().setStretchLastSection(True)
        model.dataChanged.connect(lambda *_: self.statusBar().showMessage('Changes validated.'))
        original_set = model.setData
        def set_data(index: QModelIndex, value: object, role: int | Qt.ItemDataRole = Qt.EditRole) -> bool:
            result = original_set(index, value, role)
            if not result and model.last_error:
                QMessageBox.warning(self, 'Edit rejected', model.last_error)
            return result
        model.setData = set_data
        layout.addWidget(view)
        return page

    def refresh(self) -> None:
        enabled = self.document is not None
        for title, action in self.actions.items():
            action.setEnabled(title == 'Open…' or enabled)
        self.actions['Undo'].setEnabled(enabled and bool(self.document.undo_stack))
        self.actions['Redo'].setEnabled(enabled and bool(self.document.redo_stack))
        if enabled:
            caps = self.document.by_key.get('pp/header/0/PlatformCaps')
            if caps and caps.value != getattr(self, 'curve_signature', None):
                selected = self.tabs.currentIndex()
                old = self.tabs.widget(0)
                self.tabs.removeTab(0)
                self.tabs.insertTab(0, self.curves_page(self.document), 'Curves')
                self.tabs.setCurrentIndex(selected)
                old.deleteLater()
            count = len(self.document.changes())
            self.setWindowTitle(f"{'* ' if self.document.dirty else ''}{self.document.source_path.name if self.document.source_path else 'BIOS'} — Radeation BIOS Editor")
            self.statusBar().showMessage(f'{count} changed fields · {self.document.data.get("format")} · source preserved')

    def undo(self) -> None:
        if self.document:
            self.document.undo()

    def redo(self) -> None:
        if self.document:
            self.document.redo()

    def save(self, rom: bool) -> None:
        if not self.document:
            return
        suffix = '.edited.rom' if rom else '.edited.json'
        initial = self.document.source_path.with_suffix(suffix) if self.document.source_path else Path('bios' + suffix)
        path, _ = QFileDialog.getSaveFileName(self, 'Export new ROM' if rom else 'Save complete JSON', str(initial), 'ROM (*.rom)' if rom else 'JSON (*.json)')
        if not path:
            return
        try:
            self.document.save(path, rom)
            self.statusBar().showMessage(f'Saved {path}')
        except Exception as error:
            QMessageBox.critical(self, 'Save failed', str(error))

    def review(self) -> None:
        if not self.document:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Changes from opened document')
        dialog.resize(950, 550)
        layout = QVBoxLayout(dialog)
        text = QTextEdit()
        text.setReadOnly(True)
        text.setPlainText('\n'.join(f'{b.key}\n  {old} → {new} {b.unit}' for b, old, new in self.document.changes()) or 'No changes.')
        layout.addWidget(text)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(dialog.reject)
        layout.addWidget(close)
        dialog.exec()



def configure_theme(application: QApplication) -> None:
    application.setStyle('Fusion')
    palette = application.palette()
    for group in (QPalette.Active, QPalette.Inactive, QPalette.Disabled):
        palette.setColor(group, QPalette.Highlight, QColor(HIGHLIGHT))
        palette.setColor(group, QPalette.HighlightedText, QColor(HIGHLIGHT_TEXT))
    application.setPalette(palette)
    application.setStyleSheet('QWidget { font-size: 13px; selection-background-color: HIGHLIGHT_COLOR; selection-color: HIGHLIGHT_FOREGROUND; } QMenu::item:selected { background: HIGHLIGHT_COLOR; color: HIGHLIGHT_FOREGROUND; } QMainWindow, QDialog { background: #152231; color: #e1ebf4; } QMainWindow QLabel, QDialog QLabel, QDialog QCheckBox, QStatusBar { color: #e1ebf4; } QToolBar { spacing: 8px; padding: 8px; } QTabWidget::pane { border: 1px solid #405366; } QLineEdit, QComboBox, QDoubleSpinBox { padding: 5px; }'.replace('HIGHLIGHT_COLOR', HIGHLIGHT).replace('HIGHLIGHT_FOREGROUND', HIGHLIGHT_TEXT))


def main(argv: Sequence[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    application = QApplication(argv)
    configure_theme(application)
    window = MainWindow()
    window.show()
    if len(argv) > 1:
        window.open_path(argv[1])
    return application.exec()
