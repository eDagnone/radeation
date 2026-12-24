"""Self-contained firmware projects and editable field diffs."""
import hashlib
import json
from functools import cached_property

from . import firmware_codec


class FirmwareSource:
    """Keep the original payload across edits and repeated saves."""

    def __init__(self, raw: bytes):
        self.raw = raw

    @cached_property
    def payload(self) -> str:
        return firmware_codec.pack(self.raw)

    @classmethod
    def read(cls, project: dict):
        if not isinstance(project, dict) or set(project) != {'original', 'sha256', 'diffs'}:
            raise ValueError('Expected a Radeation firmware project')
        if not isinstance(project['diffs'], dict):
            raise ValueError('Expected a field map in diffs')
        raw = firmware_codec.unpack(project['original'])
        if hashlib.sha256(raw).hexdigest() != project['sha256']:
            raise ValueError('Invalid firmware checksum')
        source = cls(raw)
        source.payload = project['original']
        return source, project['diffs']

    def serialize(self, diffs: dict) -> bytes:
        project = dict(original=self.payload, sha256=hashlib.sha256(self.raw).hexdigest(), diffs=diffs)
        return (json.dumps(project, indent=2) + '\n').encode('ascii')


def changes(bindings, originals):
    diffs = {}
    for binding in bindings:
        if binding.editable:
            before = originals[binding.key]
            value = binding.entry['value']
            if value != before or type(value) is not type(before):
                diffs[binding.key] = value
    return diffs
