from __future__ import annotations

import datetime as dt
from .binary import Image, BiosError, normalize_save
from .engine import schema_for
from .table_edit import replace_table


def replace(data: bytes, kind: str, index: int, payload: bytes | None,
            timestamp: dt.datetime | None = None) -> bytes:
    schema = schema_for(data)
    if not all(key in schema for key in ('save_size', 'firmware_revision', 'used_length')):
        raise BiosError('Native normalization metadata is unavailable for this ROM layout; table replacement is unsupported')
    if schema.get('native_layout_repair'):
        from .native_repair import repair_commands
        data, schema['used_length'] = repair_commands(data)
    image = Image(data)
    loaded = data[:data[2] * 512].ljust(max(len(data), 0x19000), b'\0')
    edited, used = replace_table(loaded, kind, index, payload, schema['used_length'])
    return normalize_save(edited, timestamp or dt.datetime.now(), output_size=schema['save_size'],
                          firmware_revision=schema['firmware_revision'], used_length=used)
