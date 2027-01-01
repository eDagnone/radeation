from dataclasses import replace
from decimal import Decimal

from PySide6.QtCore import Qt, QSignalBlocker, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QComboBox, QHeaderView, QMessageBox, QStyledItemDelegate, QTableWidget,
                               QTableWidgetItem)

from .clock_context import clock_record_labels
from .document import AVFS_WARNING, CellName
from .exact_voltages import exact_voltage, restore
from .memory_pll import needs_pll_change


# Backgrounds that show which cells use the same voltage reference, in the order of their first use
REFERENCES = ('#7a3a2c', '#2c6540', '#5a4391', '#6f5a17', '#1d6872', '#86316a', '#35599c', '#52611c', '#8a4512', '#4d5068')


class NameDelegate(QStyledItemDelegate):
    """Offers the named values of a cell in a list."""

    def createEditor(self, parent, option, index):
        names, _ = self.parent().names[index.row(), index.column()]
        if not names:
            return super().createEditor(parent, option, index)
        editor = QComboBox(parent)
        editor.setEditable(True)
        editor.setInsertPolicy(QComboBox.NoInsert)
        editor.addItems(dict.fromkeys(name.text for name in names.values()))
        editor.view().setMinimumWidth(editor.view().sizeHintForColumn(0) + 30)  # The cell can be narrower.
        return editor

    def setEditorData(self, editor, index):
        if isinstance(editor, QComboBox):
            editor.setCurrentText(index.data())
            editor.lineEdit().selectAll()
        else:
            super().setEditorData(editor, index)

    def setModelData(self, editor, model, index):
        if isinstance(editor, QComboBox):
            model.setData(index, editor.currentText())
        else:
            super().setModelData(editor, model, index)


class CurveTable(QTableWidget):
    pll_change_needed = Signal(int)  # Requested memory clock in units of 10 kHz

    def __init__(self, document, series):
        super().__init__()
        self.document = document
        self.series = series
        self.verticalHeader().hide()
        self.horizontalHeader().hide()
        self.verticalHeader().setMinimumSectionSize(20)
        self.verticalHeader().setDefaultSectionSize(24)
        self.setStyleSheet('QTableWidget {background:#172637; color:#edf5ff; gridline-color:#314559}'
                           'QLineEdit {background:white; color:black; padding:0}')
        self.setItemDelegate(NameDelegate(self))
        self.itemChanged.connect(self.commit_value)
        document.listeners.append(self.refresh)
        self.refresh()

    def cell(self, row, col, text, tooltip='', editable=False):
        item = QTableWidgetItem(text)
        item.setToolTip(tooltip)
        if not editable:
            item.setFlags(item.flags() & ~Qt.ItemIsEditable)
        if not row or not col:
            item.setBackground(QColor('#263c51'))
        if col:
            item.setTextAlignment(Qt.AlignCenter)
        if row and col and not col % 2:
            item.setForeground(QColor('#9cb2c7' if text in ('0%', '—') else '#61dfc2'))
        self.setItem(row, col, item)
        return item

    def mark(self, item, reference):
        if reference:
            colors = self.document.reference_colors
            item.setBackground(QColor(REFERENCES[colors.setdefault(reference, len(colors)) % len(REFERENCES)]))

    def refresh(self):
        with QSignalBlocker(self):
            self.populate()

    def populate(self):
        s = self.series
        traces = s.table_rows()
        rows = []
        if not s.index_x:
            rows.append((s.x_label, s.x_scale, s.voltage_x, {}, None))
        for trace in traces:
            unit = 'mV' if trace.voltage else '%' if s.fan else 'MHz'
            cells = {}
            counts = {}
            for p in trace.points:
                index = p.index_reference.value if p.index_reference else p.index
                key = (index, counts.get(index, 0))
                counts[index] = key[1] + 1
                cells[key] = p.binding(self.document)
                if not s.index_x:
                    rows[0][3][key] = p.x_binding(self.document)
            unit = unit if trace.unit is None else trace.unit
            rows.append((f'{trace.label} ({unit})' if unit else trace.label, trace.scale, trace.voltage, cells, trace))
        self.columns = sorted(set().union(*(r[3] for r in rows)))
        self.clearSpans()
        self.clearContents()
        self.targets = {}
        self.checks = {}
        self.names = {}  # The names of the values of each target, and whether it accepts others
        self.setColumnCount(2 * len(self.columns) + 1)
        self.setRowCount(1 + len(rows))
        roles = clock_record_labels(self.document) if s.clock_records else {}
        self.cell(0, 0, s.x_label if s.index_x else 'Record')
        for i, (index, _) in enumerate(self.columns):
            col = 2 * i + 1
            self.setSpan(0, col, 1, 2)
            role = roles.get(index, '')
            title = (s.columns or {}).get(index, str(index))
            item = self.cell(0, col, f'{title}\n{role}' if role else title, role)
            if s.lookup:
                self.mark(item, title.split('\n')[0])
        for row, (label, scale, voltage, cells, trace) in enumerate(rows, 1):
            self.cell(row, 0, label)
            for i, key in enumerate(self.columns):
                col = 2 * i + 1
                b = cells.get(key)
                if b is None:
                    self.cell(row, col, '—')
                    self.cell(row, col + 1, '')
                    continue
                virtual = voltage and b.value >= 0xff00
                names = trace.names(b) if trace and trace.names else {}
                free = not names.keys() - {b.value} or trace.free
                if voltage and b.original >= 0xff00 and b.original not in names:
                    names = names | {b.original: CellName(f'ID {b.original:#x}')}  # To go back to it
                name, default = names.get(b.value), names.get(b.original)
                value = name.text if name else f'ID {b.value:#x}' if virtual else f'{b.value / scale:.12g}'
                reason = '' if b.editable else b.reason
                if voltage and b.original >= 0xff00 and not reason:
                    reason = self.document.follows(b)
                    if s.clock_records and roles.get(key[0]) == 'Boot':
                        reason = 'The Linux driver uses the startup voltage for this state instead.'
                text = default.text if default else f'{b.original / scale:.12g}'
                if default and default.voltage and default.original and default.voltage != default.original:
                    text = f'{default.original:g}'  # The level has changed, but not its default.
                elif default and b.value != b.original and default.text.endswith('→ none'):
                    text = f'ID {b.original:#x}' if b.original >= 0xff00 else str(b.original)  # An edit took its level.
                tip = (f'{b.key}\nDefault: {text}\n'
                       + (reason or 'Editable'))
                if name and name.note:
                    tip += f'\n{name.note}'
                    if '→' in name.text and not self.document.voltage_problem(b, b.value):
                        edits, why = exact_voltage(self.document, b, b.value)
                        if edits:
                            tip += f'\nThe editor can now set a level to {b.value} mV. Enter the number again.'
                        elif why:
                            tip += f'\nThe editor did not set a level to {b.value} mV. {why}'
                if virtual and not reason:
                    tip += '\nThe driver sets this voltage for each chip. Enter a number in mV to use the same voltage for all.'
                    if b.key.startswith('pp/vddc_lookup/'):
                        tip += f'\n{AVFS_WARNING}'
                item = self.cell(row, col, value, tip, not reason)
                if name:
                    self.mark(item, name.reference)
                if not reason:
                    self.targets[row, col] = b, scale
                    self.names[row, col] = names, free
                    self.checks[row, col] = trace.names if trace else None
                if b.automatically_changed:
                    item.setBackground(QColor('#ffe066'))
                    item.setForeground(QColor('#172637'))
                    item.setToolTip(tip + '\nUpdated automatically by another setting')
                elif b.value != b.original:
                    item.setForeground(QColor('#61dfc2'))
                delta = '—'
                if name or default:
                    now = name.voltage if name else None if virtual else b.value
                    stock = default.original if default else None if b.original >= 0xff00 else b.original
                    if now and stock:
                        delta = '0%' if now == stock else f'{now / stock - 1:+.2%}'
                elif not virtual and not (voltage and b.original >= 0xff00) and b.original:
                    delta = '0%' if b.value == b.original else f'{(b.value / b.original - 1):+.2%}'
                self.cell(row, col + 1, delta, tip)
        self.setColumnWidth(0, max(300, max(self.fontMetrics().horizontalAdvance(self.item(r, 0).text())
                                             for r in range(self.rowCount()) if self.item(r, 0)) + 22))
        header = self.horizontalHeader()
        # Names can be longer than numbers.
        header.setMinimumSectionSize(max([94] + [self.fontMetrics().horizontalAdvance(self.item(r, c).text()) + 16
                                                 for r in range(1, self.rowCount()) for c in range(1, self.columnCount())
                                                 if self.item(r, c)]))
        for col in range(1, self.columnCount()):
            header.setSectionResizeMode(col, QHeaderView.Stretch)
        self.fit_header()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.series.clock_records:
            self.fit_header()

    def fit_header(self):
        if self.series.clock_records or self.series.columns:
            self.resizeRowToContents(0)
        self.setFixedHeight(self.verticalHeader().length() + 2 + self.horizontalScrollBar().sizeHint().height())

    def commit_value(self, item):
        target = self.targets.get((item.row(), item.column()))
        if target is None:
            return
        binding, scale = target
        names, free = self.names[item.row(), item.column()]
        text = item.text().strip()
        try:
            same = [value for value, name in names.items() if text == name.text]
            entries = [(value, name._replace(text=name.text.split(' (video')[0])) for value, name in names.items() if '→' not in name.text]
            # The name of an ID that gives another voltage is longer.
            same = same or [value for value in names if value >= 0xff00 and text.lower() == f'id {value:#x}']
            named = (same or
                     [value for value, name in entries if text.lower() in (
                         name.text.lower(), name.text.lower().split(' · ')[0], name.reference.lower())]
                     or [value for value, name in entries if value < 0xff00 and name.voltage is not None
                         and text == f'{name.voltage:g}']) if text else []
            if named:
                raw = binding.value if binding.value in named else named[0]
            elif text and not free:
                raise ValueError('Choose one of the values in the list.')
            else:
                raw = Decimal(text) * scale if text else binding.original
            if raw != int(raw):
                raise ValueError('Too many decimal places for this BIOS field.')
            edits, reason = exact_voltage(self.document, binding, int(raw)) if text and not named else (None, '')
            if edits:
                self.document.set_values(edits, 'Voltage', automatic=edits.keys() - {binding.key})
                return self.refresh()
            check = self.checks[item.row(), item.column()]
            if check and raw not in (binding.value, binding.original):
                name = check(replace(binding, entry=dict(binding.entry, value=int(raw)), preview_values=None)).get(int(raw))
                problem = name.problem if name and (not named or names[raw].text.endswith('→ none')) else ''
                if problem := problem or self.document.voltage_problem(binding, int(raw)):
                    raise ValueError(f'{problem}\n\n{reason}' if reason and reason != problem else problem)
            if binding.key == 'boot.mclk' and needs_pll_change(self.document, int(raw)):
                self.pll_change_needed.emit(int(raw))
            elif check and (not text or raw != binding.value and (
                    raw >= 0xff00 or raw == binding.original and not (named and '→' not in names[raw].text))):
                edits = restore(self.document, binding, int(raw))
                self.document.set_values(edits, automatic=edits.keys() - {binding.key})
            else:
                self.document.set_values({binding.key: int(raw)})
        except Exception as error:
            QMessageBox.warning(self, 'Value rejected', str(error))
        self.refresh()
