"""Frequency-indexed view of the existing firmware bindings."""
from collections import defaultdict
from collections.abc import Sequence
import re

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QObject, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QAbstractButton, QLabel, QMessageBox, QTableView, QVBoxLayout, QWidget

from radeation_cli.binary import BiosError

from .document import EditorDocument, FieldBinding
from .widgets import DISPLAY_ROLE, EDIT_ROLE, HORIZONTAL, ITEM_IS_EDITABLE, TOOLTIP_ROLE

# A memory clock field, a packed table clock, or an (order, label) row without a stored clock.
Row = FieldBinding | int | tuple[int, str]


def _set_order(prefix: str) -> tuple[int, ...]:
    """Sort RaBiT's X1800 profiles first, then command-table sets by table and offset."""
    kind, number = prefix.split('.')[1:3]
    return (kind == 'sets', *map(int, number.split('_')))


def _timing_sets(document: EditorDocument) -> dict[str, tuple[int, str]]:
    """Map each command-table timing set to its row."""
    labels = {}
    for key in document.timing_paths:
        labels.update(document.by_key[key].entry.get('timing_sets', {}))
    return {prefix: (index, labels[prefix]) for index, prefix in enumerate(sorted(labels, key=_set_order))}


def timing_records(document: EditorDocument) -> list[tuple[str, Row, FieldBinding]]:
    clocks = {}
    sets = _timing_sets(document)
    decoded: list[tuple[str, Row, FieldBinding]] = []
    packed: list[tuple[str, Row, FieldBinding]] = []
    mode_registers: list[tuple[str, Row, FieldBinding]] = []
    for key in document.timing_paths:
        field = document.by_key[key]
        name = field.name.strip()
        if key.startswith('memory/modules/module_'):
            module, leaf = key.rsplit('/', 1)
            leaf = leaf.split('~')[0]
            # Each legacy module contains successive clock-prefixed records.
            if leaf == 'clock_range':
                clocks[module] = field
            elif module in clocks:
                name = {'cas_latency': 'tCL', 'write_latency': 'tWL'}.get(leaf, name)
                if re.match(r't[A-Z0-9]', name):
                    decoded.append((name, clocks[module], field))
        elif key.startswith('vram/mem_clk_patch/rows/') and '/registers/' in key:
            if re.match(r't[A-Z0-9]', name):
                row = key.split('/registers/')[0]
                decoded.append((name, document.by_key[row + '/clock_range'], field))
        elif '/memory_timings/straps/' in key:  # Vega and Navi
            if re.match(r't[A-Z0-9]', name):
                head, tail = key.split('/straps/')
                row = f'{head}/straps/{tail.split("/")[0]}'
                mode = field.entry.get('definition', {}).get('register_address', 0) >= 0x14c00
                (mode_registers if mode else decoded).append((name, document.by_key[row + '/clock_range'], field))
        elif key.startswith(('memory.profiles.', 'memory.sets.')):  # X700 to X1950
            for prefix in field.entry.get('timing_sets', (key.rsplit('.timings.')[0],)):
                decoded.append((name, sets[prefix], field))
        elif key.startswith('memory.timings.'):  # COMBIOS and the X1800 refresh rate
            if re.match(r't[A-Z0-9]', name):
                decoded.append((name, (0, 'Boot'), field))
        elif key.startswith('memory/clock_timings/'):
            match = re.fullmatch(r'mm(MC_SEQ_\w*TIMING\w*)\[.*\] at (\d+) Mhz', name)
            if match:
                packed.append((match[1], int(match[2]) * 100, field))
    # Mode registers repeat some timings in another encoding.
    names = {name for name, _, _ in decoded}
    decoded += [record for record in mode_registers if record[0] not in names]
    return decoded or packed


class TimingModel(QAbstractTableModel):
    def __init__(self, document: EditorDocument,
                 records: Sequence[tuple[str, Row, FieldBinding]],
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.document = document
        self.records = records
        self.packed = isinstance(records[0][1], int)
        priority = ['tRAS', 'tCL', 'tRCDRD', 'tRCDR', 'tRCDWR', 'tRCDW', 'tRP', 'tRC', 'tRFC']
        names = {name for name, _, _ in records}
        self.names = [name for name in priority if name in names] + sorted(names.difference(priority))
        self.refresh()
        document.listeners.append(self.refresh)

    def refresh(self) -> None:
        cells = defaultdict(list)
        for name, clock, field in self.records:
            cells[name, clock.value if isinstance(clock, FieldBinding) else clock].append(field)
        for fields in cells.values():
            fields.sort(key=lambda field: field.key.casefold())
        frequencies = sorted({clock for _, clock in cells})
        reset = frequencies != getattr(self, 'frequencies', None)
        if reset:
            self.beginResetModel()
        self.cells, self.frequencies = cells, frequencies
        if reset:
            self.endResetModel()
        else:
            self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount() - 1, self.columnCount() - 1))

    def rowCount(self, parent: QModelIndex | None = None) -> int:
        return len(self.frequencies)

    def columnCount(self, parent: QModelIndex | None = None) -> int:
        return len(self.names)

    def headerData(self, section: int, orientation: Qt.Orientation,
                   role: int | Qt.ItemDataRole = DISPLAY_ROLE) -> str | None:
        if role == DISPLAY_ROLE:
            if orientation == HORIZONTAL:
                return self.names[section]
            clock = self.frequencies[section]
            if isinstance(clock, tuple):
                return clock[1]
            return 'Max' if clock == 0xffffff else f'{clock / 100:.2f}'.rstrip('0').rstrip('.') + ' MHz'

    def targets(self, index: QModelIndex) -> Sequence[FieldBinding]:
        return self.cells.get((self.names[index.column()], self.frequencies[index.row()]), ())

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        flags = super().flags(index)
        if index.isValid() and not self.packed:
            fields = self.targets(index)
            if fields and all(f.editable for f in fields):
                flags |= ITEM_IS_EDITABLE
        return flags

    def data(self, index: QModelIndex, role: int | Qt.ItemDataRole = DISPLAY_ROLE) -> str | None:
        if not index.isValid():
            return
        fields = self.targets(index)
        if role == TOOLTIP_ROLE and fields:
            return '\n'.join(f'{f.group} · {f.key} = {f.value}' for f in fields) + '\n' + fields[0].entry.get('description', '')
        if role in (DISPLAY_ROLE, EDIT_ROLE):
            if not fields:
                return '—'
            values = [f'0x{f.value:08X}' if self.packed else str(f.value) for f in fields]
            if len(set(values)) == 1:
                return values[0]
            return '/'.join(values) if role == DISPLAY_ROLE else ''

    def setData(self, index: QModelIndex, value: object, role: int | Qt.ItemDataRole = Qt.EditRole) -> bool:
        if role != Qt.EditRole or not self.flags(index) & Qt.ItemIsEditable or not str(value).strip():
            return False
        try:
            self.document.set_values({f.key: value for f in self.targets(index)},
                                     f'Edit {self.names[index.column()]} across memory modules')
        except (ValueError, BiosError) as error:
            QMessageBox.warning(self.parent(), 'Edit rejected', str(error))
            return False
        return True


class TimingView(QTableView):
    def wheelEvent(self, event: QWheelEvent) -> None:
        # Some platforms already translate Shift-wheel into horizontal input.
        if (event.modifiers() == Qt.ShiftModifier and not event.angleDelta().x()
                and not event.pixelDelta().x()):
            horizontal = QWheelEvent(
                event.position(), event.globalPosition(), event.pixelDelta().transposed(),
                event.angleDelta().transposed(), event.buttons(), Qt.NoModifier,
                event.phase(), event.inverted(), event.source(), event.pointingDevice())
            super().wheelEvent(horizontal)
            event.setAccepted(horizontal.isAccepted())
            return
        super().wheelEvent(event)


def timing_page(document: EditorDocument) -> QWidget | None:
    records = timing_records(document)
    if not records:
        return None
    page = QWidget()
    layout = QVBoxLayout(page)
    view = TimingView()
    model = TimingModel(document, records, view)
    row = model.frequencies[0]
    if not isinstance(row, tuple):
        title, rows = 'Memory clock (MHz)', ('Rows show BIOS memory clock thresholds. '
                                             'Editing a stored value updates all matching memory modules at that threshold. ')
    elif row[1] == 'Boot':
        title, rows = 'Setting', 'This BIOS stores one set of timings, applied at initialization. '
    else:
        title, rows = 'Selected by', ('Rows show the memory type, vendor, strap and clock range that select each timing set. '
                                      'A card uses only the rows for its own memory. ')
    note = QLabel('Only packed timing registers are available. This view is read-only.' if model.packed else
                  rows + 'Differing values appear in alphabetical register path order, separated by /. Hover for details. A dash means no matching field.')
    note.setWordWrap(True)
    layout.addWidget(note)
    view.setModel(model)
    view.setAlternatingRowColors(True)
    header = view.horizontalHeader()
    font = header.font()
    font.setBold(True)
    header.setFont(font)

    # Keep the clock label fixed with the row headers when scrolling sideways.
    corner = view.findChild(QAbstractButton, options=Qt.FindDirectChildrenOnly)
    label = QLabel(title)
    label.setFont(font)
    label.setAlignment(Qt.AlignCenter)
    label.setAttribute(Qt.WA_TransparentForMouseEvents)
    corner_layout = QVBoxLayout(corner)
    corner_layout.setContentsMargins(6, 0, 6, 0)
    corner_layout.addWidget(label)
    view.verticalHeader().setMinimumWidth(label.sizeHint().width() + 12)
    view.resizeColumnsToContents()
    layout.addWidget(view)
    return page
