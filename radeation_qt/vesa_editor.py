"""Edit one existing standard VESA detailed timing descriptor."""
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QGridLayout, QLabel, QPushButton, QSpinBox, QVBoxLayout)


def regular_totals(values):
    if any(values['miscinfo/' + flag] for flag in
           ('INTERLACE', 'H_REPLICATIONBY2', 'V_REPLICATIONBY2', 'DOUBLECLOCK')):
        return None
    return ((values['h_active'] + values['h_blanking_time'])
            * (values['v_active'] + values['v_blanking_time']))


class ModeEditor(QDialog):
    def __init__(self, document, record, limit, parent=None):
        super().__init__(parent)
        self.document, self.record, self.limit = document, record, limit
        self.setWindowTitle(f"Edit VESA mode 0x{record['mode_num'].value:02X}")
        self.inputs = {}
        layout = QVBoxLayout(self)
        grid = QGridLayout()
        layout.addLayout(grid)
        for col, title in enumerate(('Timing', 'Horizontal (px)', 'Vertical (lines)')):
            grid.addWidget(QLabel(title), 0, col)
        for row, (label, h, v) in enumerate((
                ('Active', 'h_active', 'v_active'),
                ('Blanking', 'h_blanking_time', 'v_blanking_time'),
                ('Sync offset', 'h_sync_offset', 'v_sync_offset'),
                ('Sync width', 'h_sync_width', 'v_syncwidth'),
                ('Border', 'h_border', 'v_border')), 1):
            grid.addWidget(QLabel(label), row, 0)
            grid.addWidget(self.number(h), row, 1)
            grid.addWidget(self.number(v), row, 2)
        grid.addWidget(QLabel('Pixel clock'), 6, 0)
        grid.addWidget(self.number('pixclk', ' MHz'), 6, 1)
        grid.addWidget(QLabel('Stored refresh'), 7, 0)
        grid.addWidget(self.number('refresh_rate', ' Hz'), 7, 1)
        self.calculate = QPushButton('Calculate clock')
        self.calculate.clicked.connect(self.calculate_clock)
        grid.addWidget(self.calculate, 7, 2)
        for i, name in enumerate(('INTERLACE', 'HSYNC_POLARITY', 'VSYNC_POLARITY',
                                  'COMPOSITESYNC', 'H_REPLICATIONBY2', 'V_REPLICATIONBY2',
                                  'DOUBLECLOCK', 'HORIZONTAL_CUTOFF', 'VERTICAL_CUTOFF')):
            key = 'miscinfo/' + name
            box = QCheckBox(name.replace('_', ' ').replace('BY2', ' ×2').title())
            box.setChecked(bool(record[key].value))
            box.setEnabled(record[key].editable)
            self.inputs[key] = box
            grid.addWidget(box, 8 + i // 3, i % 3)
        layout.addWidget(QLabel('Stored refresh alone does not change the signal. Calculate the clock\n'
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
            signal = widget.toggled if isinstance(widget, QCheckBox) else widget.valueChanged
            signal.connect(self.update_preview)
        self.update_preview()

    def number(self, key, suffix=''):
        field = self.record[key]
        scale = 100 if key == 'pixclk' else 1
        box = QDoubleSpinBox() if scale == 100 else QSpinBox()
        maximum = (1 << field.entry['bits']) - 1
        if scale == 100:
            box.setSingleStep(0.01)
            box.setMaximum(maximum / scale)
            box.setValue(field.value / scale)
        else:
            box.setMaximum(maximum)
            box.setValue(field.value)
        box.setSuffix(suffix)
        box.setEnabled(field.editable)
        self.inputs[key] = box
        return box

    def values(self):
        return {key: int(box.isChecked()) if isinstance(box, QCheckBox)
                else round(box.value() * (100 if key == 'pixclk' else 1))
                for key, box in self.inputs.items()}

    def update_preview(self):
        v = self.values()
        h = v['h_active'] + v['h_blanking_time']
        lines = v['v_active'] + v['v_blanking_time']
        self.pixels = regular_totals(v)
        self.calculate.setEnabled(bool(self.pixels and v['refresh_rate']
                                       and self.record['pixclk'].editable))
        text = f'Totals   {h} × {lines}'
        if self.pixels:
            hz = v['pixclk'] * 10000 / self.pixels
            text += f'     Calculated refresh   {hz:.2f} Hz'
            if abs(hz - v['refresh_rate']) > 1:
                text += '  (differs from stored Hz)'
        else:
            text += '     Automatic clock calculation unavailable'
        self.preview.setText(text)
        self.error.clear()

    def calculate_clock(self):
        clock = round(self.pixels * self.values()['refresh_rate'] / 10000)
        if not 0 < clock <= 65535:
            self.error.setText('The calculated pixel clock is outside the firmware field range.')
            return
        self.inputs['pixclk'].setValue(clock / 100)

    def accept(self):
        v = self.values()
        if not all(v[k] for k in ('h_active', 'v_active', 'pixclk', 'h_sync_width', 'v_syncwidth')):
            self.error.setText('Active dimensions, sync widths and pixel clock must be positive.')
            return
        if (v['h_sync_offset'] + v['h_sync_width'] > v['h_blanking_time']
                or v['v_sync_offset'] + v['v_syncwidth'] > v['v_blanking_time']):
            self.error.setText('Each sync offset plus width must fit inside its blanking interval.')
            return
        if self.limit and v['pixclk'] > self.limit * 100:
            self.error.setText(f'Pixel clock exceeds the firmware limit of {self.limit:g} MHz.')
            return
        changes = {self.record[k].key: value for k, value in v.items() if value != self.record[k].value}
        try:
            if changes:
                self.document.set_values(changes, 'Edit VESA mode')
        except ValueError as error:
            self.error.setText(str(error))
            return
        super().accept()
