from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QAbstractItemModel, QAbstractProxyModel, QAbstractTableModel, QModelIndex, Qt, QTimer
from PySide6.QtGui import QColor, QKeyEvent, QKeySequence, QResizeEvent, QShowEvent
from PySide6.QtWidgets import QApplication, QComboBox, QHeaderView, QStyledItemDelegate, QStyleOptionViewItem, QTabWidget, QTableView, QVBoxLayout, QWidget, QMessageBox

from .document import EditorDocument, FieldBinding


HIGHLIGHT = '#185b38'
HIGHLIGHT_TEXT = '#f1fff5'
AUTOMATIC_HIGHLIGHT = '#a65300'
AUTOMATIC_NOTE = 'Updated automatically by another setting'
BINDING_ROLE = Qt.UserRole + 1
# PySide spends 6 us on each lookup such as Qt.DisplayRole. Models look these up for every cell.
DISPLAY_ROLE, EDIT_ROLE, TOOLTIP_ROLE = Qt.DisplayRole, Qt.EditRole, Qt.ToolTipRole
FOREGROUND_ROLE, BACKGROUND_ROLE = Qt.ForegroundRole, Qt.BackgroundRole
HORIZONTAL, ITEM_IS_EDITABLE = Qt.Horizontal, Qt.ItemIsEditable


class LazyPage(QWidget):
    """Builds its content on first use. While hidden, it postpones the content's refreshes."""

    def __init__(self, document: EditorDocument, build: Callable[[], QWidget]) -> None:
        super().__init__()
        QVBoxLayout(self).setContentsMargins(0, 0, 0, 0)
        self.document, self.build = document, build
        self.callbacks = []
        self.stale = False
        document.listeners.append(self.refresh)

    def sync(self) -> None:
        if self.build:
            build, self.build = self.build, None
            listeners = self.document.listeners
            before = len(listeners)
            content = build()
            self.callbacks = listeners[before:]
            del listeners[before:]
            self.layout().addWidget(content)
            content.show()
        elif self.stale:
            for callback in self.callbacks:
                callback()
        self.stale = False

    def refresh(self) -> None:
        self.stale = True
        if self.isVisible():
            self.sync()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.sync()


class LazyTabs(QTabWidget):
    def widget(self, index: int) -> QWidget | None:
        page = super().widget(index)
        if isinstance(page, LazyPage):
            page.sync()
        return page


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
                   role: int | Qt.ItemDataRole = DISPLAY_ROLE) -> str | int | None:
        if role == DISPLAY_ROLE:
            return self.headers[section] if orientation == HORIZONTAL else section + 1

    def data(self, index: QModelIndex, role: int | Qt.ItemDataRole = DISPLAY_ROLE) -> FieldBinding | str | QColor | None:
        if not index.isValid():
            return None
        b = self.bindings[index.row()]
        if role == BINDING_ROLE:
            return b
        if role in (DISPLAY_ROLE, EDIT_ROLE):
            values = (b.group, b.name, b.value, b.unit, b.original,
                      ('Editable' if b.editable else b.reason) + (' · ' + b.entry['description'] if b.entry.get('description') else '')
                      + (' · ' + AUTOMATIC_NOTE if b.automatically_changed else ''))
            value = values[index.column()]
            if index.column() in (2, 4):
                value = next((choice['label'] for choice in b.entry.get('choices', [])
                              if choice['value'] == value), value)
            return str(value)
        if role == TOOLTIP_ROLE:
            choices = b.entry.get('choices', [])
            return (b.key + ('\nChoices: ' + ', '.join(f"{c['label']} = {c['value']}" for c in choices) if choices else '')
                    + ('\n' + AUTOMATIC_NOTE if b.automatically_changed else ''))
        if role == FOREGROUND_ROLE and b.value != b.original:
            return QColor(HIGHLIGHT_TEXT)
        if role == FOREGROUND_ROLE and not b.editable:
            return QColor('#8793a2')
        if role == BACKGROUND_ROLE and b.value != b.original:
            return QColor(AUTOMATIC_HIGHLIGHT if b.automatically_changed else HIGHLIGHT)

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        flags = super().flags(index)
        if index.isValid() and index.column() == 2 and self.bindings[index.row()].editable:
            flags |= ITEM_IS_EDITABLE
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
