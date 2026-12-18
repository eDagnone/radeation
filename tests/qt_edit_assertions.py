from radeation_cli.binary import Image


def automatic_edit_offsets(document, original):
    table = Image(original).table('data', 15)
    offsets = set()
    for binding in document.bindings:
        if binding.editable and binding.automatically_changed:
            entry = binding.entry
            offset = entry['offset'] + (table['offset'] if binding.key.startswith('pp/') else 0)
            size = entry.get('size') or (entry['bits'] + 7) // 8
            offsets.update(range(offset, offset + size))
    return offsets
