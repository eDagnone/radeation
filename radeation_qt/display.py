"""Display mode defaults and standard VESA timing descriptors."""
from pathlib import Path

from .vesa_editor import ModeEditor, regular_totals, totals
from .display_limits import DMT, legacy_limit, monitor_range
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QPushButton, QHeaderView, QLabel, QMessageBox,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)


def rate_code(binding):
    code = binding.value & 0x7f
    # RadEdit treats 0x20 as an alternate 60 Hz encoding for VGA.
    return 0 if binding.key == 'display.refresh.640x480' and code == 32 else code


class DisplayPage(QWidget):
    def __init__(self, document):
        super().__init__()
        self.document = document
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)
        self.defaults = [b for b in document.bindings if b.key.startswith('display.refresh.')]
        self.records = {}
        for b in document.bindings:
            if b.key.startswith('board/tables/3/timings/'):
                index, name = b.key.removeprefix('board/tables/3/timings/').split('/', 1)
                self.records.setdefault(index, {})[name] = b
            elif b.key.startswith('displays/vesa_'):
                index, name = b.key.removeprefix('displays/vesa_').split('/')
                if b.entry['bits'] == 1:
                    name = 'miscinfo/' + name.upper()
                self.records.setdefault(index, {})[name] = b
        self.records = dict(sorted(self.records.items(), key=lambda item: int(item[0])))
        absolute = 'h_total' in self.records.get('0', {})
        title = 'Refresh defaults' if self.defaults else 'Standard VESA timings'
        if self.records:
            title += '  ·  1.1' if absolute else '  ·  1.2'
        heading = QLabel(title)
        heading.setStyleSheet('font-size: 21px; font-weight: bold')
        layout.addWidget(heading)
        if document.source_path:
            layout.addWidget(QLabel(document.source_path.name))
        self.output_defaults = []
        for key, binding in document.by_key.items():
            if '/DCE_Info/' not in key or not key.endswith('hardcode_mode_num'):
                continue
            instance, field = key.split('/DCE_Info/')
            output = {'vga_hardcode_mode_num': 'VGA / CRT', 'dfp_hardcode_mode_num': 'Digital',
                      'hardcode_mode_num': 'CRT / digital'}.get(field)
            if output:
                rate = document.by_key.get(key.removesuffix('mode_num') + 'refreshrate')
                self.output_defaults.append((instance, output, binding.value, rate.value if rate else None))
        if self.output_defaults:
            layout.addWidget(QLabel('Output defaults when EDID is unavailable (read-only)'))
            for instance, output, mode, rate in self.output_defaults:
                refresh = f'{rate} Hz' if rate else 'unspecified refresh'
                layout.addWidget(QLabel(f'{instance}   ·   {output}   ·   Mode 0x{mode:02X}   ·   {refresh}'))
        self.monitor = None
        self.legacy_max = legacy_limit(document)
        self.clock_field = (document.by_key.get('firmware/MaxPixelClock') or
                            document.by_key.get('displays/limits/max_pixel_clock'))
        if self.defaults:
            headers = ['Resolution', 'Default refresh', 'Available rates (Hz)', 'ROM offset', 'Byte']
            note = ('Clock and scan estimates use VESA DMT timings. A dash means no verified timing. Changing a rate replaces the whole byte, '
                    'including bit 7. These settings do not select a boot resolution.')
        elif self.records:
            headers = ['Mode', 'Resolution', 'Refresh', 'Pixel clock', 'Blanking', 'Sync offset', 'Sync width']
            if absolute:
                headers[4:6] = ['Total', 'Sync start']
            note = ('Double-click a row to edit an existing mode. Paired values show horizontal pixels × vertical lines. '
                    'Two refresh values mean stored / calculated Hz. The mode list does not indicate a boot preference.')
        else:
            heading.setText('Display Timings')
            layout.addWidget(QLabel('No supported refresh defaults or standard VESA timings decoded for this BIOS.'))
            layout.addStretch()
            return
        controls = QHBoxLayout()
        self.limit_label = QLabel()
        self.limit_label.setStyleSheet('font-size: 16px; font-weight: bold; color: #91d9ef')
        controls.addWidget(self.limit_label)
        controls.addStretch()
        if self.records:
            self.edit = QPushButton('Edit mode…')
            self.edit.clicked.connect(self.edit_mode)
            controls.addWidget(self.edit)
        load = QPushButton('Load EDID…')
        load.clicked.connect(self.load_edid)
        controls.addWidget(load)
        self.clear = QPushButton('Clear EDID')
        self.clear.clicked.connect(lambda: self.set_monitor(None))
        controls.addWidget(self.clear)
        layout.addLayout(controls)
        self.monitor_label = QLabel()
        self.monitor_label.setWordWrap(True)
        layout.addWidget(self.monitor_label)
        headers += ['Scan', 'Horizontal', 'Headroom', 'EDID range']
        if self.defaults:
            headers.insert(5, 'Pixel clock')
        self.table = table = QTableWidget(len(self.defaults or self.records), len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setAlternatingRowColors(True)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(46 if self.defaults else 32)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        table.horizontalHeader().setMinimumSectionSize(100)
        table.horizontalHeader().setFixedHeight(36)
        table.setStyleSheet('QTableWidget { background: #192b3c; alternate-background-color: #203548; '
                            'color: #edf5fc; gridline-color: #354b60 } '
                            'QHeaderView::section { background: #304b63; color: white; border: none }')
        layout.addWidget(table)
        if self.defaults:
            table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
            table.setMinimumHeight(38 + table.rowCount() * 46 + table.horizontalScrollBar().sizeHint().height())
            table.setMaximumHeight(table.minimumHeight())
            table.horizontalHeader().moveSection(3, 9)
            table.horizontalHeader().moveSection(3, 9)
            for row, binding in enumerate(self.defaults):
                combo = QComboBox()
                combo.activated.connect(lambda i, b=binding, c=combo: self.change(b, c.itemData(i)))
                table.setCellWidget(row, 1, combo)
        else:
            table.setSelectionMode(QTableWidget.SingleSelection)
            table.cellDoubleClicked.connect(lambda row, column: self.edit_mode())
            table.currentCellChanged.connect(self.update_edit_button)
        description = QLabel(
            'These settings generally affect VESA mode in the BIOS or MS-DOS. Once the OS loads, '
            'virtually all native GPU drivers can set their own resolutions and refresh rates '
            'within the limits of the GPU, connection and monitor.\n' + note)
        description.setWordWrap(True)
        layout.addWidget(description)
        if self.defaults:
            layout.addStretch()
        self.set_monitor(None)
        if self.records:
            table.setCurrentCell(0, 0)
        document.listeners.append(self.refresh)

    def selected_record(self):
        row = self.table.currentRow()
        return list(self.records.values())[row] if row >= 0 else {}

    def update_edit_button(self):
        self.edit.setEnabled(any(b.editable for b in self.selected_record().values()))

    def edit_mode(self):
        if self.edit.isEnabled():
            ModeEditor(self.document, self.selected_record(), self.limit, self).exec()

    def load_edid(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Load binary monitor EDID', '',
                                              'EDID (*.bin *.edid);;All files (*)')
        if path:
            try:
                with Path(path).open('rb') as stream:
                    self.set_monitor(monitor_range(stream.read(32769)))
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, 'Cannot load EDID', str(error))

    def set_monitor(self, monitor):
        self.monitor = monitor
        self.clear.setEnabled(bool(monitor))
        if monitor:
            clock = f'{monitor.max_clock:g} MHz' if monitor.max_clock else 'clock unspecified'
            text = (f'EDID   {monitor.min_h}–{monitor.max_h} kHz horizontal   ·   '
                    f'{monitor.min_v}–{monitor.max_v} Hz vertical   ·   {clock}   '
                    'Range checks do not guarantee mode support.')
        else:
            text = 'No monitor loaded. Load a binary EDID to compare scan rates and pixel clocks with monitor limits.'
        self.monitor_label.setText(text)
        self.refresh()

    def metrics(self, scan, clock, total, vertical):
        horizontal = clock * 1000 / total if total and clock else None
        margin = 100 * (1 - clock / self.limit) if self.limit and clock else None
        status = self.monitor.check(clock, horizontal, vertical) if self.monitor and horizontal else '—'
        return [scan, f'{horizontal:.2f} kHz' if horizontal else '—',
                f'{margin:.1f}%' if margin is not None else '—', status]

    def change(self, binding, value):
        try:
            self.document.set_values({binding.key: value}, 'CRT refresh')
        except Exception as error:
            self.refresh()
            QMessageBox.warning(self, 'Refresh change failed', str(error))

    def fill(self, row, values):
        for column, value in enumerate(values):
            if value is not None:
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(row, column, item)

    def refresh(self):
        self.limit = self.clock_field.value / 100 if self.clock_field else self.legacy_max
        label = f'{self.limit:g} MHz' if self.limit else 'unavailable'
        self.limit_label.setText(f'Maximum pixel clock   {label}')
        for row, b in enumerate(self.defaults):
            combo = self.table.cellWidget(row, 1)
            combo.clear()
            choices = b.entry['choices']
            for choice in choices:
                combo.addItem(choice['label'], choice['value'])
            index = combo.findData(rate_code(b))
            if index < 0:
                combo.addItem('Unknown', b.value)
                index = combo.count() - 1
            combo.setCurrentIndex(index)
            combo.setEnabled(b.editable)
            combo.setToolTip(b.reason if not b.editable else b.entry['description'])
            rates = '   '.join(c['label'].replace(' Hz', '').replace(' interlaced', 'i') for c in choices)
            resolution = b.key.split('.')[-1]
            code = rate_code(b)
            timing = DMT.get(resolution, {}).get(code)
            scan = '—'
            clock = total = vertical = None
            if timing:
                khz, total, lines = timing
                clock = khz / 1000
                interlaced = resolution == '1024x768' and code == 8
                scan = 'Interlaced' if interlaced else 'Progressive'
                vertical = khz * 1000 / total / lines * (2 if interlaced else 1)
            elif resolution == '1280x1024' and code in (16, 8):
                scan = 'Interlaced'
            self.fill(row, [b.key.split('.')[-1].replace('x', ' × '), None, '    ' + rates + '    ',
                            f"0x{b.entry['offset']:04X}", f'0x{b.value:02X}',
                            f'{clock:.3f}'.rstrip('0').rstrip('.') + ' MHz' if clock else '—']
                      + self.metrics(scan, clock, total, vertical))
        for row, record in enumerate(self.records.values()):
            v = {name: b.value for name, b in record.items()}
            h, lines = totals(v)
            if 'h_total' in v:
                span, sync = f'{h} × {lines}', f"{v['h_sync_start']} × {v['v_sync_start']}"
            else:
                span = f"{v['h_blanking_time']} × {v['v_blanking_time']}"
                sync = f"{v['h_sync_offset']} × {v['v_sync_offset']}"
            pixels = regular_totals(v)
            hz = v['pixclk'] * 10000 / pixels if pixels else v['refresh_rate']
            refresh = f"{v['refresh_rate']} Hz" + (' (i)' if v['miscinfo/INTERLACE'] else '')
            if pixels and abs(hz - v['refresh_rate']) > 1:
                refresh = f"{v['refresh_rate']} / {hz:.1f} Hz"
            self.fill(row, [f"0x{v['mode_num']:02X}", f"{v['h_active']} × {v['v_active']}",
                            refresh,
                            f"{v['pixclk'] / 100:.2f} MHz",
                            span, sync,
                            f"{v['h_sync_width']} × {v['v_syncwidth']}"]
                      + self.metrics('Interlaced' if v['miscinfo/INTERLACE'] else 'Progressive',
                                     v['pixclk'] / 100, h,
                                     hz))
