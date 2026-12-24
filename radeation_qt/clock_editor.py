from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                              QFormLayout, QHBoxLayout, QLabel, QPushButton,
                              QTextEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .clock_context import clock_context, clock_record_labels, plan_clock_edit, records
from .document import EditorDocument
from .widgets import CurveWidget


class ClockEditDialog(QDialog):
    def __init__(self, document: EditorDocument, index: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.document, self.index, self.plan = document, index, None
        self.setWindowTitle(f'Coordinated edit · record {index}')
        self.resize(1000, 650)
        layout = QVBoxLayout(self)
        note = QLabel('Record changes apply to every state referencing it. Dependency changes are optional and unchecked. '
                      'Matching frequencies do not establish ownership. Lowering a record never lowers shared thresholds automatically. '
                      'Voltages and virtual IDs are preserved. Preview frequencies use MHz.')
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.inputs = {}
        for name, label in (('EngineClock', 'Core (MHz)'), ('MemoryClock', 'Memory (MHz)')):
            spin = QDoubleSpinBox()
            spin.setDecimals(2)
            spin.setRange(0, (2 ** document.by_key[f'pp/clocks/{index}/{name}'].entry['bits'] - 1) / 100)
            spin.setValue(document.by_key[f'pp/clocks/{index}/{name}'].value / 100)
            spin.valueChanged.connect(self.invalidate)
            self.inputs[name] = spin
            form.addRow(label, spin)
        layout.addLayout(form)
        preview = QPushButton('Preview changes')
        preview.clicked.connect(self.preview_changes)
        layout.addWidget(preview)
        self.table = QTreeWidget()
        self.table.setHeaderLabels(['Apply / exact field', 'Before → after (MHz)', 'Reason / shared consumers'])
        self.table.setColumnWidth(0, 280)
        self.table.setColumnWidth(1, 160)
        self.table.setWordWrap(True)
        layout.addWidget(self.table, 1)
        self.change_details = QTextEdit()
        self.change_details.setReadOnly(True)
        self.change_details.setMaximumHeight(170)
        self.change_details.setPlaceholderText('Select a preview row to read its complete reason and shared consumers.')
        self.table.currentItemChanged.connect(lambda item, previous: self.change_details.setPlainText(item.text(2) if item else ''))
        layout.addWidget(self.change_details)
        self.status = QLabel('Create a preview. Leave dependency rows unchecked for a record-only edit.')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.Apply | QDialogButtonBox.Cancel)
        self.apply_button = buttons.button(QDialogButtonBox.Apply)
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self.apply_changes)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        document.listeners.append(self.document_changed)
        self.finished.connect(lambda _: document.listeners.remove(self.document_changed))

    def invalidate(self) -> None:
        self.plan = None
        self.apply_button.setEnabled(False)
        self.table.clear()
        self.status.setText('Inputs changed. Create a new preview.')

    def document_changed(self) -> None:
        if self.plan is not None and self.document.values() != self.plan.snapshot:
            self.apply_button.setEnabled(False)
            self.status.setText('Document changed. Create a new preview before applying.')

    def preview_changes(self) -> None:
        try:
            self.plan = plan_clock_edit(self.document, self.index,
                round(self.inputs['EngineClock'].value() * 100), round(self.inputs['MemoryClock'].value() * 100))
            self.table.clear()
            for change in self.plan.changes:
                item = QTreeWidgetItem([change.key, f'{change.before / 100:g} → {change.after / 100:g}', change.reason])
                item.setToolTip(1, f'Raw 10 kHz: {change.before} → {change.after}')
                item.setToolTip(2, change.reason)
                if change.optional:
                    item.setCheckState(0, Qt.Unchecked)
                self.table.addTopLevelItem(item)
            if self.table.topLevelItemCount():
                self.table.setCurrentItem(self.table.topLevelItem(0))
            self.apply_button.setEnabled(bool(self.plan.changes))
            self.status.setText('Select each dependency change explicitly, or leave all unchecked for record-only.'
                                if self.plan.changes else 'No changes.')
        except ValueError as error:
            self.status.setText(str(error))
            self.apply_button.setEnabled(False)

    def apply_changes(self) -> None:
        if self.plan is None:
            return
        selected = [self.table.topLevelItem(i).text(0) for i in range(self.table.topLevelItemCount())
                    if self.table.topLevelItem(i).checkState(0) == Qt.Checked]
        try:
            self.plan.apply(self.document, selected)
            self.accept()
        except Exception as error:
            self.status.setText(str(error))
            self.apply_button.setEnabled(False)


class ClockContextPanel(QWidget):
    def __init__(self, document: EditorDocument, graph: CurveWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.document, self.graph = document, graph
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        controls.addWidget(QLabel('Selected clock record'))
        self.selector = QComboBox()
        self.selector.addItems([str(i) for i in range(len(records(document, 'clocks')))])
        self.selector.currentIndexChanged.connect(self.select_record)
        controls.addWidget(self.selector)
        edit = QPushButton('Coordinated edit…')
        edit.clicked.connect(self.edit_record)
        controls.addWidget(edit)
        layout.addLayout(controls)
        self.details = QTextEdit()
        self.details.setReadOnly(True)
        layout.addWidget(self.details)
        graph.recordSelected.connect(self.selector.setCurrentIndex)
        document.listeners.append(self.refresh)
        self.select_record(0)

    def select_record(self, index: int) -> None:
        self.graph.selected_record = index
        self.graph.update()
        self.refresh()

    def refresh(self) -> None:
        index = self.selector.currentIndex()
        context = clock_context(self.document, index)
        labels = clock_record_labels(self.document).get(index)
        lines = [f'Record {index}' + (f' · {labels}' if labels else ' · role unknown'), *context.stored,
                 '', 'Explicit state consumers:', *(context.consumers or ('No decoded state references.',)),
                 '', 'Independent dependency candidates (not row-index links):']
        for dep in context.dependencies:
            lines.extend([f'{dep.key}: {dep.value / 100:g} MHz / {dep.voltage}', dep.relation, dep.sharing, ''])
        if not context.dependencies:
            lines.append('No supported dependency rows available. Use raw tables for other layouts.')
        lines.extend(context.video_limits)
        lines.append('\nStored values and threshold relationships do not determine the active state or effective runtime voltage.')
        self.details.setPlainText('\n'.join(lines))

    def edit_record(self) -> None:
        ClockEditDialog(self.document, self.selector.currentIndex(), self).exec()
