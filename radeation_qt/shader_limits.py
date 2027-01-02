"""The section of the Experimental page that disables or enables shader units."""
from __future__ import annotations

from radeation_cli.shader_limits import DOUBLE, Units

from .document import EditorDocument
from .experimental import Section, show, switch


class ShaderLimits(Section):
    title = 'Shaders'

    def __init__(self, document: EditorDocument) -> None:
        super().__init__(document)
        self.units = document_units(document)
        if self.units.engines:
            self.add_all()
        for key, entry in self.units.engines.items():
            self.label(f'Shader {entry["name"].lower()}')
            self.add_switches(key, [f'Unit {unit}' for unit in range(self.units.total)])
        self.double = None
        if limits_double(document):
            self.label('Double precision')
            stock = document.by_key[DOUBLE].original
            self.double = switch('Full rate', lambda on: self.edit({DOUBLE: 0 if on else stock}))
            self.row((self.double,))

    @classmethod
    def applies(cls, document: EditorDocument) -> bool:
        return bool(document_units(document).engines) or limits_double(document)

    def values(self, masks: dict[str, int]) -> dict[str, int]:
        return self.units.edit(masks)

    def summary(self, masks: dict[str, int]) -> str:
        return f'{self.units.count(masks)} of {self.units.count(dict.fromkeys(masks, 0))} on, {self.units.shaders} in each unit'

    def refresh(self) -> None:
        super().refresh()
        self.status.setVisible(bool(self.switches))
        if self.double:
            show(self.double, not self.document.by_key[DOUBLE].value)


def document_units(document: EditorDocument) -> Units:
    """Return the units that the source BIOS can disable."""
    return Units({binding.key: dict(binding.entry, value=binding.original) for binding in document.bindings})


def limits_double(document: EditorDocument) -> bool:
    return DOUBLE in document.by_key and bool(document.by_key[DOUBLE].original)
