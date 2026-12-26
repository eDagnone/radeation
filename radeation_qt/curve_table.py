from decimal import Decimal

from PySide6.QtCore import Qt, QSignalBlocker, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTableWidget, QTableWidgetItem, QMessageBox, QHeaderView

from .clock_context import clock_record_labels
from .memory_pll import needs_pll_change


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

    def refresh(self):
        with QSignalBlocker(self):
            self.populate()

    def populate(self):
        s = self.series
        traces = s.table_rows()
        rows = []
        if not s.index_x:
            rows.append((s.x_label, s.x_scale, s.voltage_x, {}))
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
            rows.append((f'{trace.label} ({unit})', trace.scale, trace.voltage, cells))
        self.columns = sorted(set().union(*(r[3] for r in rows)))
        self.clearSpans()
        self.clearContents()
        self.targets = {}
        self.setColumnCount(2 * len(self.columns) + 1)
        self.setRowCount(1 + len(rows))
        roles = clock_record_labels(self.document) if s.clock_records else {}
        self.cell(0, 0, s.x_label if s.index_x else 'Record')
        for i, (index, _) in enumerate(self.columns):
            col = 2 * i + 1
            self.setSpan(0, col, 1, 2)
            role = roles.get(index, '')
            self.cell(0, col, f'{index}\n{role}' if role else str(index), role)
        for row, (label, scale, voltage, cells) in enumerate(rows, 1):
            self.cell(row, 0, label)
            for i, key in enumerate(self.columns):
                col = 2 * i + 1
                b = cells.get(key)
                if b is None:
                    self.cell(row, col, '—')
                    self.cell(row, col + 1, '')
                    continue
                virtual = voltage and b.value >= 0xff00
                value = f'ID {b.value:#x}' if virtual else f'{b.value / scale:.12g}'
                tip = f'{b.key}\nDefault: {b.original / scale:.12g}\n' + ('Editable' if b.editable else b.reason)
                item = self.cell(row, col, value, tip, b.editable and not virtual)
                if b.editable and not virtual:
                    self.targets[row, col] = (b, scale)
                if b.automatically_changed:
                    item.setBackground(QColor('#ffe066'))
                    item.setForeground(QColor('#172637'))
                    item.setToolTip(tip + '\nUpdated automatically by another setting')
                elif b.value != b.original:
                    item.setForeground(QColor('#61dfc2'))
                delta = '—'
                if not virtual and not (voltage and b.original >= 0xff00) and b.original:
                    delta = '0%' if b.value == b.original else f'{(b.value / b.original - 1):+.2%}'
                self.cell(row, col + 1, delta, tip)
        self.setColumnWidth(0, max(300, max(self.fontMetrics().horizontalAdvance(self.item(r, 0).text())
                                             for r in range(self.rowCount()) if self.item(r, 0)) + 22))
        header = self.horizontalHeader()
        header.setMinimumSectionSize(94)
        for col in range(1, self.columnCount()):
            header.setSectionResizeMode(col, QHeaderView.Stretch)
        self.fit_header()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.series.clock_records:
            self.fit_header()

    def fit_header(self):
        if self.series.clock_records:
            self.resizeRowToContents(0)
        self.setFixedHeight(self.verticalHeader().length() + 2 + self.horizontalScrollBar().sizeHint().height())

    def commit_value(self, item):
        target = self.targets.get((item.row(), item.column()))
        if target is None:
            return
        binding, scale = target
        try:
            raw = Decimal(item.text().strip()) * scale if item.text().strip() else binding.original
            if raw != int(raw):
                raise ValueError('Too many decimal places for this BIOS field.')
            if binding.key == 'boot.mclk' and needs_pll_change(self.document, int(raw)):
                self.pll_change_needed.emit(int(raw))
            else:
                self.document.set_values({binding.key: int(raw)})
        except Exception as error:
            QMessageBox.warning(self, 'Value rejected', str(error))
        self.refresh()
