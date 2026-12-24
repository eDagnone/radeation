"""Display mode defaults and standard VESA timing descriptors."""
from collections.abc import Iterable, Sequence
from pathlib import Path

from .tv_hardware import hardware_report
from .vesa_editor import ModeEditor, regular_totals, totals
from .display_limits import DMT, MonitorRange, legacy_limit, monitor_range
from .document import EditorDocument, FieldBinding
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QScrollArea, QCheckBox, QGridLayout, QComboBox, QFileDialog, QHBoxLayout, QPushButton, QHeaderView, QLabel, QMessageBox,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)


def rate_code(binding: FieldBinding) -> int:
    code = binding.value & 0x7f
    # RadEdit treats 0x20 as an alternate 60 Hz encoding for VGA.
    return 0 if binding.key == 'display.refresh.640x480' and code == 32 else code


class DisplayPage(QWidget):
    def __init__(self, document: EditorDocument) -> None:
        super().__init__()
        self.document = document
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        self.scroll.setStyleSheet('QScrollArea { background: transparent }')
        content = QWidget()
        self.scroll.setWidget(content)
        content.setAutoFillBackground(False)
        self.scroll.viewport().setAutoFillBackground(False)
        outer.addWidget(self.scroll)
        layout = QVBoxLayout(content)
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
        if document.data.get('bios', {}).get('display_only'):
            layout.addWidget(QLabel('Only display settings are decoded for this BIOS revision.'))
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
            self.add_tv_controls(layout)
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
        self.style_table(table, headers, 46 if self.defaults else 32)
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
            table.setMinimumHeight(200)
            table.setSelectionMode(QTableWidget.SingleSelection)
            table.cellDoubleClicked.connect(lambda row, column: self.edit_mode())
            table.currentCellChanged.connect(self.update_edit_button)
        description = QLabel(
            'These settings generally affect VESA mode in the BIOS or MS-DOS. Once the OS loads, '
            'virtually all native GPU drivers can set their own resolutions and refresh rates '
            'within the limits of the GPU, connection and monitor.\n' + note)
        description.setWordWrap(True)
        layout.addWidget(description)
        self.add_tv_controls(layout)
        if self.defaults:
            layout.addStretch()
        self.set_monitor(None)
        if self.records:
            table.setCurrentCell(0, 0)
        document.listeners.append(self.refresh)

    @staticmethod
    def style_table(table: QTableWidget, headers: Sequence[str], height: int) -> None:
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setAlternatingRowColors(True)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(height)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        table.horizontalHeader().setMinimumSectionSize(100)
        table.horizontalHeader().setFixedHeight(36)
        table.setStyleSheet('QTableWidget { background: #192b3c; alternate-background-color: #203548; '
                            'color: #edf5fc; gridline-color: #354b60 } '
                            'QHeaderView::section { background: #304b63; color: white; border: none }')

    def add_tv_controls(self, layout: QVBoxLayout) -> None:
        fields = self.document.by_key
        rows = []
        def add(key: str, name: str) -> None:
            b = fields.get(key)
            if b and b.value is not None and b.entry.get('choices'):
                rows.append((name, b))

        add('tv.standard', 'Default standard')
        add('displays/tv/standard', 'Default standard')
        add('other/tv_standard/bootup_tv_standard', 'Default standard')
        add('features.tv_enabled', 'TV output')
        add('displays/support/tv1_support', 'TV1 output')
        add('displays/support/tv2_support', 'TV2 output')
        vivo = fields.get('features.vivo_enabled')
        if vivo and (vivo.editable or vivo.value):
            add(vivo.key, 'Video in / video out (VIVO)')
        prefix = 'other/multimedia_config_info_table/'
        inputs = ['tuner_type', 'video_decoder_type'] + [f'video_input{i}_type' for i in range(4)]
        has_input = any(fields[prefix + key].value for key in inputs if prefix + key in fields)
        if has_input:
            for key, name in [('tuner_type', 'Tuner'), ('video_input_for_tuner', 'Tuner input'),
                              ('video_decoder_type', 'Video decoder'), ('video_standard_crystal', 'Decoder crystal')]:
                add(prefix + key, name)
            for i in range(4):
                add(prefix + f'video_input{i}_type', f'Video input {i}')
        flags = [b for b in fields.values() if b.key.startswith(('tv.supported.', 'displays/tv/support_'))]
        if not rows and not flags:
            return
        title = QLabel('TV output and video input' if has_input or (vivo and vivo.value) else 'TV output')
        title.setStyleSheet('font-size: 21px; font-weight: bold')
        layout.addWidget(title)
        self.tv_table = table = QTableWidget(len(rows) + bool(flags), 3)
        self.style_table(table, ['Setting', 'BIOS value', 'Original'], 40)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        for col in (0, 2):
            table.horizontalHeader().setSectionResizeMode(col, QHeaderView.Interactive)
            table.setColumnWidth(col, 230)
        table.setFixedHeight(38 + min(table.rowCount(), 5) * 40)
        layout.addWidget(table)
        controls = []
        for row, (name, b) in enumerate(rows):
            table.setItem(row, 0, QTableWidgetItem(name))
            combo = QComboBox()
            for choice in b.entry['choices']:
                combo.addItem(choice['label'], choice['value'])
            if combo.findData(b.original) < 0:
                combo.addItem(f'Unknown ({b.original})', b.original)
            table.setItem(row, 2, QTableWidgetItem(combo.itemText(combo.findData(b.original))))
            combo.setEnabled(b.editable)
            combo.activated.connect(lambda i, c=combo, field=b: self.change(field, c.itemData(i), 'TV settings'))
            table.setCellWidget(row, 1, combo)
            controls.append((b, combo))
        if flags:
            row = len(rows)
            table.setItem(row, 0, QTableWidgetItem('Supported standards'))
            panel = QWidget()
            boxes = QGridLayout(panel)
            table.setRowHeight(row, 64)
            table.setFixedHeight(table.height() + 24)
            boxes.setContentsMargins(6, 0, 6, 0)
            original = []
            for index, b in enumerate(flags):
                label = b.name.removeprefix('Support ')
                box = QCheckBox(label)
                box.setEnabled(b.editable)
                box.setToolTip(f'Toggle {label} support independently of the default standard.')
                box.clicked.connect(lambda checked, field=b: self.change(field, int(checked), 'TV settings'))
                boxes.addWidget(box, index // 4, index % 4)
                controls.append((b, box))
                if b.original:
                    original.append(label)
            table.setCellWidget(row, 1, panel)
            table.setItem(row, 2, QTableWidgetItem(', '.join(original) or 'None'))
            hint = QLabel('Check or clear a standard to change what the BIOS advertises. '
                          'The default standard is set separately.')
            hint.setWordWrap(True)
            layout.addWidget(hint)

        heading = QLabel('TV hardware capabilities')
        heading.setStyleSheet('font-size: 18px; font-weight: bold')
        layout.addWidget(heading)
        details, groups, _ = hardware_report(fields, flags, self.document.legacy_tv)
        capture = [(k, v) for k, v in details if k in ('Tuner', 'Video decoder', 'Decoder crystal')
                   or k.startswith('Input ')]
        output = [(k, v) for k, v in details if (k, v) not in capture]
        self.hardware = self.hardware_table(output)
        layout.addWidget(self.hardware)
        if capture:
            inputs = [(k, v) for k, v in capture if k.startswith('Input ')]
            if inputs:
                capture = [(k, v) for k, v in capture if not k.startswith('Input ')]
                capture.append(('Capture inputs', ' · '.join(f'{k[6:]} {v}' for k, v in inputs)))
            self.capture_hardware = self.hardware_table(capture)
            layout.addWidget(self.capture_hardware)
        if groups:
            summary = QGridLayout()
            summary.setHorizontalSpacing(24)
            summary.setColumnStretch(1, 1)
            for row, (status, names) in enumerate(groups.items()):
                label = QLabel(status)
                label.setStyleSheet('color: #91d9ef; font-weight: bold')
                summary.addWidget(label, row, 0)
                values = QLabel(', '.join(names))
                values.setWordWrap(True)
                summary.addWidget(values, row, 1)
            layout.addLayout(summary)
        self.tv_warning = QLabel()
        self.tv_warning.setWordWrap(True)
        self.tv_warning.setTextFormat(Qt.PlainText)
        self.tv_warning.setStyleSheet('color: #ffcc80; font-weight: bold')
        layout.addWidget(self.tv_warning)
        explanation = QLabel('Factory support reflects the opened BIOS. Potential support means the BIOS lists '
                             'a programmable output path. Neither confirms that the board can produce the signal.')
        explanation.setWordWrap(True)
        layout.addWidget(explanation)

        def refresh_tv() -> None:
            _, _, warnings = hardware_report(fields, flags, self.document.legacy_tv)
            self.tv_warning.setText('  '.join(warnings))
            self.tv_warning.setVisible(bool(warnings))
            for b, control in controls:
                if isinstance(control, QComboBox):
                    control.setCurrentIndex(control.findData(b.value))
                else:
                    control.setChecked(bool(b.value))
                control.setStyleSheet('background: #185b38; color: white' if b.value != b.original else
                                      'color: #edf5fc' if isinstance(control, QCheckBox) else '')
        self.document.listeners.append(refresh_tv)
        refresh_tv()

    def hardware_table(self, details: Sequence[tuple[str, str]]) -> QTableWidget:
        table = QTableWidget(1, len(details))
        self.style_table(table, [title for title, _ in details], 44)
        table.setFixedHeight(82 + table.horizontalScrollBar().sizeHint().height())
        for column, (_, value) in enumerate(details):
            item = QTableWidgetItem(value)
            item.setTextAlignment(Qt.AlignCenter)
            item.setToolTip(value)
            table.setItem(0, column, item)
        table.horizontalHeader().setMinimumSectionSize(150)
        return table

    def selected_record(self) -> dict[str, FieldBinding]:
        row = self.table.currentRow()
        return list(self.records.values())[row] if row >= 0 else {}

    def update_edit_button(self) -> None:
        self.edit.setEnabled(any(b.editable for b in self.selected_record().values()))

    def edit_mode(self) -> None:
        if self.edit.isEnabled():
            ModeEditor(self.document, self.selected_record(), self.limit, self).exec()

    def load_edid(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, 'Load binary monitor EDID', '',
                                              'EDID (*.bin *.edid);;All files (*)')
        if path:
            try:
                with Path(path).open('rb') as stream:
                    self.set_monitor(monitor_range(stream.read(32769)))
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, 'Cannot load EDID', str(error))

    def set_monitor(self, monitor: MonitorRange | None) -> None:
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

    def metrics(self, scan: str, clock: float | None, total: int | None,
                vertical: float | None) -> list[str]:
        horizontal = clock * 1000 / total if total and clock else None
        margin = 100 * (1 - clock / self.limit) if self.limit and clock else None
        status = self.monitor.check(clock, horizontal, vertical) if self.monitor and horizontal else '—'
        return [scan, f'{horizontal:.2f} kHz' if horizontal else '—',
                f'{margin:.1f}%' if margin is not None else '—', status]

    def change(self, binding: FieldBinding, value: object, label: str = "CRT refresh") -> None:
        try:
            self.document.set_values({binding.key: value}, label)
        except Exception as error:
            self.document.notify()
            QMessageBox.warning(self, label + ' change failed', str(error))

    def fill(self, row: int, values: Iterable[str | None]) -> None:
        for column, value in enumerate(values):
            if value is not None:
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(row, column, item)

    def refresh(self) -> None:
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
