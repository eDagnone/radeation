import sys
from collections.abc import Sequence
from functools import partial
from pathlib import Path

from PySide6.QtCore import QModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtGui import QAction, QCloseEvent, QColor, QKeySequence, QPalette
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMainWindow,
    QMessageBox, QScrollArea, QTabWidget, QTextEdit, QVBoxLayout, QWidget)

from radeation_cli.precombios.mach64 import memory_pll

from .document import EditorDocument, FieldBinding, curves, fan_curve_falls
from .display import DisplayPage
from .tweaks import TweaksPage
from .timing_matrix import timing_page, timing_records
from .curve_table import CurveTable
from .emulator_test import EmulatorTest, bios_kind
from .memory_channels import MemoryChannelsPage
from .memory_pll import MemoryPllPage
from .shader_limits import ShaderLimitsPage, document_limits
from .widgets import FieldModel, LazyPage, LazyTabs, Spreadsheet, HIGHLIGHT, HIGHLIGHT_TEXT


class RegisterModel(FieldModel):
    def setData(self, index: QModelIndex, value: object, role: int | Qt.ItemDataRole = Qt.EditRole) -> bool:
        result = super().setData(index, value, role)
        if not result and self.last_error:
            QMessageBox.warning(self.parent().window(), 'Edit rejected', self.last_error)
        return result


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.document = self.bios_kind = None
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
                ('Review changes', self.review, None), ('Test in emulator', self.test, None)]:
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
        path, _ = QFileDialog.getOpenFileName(self, 'Open BIOS / JSON', str(Path.cwd() / 'bios'), 'BIOS and JSON (*.rom *.bin *.vbi *.json);;All files (*)')
        if path:
            self.open_path(path)

    def open_path(self, path: str | Path) -> bool:
        try:
            document = EditorDocument.load(path)
        except Exception as error:
            QMessageBox.critical(self, 'Open failed', str(error))
            return False
        if self.document:
            self.document.listeners.clear()  # They keep the old pages and document alive.
        self.document = document
        self.bios_kind = bios_kind(document.original_rom)
        self.tabs = LazyTabs()
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        if document.warnings:
            warning = QLabel('\n'.join(document.warnings))
            warning.setWordWrap(True)
            warning.setTextFormat(Qt.PlainText)
            warning.setStyleSheet('color: #ffcc80; font-weight: bold; padding: 8px')
            layout.addWidget(warning)
        layout.addWidget(self.tabs, 1)
        self.setCentralWidget(page)  # deletes the previous tabs
        self.tabs.addTab(self.curves_page(document), 'Overclocking')
        self.register_tabs = LazyTabs()
        for category in ('PowerPlay', 'Memory timings', 'Other fields'):
            bindings = [b for b in document.bindings if b.category == category]
            self.register_tabs.addTab(LazyPage(document, partial(self.table_page, bindings, category)), category)
        self.tabs.addTab(self.register_tabs, 'Registers')
        self.tabs.addTab(LazyPage(document, partial(DisplayPage, document)), 'Display Timings')
        self.tabs.addTab(LazyPage(document, partial(TweaksPage, document)), 'Tweaks')
        self.tabs.addTab(LazyPage(document, partial(MemoryChannelsPage, document)), 'Memory Channels')
        if document_limits(document):
            self.tabs.addTab(LazyPage(document, partial(ShaderLimitsPage, document)), 'Shader Limits (experimental)')
        # Few of these images have decoded PowerPlay data, but most have memory timings.
        empty = (document.data.get('bios', {}).get('display_only', False)
                 and not curves(document) and not timing_records(document))
        self.tabs.setTabEnabled(0, not empty)
        self.tabs.setCurrentIndex(2 if empty else 0)
        info = QTextEdit()
        info.setReadOnly(True)
        info.setPlainText(f"Source: {path}\nFormat: {document.data.get('format')}\nFields: {len(document.bindings)}\nWritable fields: {sum(b.editable for b in document.bindings)}\n\nRegister values use firmware storage units. For example, 10kHz clocks divide by 100 to obtain MHz, and 0.01degC / 0.01% values divide by 100. Overclocking tables use human units.\n\nMemory timings expose each decoded register bitfield separately, grouped by memory module / timing record / register. Reserved bits and unknown layouts remain read-only. Search by path, register, name or value.\n\nCopy selections with Ctrl+C. Paste a single column of values into Value with Ctrl+V; the whole paste is validated and undone together. Named enum labels and hexadecimal integer input are accepted.\n\nModern BIOSes are read-only, except memory timings and selected power, clock, fan and voltage limits on Navi 10 (RX 5700 series), and voltages on the RX 6700 XT and Vega 64. Those images carry an AMD signature that this editor cannot regenerate. This editor does not flash devices. Exporting bytes does not establish hardware stability.\n\nExcept for display, memory channel, shader limit and Mac driver edits, successful edits also apply 20 percent clock headroom and disable supported engine/memory spread spectrum. Supported editable numeric power/current upper limits become their storage maximum minus one. Tweaks switches these on or off. Automatic changes appear yellow in Overclocking and orange in Registers. Explicitly edited fields take precedence in that transaction. Undo restores the whole transaction.")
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
        self.curve_tabs = LazyTabs()
        layout.addWidget(self.curve_tabs)
        pll_page = MemoryPllPage(document) if memory_pll(document.data) else None
        series_list = curves(document)
        if series_list:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            content = QWidget()
            content.setStyleSheet('QWidget#curveContent {background:#152231}')
            content.setObjectName('curveContent')
            stack = QVBoxLayout(content)
            hint = QLabel('Current values on the left, change from source BIOS on the right. Double-click a writable value to edit. '
                          'Cells with the same color share a voltage.' if any(series.lookup for series in series_list) else
                          'Current values on the left, change from source BIOS on the right. Double-click a writable value to edit.')
            hint.setStyleSheet('color:#c3d3e3')
            stack.addWidget(hint)
            for series in series_list:
                title = QLabel(series.title)
                title.setStyleSheet('color:#75dfcd; font-size:16px; font-weight:bold; padding-top:6px')
                if series.note.startswith(('Read-only', 'Editable')):
                    title.setToolTip(series.note)
                stack.addWidget(title)
                if series.warning:
                    warning = QLabel('⚠ ' + series.warning)
                    warning.setWordWrap(True)
                    warning.setStyleSheet('color:#ffcc80')
                    stack.addWidget(warning)
                table = CurveTable(document, series)
                table.pll_change_needed.connect(partial(self.show_pll_page, pll_page))
                stack.addWidget(table)
            stack.addStretch()
            scroll.setWidget(content)
            self.curve_tabs.addTab(scroll, 'Values' if any(b.editable and b.category != 'Mac' for b in document.bindings) else 'Values (read-only)')
        if timing_records(document):
            self.curve_tabs.addTab(LazyPage(document, partial(timing_page, document)), "Memory timings")
        if pll_page:
            self.curve_tabs.addTab(pll_page, 'Memory PLL')
        if not self.curve_tabs.count():
            self.curve_tabs.addTab(QLabel('No supported PowerPlay dependency or fan curve layout is decoded for this BIOS.\nAvailable named clocks and fan fields remain in the tables.'), 'Unavailable')
        self.curve_callbacks = [callback for callback in document.listeners if callback not in before]
        return page

    def show_pll_page(self, page: MemoryPllPage, clock: int) -> None:
        page.propose(clock)
        self.curve_tabs.setCurrentWidget(page)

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
        model = RegisterModel(self.document, bindings, page)
        class Filter(QSortFilterProxyModel):
            def filterAcceptsRow(self, row: int, parent: QModelIndex) -> bool:
                b = self.sourceModel().bindings[row]
                return (group.currentIndex() == 0 or b.group == group.currentText()) and search.text().lower() in ' '.join((b.key, b.group, b.name, str(b.value), b.description)).lower()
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
                self.tabs.insertTab(0, self.curves_page(self.document), 'Overclocking')
                self.tabs.setCurrentIndex(selected)
                old.deleteLater()
            count = len(self.document.changes())
            self.actions['Test in emulator'].setEnabled(bool(self.bios_kind and count))
            self.actions['Test in emulator'].setToolTip(
                'Only for cards from the Radeon 7200 on' if not self.bios_kind else
                'Compare startup and display modes with the source BIOS' if count else 'Nothing is changed')
            self.setWindowTitle(f"{'* ' if self.document.dirty else ''}{self.document.source_path.name if self.document.source_path else 'BIOS'} — Radeation BIOS Editor")
            self.statusBar().showMessage(f'{count} changed fields · {self.document.data.get("format")} · source preserved')

    def undo(self) -> None:
        if self.document:
            self.document.undo()

    def redo(self) -> None:
        if self.document:
            self.document.redo()

    def save(self, rom: bool) -> None:
        if not self.document or rom and fan_curve_falls(self.document) and QMessageBox.warning(
                self, 'Fan curve falls', 'Your edits make the temperature or duty fall from one fan point to the next. '
                'The fan may slow down as the card gets hotter.\n\nExport anyway?',
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
            return
        suffix = '.edited.rom' if rom else '.edited.json'
        initial = self.document.source_path.with_suffix(suffix) if self.document.source_path else Path('bios' + suffix)
        path, _ = QFileDialog.getSaveFileName(self, 'Export new ROM' if rom else 'Save complete JSON', str(initial), 'ROM (*.rom)' if rom else 'JSON (*.json)')
        if not path:
            return
        try:
            files = self.document.save(path, rom)
            self.statusBar().showMessage('Saved ' + ' and '.join(map(str, files)))
        except Exception as error:
            QMessageBox.critical(self, 'Save failed', str(error))

    def test(self) -> None:
        try:
            EmulatorTest(self.document, self.bios_kind, self).exec()
        except Exception as error:
            QMessageBox.critical(self, 'Test failed', str(error))

    def review(self) -> None:
        if not self.document:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Changes from opened document')
        dialog.resize(950, 550)
        layout = QVBoxLayout(dialog)
        text = QTextEdit()
        text.setReadOnly(True)
        text.setPlainText('\n'.join(f'{b.key}\n  {old} → {new if len(str(new)) < 500 else "driver from a Mac ROM"} {b.unit}' + (f'\n  {b.note}' if b.note else '') for b, old, new in self.document.changes()) or 'No changes.')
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
    application.setStyleSheet('QWidget { font-size: 13px; selection-background-color: HIGHLIGHT_COLOR; selection-color: HIGHLIGHT_FOREGROUND; } QMenu::item:selected { background: HIGHLIGHT_COLOR; color: HIGHLIGHT_FOREGROUND; } QMainWindow, QDialog { background: #152231; color: #e1ebf4; } QMainWindow QLabel, QDialog QLabel, QDialog QCheckBox, QMainWindow QCheckBox:enabled, QStatusBar { color: #e1ebf4; } QToolBar { spacing: 8px; padding: 8px; } QTabWidget::pane { border: 1px solid #405366; } QLineEdit, QComboBox, QDoubleSpinBox { padding: 5px; }'.replace('HIGHLIGHT_COLOR', HIGHLIGHT).replace('HIGHLIGHT_FOREGROUND', HIGHLIGHT_TEXT))


def main(argv: Sequence[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    application = QApplication(argv)
    configure_theme(application)
    window = MainWindow()
    window.show()
    if len(argv) > 1:
        window.open_path(argv[1])
    return application.exec()
