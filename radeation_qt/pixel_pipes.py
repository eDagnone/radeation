"""The section of the Experimental page that turns on pixel pipes that the BIOS turns off."""
from __future__ import annotations

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QRadioButton

from radeation_cli.pixel_pipes import KEY, chip, offers, pipes

from .document import EditorDocument
from .experimental import Section

NOTE = '''When the card starts, the GPU reads from this BIOS how many pixel pipes to turn off, in groups of 4. This \
BIOS leaves {stock} on, and the chip has {total}. Fuses in the chip or cut bridges on its package can turn off pipes \
too. No BIOS can turn those on, so the result depends on your card:'''
X800_KNOWN = '''<b>Known from real cards:</b> some X800 GTO owners got 16 pipes by changing this value. On other cards, \
the fuses kept 4 pipes off. No X800 GT is known that gained pipes. A review tried BIOSes of faster cards on two of \
them, without success.'''
KNOWN = {
    'R430': X800_KNOWN,
    'R480': X800_KNOWN,
    'R520': '''<b>Known from real cards:</b> some X1800 GTO owners got 16 pipes by changing this value. Other chips \
have fuses against it.''',
    'R580': '''<b>Known from real cards:</b> a few X1900 GT owners reported 16 pipes from the same change as on the \
X1800 GTO. Most of these chips are said to have fuses against it.''',
    'RV560': '''<b>Not known from real cards:</b> nobody is known to have tried this. Reviews found that the X1950 Pro \
uses the same chip in another package, with 12 pipes. That this value sets them was found by comparing BIOSes.''',
}
X800_CHECK = '''<b>Check your card first.</b> In ATITool, hold Shift and click Settings. For 16 pipes, the 5th digit \
after 0x in CONFIG_DIE_FUSES must be F, and so must the last digit of CONFIG_SUBSTRATE_FUSES.'''
X1000_CHECK = '''<b>Check your card first.</b> In ATITool, hold Shift and click Settings. Forum members expect \
16 pipes only if GB_PIPE_SELECT is 0x3FE4 or 0x2724, and not from all of those cards. The rule comes from X800 cards.'''
CHECK = {
    'R430': X800_CHECK, 'R480': X800_CHECK, 'R520': X1000_CHECK, 'R580': X1000_CHECK,
    'RV560': '<b>No check is known</b> that shows whether fuses turned off pipes of this chip.',
}
CHECK_12 = ' If the last digit of CONFIG_SUBSTRATE_FUSES is D, the card stays at 8 pipes.'
RISK = '''<b>Risk:</b> ATI may have turned off pipes because they are faulty. Using them can cause wrong colors or \
crashes. The card also draws more power. After flashing, ATITool shows the number of active pipes.'''
RISK_12 = ''' If 16 pipes cause errors, 12 may still work. The GPU chooses which pipes stay off, and the BIOS cannot \
select them.'''


class PixelPipes(Section):
    title = 'Pixel pipes'

    def __init__(self, document: EditorDocument) -> None:
        super().__init__(document)
        name, values = chip(document.original_rom), document_offers(document)
        counts = [pipes(value) for value in values]
        stock, total = counts[0], counts[-1]
        self.text(NOTE.format(stock=stock, total=total))
        rows = []
        for working in reversed(counts):
            after = [min(working, count) for count in counts[1:]]
            rows.append([f'{working} pipes', f'{stock} pipes'] + [
                f'{count} pipes ' + (f'(+{(count - stock) / stock:.0%})' if count > stock else '(no gain)')
                for count in after])
        self.table(('Left on by fuses', f'This BIOS ({stock})', *(f'Set to {count}' for count in counts[1:])), rows)
        partial = len(values) > 2
        self.text(KNOWN[name])
        self.text(CHECK[name] + (CHECK_12 if partial else ''))
        self.text(RISK + (RISK_12 if partial else ''))
        self.buttons: dict[int, QRadioButton] = {}
        for value, count in zip(values, counts):
            button = self.buttons[value] = QRadioButton(f'{count} pipes' + (' (original)' if count == stock else ''))
            palette = button.palette()
            palette.setColor(QPalette.WindowText, QColor('#e1ebf4'))  # A style sheet would also color the dot.
            button.setPalette(palette)
            button.setAutoExclusive(False)  # Registers can also set fewer pipes, which checks none of them.
            button.clicked.connect(lambda _, value=value: self.edit({KEY: value}))
            self.content.addWidget(button)

    @classmethod
    def applies(cls, document: EditorDocument) -> bool:
        return len(document_offers(document)) > 1

    def refresh(self) -> None:
        for value, button in self.buttons.items():
            button.setChecked(self.document.by_key[KEY].value == value)


def document_offers(document: EditorDocument) -> list[int]:
    """Return the value of the source BIOS, then those that leave more pipes on."""
    binding = document.by_key.get(KEY)
    return offers(dict(binding.entry, value=binding.original)) if binding else []
