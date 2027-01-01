"""Edit one existing standard VESA detailed timing descriptor."""
from collections.abc import Mapping

from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QGridLayout, QLabel, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from .document import EditorDocument, FieldBinding


def totals(v: Mapping[str, int]) -> tuple[int, int]:
    if 'h_total' in v:
        return v['h_total'], v['v_total']
    return v['h_active'] + v['h_blanking_time'], v['v_active'] + v['v_blanking_time']


def refresh_rate(values: Mapping[str, int]) -> float:
    """Calculate the vertical frequency. Interlaced modes give the field rate."""
    h, lines = totals(values)
    return values['pixclk'] * 10000 / h / lines * (2 if values['miscinfo/INTERLACE'] else 1)


def regular_totals(values: Mapping[str, int]) -> int | None:
    if any(values.get('miscinfo/' + flag) for flag in
           ('INTERLACE', 'H_REPLICATIONBY2', 'V_REPLICATIONBY2', 'DOUBLECLOCK')):
        return None
    h, lines = totals(values)
    return h * lines


class ModeEditor(QDialog):
    def __init__(self, document: EditorDocument, record: Mapping[str, FieldBinding],
                 limit: float | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.document, self.record, self.limit = document, record, limit
        self.setWindowTitle(f"Edit VESA mode 0x{record['mode_num'].value:02X}" if 'mode_num' in record else
                            'Edit ' + record['h_total'].group)
        self.inputs = {}
        layout = QVBoxLayout(self)
        grid = QGridLayout()
        layout.addLayout(grid)
        for col, title in enumerate(('Timing', 'Horizontal (px)', 'Vertical (lines)')):
            grid.addWidget(QLabel(title), 0, col)
        absolute = 'h_total' in record
        rows = [
            ('Active', 'h_active', 'v_active'),
            ('Total', 'h_total', 'v_total') if absolute else ('Blanking', 'h_blanking_time', 'v_blanking_time'),
            ('Sync start', 'h_sync_start', 'v_sync_start') if absolute else ('Sync offset', 'h_sync_offset', 'v_sync_offset'),
            ('Sync width', 'h_sync_width', 'v_syncwidth')]
        if 'overscan_left' in record:
            rows.extend([('Overscan left / top', 'overscan_left', 'overscan_top'),
                         ('Overscan right / bottom', 'overscan_right', 'overscan_bottom')])
        elif not absolute:
            rows.append(('Border', 'h_border', 'v_border'))
        for row, (label, h, v) in enumerate(rows, 1):
            grid.addWidget(QLabel(label), row, 0)
            grid.addWidget(self.number(h), row, 1)
            grid.addWidget(self.number(v), row, 2)
        grid.addWidget(QLabel('Pixel clock'), 7, 0)
        grid.addWidget(self.number('pixclk', ' MHz'), 7, 1)
        if 'clock_select' in record:
            self.clocks = clocks = QComboBox()
            for choice in record['clock_select'].entry['choices']:
                clocks.addItem(choice['label'], choice['value'])
            clocks.setCurrentIndex(clocks.findData(record['clock_select'].value))
            clocks.setEnabled(record['clock_select'].editable)
            clocks.currentIndexChanged.connect(self.select_clock)
            self.inputs['clock_select'] = clocks
            grid.addWidget(clocks, 7, 2)
        self.calculate = QPushButton('Calculate clock')
        self.calculate.clicked.connect(self.calculate_clock)
        if 'refresh_rate' in record:
            grid.addWidget(QLabel('Stored refresh'), 8, 0)
            grid.addWidget(self.number('refresh_rate', ' Hz'), 8, 1)
            grid.addWidget(self.calculate, 8, 2)
        flags = [name for name in ('INTERLACE', 'HSYNC_POLARITY', 'VSYNC_POLARITY', 'DOUBLE_SCAN',
                                   'COMPOSITESYNC', 'H_REPLICATIONBY2', 'V_REPLICATIONBY2',
                                   'DOUBLECLOCK', 'HORIZONTAL_CUTOFF', 'VERTICAL_CUTOFF') if 'miscinfo/' + name in record]
        for i, name in enumerate(flags):
            key = 'miscinfo/' + name
            box = QCheckBox(name.replace('_', ' ').replace('BY2', ' ×2').title())
            box.setChecked(bool(record[key].value))
            box.setEnabled(record[key].editable)
            self.inputs[key] = box
            grid.addWidget(box, 9 + i // 3, i % 3)
        layout.addWidget(QLabel('The BIOS offers these pixel clocks. Choose one, then set the totals\n'
                                'for the target refresh rate.' if 'clock_select' in record else
                                'Stored refresh alone does not change the signal. Calculate the clock\n'
                                'from the target Hz and totals, or enter the pixel clock directly.'))
        self.preview = QLabel()
        layout.addWidget(self.preview)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setStyleSheet('color: #ffad86')
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        for widget in self.inputs.values():
            signal = (widget.toggled if isinstance(widget, QCheckBox) else widget.currentIndexChanged
                      if isinstance(widget, QComboBox) else widget.valueChanged)
            signal.connect(self.update_preview)
        self.update_preview()

    def number(self, key: str, suffix: str = '') -> QDoubleSpinBox | QSpinBox:
        field = self.record[key]
        scale = 100 if key == 'pixclk' else 1
        box = QDoubleSpinBox() if scale == 100 else QSpinBox()
        maximum = field.entry.get('maximum', (1 << field.entry['bits']) - 1)
        if scale == 100:
            box.setSingleStep(0.01)
            box.setMaximum(maximum / scale)
            box.setValue(field.value / scale)
        else:
            box.setRange(field.entry.get('minimum', 0), maximum)
            box.setSingleStep(field.entry.get('divisor', 1))
            box.setValue(field.value)
        box.setSuffix(suffix)
        box.setEnabled(field.editable)
        self.inputs[key] = box
        return box

    def values(self) -> dict[str, int]:
        return {key: int(box.isChecked()) if isinstance(box, QCheckBox)
                else box.currentData() if isinstance(box, QComboBox)
                else round(box.value() * (100 if key == 'pixclk' else 1))
                for key, box in self.inputs.items()}

    def select_clock(self, index: int) -> None:
        self.inputs['pixclk'].setValue(self.record['clock_select'].entry['choices'][index]['clock'] / 100)

    def update_preview(self) -> None:
        v = self.values()
        h, lines = totals(v)
        self.pixels = regular_totals(v)
        stored = v.get('refresh_rate')
        self.calculate.setEnabled(bool(self.pixels and stored
                                       and self.record['pixclk'].editable))
        text = f'Totals   {h} × {lines}'
        if self.pixels:
            hz = v['pixclk'] * 10000 / self.pixels
            text += f'     Calculated refresh   {hz:.2f} Hz'
            if stored and abs(hz - stored) > 1:
                text += '  (differs from stored Hz)'
        else:
            text += '     Automatic clock calculation unavailable'
        self.preview.setText(text)
        self.error.clear()

    def calculate_clock(self) -> None:
        clock = round(self.pixels * self.values()['refresh_rate'] / 10000)
        if not 0 < clock <= 65535:
            self.error.setText('The calculated pixel clock is outside the firmware field range.')
            return
        self.inputs['pixclk'].setValue(clock / 100)

    def accept(self) -> None:
        v = self.values()
        if not all(v[k] for k in ('h_active', 'v_active', 'pixclk', 'h_sync_width', 'v_syncwidth')):
            self.error.setText('Active dimensions, sync widths and pixel clock must be positive.')
            return
        if 'h_total' in v:
            # The sync pulse of EGA modes can end in the next line.
            wrap = self.record['h_total'].entry.get('sync_wrap', 0)
            if (not v['h_active'] <= v['h_sync_start'] < v['h_total']
                    or v['h_sync_start'] + v['h_sync_width'] > v['h_total'] + wrap
                    or not v['v_active'] <= v['v_sync_start'] <= v['v_total'] - v['v_syncwidth']):
                self.error.setText('Sync must start after the active area and finish within the total.')
                return
        elif (v['h_sync_offset'] + v['h_sync_width'] > v['h_blanking_time']
                or v['v_sync_offset'] + v['v_syncwidth'] > v['v_blanking_time']):
            self.error.setText('Each sync offset plus width must fit inside its blanking interval.')
            return
        if self.limit and v['pixclk'] > self.limit * 100:
            self.error.setText(f'Pixel clock exceeds the firmware limit of {self.limit:g} MHz.')
            return
        changes = {self.record[k].key: value for k, value in v.items()
                   if value != self.record[k].value and self.record[k].editable}
        try:
            if changes:
                self.document.set_values(changes, 'Edit VESA mode')
        except ValueError as error:
            self.error.setText(str(error))
            return
        super().accept()
