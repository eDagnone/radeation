from __future__ import annotations

import math

from PySide6.QtCore import QAbstractItemModel, QAbstractProxyModel, QAbstractTableModel, QEvent, QModelIndex, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeyEvent, QKeySequence, QMouseEvent, QPaintEvent, QPainter, QPen, QResizeEvent, QShowEvent, QTextLayout, QTextOption
from PySide6.QtWidgets import QApplication, QComboBox, QHeaderView, QLabel, QStyledItemDelegate, QStyleOptionViewItem, QTableView, QWidget, QMessageBox

from .clock_context import clock_record_labels
from .document import CurveSeries, EditorDocument, FieldBinding, PlotTrace


HIGHLIGHT = '#185b38'
HIGHLIGHT_TEXT = '#f1fff5'
AUTOMATIC_HIGHLIGHT = '#a65300'
AUTOMATIC_NOTE = 'Updated automatically by another setting'
BINDING_ROLE = Qt.UserRole + 1


class FieldModel(QAbstractTableModel):
    headers = ('Group / record', 'Field', 'Value', 'Unit', 'Original', 'Access / description')

    def __init__(self, document: EditorDocument, bindings: list[FieldBinding], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.document, self.bindings = document, bindings
        self.last_error = ''
        document.listeners.append(self.refresh)

    def refresh(self) -> None:
        if self.bindings:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.bindings) - 1, 5))

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.bindings)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return len(self.headers)

    def headerData(self, section: int, orientation: Qt.Orientation,
                   role: int | Qt.ItemDataRole = Qt.DisplayRole) -> str | int | None:
        if role == Qt.DisplayRole:
            return self.headers[section] if orientation == Qt.Horizontal else section + 1

    def data(self, index: QModelIndex, role: int | Qt.ItemDataRole = Qt.DisplayRole) -> FieldBinding | str | QColor | None:
        if not index.isValid():
            return None
        b = self.bindings[index.row()]
        if role == BINDING_ROLE:
            return b
        if role in (Qt.DisplayRole, Qt.EditRole):
            values = (b.group, b.name, b.value, b.unit, b.original,
                      ('Editable' if b.editable else b.reason) + (' · ' + b.entry['description'] if b.entry.get('description') else '')
                      + (' · ' + AUTOMATIC_NOTE if b.automatically_changed else ''))
            value = values[index.column()]
            if index.column() in (2, 4):
                value = next((choice['label'] for choice in b.entry.get('choices', [])
                              if choice['value'] == value), value)
            return str(value)
        if role == Qt.ToolTipRole:
            choices = b.entry.get('choices', [])
            return (b.key + ('\nChoices: ' + ', '.join(f"{c['label']} = {c['value']}" for c in choices) if choices else '')
                    + ('\n' + AUTOMATIC_NOTE if b.automatically_changed else ''))
        if role == Qt.ForegroundRole and b.value != b.original:
            return QColor(HIGHLIGHT_TEXT)
        if role == Qt.ForegroundRole and not b.editable:
            return QColor('#8793a2')
        if role == Qt.BackgroundRole and b.value != b.original:
            return QColor(AUTOMATIC_HIGHLIGHT if b.automatically_changed else HIGHLIGHT)

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        flags = super().flags(index)
        if index.isValid() and index.column() == 2 and self.bindings[index.row()].editable:
            flags |= Qt.ItemIsEditable
        return flags

    def setData(self, index: QModelIndex, value: object, role: int | Qt.ItemDataRole = Qt.EditRole) -> bool:
        if role != Qt.EditRole or index.column() != 2:
            return False
        try:
            self.document.set_values({self.bindings[index.row()].key: value})
            self.last_error = ''
            return True
        except Exception as error:
            self.last_error = str(error)
            return False


class FieldDelegate(QStyledItemDelegate):
    def createEditor(self, parent: QWidget, option: QStyleOptionViewItem, index: QModelIndex) -> QWidget | None:
        binding = index.data(BINDING_ROLE)
        if binding is None or not binding.editable:
            return super().createEditor(parent, option, index)
        choices = binding.entry.get('choices', [])
        allowed = binding.entry.get('allowed_values')
        if allowed is None and not choices:
            return super().createEditor(parent, option, index)
        editor = QComboBox(parent)
        editor.setEditable(allowed is None)
        editor.setInsertPolicy(QComboBox.NoInsert)
        if allowed is not None:
            labels = {choice['value']: choice['label'] for choice in choices}
            for value in allowed:
                editor.addItem(labels.get(value, str(value)), value)
        else:
            for choice in choices:
                editor.addItem(choice['label'], choice['value'])
        return editor

    def setEditorData(self, editor: QWidget, index: QModelIndex) -> None:
        if not isinstance(editor, QComboBox):
            return super().setEditorData(editor, index)
        binding = index.data(BINDING_ROLE)
        editor.setCurrentIndex(editor.findData(binding.value))
        if editor.currentIndex() < 0 and editor.isEditable():
            editor.setEditText(str(binding.value))
        elif editor.currentIndex() < 0:
            editor.setPlaceholderText(f'Current: {binding.value} (not in table)')

    def setModelData(self, editor: QWidget, model: QAbstractItemModel, index: QModelIndex) -> None:
        if not isinstance(editor, QComboBox):
            return super().setModelData(editor, model, index)
        if editor.isEditable() and editor.currentText() != editor.itemText(editor.currentIndex()):
            value = editor.currentText()
        elif editor.currentIndex() >= 0:
            value = editor.currentData()
        else:
            return
        model.setData(index, value, Qt.EditRole)


class EditableTable(QTableView):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setItemDelegate(FieldDelegate(self))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if (event.key() in (Qt.Key_Backspace, Qt.Key_Delete)
                and event.modifiers() == Qt.NoModifier
                and self.state() != QTableView.EditingState):
            proposals = {}
            source = None
            for index in self.selectedIndexes():
                if not index.flags() & Qt.ItemIsEditable:
                    continue
                source = self.model()
                while isinstance(source, QAbstractProxyModel):
                    index = source.mapToSource(index)
                    source = source.sourceModel()
                proposals[source.bindings[index.row()].key] = ''
            if proposals:
                try:
                    source.document.set_values(proposals, 'Reset values')
                except Exception as error:
                    QMessageBox.warning(self, 'Reset rejected', str(error))
            event.accept()
            return
        super().keyPressEvent(event)


class Spreadsheet(EditableTable):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAlternatingRowColors(True)
        self.setSortingEnabled(True)
        self.setSelectionMode(QTableView.ExtendedSelection)
        self.setSelectionBehavior(QTableView.SelectItems)
        self.setWordWrap(True)
        self.verticalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._row_size_timer = QTimer(self)
        self._row_size_timer.setSingleShot(True)
        self._row_size_timer.timeout.connect(self._resize_visible_rows)
        self.horizontalHeader().sectionResized.connect(self._schedule_row_sizes)

    def setModel(self, model: QAbstractItemModel | None) -> None:
        previous = self.model()
        signals = ('dataChanged', 'modelReset', 'layoutChanged', 'rowsInserted', 'rowsRemoved')
        if previous is not None:
            for name in signals:
                getattr(previous, name).disconnect(self._schedule_row_sizes)
        super().setModel(model)
        if model is not None:
            for name in signals:
                getattr(model, name).connect(self._schedule_row_sizes)
        self._schedule_row_sizes()

    def _schedule_row_sizes(self, *_: object) -> None:
        if self.isVisible() and not self._row_size_timer.isActive():
            self._row_size_timer.start(0)

    def _resize_visible_rows(self) -> None:
        if not self.isVisible() or self.model() is None:
            return
        row = self.rowAt(0)
        if row < 0:
            return
        scrollbar = self.verticalScrollBar()
        at_bottom = scrollbar.maximum() > 0 and scrollbar.value() == scrollbar.maximum()
        last = self.rowAt(self.viewport().height() - 1)
        if last < 0:
            last = self.model().rowCount() - 1
        for row in range(last, row - 1, -1):
            if not self.isRowHidden(row):
                self.resizeRowToContents(row)
        if at_bottom:
            self.updateGeometries()
            scrollbar.setValue(scrollbar.maximum())
        exposed_last = self.rowAt(self.viewport().height() - 1)
        if exposed_last < 0:
            exposed_last = self.model().rowCount() - 1
        if exposed_last != last:
            self._schedule_row_sizes()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._schedule_row_sizes()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._schedule_row_sizes()

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        super().scrollContentsBy(dx, dy)
        self._schedule_row_sizes()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.matches(QKeySequence.Copy):
            selected = self.selectedIndexes()
            if selected:
                rows = sorted({i.row() for i in selected})
                cols = sorted({i.column() for i in selected})
                QApplication.clipboard().setText('\n'.join('\t'.join(str(self.model().data(self.model().index(r, c)) or '') for c in cols) for r in rows))
            return
        if event.matches(QKeySequence.Paste):
            index = self.currentIndex()
            if not index.isValid():
                return
            proxy = self.model()
            source = proxy.sourceModel()
            lines = QApplication.clipboard().text().splitlines() or ['']
            proposals = {}
            try:
                for offset, line in enumerate(lines):
                    cells = line.split('\t')
                    if len(cells) != 1 or index.column() != 2:
                        raise ValueError('Paste one column of values into the Value column.')
                    target = proxy.index(index.row() + offset, 2)
                    if not target.isValid():
                        raise ValueError('Pasted values exceed table rows.')
                    b = source.bindings[proxy.mapToSource(target).row()]
                    proposals[b.key] = cells[0]
                source.document.set_values(proposals, 'Paste values')
            except Exception as error:
                QMessageBox.warning(self, 'Paste rejected', str(error))
            return
        super().keyPressEvent(event)


class CurveValueModel(FieldModel):
    headers = ('Label / source path (raw storage units)', 'Value')

    def __init__(self, document: EditorDocument, series: CurveSeries, parent: QWidget | None = None) -> None:
        self.series = series
        super().__init__(document, series.sidebar_bindings(document), parent)

    def refresh(self) -> None:
        bindings = self.series.sidebar_bindings(self.document)
        if [b.key for b in bindings] == [b.key for b in self.bindings]:
            if bindings:
                self.dataChanged.emit(self.index(0, 0), self.index(len(bindings) - 1, 1))
        else:
            self.beginResetModel()
            self.bindings = bindings
            self.endResetModel()

    def data(self, index: QModelIndex, role: int | Qt.ItemDataRole = Qt.DisplayRole) -> FieldBinding | str | QColor | None:
        if not index.isValid():
            return None
        b = self.bindings[index.row()]
        if role in (Qt.DisplayRole, Qt.EditRole):
            if index.column() == 1:
                return str(b.value)
            virtual = ' · VIRTUAL ID (not mV)' if b.name in ('Voltage', 'Vdd', 'VDDC', 'VDDCI', 'Vddci', 'Mvdd') and b.value >= 0xff00 else ''
            unit = b.unit or ('mV / virtual ID' if b.name in ('Voltage', 'Vdd', 'VDDC', 'VDDCI', 'Vddci', 'Mvdd') else 'raw')
            return f'{b.key} [{unit}]{virtual}'
        if role == Qt.ToolTipRole:
            return (f'{b.name}: {b.value} {b.unit}\n{b.key}\n' + ('Editable' if b.editable else b.reason)
                    + ('\n' + b.entry['description'] if b.entry.get('description') else '')
                    + ('\n' + AUTOMATIC_NOTE if b.automatically_changed else ''))
        return super().data(index, role)

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if index.isValid() and index.column() == 1 and self.bindings[index.row()].editable:
            flags |= Qt.ItemIsEditable
        return flags

    def setData(self, index: QModelIndex, value: object, role: int | Qt.ItemDataRole = Qt.EditRole) -> bool:
        if role != Qt.EditRole or index.column() != 1:
            return False
        try:
            self.document.set_values({self.bindings[index.row()].key: value})
            self.last_error = ''
            return True
        except Exception as error:
            self.last_error = str(error)
            QMessageBox.warning(None, 'Curve value rejected', str(error))
            return False


class CurveWidget(QWidget):
    recordSelected = Signal(int)
    colors = ('#5ce0c2', '#ffc16e', '#ba9cff', '#ff819a', '#7db9ff', '#e8e477')

    def __init__(self, document: EditorDocument, series: CurveSeries, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.document, self.series = document, series
        self.selected = self.preview = None
        self.selected_record = None
        self.drag_moved = False
        self.extents = {}
        self.last_error = ''
        self.setMinimumSize(460, 300)
        self.unresolved_label = QLabel(self) if series.voltage_x else None
        if self.unresolved_label is not None:
            self.unresolved_label.setWordWrap(True)
            self.unresolved_label.setStyleSheet('color: #ffc16e; background: transparent')
        self.setMouseTracking(True)
        document.listeners.append(self.refresh_layout)
        self.refresh_layout()

    def refresh_layout(self) -> None:
        if self.unresolved_label is not None:
            self.unresolved_label.setText(self.unresolved_summary())
            width = max(1, self.width() - 32)
            height = self.unresolved_label.heightForWidth(width) if self.unresolved_label.text() else 0
            self.unresolved_label.setGeometry(16, 60, width, height)
            self.setMinimumHeight(max(300, height + 260))
        if self.series.clock_record_axis:
            ticks = self.x_ticks()
            if len(ticks) > 1:
                glyph_width = max(self.fontMetrics().horizontalAdvance(char)
                                  for _, label in ticks for char in label if char != '\n')
                self.setMinimumWidth(max(460, math.ceil(200 + (glyph_width + 8) * self.bounds()[1])))
            top = 60 + 24 * ((len(self.series.plot_traces()) + 1) // 2)
            self.setMinimumHeight(math.ceil(top + 120 + self.x_label_margin()))
        self.update()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.FontChange:
            self.refresh_layout()
        super().changeEvent(event)

    def resizeEvent(self, event: QResizeEvent) -> None:
        self.refresh_layout()
        super().resizeEvent(event)

    def x_tick_layouts(self) -> list[tuple[float, QRectF, QTextLayout]]:
        ticks = self.x_ticks()
        maximum = self.bounds()[1]
        width = max(1, self.width() - 200)
        centers = [100 + value / maximum * width for value, _ in ticks]
        result = []
        for i, (value, label) in enumerate(ticks):
            center = centers[i]
            spacing = centers[1] - centers[0] if len(centers) > 1 else 80
            previous = centers[i - 1] if i else center - spacing
            following = centers[i + 1] if i + 1 < len(centers) else center + spacing
            left, right = (previous + center) / 2, (center + following) / 2
            left, right = max(0, left), min(self.width(), right)
            layout = QTextLayout(label.replace('\n', '\u2028'), self.font())
            option = QTextOption(Qt.AlignHCenter)
            option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
            layout.setTextOption(option)
            layout.beginLayout()
            height = 0
            while True:
                line = layout.createLine()
                if not line.isValid():
                    break
                line.setLineWidth(max(1, right - left - 8))
                line.setPosition(QPointF(4, height))
                height += line.height()
            layout.endLayout()
            result.append((value, QRectF(left, 0, right - left, height), layout))
        return result

    def x_label_margin(self) -> float:
        if not self.series.clock_record_axis:
            return 65
        return max(65, max((rect.height() for _, rect, _ in self.x_tick_layouts()), default=0) + 40)

    def trace_points(self, trace: PlotTrace) -> list[tuple[float, float] | None]:
        result = []
        for point in trace.points:
            binding = point.binding(self.document)
            x_binding = point.x_binding(self.document)
            if (binding is None or (trace.voltage and binding.value >= 0xff00)
                    or (not self.series.index_x and x_binding is None)
                    or (self.series.voltage_x and x_binding.value >= 0xff00)):
                result.append(None)
            else:
                result.append(((point.index_reference.value if point.index_reference else point.index) if self.series.index_x else x_binding.value / self.series.x_scale, binding.value / trace.scale))
        return result

    def unresolved_summary(self) -> str:
        missing = []
        for trace in self.series.plot_traces():
            for point in trace.points:
                binding = point.x_binding(self.document)
                if binding is None or binding.value >= 0xff00:
                    index = point.x_reference.value if point.x_reference else point.index
                    value = f'0x{binding.value:04x}' if binding else 'missing entry'
                    missing.append(f'State {point.index}, lookup {index}: {value}')
        if not missing:
            return ''
        return ('Unresolved core states (not plotted). Virtual IDs require the target GPU fuse data and core clock. '
                + ' · '.join(missing))

    def points(self) -> list[tuple[float, float] | None]:
        return self.trace_points(self.series.plot_traces()[0])

    def plot_rect(self) -> QRectF:
        top = 60 + 24 * ((len(self.series.plot_traces()) + 1) // 2)
        if self.unresolved_label is not None and self.unresolved_label.text():
            top += self.unresolved_label.height()
        return QRectF(100, top, max(1, self.width() - 200), max(1, self.height() - top - self.x_label_margin()))

    def bounds(self, axis: str = 'left') -> tuple[float, float, float, float]:
        traces = self.series.plot_traces()
        points = [(trace.axis, point) for trace in traces
                  for point in self.trace_points(trace) if point is not None]
        maxima = {'x': max([point[0] for _, point in points] + [0])}
        for side in ('left', 'right'):
            maxima[side] = max([point[1] for side_, point in points if side_ == side] + [0])
        for dimension, maximum in maxima.items():
            current = self.extents.get(dimension)
            if current is None or (self.selected is None and
                                   (maximum > current or maximum <= current * 0.5)):
                self.extents[dimension] = max(1, maximum * 1.2)
        return 0, self.extents['x'], 0, 100 if self.series.fan else self.extents[axis]

    def screen_point(self, point: tuple[float, float], axis: str = 'left') -> QPointF:
        xmin, xmax, ymin, ymax = self.bounds(axis)
        r = self.plot_rect()
        return QPointF(r.left() + point[0] / xmax * r.width(), r.bottom() - point[1] / ymax * r.height())

    def value_point(self, point: QPointF, axis: str = 'left') -> tuple[float, float]:
        _, xmax, _, ymax = self.bounds(axis)
        r = self.plot_rect()
        x = max(0, (point.x() - r.left()) / r.width() * xmax)
        y = max(0, (r.bottom() - point.y()) / r.height() * ymax)
        return x, min(100, y) if self.series.fan else y

    def axis_labels(self) -> dict[str, str]:
        labels = {}
        for trace in self.series.plot_traces():
            if any(point is not None for point in self.trace_points(trace)):
                labels[trace.axis] = ('Voltage (mV)' if trace.voltage else
                                      'Fan duty (%)' if self.series.fan else 'Frequency (MHz)')
        return labels

    def x_ticks(self) -> list[tuple[float, str]]:
        if not self.axis_labels():
            return []
        maximum = self.bounds()[1]
        if self.series.clock_record_axis:
            return [(index, str(index) + ('\n' + label if label else ''))
                    for index, label in clock_record_labels(self.document).items()]
        if self.series.index_x:
            step = max(1, math.ceil(maximum / 6))
            return [(value, str(value)) for value in range(0, math.floor(maximum) + 1, step)]
        return [(maximum * i / 5, f'{maximum * i / 5:.1f}') for i in range(6)]

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor('#111c29'))
        r = self.plot_rect()
        traces = self.series.plot_traces()
        labels = self.axis_labels()
        painter.setPen(QColor('#536376'))
        if labels:
            painter.drawLine(r.bottomLeft(), r.bottomRight())
        for side, title in labels.items():
            x = r.left() if side == 'left' else r.right()
            painter.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            painter.save()
            painter.setPen(QColor('#c3d3df'))
            painter.translate(18 if side == 'left' else self.width() - 18, r.center().y())
            painter.rotate(-90 if side == 'left' else 90)
            title_width = max(r.height(), painter.fontMetrics().horizontalAdvance(title) + 8)
            painter.drawText(QRectF(-title_width / 2, -12, title_width, 24), Qt.AlignCenter, title)
            painter.restore()
        for i in range(6):
            y = r.bottom() - r.height() * i / 5
            painter.setPen(QColor('#273748'))
            painter.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            painter.setPen(QColor('#c3d3df'))
            for side in labels:
                x = r.left() if side == 'left' else r.right()
                direction = -1 if side == 'left' else 1
                painter.drawLine(QPointF(x, y), QPointF(x + direction * 4, y))
                rect = QRectF(30, y - 10, r.left() - 38, 20) if side == 'left' else QRectF(r.right() + 8, y - 10, self.width() - r.right() - 38, 20)
                painter.drawText(rect, Qt.AlignRight if side == 'left' else Qt.AlignLeft, f'{self.bounds(side)[3] * i / 5:.0f}')
        if self.series.clock_record_axis:
            for value, rect, layout in self.x_tick_layouts():
                x = r.left() + value / self.bounds()[1] * r.width()
                painter.drawLine(QPointF(x, r.bottom()), QPointF(x, r.bottom() + 4))
                rect.moveTop(r.bottom() + 5)
                painter.save()
                painter.setClipRect(rect)
                layout.draw(painter, rect.topLeft())
                painter.restore()
        else:
            for value, label in self.x_ticks():
                x = r.left() + value / self.bounds()[1] * r.width()
                painter.drawLine(QPointF(x, r.bottom()), QPointF(x, r.bottom() + 4))
                painter.drawText(QRectF(x - 25, r.bottom() + 5, 50, 20), Qt.AlignCenter, label)
        if labels:
            painter.drawText(QRectF(r.left(), self.height() - 28, r.width(), 24), Qt.AlignCenter, self.series.x_label)
        for position, (ti, trace) in enumerate(sorted(enumerate(traces), key=lambda item: item[1].axis != 'left')):
            color = QColor(self.colors[ti % len(self.colors)])
            painter.setPen(color)
            legend = f'{trace.label} ({trace.axis})'
            painter.drawText(QPointF(12 + (position % 2) * self.width() / 2, 46 + (position // 2) * 24), legend)
        for ti, trace in enumerate(traces):
            color = QColor(self.colors[ti % len(self.colors)])
            previous = None
            for pi, value in enumerate(self.trace_points(trace)):
                if value is None:
                    previous = None
                    continue
                if self.selected == (ti, pi) and self.preview:
                    value = self.preview
                screen = self.screen_point(value, trace.axis)
                painter.setPen(QPen(color, 2))
                if previous is not None:
                    painter.drawLine(previous, screen)
                binding = trace.points[pi].binding(self.document)
                painter.setBrush(color if binding.editable else QColor('#7a8794'))
                radius = 8 if self.series.clock_record_axis and self.selected_record == trace.points[pi].index else 6
                painter.drawEllipse(screen, radius, radius)
                label = f'{value[1]:.2f}'.rstrip('0').rstrip('.')
                painter.drawText(screen + QPointF(8, -8), '0' if label == '-0' else label)
                previous = screen

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.LeftButton:
            return
        candidates = []
        for ti, trace in enumerate(self.series.plot_traces()):
            for pi, value in enumerate(self.trace_points(trace)):
                if value is not None and trace.points[pi].binding(self.document).editable:
                    distance = (self.screen_point(value, trace.axis) - event.position()).manhattanLength()
                    if distance < 18:
                        candidates.append((distance, -ti, -pi, value))
        if candidates:
            if self.document.data.get('format') == 'atombios-rabit-v1':
                _, ti, pi, value = min(candidates)
            else:
                _, ti, pi, value = min(candidates, key=lambda item: (item[1], item[2]))
            ti, pi = -ti, -pi
            trace = self.series.plot_traces()[ti]
            self.selected, self.preview = (ti, pi), value
            self.drag_moved = False
            self.press_position = event.position()
            if self.series.clock_record_axis:
                self.selected_record = trace.points[pi].index
                self.recordSelected.emit(self.selected_record)
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self.selected is None:
            return
        if not self.drag_moved and (event.position() - self.press_position).manhattanLength() < QApplication.startDragDistance():
            return
        self.drag_moved = True
        ti, pi = self.selected
        trace = self.series.plot_traces()[ti]
        x, y = self.value_point(event.position(), trace.axis)
        if self.series.index_x:
            x = trace.points[pi].index_reference.value if trace.points[pi].index_reference else trace.points[pi].index
        elif self.series.fan:
            points = self.trace_points(trace)
            low = points[pi - 1][0] + 0.01 if pi else 0
            high = points[pi + 1][0] - 0.01 if pi + 1 < len(points) else float('inf')
            x = max(low, min(high, x))
        if self.series.voltage_x:
            x = min(x, 0xfeff / self.series.x_scale)
            x_binding = trace.points[pi].x_binding(self.document)
            allowed_x = x_binding.entry.get('allowed_values')
            if allowed_x:
                x = min(allowed_x, key=lambda value: abs(value - x * self.series.x_scale)) / self.series.x_scale
        binding = trace.points[pi].binding(self.document)
        allowed = binding.entry.get('allowed_values')
        if allowed:
            y = min(allowed, key=lambda value: abs(value - y * trace.scale)) / trace.scale
        self.preview = x, y
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self.selected is not None and not self.drag_moved:
            self.selected = self.preview = None
            self.update()
            return
        if self.selected is None:
            return
        ti, pi = self.selected
        trace = self.series.plot_traces()[ti]
        point = trace.points[pi]
        x, y = self.preview
        proposals = {point.binding(self.document).key: round(y * trace.scale)}
        x_binding = point.x_binding(self.document)
        if x_binding and x_binding.editable:
            proposals[x_binding.key] = round(x * self.series.x_scale)
        self.selected = self.preview = None
        try:
            self.document.set_values(proposals, 'Drag curve point')
            self.last_error = ''
        except Exception as error:
            self.last_error = str(error)
            QMessageBox.warning(self, 'Curve edit rejected', str(error))
        self.update()
