from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
import tempfile
from collections.abc import Callable, Collection, Iterable, Mapping, Set
from dataclasses import dataclass
from functools import cached_property, partial
from typing import NamedTuple

from radeation_cli.atombios.regulators import PREFIX, Label, Level, labels, levels
from radeation_cli.binary import Image
from radeation_cli.combios import startup as combios_startup
from radeation_cli import engine, mac, project as projects, vbe7
from radeation_cli.memory_channels import is_channel_field
from .driver_voltages import CLOCKS, Voltage, driver_voltages

LEVEL_PREFIXES = PREFIX, 'voltage/regulator_levels/'


@dataclass
class FieldBinding:
    key: str
    entry: dict
    name: str
    group: str
    category: str
    editable: bool
    original: object
    preview_values: dict | None = None
    automatic: bool = False
    note: str = ''  # What the BIOS does with the value at startup

    @property
    def value(self) -> object:
        if self.preview_values is not None:
            return self.preview_values.get(self.key, self.entry['value'])
        return self.entry['value']

    @property
    def automatically_changed(self) -> bool:
        return self.value != self.original and (not self.editable or self.automatic
                                                or self.value != self.entry['value'])

    @property
    def unit(self) -> str:
        return self.entry.get('unit', '')

    @property
    def reason(self) -> str:
        return self.entry.get('reason', self.entry.get('unavailable_reason', 'Structural or unsupported field'))

    @property
    def description(self) -> str:
        text = self.entry.get('description') or ''
        return f'{text}{"" if not text or text.endswith(".") else "."} {self.note}'.strip() if self.note else text

    def parse(self, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            value = copy.deepcopy(self.original)
        if isinstance(self.original, int) and not isinstance(self.original, bool):
            if isinstance(value, str):
                choices = self.entry.get('choices', [])
                matched = next((c['value'] for c in choices if c['label'] == value), None)
                value = matched if matched is not None else int(value, 16 if value.lower().startswith('0x') else 10)
            if type(value) is not int:
                raise ValueError('Expected an integer')
            bits = self.entry.get('bits') or self.entry.get('size', 0) * 8
            if bits:
                signed = self.entry.get('signed', False)
                low = -(1 << (bits - 1)) if signed else 0
                high = (1 << (bits - int(signed))) - 1
                divisor = self.entry.get('divisor', 1)
                low, high = low * divisor, max(high * divisor, self.entry.get('maximum', 0))
                if not low <= value <= high:
                    raise ValueError(f'Expected {low}..{high}')
        elif isinstance(self.original, str):
            value = str(value)
        if ('allowed_values' in self.entry and value not in self.entry['allowed_values']
                and value != self.original):
            raise ValueError(f"Expected one of {self.entry['allowed_values']}")
        return value


@dataclass(frozen=True)
class ValueState:
    value: object
    automatic: bool


@dataclass(frozen=True)
class ValueChange:
    binding: FieldBinding
    before: ValueState
    after: ValueState


@dataclass(frozen=True)
class DerivedState:
    """What the engine derives from the requested values, for the fields one edit affects."""
    generated: dict[str, object]
    constraints: dict[str, dict]


@dataclass(frozen=True)
class EditCommand:
    label: str
    changes: list[ValueChange]
    before: DerivedState
    after: DerivedState


POWER_LIMITS = {
    'header': {'TDPLimit', 'NearTDPLimit', 'TDPODLimit', 'PowerControlLimit'},
    'powertune': {'TDP', 'ConfigurableTDP', 'TDC', 'BatteryPowerLimit', 'SmallPowerLimit',
                  'MaximumPowerDeliveryLimit', 'EDCLimit', 'BoostPowerLimit'},
    'ppm': {'PlatformTDP', 'SmallACPlatformTDP', 'PlatformTDC', 'SmallACPlatformTDC',
            'ApuTDP', 'DGpuTDP'},
    'vq_budgeting': {'SustainableSOCPowerLimitLow', 'SustainableSOCPowerLimitHigh'},
}


CLOCK_PAIRS = {
    ('header', 'MaxODEngineClock'): ({'sclk_dependency'}, 'Sclk'),
    ('header', 'MaxODMemoryClock'): ({'mclk_dependency'}, 'Mclk'),
    ('extended_header', 'MaxEngineClock'): ({'vddc_sclk_dependency', 'sclk_vddgfx_dependency'}, 'Clock'),
    ('extended_header', 'MaxMemoryClock'): ({'vddci_mclk_dependency', 'vddc_mclk_dependency', 'mvdd_mclk_dependency'}, 'Clock'),
}


# Edits of these fields bring no automatic adjustments.
PLAIN = (mac.KEY, 'board/tables/3/timings/', 'displays/vesa_', 'display.refresh.', 'display.modes.', 'tv.',
         'displays/tv/', 'other/tv_standard/', 'displays/support/tv', 'other/multimedia_config_info_table/',
         'features.tv_enabled', 'features.vivo_enabled', 'shader/', 'unlocking/')


def _plain(keys: Iterable[str]) -> bool:
    return all(key.startswith(PLAIN) or is_channel_field(key) for key in keys)


def storage_maximum(entry: dict) -> int:
    bits = entry.get('bits') or entry.get('size', 0) * 8
    if not bits:
        raise ValueError('Numeric limit has no storage width')
    return (1 << (bits - int(entry.get('signed', False)))) - 1


def _category(key: str, group: str, tab: str | None) -> str:
    group = group.lower()
    if 'power' in group or tab == 'Performance':
        return 'PowerPlay'
    if key.startswith('vram/') or group.startswith(('memory', 'vram')) or tab in ('MemAdjustment', 'MemInfo'):
        return 'Memory timings'
    return 'Other fields'


def _is_voltage(binding: FieldBinding) -> bool:
    """Return whether the field holds a voltage in mV or the ID of one."""
    return (binding.key.startswith('pp/') and binding.name in ('VDDC', 'VDDCI', 'Voltage', 'Vdd', 'Vddc', 'Vddci', 'Mvdd')
            or binding.key in ('voltage/vddc_mv', 'voltage/vddc_boost_mv'))


def _constraints(entry: dict) -> dict:
    return {key: entry[key] for key in ('allowed_values', 'choices') if key in entry}


def _set_constraints(entry: dict, constraints: dict) -> None:
    entry.pop('allowed_values', None)
    entry.pop('choices', None)
    entry.update(constraints)


def _editable_copy(export: dict) -> dict:
    """Copy the field entries, which the editor changes, and the source, which imports check against the export."""
    copies = {id(field): dict(field) for field in export.get('fields', [])}

    def record_copy(record: dict) -> dict:
        # Modern PowerPlay records hold the same entries as the field list.
        return dict(record, fields={name: copies.get(id(entry)) or dict(entry)
                                    for name, entry in record['fields'].items()})

    def powerplay_copy(powerplay: dict) -> dict:
        sections = {}
        for name, shape in powerplay['sections'].items():
            sections[name] = dict(shape, records=[record_copy(record) for record in shape['records']])
            if shape.get('header'):
                sections[name]['header'] = record_copy(shape['header'])
        return dict(powerplay, sections=sections)

    document = dict(export)
    if 'source' in export:
        document['source'] = dict(export['source'])
    if 'fields' in export:
        document['fields'] = [copies[id(field)] for field in export['fields']]
    powerplay = export.get('powerplay')
    if isinstance(powerplay, list):
        document['powerplay'] = [powerplay_copy(policy) for policy in powerplay]
    elif powerplay:
        document['powerplay'] = powerplay_copy(powerplay)
    return document


class EditorDocument:
    def __init__(self, document: dict, source_path: str | Path | None = None, *,
                 rom: bytes | None = None) -> None:
        """Pass rom only when document is this process's own engine.export_document(rom).

        Such an export needs no validation. Every other document is imported and checked.
        """
        self.source_path = Path(source_path).resolve() if source_path else None
        self.halves = False  # Whether the ROM is split into chips with the even and the odd bytes
        if rom is not None:
            unchanged, baseline = True, document
            self._source = projects.FirmwareSource(rom)
        else:
            # The backend reconstructs authoritative permissions from the embedded ROM.
            rom = engine.import_document(document)
            from radeation_cli.precombios import early, mach64
            from radeation_cli import gcn, modern, rabit
            decoder = {gcn.SCHEMA: gcn.source_bytes, modern.SCHEMA: modern.source_bytes,
                       rabit.SCHEMA: rabit.source_bytes, mach64.SCHEMA: mach64.source_bytes,
                       early.SCHEMA: early.source_bytes,
                       'atombios-json': engine.source_bytes}.get(document['format'])
            self._source = projects.FirmwareSource(decoder(document) if decoder else rom)
            unchanged = rom == self.original_rom
            baseline = engine.export_document(rom)
        # Every edit is checked against the source again. Nothing may modify this export.
        self._source_export = baseline if unchanged else None
        if (baseline.get('format') == 'atombios-rabit-v1'
                or isinstance(baseline.get('powerplay'), list)
                or ('powerplay' not in document and 'powerplay' in baseline)):
            document = baseline
        self.legacy_tv = {}
        if baseline.get('format') == 'atombios-rabit-v1':
            from radeation_cli.legacy_tv import legacy_hardware
            self.legacy_tv = legacy_hardware(rom, baseline['bios'])
        self.data = _editable_copy(document) if document is baseline else copy.deepcopy(document)
        fields = {str(field['path']): field for field in self.data.setdefault('fields', [])}
        authoritative = {str(f['path']): f for f in baseline.get('fields', [])}
        for path, field in authoritative.items():
            if path not in fields:
                fields[path] = dict(field)
                self.data['fields'].append(fields[path])
        # Preserve firmware record order even when an imported JSON field list is reordered.
        self.timing_paths = [key for key in authoritative if key.startswith((
            "memory/modules/module_", "memory/clock_timings/", "vram/mem_clk_patch/rows/",
            "memory.profiles.", "memory.sets.", "memory.timings.")) or "/memory_timings/straps/" in key]
        pp = self.data.get('powerplay')
        policy_bindings = {}
        if isinstance(pp, list):
            for policy in pp:
                instance = f"{policy['offset']:x}"
                for section, shape in policy['sections'].items():
                    for index, record in enumerate(shape['records']):
                        for name, entry in record['fields'].items():
                            policy_bindings[entry['path']] = (
                                f'pp/{instance}/{section}/{index}/{name}', name,
                                f'{instance} / {section} / {index}')
        self.bindings = []
        self.preview_values = {}
        self.listeners = []
        self.undo_stack = []
        self.redo_stack = []
        self.reference_colors = {}  # By voltage reference, so that all tables use the same color
        self._chip_levels = None
        self._labels = None  # With the edits that they follow from
        self.tweaks_off = set()  # Rules that edits skip, unless all their values are applied
        for path in [*(path for path in fields if path not in policy_bindings), *policy_bindings]:
            field = fields[path]
            auth = authoritative.get(path, {})
            if path in policy_bindings:
                key, name, group = policy_bindings[path]
                category = 'PowerPlay'
            else:
                key = path
                name = auth.get('name', path)
                group = (auth['group'] if 'group' in auth else
                         ' / '.join(filter(None, (auth.get('tab'), auth.get('function')))) or 'Fields')
                category = auth['category'] if 'category' in auth else _category(key, group, auth.get('tab'))
            value = field['value']
            for constraint in ('allowed_values', 'choices'):
                field.pop(constraint, None)
            if path.startswith('board/tables/3/timings/') and auth.get('editable'):
                field.pop('reason', None)
            field.update(auth, value=value)
            self.bindings.append(FieldBinding(key, field, name, group, category,
                                              bool(auth.get('editable')), value, self.preview_values))
        if isinstance(pp, dict) and isinstance(pp.get('sections'), dict):
            for section, shape in pp['sections'].items():
                baseline_shape = baseline.get('powerplay', {}).get('sections', {}).get(section, {})
                records = [('header', shape['header'])] if shape.get('header') else []
                records += [(str(i), r) for i, r in enumerate(shape.get('records', []))]
                for index, record in records:
                    baseline_record = (baseline_shape.get('header', {}) if index == 'header'
                                       else baseline_shape.get('records', [])[int(index)])
                    baseline_fields = baseline_record.get('fields', {})
                    for name, entry in record['fields'].items():
                        auth = baseline_fields.get(name, {})
                        for key in ('allowed_values', 'choices'):
                            entry.pop(key, None)
                            if key in auth:
                                entry[key] = auth[key]
                        structural = (section in ('header', 'extended_header') and name.endswith('Offset') and name != 'UlvVoltageOffset') or name in {
                            'StructureSize', 'FormatRevision', 'ContentRevision', 'DataRevision', 'TableRevision', 'TableSize', 'FormatID', 'Size', 'RevId', 'NumEntries', 'EntrySize', 'NumStates', 'NumDPMLevels', 'StateEntrySize', 'ClockInfoSize', 'NonClockSize', 'NumCustomThermalPolicy'}
                        editable = not structural and not name.startswith(('Reserved', 'Padding')) and not (section == 'sclk_dependency' and name == 'VddInd')
                        self.bindings.append(FieldBinding(f'pp/{section}/{index}/{name}', entry, name,
                                                         f'{section} / {index}', 'PowerPlay', editable, entry['value'],
                                                         self.preview_values))
        # The engine does not know this field. build() applies it to the finished ROM.
        reason = mac.unsupported(self.original_rom)
        self.bindings.append(FieldBinding(mac.KEY, dict(path=mac.KEY, value=mac.SOURCE, reason=reason),
                                          'Mac driver', 'Mac', 'Mac', not reason, mac.SOURCE, self.preview_values))
        self.by_key = {b.key: b for b in self.bindings}
        notes = {}
        if baseline.get('bios', {}).get('kind') == 'COMBIOS':
            notes = combios_startup.overwritten(rom, baseline['fields'])
            for key, note in notes.items():
                self.by_key[key].note = note
        self.warnings = combios_startup.warnings(rom, notes)
        if document is not baseline:
            self.preview_values.update(self._generated_values(self._effective_fields(baseline)))
            for key, value in self.preview_values.items():
                self.by_key[key].original = value
        self._values = {b.key: b.original for b in self.bindings}
        self.saved_values = self.values()
        self._source_values = {b.key: b.entry['value'] for b in self.bindings} if unchanged else None

    @property
    def original_rom(self) -> bytes:
        return self._source.raw

    @classmethod
    def load(cls, path: str | Path) -> EditorDocument:
        from radeation_cli.precombios import early
        path = Path(path)
        if path.suffix.lower() == '.json':
            return cls.from_project(json.loads(path.read_bytes()), path)
        raw, halves = early.read(path)
        document = cls._from_rom(raw, path)
        document.halves = halves
        return document

    @classmethod
    def _from_rom(cls, raw: bytes, path: str | Path | None = None) -> EditorDocument:
        return cls(engine.export_document(raw), path, rom=raw)

    @classmethod
    def from_project(cls, project: dict, path=None) -> EditorDocument:
        source, diffs = projects.FirmwareSource.read(project)
        doc = cls._from_rom(source.raw, path)
        doc._source = source
        if diffs.pop('shader/units_per_engine', None):  # Projects from before each unit had a switch
            diffs.update({key: 0 for key in doc.by_key if key.startswith('shader/engine_')})
        states = []
        for key, value in diffs.items():
            binding = doc.by_key.get(key)
            if not binding or not binding.editable:
                raise ValueError(f'Unknown or read-only field {key}')
            states.append((binding, ValueState(value, False)))
        # Replay exactly the stored values without triggering new automatic tweaks.
        if states:
            doc._apply_values(states)
            doc.saved_values = doc.values()
            # The voltages that follow another one continue to do so.
            replaced = [doc.by_key[key] for key in diffs if key.endswith('/Voltage') and doc.by_key[key].original >= 0xff00]
            for binding in replaced:
                binding.automatic = True
            targets = doc._voltage_targets({})
            for binding in replaced:
                binding.automatic = binding.value == targets.get(binding.key)
            # An exact voltage sets the code and the name of a level. Another code was changed by hand.
            for level, binding in doc.voltage_levels():
                names, source = ({label.voltage for label in rows.get(level.rail, []) if label.number == level.number}
                                 for rows in (doc.voltage_labels(), doc.source_labels))
                binding.automatic = binding.value != binding.original and any(
                    binding.value == level.nearest(name) for name in names - source)
            # It can also lower the dependency tables to the highest level.
            highest = max([label.voltage for label in doc.voltage_labels().get('VDDC', [])], default=0) if doc.voltage_levels() else 0
            for binding in [doc.by_key[key] for key in diffs if key.startswith('pp/vddc_') and key.endswith('/Voltage')]:
                binding.automatic = binding.automatic or binding.value == highest < binding.original < 0xff00
        if not _plain(diffs):
            # Other edits bring the adjustments, so a missing one was switched off.
            doc.tweaks_off = {rule for rule, _, _ in doc._automatic_rules} - {
                rule for rule, binding, _ in doc._automatic_rules if binding.value != binding.original}
        return doc

    def project_bytes(self) -> bytes:
        raw = self.original_rom
        if self._source_values is None:
            self._source_values = type(self)._from_rom(raw)._source_values
        return self._source.serialize(projects.changes(self.bindings, self._source_values))

    def build(self, **options) -> bytes:
        rom = engine.import_document(self.data, baseline=self._source_export, **options)
        return mac.apply(rom, self.by_key[mac.KEY].entry['value'])

    def values(self) -> dict[str, object]:
        # The engine only accepts int, str and None, so no value can be modified in place.
        return dict(self._values)

    @property
    def dirty(self) -> bool:
        return self._values != self.saved_values

    def notify(self) -> None:
        for listener in self.listeners:
            listener()

    def _effective_fields(self, effective: dict) -> dict[str, dict]:
        fields = {str(field['path']): field for field in effective.get('fields', [])}
        pp = effective.get('powerplay')
        if isinstance(pp, dict):
            for section, shape in pp.get('sections', {}).items():
                records = [('header', shape['header'])] if shape.get('header') else []
                records += [(str(i), record) for i, record in enumerate(shape.get('records', []))]
                for index, record in records:
                    for name, entry in record['fields'].items():
                        fields[f'pp/{section}/{index}/{name}'] = entry
        return fields

    def _generated_values(self, fields: dict[str, dict]) -> dict[str, object]:
        return {b.key: fields[b.key]['value'] for b in self.bindings
                if b.key in fields and fields[b.key]['value'] != b.entry['value']
                and (not b.editable or b.key.startswith('voltage/')  # Some of these fields are the same bytes.
                     or (b.key.startswith('pp/vddc_sclk_dependency/') and b.name == 'Clock'))}

    def _apply_values(self, states: list[tuple[FieldBinding, ValueState]]) -> tuple[DerivedState, DerivedState]:
        """Validate new values and apply them. Return the affected derived state before and after."""
        previous = [(binding, binding.entry['value']) for binding, _ in states]
        try:
            for binding, state in states:
                binding.entry['value'] = state.value
            effective = engine.export_document(self.build())
            fields = self._effective_fields(effective)
            preview = self._generated_values(fields)
        except Exception:
            for binding, value in previous:
                binding.entry['value'] = value
            raise
        generated = {key for key, _ in self.preview_values.items() ^ preview.items()}
        before = DerivedState({key: self.preview_values[key] for key in generated if key in self.preview_values}, {})
        after = DerivedState({key: preview[key] for key in generated if key in preview}, {})
        for binding in self.bindings:
            entry, refreshed = binding.entry, fields.get(binding.key)
            if refreshed is None or not ('choices' in entry or 'choices' in refreshed
                                         or 'allowed_values' in entry or 'allowed_values' in refreshed):
                continue
            old, new = _constraints(entry), _constraints(refreshed)
            if old != new:
                before.constraints[binding.key], after.constraints[binding.key] = old, new
            else:
                _set_constraints(entry, old)
        self._restore(states, before, after)
        return before, after

    def _restore(self, states: list[tuple[FieldBinding, ValueState]],
                 current: DerivedState, target: DerivedState) -> None:
        """Move to values the engine has already accepted, with what it derived from them."""
        for binding, state in states:
            binding.entry['value'] = state.value
            binding.automatic = state.automatic
        for key in current.generated:
            del self.preview_values[key]
        self.preview_values.update(target.generated)
        for key, constraints in target.constraints.items():
            _set_constraints(self.by_key[key].entry, constraints)
        for key in {binding.key for binding, _ in states} | current.generated.keys() | target.generated.keys():
            self._values[key] = self.by_key[key].value

    def set_values(self, proposals: Mapping[str, object], label: str = 'Edit', adjust: bool = True, automatic: Set[str] = frozenset()) -> bool:
        """Apply an edit. These fields only change because of another one in it."""
        direct = {}
        for key, value in proposals.items():
            binding = self.by_key[key]
            if not binding.editable:
                raise ValueError(f'{binding.name} is read-only. {binding.reason}')
            direct[key] = binding.parse(value)
            if direct[key] not in (binding.value, binding.original):
                self._check_voltage(binding, direct[key])
        value_changed = any(value != self.by_key[key].value
                            or type(value) is not type(self.by_key[key].value)
                            for key, value in direct.items())
        adjust = adjust and value_changed and not _plain(direct)
        adjustments = self._automatic_values(direct) if adjust else {}
        states = {key: ValueState(self.by_key[key].parse(value), True)
                  for key, value in adjustments.items() if key not in direct}
        states.update({key: ValueState(value, key in automatic and (value != self.by_key[key].value or self.by_key[key].automatic))
                       for key, value in direct.items()})
        changes = []
        for key, after in states.items():
            binding = self.by_key[key]
            before = ValueState(binding.entry['value'], binding.automatic)
            if before != after or type(before.value) is not type(after.value):
                changes.append(ValueChange(binding, before, after))
        if changes:
            derived = self._apply_values([(change.binding, change.after) for change in changes])
            self.undo_stack.append(EditCommand(label, changes, *derived))
            self.redo_stack.clear()
            self.notify()
        return bool(changes)

    def _check_voltage(self, binding: FieldBinding, value: int) -> None:
        """Reject a value in mV that no card can give, and a voltage ID that this BIOS does not use."""
        if not _is_voltage(binding):
            return
        if value >= 0xff00:
            known = {b.original for b in self.bindings if _is_voltage(b)}
            known |= {label.leakage_id for items in self.voltage_labels().values() for label in items}
            if value not in known | _leakage_voltages(self).keys():
                raise ValueError(f'This BIOS does not use the voltage ID {value:#x}.')
        elif value > 2000 or value < 500 <= binding.original:
            raise ValueError('Enter a voltage from 500 to 2000 mV.')

    def undo(self) -> None:
        if self.undo_stack:
            command = self.undo_stack.pop()
            self._restore([(change.binding, change.before) for change in command.changes],
                          command.after, command.before)
            self.redo_stack.append(command)
            self.notify()

    def redo(self) -> None:
        if self.redo_stack:
            command = self.redo_stack.pop()
            self._restore([(change.binding, change.after) for change in command.changes],
                          command.before, command.after)
            self.undo_stack.append(command)
            self.notify()

    def changes(self) -> list[tuple[FieldBinding, object, object]]:
        return [(b, b.original, b.value) for b in self.bindings if self._values[b.key] != b.original]

    @cached_property
    def _level_fields(self) -> list[tuple[Level, FieldBinding]]:
        bindings = [b for b in self.bindings if b.key.startswith(LEVEL_PREFIXES)]
        return list(zip(levels(Image(self.original_rom, strict=False)), bindings)) if bindings else []

    def voltage_levels(self) -> list[tuple[Level, FieldBinding]]:
        """Return the regulator levels with their fields."""
        return self._level_fields

    def voltage_labels(self) -> dict[str, list[Label]]:
        """Return the voltages that PowerPlay states can ask for in the edited BIOS, by rail."""
        edits = {b.key: b.value for b in self._label_fields if b.value != b.original}
        if self._labels is None or self._labels[0] != edits:
            self._labels = edits, labels(Image(self.build() if edits else self.original_rom, strict=False))
        return self._labels[1]

    @cached_property
    def _label_fields(self) -> list[FieldBinding]:
        return [b for b in self.bindings if b.key.startswith('voltage/') and not b.key.startswith(LEVEL_PREFIXES)]

    @cached_property
    def source_labels(self) -> dict[str, list[Label]]:
        return labels(Image(self.original_rom, strict=False))

    def replaced_levels(self) -> list[tuple[Level, FieldBinding]]:
        """Return the levels that depend on the chip in the source BIOS. Their fields hold no voltage until an edit sets one."""
        if self._chip_levels is None:
            places = {b.entry['offset']: b for b in self.bindings if b.name == 'i2c_reg_data'}
            self._chip_levels = [(label.register, places[label.register.offset])
                                 for items in self.source_labels.values()
                                 for label in items if label.register and label.register.offset in places]
        return self._chip_levels

    def save(self, path: str | Path, rom: bool = False) -> list[Path]:
        """Write the project, the ROM, or the two halves of a ROM that was opened as such. Return the new files."""
        path = Path(path).resolve()
        outputs = {path: self.build()}
        if not rom:
            outputs = {path: self.project_bytes()}
        elif self.halves:
            from radeation_cli.precombios import early
            outputs = {path.with_stem(f'{path.stem}-{name}'): half
                       for name, half in zip(('even', 'odd'), early.split(outputs[path]))}
        if self.source_path in outputs:
            raise ValueError('Choose a new destination. The opened source is never overwritten.')
        path.parent.mkdir(parents=True, exist_ok=True)
        temporaries, published = [], []
        try:
            for output in outputs.values():
                fd, temporary = tempfile.mkstemp(prefix='.radeation-', dir=path.parent)
                temporaries.append(temporary)
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(output)
                    stream.flush()
                    os.fsync(stream.fileno())
            for temporary, target in zip(temporaries, outputs):
                # Hard-link creation publishes the complete file atomically and cannot clobber.
                os.link(temporary, target)
                published.append(target)
        except BaseException:
            for target in published:
                os.unlink(target)
            raise
        finally:
            for temporary in temporaries:
                os.unlink(temporary)
        self.saved_values = self.values()
        self.notify()
        return published

    @cached_property
    def _automatic_rules(self) -> list[tuple[str, FieldBinding, list[str]]]:
        """Each field that edits adjust: its rule, its binding and the fields the rule reads."""
        clocks = {}
        for binding in self.bindings:
            parts = binding.key.split('/')
            if parts[0] == 'pp':
                clocks.setdefault((*parts[1:-3], parts[-3], binding.name), []).append(binding.key)
        rules = []
        for binding in self.bindings:
            if not binding.editable:
                continue
            parts = binding.key.split('/')
            if parts[0] == 'pp':
                section = parts[-3]
                if binding.name in POWER_LIMITS.get(section, set()):
                    rules.append(('maximum', binding, []))
                sections, clock = CLOCK_PAIRS.get((section, binding.name), ((), ''))
                sources = [key for source in sections
                           for key in clocks.get((*parts[1:-3], source, clock), [])]
                if sources:
                    rules.append(('headroom', binding, sources))
            if binding.group == 'ASIC_InternalSS_Info' and binding.name == 'percentage':
                clock = binding.key.rsplit('/', 1)[0] + '/ClockIndication'
                if clock in self.by_key:
                    rules.append(('spread', binding, [clock]))
            if binding.key in ('firmware/FirmwareCapability/MemoryClockSS_Support',
                               'firmware/FirmwareCapability/EngineClockSS_Support'):
                rules.append(('spread', binding, []))
        return rules

    def _adjustments(self, direct: Mapping[str, object]) -> list[tuple[str, FieldBinding, int]]:
        """Return the rule, field and value of each adjustment, given values about to be set."""
        def current(key: str) -> object:
            return direct[key] if key in direct else self.by_key[key].value

        result = []
        for rule, binding, sources in self._automatic_rules:
            if rule == 'maximum':
                value = (storage_maximum(binding.entry) - 1) * binding.entry.get('divisor', 1)
            elif rule == 'headroom':
                clocks = [clock for clock in map(current, sources) if isinstance(clock, int)]
                if not clocks:
                    continue
                ceiling = storage_maximum(binding.entry) * binding.entry.get('divisor', 1)
                headroom = (max(clocks) * 120 + 99) // 100
                value = min(ceiling, max(current(binding.key), headroom))
            elif sources and current(sources[0]) not in (1, 2):
                continue
            else:
                value = 0
            result.append((rule, binding, value))
        return result

    def tweak_applied(self, tweak: str) -> bool | None:
        """Return whether all fields of a rule have its values, or None if the BIOS has no such field."""
        applied = [binding.value == value for rule, binding, value in self._adjustments({}) if rule == tweak]
        return all(applied) if applied else None

    def set_tweak(self, tweak: str, enabled: bool) -> None:
        """Apply a rule, or restore the source values of its fields and keep later edits from applying it."""
        self.set_values({binding.key: value if enabled else binding.original
                         for rule, binding, value in self._adjustments({}) if rule == tweak}, 'Tweak', adjust=False)
        if not enabled:
            self.tweaks_off.add(tweak)

    def _automatic_values(self, direct: Mapping[str, object]) -> dict[str, int]:
        off = {tweak for tweak in self.tweaks_off if not self.tweak_applied(tweak)}
        return self._linked_voltages(direct) | {
            binding.key: value for rule, binding, value in self._adjustments(direct)
            if rule not in off and value != direct.get(binding.key, binding.value)}

    @cached_property
    def _pp_sections(self) -> dict[str, dict[int, dict[str, FieldBinding]]]:
        sections = {}
        for binding in self.bindings:
            parts = binding.key.split('/')
            if parts[0] == 'pp' and len(parts) == 4 and parts[2].isdigit():
                sections.setdefault(parts[1], {}).setdefault(int(parts[2]), {})[parts[3]] = binding
        return sections

    @cached_property
    def id_controller(self) -> vbe7.Controller | None:
        """Return the regulator chip whose codes follow the voltages of the IDs, if the BIOS has them."""
        shape = vbe7.layout(self.original_rom)
        return None if shape is None or shape.gpio else vbe7.CONTROLLERS[shape.controller]

    @cached_property
    def id_rows(self) -> dict[int, list[tuple[FieldBinding, FieldBinding]]]:
        """Return the fields with the voltage and the regulator code of each ID, one pair for each kind of chip."""
        result = {}
        for key, mode in self.by_key.items():
            if not key.startswith('voltage/objects/') or not key.endswith('/voltage_mode') or mode.original not in (16, 17):
                continue
            root = key.removesuffix('voltage_mode')
            if self.by_key[root + 'voltage_type'].original == 1:
                fields = [b for b in self.bindings if b.key.startswith(root + 'lut/')]
                result[0xff12 - mode.original] = list(zip([b for b in fields if b.name == 'VoltageLevel'],
                                                          [b for b in fields if b.name == 'VoltageId']))
        return result

    def _pp_records(self, section: str) -> list[dict[str, FieldBinding]]:
        return list(self._pp_sections.get(section, {}).values())

    @cached_property
    def states_have_voltages(self) -> bool:
        return any('VDDC' in record for record in self._pp_records('clocks'))

    def _linked_voltages(self, direct: Mapping[str, object]) -> dict[str, int]:
        """Return the voltages that an edit must change too."""
        return {key: value for key, value in self._voltage_targets(direct).items()
                if value != direct.get(key, self.by_key[key].value)}

    def _voltage_targets(self, direct: Mapping[str, object]) -> dict[str, int]:
        """Return the voltages that must follow when a number replaces a voltage ID, or the driver would ignore the number."""
        def current(binding: FieldBinding) -> int:
            return direct.get(binding.key, binding.value)

        def replaced(binding: FieldBinding) -> bool:
            return binding.original >= 0xff00 > current(binding)

        targets = {}
        if self.states_have_voltages:
            wanted = {}
            for state in self._pp_records('clocks'):
                if replaced(state['VDDC']):
                    for voltage in filter(None, self._dependencies(state, direct)):
                        wanted.setdefault(voltage.key, []).append(current(state['VDDC']))
            gone = {}  # IDs that no clock record has any more. An exact voltage can take their levels.
            if self.voltage_levels():
                fields = [state['VDDC'] for state in self._pp_records('clocks')]
                left = {current(field) for field in fields}
                for field in fields:
                    if replaced(field) and field.original not in left:
                        gone[field.original] = max(gone.get(field.original, 0), current(field))
            for section in ('vddc_sclk_dependency', 'vddc_mclk_dependency'):
                for row in self._pp_records(section):
                    voltage = row.get('Voltage')
                    # Other states can rely on the numbers in these tables, so only the IDs follow.
                    if voltage and voltage.original >= 0xff00:
                        base = voltage.original if voltage.automatic else current(voltage)
                        targets[voltage.key] = min([gone.get(base, base), *wanted.get(voltage.key, [])])
        else:
            # The memory, video and audio clocks have their own voltages with the same IDs as the core clocks.
            core = [row['Voltage'] for row in self._pp_records('vddc_sclk_dependency') if 'Voltage' in row]
            numbers = {voltage.original: current(voltage) for voltage in core if replaced(voltage)}
            for section in ('vddc_mclk_dependency', 'vce_limits', 'uvd_limits', 'samu', 'acp', 'phase_shedding'):
                for row in self._pp_records(section):
                    voltage = row.get('Voltage')
                    if voltage and voltage.original >= 0xff00 and (voltage.automatic or current(voltage) == voltage.original):
                        targets[voltage.key] = numbers.get(voltage.original, voltage.original)
        return {key: value for key, value in targets.items() if self.by_key[key].editable}

    @property
    def _is_hd7000(self) -> bool:
        """Return whether the driver limits the clocks of a state to those in the dependency tables."""
        return self.data['powerplay']['table']['format_revision'] >= 6

    def _dependencies(self, state: dict[str, FieldBinding], direct: Mapping[str, object]) -> list[FieldBinding | None]:
        """Return the voltages that the driver compares with that of a clock record, or None for a clock above a table."""
        result = []
        for section, name in (('vddc_sclk_dependency', 'EngineClock'), ('vddc_mclk_dependency', 'MemoryClock')):
            rows = [row for row in self._pp_records(section) if 'Clock' in row and 'Voltage' in row]
            clock = direct.get(state[name].key, state[name].value)
            if rows:
                result.append(next((row['Voltage'] for row in rows if direct.get(row['Clock'].key, row['Clock'].value) >= clock),
                                   rows[-1]['Voltage'] if self._is_hd7000 else None))
        return result

    def _states(self) -> list[tuple[dict[str, int], list[int]]]:
        """Return the fields and the clock records, from low to high, of each PowerPlay state."""
        kinds, count = self._pp_records('nonclock'), len(self._pp_records('clocks'))
        result = []
        for state in self._pp_records('states'):
            kind = state['NonClockInfoIndex'].value if 'NonClockInfoIndex' in state else count
            levels = [field.value for name, field in state.items() if name.startswith('ClockInfoIndex')]
            result.append(({name: field.value for name, field in kinds[kind].items()} if kind < len(kinds) else {},
                           [level for level in levels if level < count]))
        return result

    def uses_voltage(self, index: int) -> bool:
        """Return whether the driver uses the voltage of a clock record. For video encoding it takes only the clocks."""
        return any(index in levels for state, levels in self._states() if not state.get('Classification', 0) & 8)

    def record_voltages(self, index: int, rail: str, direct: Mapping[str, object] = {}) -> list[Voltage]:
        """Return the different voltages that the driver uses for a clock record, those of normal states first."""
        found = {}
        for voltage in self.voltages_by_state(index, rail, direct):
            other = found.setdefault(voltage.value, voltage)
            found[voltage.value] = other._replace(fixed=other.fixed and voltage.fixed, asked=other.asked | voltage.asked)
        return list(found.values())

    def voltages_by_state(self, index: int, rail: str, direct: Mapping[str, object] = {}, names: list[int] | None = None) -> list[Voltage]:
        """Return the voltage or ID that the driver uses for a clock record in each state, and what asks for it if not the record.

        The result is for the current values, or for these new ones of fields and of the names of the VDDC levels.
        It is for the chips that get the highest voltage.
        """
        def current(binding: FieldBinding) -> int:
            return direct.get(binding.key, binding.value)

        records = [{name: current(field) for name, field in record.items()} | {'index': i}
                   for i, record in enumerate(self._pp_records('clocks'))]
        own = [Voltage(records[index][rail])]
        tables = {(rail, clock): [(current(row['Clock']), current(row['Voltage']))
                                  for row in self._pp_records(f"{rail.lower()}_{'sclk' if clock == 'EngineClock' else 'mclk'}_dependency")
                                  if 'Clock' in row and 'Voltage' in row]
                  for rail, clocks in CLOCKS.items() for clock in clocks}
        if not tables['VDDC', 'EngineClock'] and not tables['VDDC', 'MemoryClock']:
            return own  # Before the HD 6000, the driver uses each voltage as it is.
        # An ID in these tables is above all voltages, because si_dpm.c replaces the IDs before it reads the tables.
        # Of the HD 6000, only the HD 6900 (ni_dpm.c) replaces them correctly.
        raw = {key: [(clock, 0xffff if voltage >= 0xff00 else voltage) for clock, voltage in rows] for key, rows in tables.items()}
        variants = [raw] if self._is_hd7000 else [tables, raw]
        # The driver gives the startup state the startup voltage, and the ultra low voltage state its own.
        states = [(state, levels) for state, levels in self._states()
                  if levels and not (state.get('Classification', 0) & 8 or state.get('Classification2', 0) & 2)]
        fastest = next((levels[-1] for state, levels in reversed(states) if state.get('Classification', 0) & 7 == 5), index)
        ids = {label.leakage_id: label.voltage for label in self.voltage_labels().get('VDDC', []) if label.leakage_id}
        ids |= {value: current(field) for value, field in _leakage_voltages(self).items()}
        outputs = {rail: [label.voltage for label in items] for rail, items in self.voltage_labels().items()}
        outputs |= {'VDDC': names} if names else {}
        chips = [ids | {value: level.value for value, (level, _) in zip(self.id_rows, rows)} for rows in zip(*self.id_rows.values())] or [ids]
        found = []
        for state, levels in sorted(states, key=lambda item: bool(item[0].get('DCLK'))):
            if index not in levels:
                continue
            video, at = bool(state.get('DCLK')), levels.index(index)
            by_chip = [(i, driver_voltages([records[level] for level in levels], records[fastest], variant, outputs, chip,
                                           self._is_hd7000, video)[at][rail])
                       for i, chip in enumerate(chips) for variant in variants]
            values = [chips[i].get(voltage.value, voltage.value) for i, voltage in by_chip]
            _, highest = by_chip[values.index(max(values))]
            rows = {next((output for output in outputs.get(rail, []) if value <= output), value) for value in values}
            found.append(highest._replace(video=video, fixed=len(rows) == 1, asked=frozenset((i, value) for (i, _), value in zip(by_chip, values))))
        return found or own

    def voltage_problem(self, binding: FieldBinding, number: int) -> str:
        """Return why the driver would not use this number in a clock record, if so."""
        index, rail = next(((i, rail) for i, record in enumerate(self._pp_records('clocks')) for rail in CLOCKS
                            if record.get(rail) is binding), (None, ''))
        if index is None or number >= 0xff00:
            return ''
        direct = {binding.key: number}
        voltages = self.record_voltages(index, rail, direct | self._linked_voltages(direct))
        if any(voltage.value == number and voltage.fixed for voltage in voltages):
            return ''
        voltage, source, *_ = voltages[0]
        if voltage == number:
            return ('On some chips, the driver would use another voltage, because a state with this record also has an ID for a lower voltage. '
                    'Replace that one first.')
        if voltage >= 0xff00:
            return f'The driver would use the ID {voltage:#x} of {source}. Replace that one first.'
        return (f'The driver would use the {voltage} mV of {source}. '
                f"Enter at {'least' if voltage > number else 'most'} {voltage}, or change that first.")

    def follows(self, binding: FieldBinding) -> str:
        """Return why a number instead of this voltage ID has no effect on its own, if so."""
        if self.states_have_voltages and binding.key.startswith(('pp/vddc_sclk_dependency/', 'pp/vddc_mclk_dependency/')):
            return ('The driver takes the voltage of the clock record if it is higher, so a change here alone has no effect. '
                    'Replace the ID in the clock record. This voltage follows if necessary.')
        if binding.key.startswith('pp/vddc_mclk_dependency/'):
            return 'This voltage follows the core voltage with the same ID. Replace the ID there.'
        return ''


AVFS_WARNING = ('This chip can adjust its own core voltage (AVFS). If you replace an ID with a number, '
                'the card may not use exactly that voltage.')


@dataclass
class RecordCell:
    x: FieldBinding | None
    y: FieldBinding | None
    index: int
    reference: FieldBinding | None = None
    lookup_section: str = ''
    index_reference: FieldBinding | None = None
    x_reference: FieldBinding | None = None

    def x_binding(self, document: EditorDocument) -> FieldBinding | None:
        if self.x_reference:
            return document.by_key.get(f'pp/{self.lookup_section}/{self.x_reference.value}/Vdd')
        return self.x

    def binding(self, document: EditorDocument) -> FieldBinding | None:
        if self.reference:
            return document.by_key.get(f'pp/{self.lookup_section}/{self.reference.value}/Vdd')
        return self.y


class CellName(NamedTuple):
    """How a table shows a stored value that is a code, an index or a label."""
    text: str
    voltage: float | None = None  # In mV, now and in the source BIOS
    original: float | None = None
    reference: str = ''  # The entry of a voltage lookup table that it stands for
    note: str = ''
    problem: str = ''  # Why the cell does not accept this value


@dataclass
class TableRow:
    label: str
    points: list[RecordCell]
    scale: float = 1
    voltage: bool = False
    names: Callable[[FieldBinding], dict[int, CellName]] | None = None
    unit: str | None = None  # Instead of the usual one
    free: bool = False  # Accept values without a name


@dataclass
class RecordTable:
    title: str
    points: list
    x_label: str
    x_scale: float = 1
    y_scale: float = 1
    index_x: bool = False
    fan: bool = False
    traces: list[TableRow] | None = None
    sources: list[FieldBinding] | None = None
    note: str = ''
    clock_records: bool = False
    voltage_x: bool = False
    columns: dict[int, str] | None = None  # Titles of the columns, by index
    warning: str = ''
    lookup: bool = False  # The first line of these titles is a reference that other tables use.

    def table_rows(self) -> list[TableRow]:
        return self.traces or [TableRow('Fan duty', [RecordCell(x, y, i) for i, (x, y) in enumerate(self.points)], self.y_scale)]

    def source_bindings(self, document: EditorDocument) -> list[FieldBinding]:
        keys = {b.key for b in self.sources or []}
        x_keys = set()
        for trace in self.table_rows():
            for point in trace.points:
                x = point.x_binding(document)
                if self.voltage_x and x:
                    x_keys.add(x.key)
                for binding in (x, point.binding(document), point.reference, point.index_reference, point.x_reference):
                    if binding:
                        keys.add(binding.key)
        return [document.by_key[key] for key in sorted(keys, key=lambda key: (key not in x_keys, key))]


def _choice_names(binding: FieldBinding) -> dict[int, CellName]:
    """Name values by the choices of the field, with a number if it is a voltage."""
    result = {}
    for choice in binding.entry.get('choices', []):
        text = choice['label'].removesuffix(' mV')
        voltage = float(text) if text != choice['label'] else None
        result[choice['value']] = CellName(text, voltage, voltage)
    return result


def _leakage_voltages(document: EditorDocument) -> dict[int, FieldBinding]:
    """Return the voltages behind the IDs in PowerPlay states, which depend on the leakage of the chip."""
    keys = {0xff01: 'voltage/vddc_mv', 0xff02: 'voltage/vddc_boost_mv'}
    return {value: document.by_key[key] for value, key in keys.items() if key in document.by_key}


def _id_outputs(document: EditorDocument, value: int) -> list[float]:
    """Return the voltages in mV behind an ID, one for each kind of chip."""
    result = []
    for level, code in document.id_rows.get(value, []):
        output = document.id_controller.decode(code.value) if document.id_controller else level.value
        result.append(level.value if abs(output - level.value) < 1 else output)  # The BIOS stores whole numbers.
    return result


def _row_id(document: EditorDocument, row: Label) -> int | None:
    """Return the ID whose voltage the pins of a VDDC row select. A regulator level has its own voltage."""
    if row.leakage_id or not document.id_rows or any(level.rail == 'VDDC' for level, _ in document.voltage_levels()):
        return row.leakage_id
    return next((value for value, chips in sorted(document.id_rows.items())
                 if document.id_controller and max((level.value for level, _ in chips), default=0) == row.voltage), None)


def _card_outputs(document: EditorDocument, rail: str, asked: Iterable[tuple[int, int]]) -> set[float | None]:
    """Return what the card gives for the voltages that the driver uses on each kind of chip. None is a voltage above all levels."""
    rows, voltages = document.voltage_labels().get(rail, []), _reference_voltages(document, rail)
    result = set()
    for chip, voltage in asked:
        row = next((row for row in rows if voltage <= row.voltage), None)
        other = _id_outputs(document, _row_id(document, row)) if row and rail == 'VDDC' else []
        if row is None:
            result.add(None if rows else voltage)
        elif other:
            result.add(other[min(chip, len(other) - 1)])
        else:
            result.update(voltage for voltage, _ in voltages.get(row.number, [(row.voltage, 0)]))
    return result


def _id_voltage(document: EditorDocument, value: int, asked: int) -> tuple[float | None, bool]:
    """Return the highest voltage that the card gives for an ID, and whether it depends on the chip."""
    chips = [level.value for level, _ in document.id_rows.get(value, [])]
    found = _card_outputs(document, 'VDDC', enumerate(chips or [asked]))
    if not document.voltage_labels().get('VDDC'):
        found = set(_id_outputs(document, value)) or found
    return None if None in found else max(found), len(found) > 1 or not chips


def _reference_voltages(document: EditorDocument, rail: str) -> dict[int, list[tuple[float, float]]]:
    """Return the voltages of each level of a rail in mV, now and in the source BIOS."""
    result = {}
    for level, binding in document.voltage_levels():
        if level.rail == rail:
            result.setdefault(level.number, []).append((level.voltages[binding.value], level.voltages[binding.original]))
    for level, binding in document.replaced_levels():
        if level.rail == rail and binding.value in level.voltages:
            result[level.number] = [(level.voltages[binding.value], level.voltages[binding.value])]
    leakage = _leakage_voltages(document)
    for label in document.voltage_labels().get(rail, []):
        if binding := leakage.get(label.leakage_id):
            result[label.number] = [(max(_id_outputs(document, label.leakage_id), default=binding.value), binding.original)]
        elif label.leakage_id or result:
            result.setdefault(label.number, [(label.voltage, label.voltage)])
    return result


def _state_voltages(document: EditorDocument, rail: str) -> Callable[[FieldBinding], dict[int, CellName]]:
    """Name the voltages of PowerPlay states by the regulator levels that the driver selects with them."""
    def names(binding: FieldBinding) -> dict[int, CellName]:
        voltages = _reference_voltages(document, rail)
        rows = document.voltage_labels().get(rail, [])
        records = document._pp_records('clocks') if binding.key.startswith('pp/clocks/') else []
        fields = _leakage_voltages(document) if rail == 'VDDC' else {}
        ids = {row.leakage_id: row.voltage for row in rows if row.leakage_id} | {value: field.value for value, field in fields.items()}

        def name(value: int) -> CellName | None:
            asked = ids.get(value, value)
            row = next((row for row in rows if asked <= row.voltage), None)
            label = f'ID {value:#x}' if value in ids else str(value)
            if not rows and value not in ids or asked >= 0xff00:
                return None
            # The pins of this row can also select the voltage of an ID.
            leakage = row and rail == 'VDDC' and _row_id(document, row)
            varies = leakage and len(set(_id_outputs(document, leakage))) != 1
            if row is None and rows:
                problem = f'The highest {rail} of this card is {max(row.voltage for row in rows)} mV. The Linux driver does not accept more.'
                if voltages:
                    problem += f' To get more for all states with {rail}-{rows[-1].number}, raise it in the lookup table.'
                return (CellName(f'{label} → none', note=problem, problem=problem) if voltages or value in ids else
                        CellName(str(value), value, value, problem=problem))
            if value in ids:
                # The BIOS gives less to some chips, but an edit sets one voltage for all.
                output, varies = _id_voltage(document, value, asked)
                reference = f'{rail}-{row.number}' if voltages and row else label
                return CellName(f"{label} · {'≤ ' if varies else ''}{output:g}", output, fields[value].original if value in fields else output,
                                reference, f'This is {reference}.' if voltages else '')
            if not voltages:  # The pins select the voltage without a regulator level.
                output = max(_id_outputs(document, leakage), default=row.voltage) if leakage else row.voltage
                if abs(output - value) < 1 and not varies:
                    return CellName(str(value), value, value)
                return CellName(f"{value} → {'≤ ' if varies else ''}{output:g}", output, output,
                                note='The Linux driver takes the next voltage that the pins can select.', problem='' if not varies else (
                                    f'{value} mV selects the voltage of ID {leakage:#x}, which depends on the chip. ' + (
                                        f'For one voltage on all chips, change ID {leakage:#x} in the {rail} voltage lookup table.'
                                        if leakage in fields else 'Enter a lower voltage.')))
            reference = f'{rail}-{row.number}'
            # Another level can have had this voltage in the source BIOS.
            source = next((item for item in document.source_labels.get(rail, []) if asked <= item.voltage), row)
            now = list(dict.fromkeys(voltage for voltage, _ in voltages[row.number]))
            stock = list(dict.fromkeys(voltage for _, voltage in voltages.get(source.number, [])))
            output, problem = ('≤ ' if varies else '') + ' / '.join(f'{voltage:g}' for voltage in now), ''
            if value == row.voltage:
                text, note = f'{reference} · {output}', f'The BIOS stores {value} mV, which is the name of {reference}.'
            else:
                text, note = f'{value} → {reference} · {output}', (
                    f'The regulator has no level for {value} mV. The Linux driver takes the first level with at least this voltage.')
            if row.leakage_id or len(now) > 1:
                problem = (f'{value} mV selects {reference}, and the voltage of {reference} depends on the chip. '
                           f'For one voltage on all chips, change {reference} in the {rail} voltage lookup table.')
            return CellName(text, now[0] if len(now) == 1 else None, stock[0] if len(stock) == 1 else None, reference, note, problem)

        result = {}
        for value in [row.leakage_id or row.voltage for row in rows if row.leakage_id or not fields or not _row_id(document, row)] + [binding.value, binding.original]:
            if found := name(value):
                result[value] = found
        for value in fields:
            if found := name(value):
                result[value] = found
        index = next((i for i, record in enumerate(records) if record[rail].key == binding.key), None)
        found = document.record_voltages(index, rail, {binding.key: binding.value}) if index is not None else []
        if found and ([voltage.value for voltage in found] != [binding.value] or not found[0].fixed):
            def used(voltage: Voltage) -> CellName:
                value = voltage.value
                found = result.get(value) or name(value) or CellName(f'ID {value:#x}' if value >= 0xff00 else str(value))
                if voltage.fixed or not rows or any(asked >= 0xff00 for _, asked in voltage.asked):
                    return found
                outputs = _card_outputs(document, rail, voltage.asked)
                label = re.match(r'(.* (?:→|·) )?', found.text)[0]
                if None in outputs:
                    return found._replace(text=f"{label.replace(' · ', ' → ') or f'{value} → '}none", voltage=None)
                return found._replace(text=f"{label}{'≤ ' if len(outputs) > 1 else ''}{max(outputs):g}", voltage=max(outputs))

            normal = [voltage for voltage in found if not voltage.video] or found
            shown, stored = used(normal[0]), result.get(binding.value)
            if [voltage.value for voltage in normal] != [binding.value]:
                asked = f'ID {binding.value:#x}' if binding.value >= 0xff00 else binding.value
                shown = shown._replace(text=f"{asked} → {' / '.join(dict.fromkeys(used(voltage).text.split(' → ')[-1] for voltage in normal))}")
            notes = [f'The Linux driver uses the voltage of {voltage.source}.' for voltage in normal if voltage.source]
            if len(normal) > 1:
                shown = shown._replace(voltage=None, reference='')
                notes.append('The voltage depends on the state, because several states use this record.')
            for voltage in found[len(normal):]:
                output = re.split(' → | · ', used(voltage).text)[-1]
                shown = shown._replace(text=f'{shown.text} (video {output})')
                notes.append(f"During video playback, the driver uses the voltage of {voltage.source or 'this record'}.")
            result[binding.value] = shown._replace(problem=stored.problem if stored else '', note=' '.join(notes) or shown.note)
        for value, field in fields.items():
            # A number took the level of this ID. To choose the ID brings the level back, if the source BIOS has it.
            if index is not None and voltages and value != binding.value and all(row.leakage_id != value for row in rows) and any(
                    row.leakage_id == value for row in document.source_labels.get(rail, [])):
                result[value] = CellName(f'ID {value:#x}', original=field.original)
        if index is not None and not document.uses_voltage(index):
            result = {value: found._replace(note='The Linux driver does not use the voltage of this record.') for value, found in result.items()}
        return result
    return names


def _level_tables(document: EditorDocument) -> list[RecordTable]:
    """Make the tables with the voltages behind the references in PowerPlay states."""
    by_rail, outputs = {}, {}
    for level, binding in document.voltage_levels():
        by_rail.setdefault(level.rail, []).append((level.number, level.leakage, binding))
        outputs[binding.key] = level.voltages

    def output_names(binding: FieldBinding) -> dict[int, CellName]:
        names = _choice_names(binding)
        for value in {binding.value, binding.original} - names.keys() if binding.key in outputs else ():
            names[value] = CellName(f'{outputs[binding.key][value]:g}', *[outputs[binding.key][value]] * 2)
        if binding.key in vbe7.PATHS:
            value, number, rows = binding.value, 0xff01 + vbe7.PATHS.index(binding.key), document.voltage_labels().get('VDDC', [])
            if rows and document.id_controller is None and value > max(row.voltage for row in rows):
                note = f'The highest VDDC of this card is {max(row.voltage for row in rows)} mV. The Linux driver does not accept more.'
                names[value] = CellName(f'{value} → none', original=binding.original, note=note, problem=note)
            elif value == document.by_key[binding.key].value:
                if any(row.leakage_id == number for row in rows):
                    output = max(_id_outputs(document, number))
                else:
                    output = _id_voltage(document, number, value)[0]
                if output is not None and abs(output - value) >= 1:
                    names[value] = CellName(f'{value} → {output:g}', output, binding.original,
                                            note='The card has no step for exactly this voltage.')
        return names

    rows = document.voltage_labels() if by_rail else {}
    for value, binding in _leakage_voltages(document).items():
        # In a saved project, a number can have replaced the ID.
        number = next((row.number for row in [*rows.get('VDDC', []), *document.source_labels.get('VDDC', [])]
                       if rows and row.leakage_id == value), None)
        by_rail.setdefault('VDDC', []).append((number, value, binding))
    result = []
    for rail, items in by_rail.items():
        items.sort(key=lambda item: (item[0] is None, item[0]))  # Values without a level come last.
        columns = {}

        def output(binding: FieldBinding, numbers: dict = {item[2].key: item[0] for item in items if (item[1] or 0) > 255}) -> dict:
            for level, field in document.replaced_levels():
                if level.number == numbers.get(binding.key) and field.value in level.voltages:
                    voltage = level.voltages[field.value]
                    return {binding.value: CellName(f'{voltage:g}', voltage, binding.original, note=(
                        'A clock record replaced the ID, so this level no longer depends on the chip. Change the clock record.'))}
            return output_names(binding)

        for i, (number, leakage, _) in enumerate(items):
            title = f"{'REG2' if rail == 'Regulator 2' else rail}-{number}" if number is not None else f'ID {leakage:#x}'
            note = ('' if leakage is None else 'Other chips' if leakage == 255 else f'Leakage ID {leakage}' if leakage < 255
                    else 'Depends on the chip' if number is None else f'ID {leakage:#x}, depends on the chip')
            columns[i] = f'{title}\n{note}' if note else title
        traces = [TableRow('Regulator output', [RecordCell(None, binding, i) for i, (*_, binding) in enumerate(items)],
                           voltage=True, names=output)]
        if rail in rows:
            def name(binding: FieldBinding, rail: str = rail, numbers: tuple = tuple(item[0] for item in items)) -> dict[int, CellName]:
                rows = document.voltage_labels().get(rail, [])
                number, highest, found = numbers[binding.value], 0, []
                for row in rows:
                    if row.number == number:
                        found.append(f'{row.voltage} (never used)' if row.voltage <= highest else str(row.voltage))
                    highest = max(highest, row.voltage)
                return {binding.value: CellName(' / '.join(found) or '—', note=(
                    'PowerPlay states select a level by this name. The Linux driver takes the first level in the BIOS with at least the voltage of the state.'))}

            traces.append(TableRow('Name in the driver and PowerPlay', [
                RecordCell(None, FieldBinding('', dict(value=i, reason='Read-only here'), 'Name', '', '', False, i), i)
                for i in range(len(items))], voltage=True, names=name))
        title = 'Regulator 2 levels' if rail == 'Regulator 2' else f'{rail} voltage lookup'
        result.append(RecordTable(title, [], 'Reference', index_x=True, traces=traces, columns=columns, lookup=True, note=(
            'Editable. All PowerPlay states with the same reference share its voltage.')))
    return result


def _modern_curves(document: EditorDocument) -> list[RecordTable]:
    result = []
    bindings = {b.entry['path']: b for b in document.bindings}
    navi_clocks = {
        'navi10': ('Gfx', 'Socclk', 'Uclk', 'Dclk', 'Vclk', 'Dcefclk', 'Dispclk', 'Pixclk', 'Phyclk'),
        'navi22': ('Gfx', 'Socclk', 'Uclk', 'Fclk', 'Dclk', 'Vclk', 'Dclk', 'Vclk',
                   'Dcefclk', 'Dispclk', 'Pixclk', 'Phyclk', 'Dtbclk'),
        'navi48': ('Gfx', 'Socclk', 'Uclk', 'Fclk', 'Dclk', 'Vclk', 'Dispclk', 'DppClk',
                   'Dprefclk', 'Dcfclk', 'Dtbclk'),
    }
    for policy in document.data['powerplay']:
        family = policy.get('family')
        identity = f"{family} policy at 0x{policy['offset']:x}"
        suffix = f" (0x{policy['offset']:x})" if len(document.data['powerplay']) > 1 else ''

        def records(section: str) -> list[dict[str, FieldBinding]]:
            return [{name: bindings[entry['path']] for name, entry in row['fields'].items()}
                    for row in policy['sections'].get(section, {}).get('records', [])]

        def add_table(section: str, field: str, title: str, scale: float = 1,
                      voltage: bool = False, count: int | None = None,
                      context: Iterable[FieldBinding] = (), note: str = '',
                      x_label: str = 'Stored table entry index', references: Iterable[tuple[str, str, str]] = (),
                      extra: Iterable[TableRow] = (), columns: dict[int, str] | None = None) -> None:
            rows = records(section)
            visible_rows = rows if count is None else rows[:count]
            if not visible_rows or any(field not in row for row in visible_rows):
                return
            access = 'Editable' if any(row[field].editable for row in visible_rows) else 'Read-only'
            trace = TableRow('Stored/base voltage' if voltage else 'Stored frequency',
                              [RecordCell(None, row[field], i) for i, row in enumerate(visible_rows)],
                              scale, voltage)
            rows_below = [TableRow(name, [RecordCell(None, row[index], i) for i, row in enumerate(visible_rows)],
                                   voltage=True, names=partial(lookup_names, lookup))
                          for name, index, lookup in references if all(index in row for row in visible_rows)]
            result.append(RecordTable(
                title + suffix, [], x_label,
                index_x=True, traces=[trace, *rows_below, *extra], columns=columns, lookup=bool(columns),
                sources=[b for row in rows for b in row.values()] + list(context),
                note=f'{access} {identity}. {note} These are stored BIOS values, not measured operating curves.'))

        def lookup_names(lookup: str, _: FieldBinding) -> dict[int, CellName]:
            return {i: CellName(f"{rails[lookup]}-{i} · {row['usVdd'].value}", row['usVdd'].value, row['usVdd'].original,
                                f'{rails[lookup]}-{i}') for i, row in enumerate(records(lookup + '.entries'))}

        def add_voltages(title: str, columns: dict[int, str], rows: dict[str, list[FieldBinding | None]], scale: float) -> None:
            traces = [TableRow(name, [RecordCell(None, binding, i) for i, binding in enumerate(cells)], scale, True)
                      for name, cells in rows.items() if all(cells)]
            if traces:
                result.append(RecordTable(title + suffix, [], 'Limit', index_x=True, traces=traces, columns=columns,
                                          note=f'Editable {identity}. Stored voltage limits.'))

        if family == 'vega10':
            core = ('VDDC', 'ucVddInd', 'VddcLookupTable')
            memory = (('MVDD', 'ucVddMemInd', 'VddmemLookupTable'), ('VDDCI', 'ucVddciInd', 'VddciLookupTable'))
            rails = dict(VddcLookupTable='VDDC', VddmemLookupTable='MVDD', VddciLookupTable='VDDCI')
            for section, field, title in (
                ('GfxclkDependencyTable', 'ulClk', 'Core clock'),
                ('MclkDependencyTable', 'ulMemClk', 'Memory clock'),
                ('SocclkDependencyTable', 'ulClk', 'SoC clock'),
                ('DcefclkDependencyTable', 'ulClk', 'Display engine clock'),
                ('PixclkDependencyTable', 'ulClk', 'Pixel clock'),
                ('DispClkDependencyTable', 'ulClk', 'Display clock'),
                ('PhyClkDependencyTable', 'ulClk', 'PHY clock'),
            ):
                add_table(section + '.entries', field, title, scale=100,
                          references=(core, *memory) if section == 'MclkDependencyTable' else (core,),
                          note='Clock storage uses 10 kHz units. Each clock refers to an entry of the voltage lookup tables.')
                if section == 'SocclkDependencyTable':
                    for lookup, rail in rails.items():
                        add_table(lookup + '.entries', 'usVdd', f'{rail} voltage lookup', voltage=True, x_label='Reference',
                                  columns={i: f'{rail}-{i}' for i in range(len(records(lookup + '.entries')))},
                                  note='Base voltages in mV. All clocks with the same reference share its voltage.')
        elif family in navi_clocks and 'smc_pptable' in policy['decoded_sections']:
            prefix = 'smc_pptable.SkuTable' if family == 'navi48' else 'smc_pptable'
            descriptors = records(prefix + '.DpmDescriptor')
            for index, clock in enumerate(navi_clocks[family]):
                if index >= len(descriptors):
                    continue
                descriptor = descriptors[index]
                count = descriptor.get('NumDiscreteLevels')
                mode = descriptor.get('SnapToDiscrete')
                section = prefix + '.FreqTable' + clock
                capacity = len(records(section))
                if (count is None or mode is None or mode.value not in (0, 1)
                        or not 0 < count.value <= capacity
                        or (mode.value == 0 and count.value not in (1, 2))):
                    continue
                if mode.value == 1:
                    note = f'{count.value} declared discrete frequency entries in MHz.'
                    x_label = 'Discrete frequency entry index'
                elif count.value == 2:
                    note = 'Fine-grained frequency range: entries 0 and 1 are Fmin and Fmax in MHz, not discrete operating states.'
                    x_label = 'Range endpoint index (0 = min, 1 = max)'
                else:
                    note = 'One declared frequency entry in MHz for this fine-grained clock domain.'
                    x_label = 'Stored frequency entry index'
                domain = f'{clock} {0 if index in (4, 5) else 1}' if family == 'navi22' and clock in ('Dclk', 'Vclk') else clock
                voltages = []
                if clock == 'Uclk' and family != 'navi48':
                    for name in ('Vddci', 'Mvdd'):
                        rows = records(f'{prefix}.Mem{name}Voltage')[:count.value]
                        voltages.append(TableRow(name.upper(), [RecordCell(None, row['value'], i) for i, row in enumerate(rows)],
                                                 4, True))
                add_table(section, 'value', domain + ' frequency', count=count.value, extra=voltages,
                          context=descriptor.values(), x_label=x_label,
                          note=note + ' Unused array slots and the descriptor remain in Registers.')
                if clock == 'Uclk' and family != 'navi48':
                    table = records(prefix)[0]
                    add_voltages('Voltage limits', {0: 'Minimum', 1: 'Maximum'}, {
                        name: [table.get(f'{limit}Voltage{rail}') for limit in ('Min', 'Max')]
                        for name, rail in (('Core (GFX) voltage', 'Gfx'), ('SoC voltage', 'Soc'))}, 4)
                    if family == 'navi10':
                        low, high = records('overdrive_table.min'), records('overdrive_table.max')
                        add_voltages('Voltage curve limits for overclocking tools', {i: f'Curve point {i + 1}' for i in range(3)}, {
                            name: [rows[i]['value'] for i in (3, 5, 7)] if len(rows) > 7 else [None]
                            for name, rows in (('Lowest voltage', low), ('Highest voltage', high))}, 1)
    return result


def fan_curve_falls(document: EditorDocument) -> bool:
    """Whether edits make the temperature or duty of an early fan curve fall, or fall further, from one point to the next."""
    for name in ('temperature', 'duty'):
        points = [b for index in range(8) if (b := document.by_key.get(f'features.fan.{index}.{name}'))]
        if any(a.value - b.value > max(0, a.original - b.original) for a, b in zip(points, points[1:])):
            return True
    return False


def curves(document: EditorDocument) -> list[RecordTable]:
    if (document.data.get('bios', {}).get('display_only')
            and not document.by_key.keys() & {'powerplay.0.sclk', 'features.fan.0.duty', 'boot.voltage_pin'}):
        return []
    if document.data.get('format') in ('atombios-rabit-v1', 'atombios-mach64-v1', 'atombios-early-v1'):
        lookup = document.by_key
        axes = (('sclk', 'Core frequency'), ('mclk', 'Memory frequency'))
        records = []
        index = 0
        while f'powerplay.{index}.sclk' in lookup:
            prefix = f'powerplay.{index}.'
            if prefix + 'maximum_temperature' in lookup and not lookup[prefix + 'maximum_temperature'].value:
                break
            records.append([lookup[prefix + key] for key, _ in axes])
            index += 1
        if records:
            title, label = 'PowerPlay clock states', 'PowerPlay state index'
            note = ('Each point is a stored PowerPlay state. Drag a clock point to edit that state. '
                    'Voltage settings are in the same table if the BIOS has them.')
            sources = [binding for binding in document.bindings if binding.key.startswith('powerplay.')]
        else:
            # The mach64 GX has one clock for each memory type.
            axes += (('mclk_vram', 'Memory frequency with VRAM'), ('mclk_dram', 'Memory frequency with DRAM'))
            axes = [(key, name) for key, name in axes if 'boot.' + key in lookup]
            records = [[lookup['boot.' + key] for key, _ in axes]]
            title, label = 'Boot clocks', 'Boot clock'
            note = ('This BIOS has no active decoded PowerPlay states. Each point is a stored boot clock. '
                    'Clock edits automatically update the PLL initialization settings.')
            sources = [binding for binding in document.bindings if binding.key.startswith('boot.')]
        traces = [TableRow(name, [RecordCell(None, pair[axis], i)
                                          for i, pair in enumerate(records)], 100)
                  for axis, (_, name) in enumerate(axes)]
        boot = lookup.get('boot.voltage_index')
        for key, name, unit in (('voltage_index', 'Core voltage', 'mV'), ('low_voltage', 'Low core voltage', '')):
            settings = [lookup.get(f'powerplay.{i}.{key}') for i in range(len(records))]
            if index and all(settings) and (boot or not unit):
                traces.append(TableRow(name, [RecordCell(None, binding, i) for i, binding in enumerate(settings)], unit=unit,
                                       voltage=True, names=(lambda _: _choice_names(boot)) if unit else _choice_names))
        result = [RecordTable(title, [], label, index_x=True,
                              traces=traces, sources=sources, note=note)] if records[0] else []
        pin = lookup.get('boot.voltage_pin')
        if boot or pin:
            result.append(RecordTable(
                'Startup voltage', [], 'Setting', index_x=True, columns={0: 'At startup'},
                traces=[TableRow('Core voltage' if boot else pin.name, [RecordCell(None, boot or pin, 0)], voltage=True,
                                 unit='mV' if boot else '', names=_choice_names)],
                note='Editable. ' + (boot or pin).description))
        memory = [b for b in document.bindings if b.key.startswith('memory.voltage.')]
        if memory:
            vendors = list(dict.fromkeys(b.group for b in memory))
            result.append(RecordTable(
                'Memory voltage at startup', [], 'Memory vendor', index_x=True,
                columns={i: group.removeprefix('Memory voltage, ') for i, group in enumerate(vendors)},
                traces=[TableRow(name, [RecordCell(None, b, vendors.index(b.group)) for b in memory if b.name == name],
                                 voltage=True, names=_choice_names) for name in dict.fromkeys(b.name for b in memory)],
                note='Editable. A card uses only the voltages for its own memory.'))
        pixel_clocks = [binding for binding in document.bindings if binding.key.startswith('pll.source.')]
        if pixel_clocks:
            result.append(RecordTable(
                'Pixel clock sources', [], 'Source', index_x=True, sources=pixel_clocks,
                traces=[TableRow('Pixel clock', [RecordCell(None, binding, int(binding.key.rsplit('.', 1)[1]))
                                                 for binding in pixel_clocks], 100)],
                note='VGA modes select one of these clocks. Display Timings lists the modes.'))
        fan_points = [(lookup.get(f'features.fan.{index}.temperature'),
                       lookup.get(f'features.fan.{index}.duty')) for index in range(8)]
        if all(x is not None and y is not None for x, y in fan_points):
            result.append(RecordTable(
                'Fan temperature / PWM', fan_points, 'Temperature (°C)',
                fan=True, sources=[b for b in document.bindings if b.key.startswith('features.fan.')],
                note='Stored LM63 lookup points in degrees Celsius and percent. Duty edits round to the controller step.'
                     + ('' if fan_points[0][0].editable else ' The first temperature is fixed by firmware.')))
        return result
    if isinstance(document.data.get('powerplay'), list):
        return _modern_curves(document)
    result = []
    lookup = document.by_key
    def section_fields(section: str) -> list[FieldBinding]:
        return [b for b in document.bindings if b.key.startswith(f'pp/{section}/') and '/header/' not in b.key]
    def context(names: Collection[str]) -> list[FieldBinding]:
        return [b for b in document.bindings if b.key.startswith('pp/') and b.name in names]
    # PP7 indices name voltage lookup entries, not positions in another dependency table.
    caps = lookup.get('pp/header/0/PlatformCaps')
    objects = [b for b in document.bindings if b.key.startswith('voltage/objects/') and b.name == 'voltage_type']
    gfx_svid2 = any(b.value == 5 and lookup.get(b.key.rsplit('/', 1)[0] + '/voltage_mode') and lookup[b.key.rsplit('/', 1)[0] + '/voltage_mode'].value == 7 for b in objects)
    sclk_rail = ('vddgfx_lookup' if caps.value & 1 and gfx_svid2 else 'vddc_lookup') if caps and objects else None
    groups = {}
    for section, clock, reference_name, rail, label in [('sclk_dependency', 'Sclk', 'VddInd', sclk_rail, 'Core'), ('mclk_dependency', 'Mclk', 'VddcInd', 'vddc_lookup', 'Memory')]:
        sources = section_fields(section)
        frequencies = [b for b in sources if b.name == clock]
        if not frequencies or not rail:
            continue
        traces, grouped_sources = groups.setdefault(rail, ([], []))
        points = []
        for i, b in enumerate(frequencies):
            ref = lookup.get(b.key.rsplit('/', 1)[0] + '/' + reference_name)
            if ref:
                points.append(RecordCell(None, b, i, index_reference=ref))
        traces.append(TableRow(label + ' frequency', points, 100))
        if section == 'mclk_dependency':
            for voltage_name in ('Vddci', 'Mvdd'):
                voltage_points = [RecordCell(None, lookup[b.key.rsplit('/', 1)[0] + '/' + voltage_name], i, index_reference=lookup[b.key.rsplit('/', 1)[0] + '/' + reference_name]) for i, b in enumerate(frequencies) if b.key.rsplit('/', 1)[0] + '/' + voltage_name in lookup]
                if voltage_points:
                    traces.append(TableRow(voltage_name + ' stored voltage', voltage_points, voltage=True))
        grouped_sources.extend(sources)
    for rail, (traces, sources) in groups.items():
        voltages = [b for b in section_fields(rail) if b.name == 'Vdd']
        traces.insert(0, TableRow(rail.upper() + ' stored/base voltage', [RecordCell(None, b, int(b.key.split('/')[2])) for b in voltages], voltage=True))
        sources += section_fields(rail) + section_fields('states')
        sources += context({'MaxODEngineClock', 'MaxODMemoryClock'})
        sources += [b for b in document.bindings if b.key.startswith('voltage/objects/') and b.name in ('voltage_type', 'voltage_mode')]
        if caps:
            sources.append(caps)
        # The chips with their core clocks on this rail, such as the RX 480, have AVFS. The R9 285 and R9 380X do not use it.
        avfs = rail == sclk_rail == 'vddc_lookup' and any(b.original >= 0xff00 for b in voltages)
        result.append(RecordTable(rail.replace('_', ' ').title() + ' dependencies', [], rail.replace('_', ' ').upper() + ' index', index_x=True, traces=traces, sources=sources, note='Clock points use explicit voltage lookup indices. Multiple consumers of one index remain separate editable points. SCLK rail follows PlatformCaps VDDGFX control and the decoded VDDGFX SVID2 object. These are stored/base voltages; offsets and state references are in Registers.',
                                  warning=AVFS_WARNING if avfs else ''))
    if sclk_rail and sclk_rail in groups:
        core = next((trace for trace in groups[sclk_rail][0] if trace.label == 'Core frequency'), None)
        if core:
            points = [RecordCell(None, point.y, point.index, lookup_section=sclk_rail,
                                x_reference=point.index_reference) for point in core.points]
            result.append(RecordTable(
                'Core voltage / frequency (experimental)', [],
                sclk_rail.split('_')[0].upper() + ' stored/base voltage (mV)',
                traces=[TableRow('Core frequency', points, 100)],
                sources=section_fields('sclk_dependency'), voltage_x=True,
                note='Shared lookup edits affect all consumers. Voltage offsets and lookup references are preserved.'))
    aligned_dependencies = {}
    for section, clock, label in [('sclk_dependency' , 'Sclk', 'Core'), ('mclk_dependency', 'Mclk', 'Memory'),
                                   ('vddc_sclk_dependency', 'Clock', 'Core'), ('vddc_mclk_dependency', 'Clock', 'Memory'), ('vddci_mclk_dependency', 'Clock', 'Memory'), ('mvdd_mclk_dependency', 'Clock', 'Memory')]:
        if section == 'mclk_dependency' or (section == 'sclk_dependency' and sclk_rail):
            continue
        sources = section_fields(section)
        clocks = [b for b in sources if b.name == clock]
        if not clocks:
            continue
        traces = [TableRow(label + ' frequency', [RecordCell(None, b, i) for i, b in enumerate(clocks)], 100)]
        volts = []
        for i, binding in enumerate(clocks):
            prefix = binding.key.rsplit('/', 1)[0]
            voltage = lookup.get(prefix + '/Voltage')
            reference = lookup.get(prefix + '/VddcInd')
            if voltage or reference:
                volts.append(RecordCell(None, voltage, i, reference, 'vddc_lookup'))
        if volts:
            rail = section.split('_')[0].upper()
            traces.insert(0, TableRow(f'{label} {rail} stored voltage', volts, voltage=True, free=True,
                                      names=_state_voltages(document, rail)))
        note = 'Each point uses its own dependency record. Separate SCLK and MCLK tables have independent indices.'
        if section == 'sclk_dependency':
            note += ' VddInd selects VDDC or VDDGFX at runtime; no physical voltage is inferred. Both candidate lookup tables are listed below.'
            sources += section_fields('vddc_lookup') + section_fields('vddgfx_lookup')
        note += ' Voltage values ≥ 0xff00 are virtual IDs, displayed without a percentage.'
        names = {'MaxODEngineClock', 'MaxEngineClock', 'EngineClockIndexHigh', 'EngineClockIndexLow'} if label == 'Core' else {'MaxODMemoryClock', 'MaxMemoryClock', 'MemoryClockIndexHigh', 'MemoryClockIndexLow'}
        sources += context(names)
        series = RecordTable(section.replace('_', ' ').title(), [], 'Dependency record index', index_x=True, traces=traces, sources=sources, note=note)
        alignment = None
        if clock == 'Clock' and len(volts) == len(clocks) and all(p.y and not p.reference for p in volts):
            alignment = (section.split('_')[0], tuple(p.y.value for p in volts))
        if alignment is not None and alignment in aligned_dependencies:
            combined = aligned_dependencies[alignment]
            combined.traces.extend(traces)
            combined.sources.extend(sources)
            combined.title = alignment[0].upper() + ' core / memory dependencies'
            combined.x_label = 'Independent dependency table row index'
            combined.note = ('These independent tables had identical ordered voltage values when this table was created. '
                             'Rows are overlaid for comparison; editing a point changes only its own field. '
                             'The overlay stays in place after edits, even if the values diverge. '
                             'Voltage values ≥ 0xff00 are virtual IDs, displayed without a percentage.')
        else:
            result.append(series)
            if alignment is not None:
                aligned_dependencies[alignment] = series
    clocks = section_fields('clocks')
    engines = [b for b in clocks if b.name == 'EngineClock']
    if engines:
        indexed_clocks = document.data['powerplay']['table']['format_revision'] in (3, 4, 5, 6)
        traces = []
        fields = [('MemoryClock', 'Memory frequency', 100, False), ('VDDC', 'VDDC', 1, True), ('VDDCI', 'VDDCI', 1, True)]
        if indexed_clocks:
            fields.insert(0, ('EngineClock', 'Core frequency', 100, False))
        for name, label, scale, voltage in fields:
            points = [RecordCell(None if indexed_clocks else b, lookup[b.key.rsplit('/', 1)[0] + '/' + name], i) for i, b in enumerate(engines) if b.key.rsplit('/', 1)[0] + '/' + name in lookup]
            if points:
                traces.append(TableRow(label, points, scale, voltage, free=True,
                                       names=_state_voltages(document, label) if voltage else None))
        if traces:
            sources = clocks + section_fields('states') + section_fields('nonclock')
            sources += context({'MaxEngineClock', 'MaxMemoryClock'})
            voltage_note = '' if any(t.voltage for t in traces) else ' This clock-record layout stores no voltages; see the separate dependency tables.'
            result.insert(0, RecordTable('Core / memory clock records', [], 'Clock record index' if indexed_clocks else 'Core frequency (MHz)', 100, index_x=indexed_clocks, traces=traces, sources=sources, clock_records=indexed_clocks, note='Edit the stored record directly. Required dependency adjustments appear in yellow. Core, memory and available voltages share the same clock record. State indices reference these records; policy maxima are context, not additional operating points. Virtual voltage IDs appear in hexadecimal.' + voltage_note))
    result[bool(engines):bool(engines)] = _level_tables(document)
    points = [(lookup.get(f'pp/fan/0/T{suffix}'), lookup.get(f'pp/fan/0/PWM{suffix}')) for suffix in ('Min', 'Med', 'High')]
    if all(x and y for x, y in points):
        result.append(RecordTable('Fan temperature / PWM', points, 'Temperature (°C)', 100, 100, fan=True, sources=section_fields('fan'), note='Temperature and fan duty use degrees Celsius and percent.'))
    return result
