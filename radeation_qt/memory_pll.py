"""Memory PLL settings of Rage BIOSes whose output divider limits the memory clock."""
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
                               QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from radeation_cli.precombios.mach64 import memory_pll

from .document import EditorDocument

CLOCK, DIVIDER = 'boot.mclk', 'boot.mclk_divider'
LOWEST_FEEDBACK = 0x80  # "Suggested range" in ATI's Rage Pro Programmer's Guide, appendix F


def needs_pll_change(document: EditorDocument, clock: int) -> bool:
    """Tell whether only another output divider makes this memory clock possible."""
    pll = memory_pll(document.data)
    return bool(pll and document.by_key[DIVIDER].value and pll.maximums[2] < clock <= pll.maximums[1])


class MemoryPllPage(QWidget):
    """Edits the memory clock through linked inputs. The document changes only on Apply."""

    def __init__(self, document: EditorDocument) -> None:
        super().__init__()
        self.document = document
        self.pll = pll = memory_pll(document.data)
        self.source_clock = max(document.by_key[CLOCK].original, pll.minimum)
        standard, extended = (f'{pll.maximums[divider] / 100:.0f} MHz' for divider in (2, 1))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)
        heading = QLabel('Memory PLL')
        heading.setStyleSheet('font-size: 21px; font-weight: bold')
        layout.addWidget(heading)
        note = QLabel(f'With an output divider of 2, the 8-bit feedback divider limits the memory clock to {standard}. '
                      f'An output divider of 1 raises the limit to {extended}.')
        note.setWordWrap(True)
        layout.addWidget(note)

        self.clock_input = QDoubleSpinBox(decimals=2, suffix=' MHz')
        self.percent_input = QDoubleSpinBox(decimals=1, suffix=' %')
        self.divider_input = QComboBox()
        for label, divider in (('Automatic', 0), (f'÷2, up to {standard}', 2), (f'÷1, up to {extended}', 1)):
            self.divider_input.addItem(label, divider)
        self.feedback_input = QSpinBox()
        form = QFormLayout()
        form.setHorizontalSpacing(24)
        form.setLabelAlignment(Qt.AlignVCenter)
        for label, field in (('Memory clock', self.clock_input), ('Change from source BIOS', self.percent_input),
                             ('Output divider', self.divider_input), ('Feedback divider', self.feedback_input)):
            field.setFixedSize(200, 30)
            field.setStyleSheet('padding: 0 5px')
            form.addRow(label, field)
        form.addRow('Reference clock', QLabel(f'{pll.reference / 100:.2f} MHz'))
        form.addRow('Reference divider', QLabel(f'{pll.reference_divider} (shared with the pixel clocks)'))
        layout.addLayout(form)
        # A field refuses characters that exceed its range, which turns 236 into 23. So show_settings checks the range.
        for field in (self.clock_input, self.percent_input, self.feedback_input):
            field.setRange(-99999, 99999)
        self.clock_input.valueChanged.connect(
            lambda value: self.show_settings(round(value * 100), source=self.clock_input))
        self.percent_input.valueChanged.connect(
            lambda value: self.show_settings(round(self.source_clock * (1 + value / 100)), source=self.percent_input))
        self.divider_input.activated.connect(lambda _: self.show_settings(self.clock))
        self.feedback_input.valueChanged.connect(self.change_feedback)

        self.formula = QLabel()
        self.formula.setStyleSheet('font-size: 16px; font-weight: bold; color: #91d9ef')
        layout.addWidget(self.formula)
        rows = ('Requested memory clock', 'Output divider', 'Feedback divider', 'PLL frequency', 'Actual memory clock')
        self.table = QTableWidget(len(rows), 2)
        self.table.setVerticalHeaderLabels(rows)
        self.table.setHorizontalHeaderLabels(('Current', 'After Apply'))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.NoSelection)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.setCornerButtonEnabled(False)
        self.table.setStyleSheet('QTableWidget {background:#172637; color:#edf5ff; gridline-color:#314559}'
                                 'QHeaderView::section, QTableCornerButton::section '
                                 '{background:#263c51; color:#edf5ff; border:1px solid #314559; padding:4px}')
        self.table.setMaximumWidth(640)
        self.table.setFixedHeight(self.table.verticalHeader().length()
                                  + self.table.horizontalHeader().sizeHint().height() + 2)
        layout.addWidget(self.table)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.apply_button = QPushButton('Apply')
        self.apply_button.clicked.connect(self.apply)
        self.source_button = QPushButton('Use source values')
        self.source_button.clicked.connect(self.use_source)
        buttons = QHBoxLayout()
        buttons.addWidget(self.apply_button)
        buttons.addWidget(self.source_button)
        buttons.addStretch()
        layout.addLayout(buttons)
        layout.addStretch()
        document.listeners.append(self.refresh)
        self.refresh()

    @property
    def divider(self) -> int:
        """Output divider of the inputs."""
        return self.divider_input.currentData() or self.pll.output_divider(self.clock)

    def refresh(self) -> None:
        """Load the values of the document."""
        self.load(*(self.document.by_key[key].value for key in (CLOCK, DIVIDER)))

    def use_source(self) -> None:
        self.load(*(self.document.by_key[key].original for key in (CLOCK, DIVIDER)))

    def load(self, clock: int, divider_field: int) -> None:
        divider = divider_field + 1
        self.show_settings(clock, 0 if divider == self.pll.output_divider(clock) else divider)

    def propose(self, clock: int) -> None:
        """Fill in a memory clock and the output divider that it needs."""
        self.show_settings(clock, 0)

    def change_feedback(self, feedback: int) -> None:
        # A feedback divider belongs to one output divider, so keep that divider.
        self.show_settings(round(self.pll.clock(feedback, self.divider)), self.divider, self.feedback_input)

    def show_settings(self, clock: int, choice: int | None = None, source: QWidget | None = None) -> None:
        """Show a memory clock in every input except its source, where the user may still be typing.

        A choice of 0 selects the output divider automatically.
        """
        pll = self.pll
        if choice is not None:
            self.divider_input.setCurrentIndex(self.divider_input.findData(choice))
        highest = pll.maximums[self.divider_input.currentData() or 1]
        in_range = pll.minimum <= clock <= highest
        self.clock = clock
        divider = self.divider
        feedback = pll.feedback(clock, divider)
        for field, value in ((self.clock_input, clock / 100), (self.feedback_input, feedback),
                             (self.percent_input, (clock / self.source_clock - 1) * 100)):
            if field is not source:
                with QSignalBlocker(field):
                    field.setValue(value)
        self.formula.setText(f'2 × {pll.reference / 100:.2f} MHz × {feedback} ÷ {pll.reference_divider} ÷ {divider}'
                             f' = {pll.clock(feedback, divider) / 100:.2f} MHz')
        current = tuple(self.document.by_key[key].value for key in (CLOCK, DIVIDER))
        columns = [self.describe(current[0], current[1] + 1), self.describe(clock, divider)]
        for column, texts in enumerate(columns):
            for row, text in enumerate(texts):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignCenter)
                if column and text != columns[0][row]:
                    item.setForeground(QColor('#61dfc2'))
                self.table.setItem(row, column, item)
        if not in_range:
            self.status.setText(f'⚠ {clock / 100:.2f} MHz is out of range. This setting allows '
                                f'{pll.minimum / 100:.2f} to {highest / 100:.2f} MHz.')
        elif feedback < LOWEST_FEEDBACK:
            self.status.setText(f'⚠ ATI recommends a feedback divider of at least {LOWEST_FEEDBACK}. '
                                'Lower values can make the clock unstable.')
        elif divider == 1:
            self.status.setText('An output divider of 1 adds a small routine to the BIOS. The memory chips and timings '
                                'must also support this clock.')
        else:
            self.status.setText('This clock is within the range of the standard output divider. The memory chips and '
                                'timings must also support it.')
        self.apply_button.setEnabled(in_range and current != (clock, divider - 1))

    def describe(self, clock: int, divider: int) -> tuple[str, ...]:
        feedback = self.pll.feedback(clock, divider)
        actual = self.pll.clock(feedback, divider) / 100
        return (f'{clock / 100:.2f} MHz', f'÷{divider}', f'{feedback} (0x{feedback:02X})',
                f'{actual * divider:.2f} MHz', f'{actual:.2f} MHz')

    def apply(self) -> None:
        try:
            self.document.set_values({CLOCK: self.clock, DIVIDER: self.divider - 1}, 'Memory PLL')
        except Exception as error:
            QMessageBox.warning(self, 'Edit rejected', str(error))
