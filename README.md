# Radeation - Splitting the ATOMBIOS!

Radeation reads and edits ATOMBIOS firmware through a Python CLI and Qt (GUI) editor. It can read and write all bioses from the Radeon 7200 (Released in 2000) to the RX 590 (Released 2018). BIOS files for cards made after this (including the 9070 XT) are read-only.

This is effectively a collection of the functionality of the following tools:

- [Radedit](https://sourceforge.net/projects/radedit/)
- [RaBiT 2.2.1](https://www.techpowerup.com/download/rabit-bios-editor/)
- [Radeon Bios Editor (RBE)](https://www.techpowerup.com/download/techpowerup-radeon-bios-editor/)
- [VBE7](https://www.techpowerup.com/forums/threads/vbe7-vbios-editor-for-radeon-hd-7000-series-cards.189089/)
- [Tonga Bios Reader](https://github.com/Hedzin/TongaBiosReader)
- [Hawaii Bios Reader](https://github.com/OneB1t/HawaiiBiosReader)
- [Red Bios Editor](https://www.igorslab.de/en/download-area-new-version-of-morepowertool-mpt-and-final-release-of-redbioseditor-rbe/)
- [More Power Tool](https://www.igorslab.de/en/download-area-new-version-of-morepowertool-mpt-and-final-release-of-redbioseditor-rbe/)
- [More Clock Tool](https://www.igorslab.de/en/download-area-new-version-of-morepowertool-mpt-and-final-release-of-redbioseditor-rbe/)
- [YAABE](https://github.com/netblock/yaabe)

Plus some more added on, including the ability to edit more constants, and partial ATOMBIOS / COMBIOS decompilers.

## Run

Requires Bash and Python 3 with `venv` support. From the repository root:

```sh
./radeation                       # Open the desktop editor
./radeation path/to/bios.rom      # Open a BIOS directly
./radeation-cli --help            # List CLI commands
```

The launchers create `.venv` and install dependencies automatically. The first run needs internet access.

A C compiler (`cc`, from the `gcc` or `clang` package) is optional. Without one, saving and
opening JSON projects takes 10 to 50 seconds for most ROMs and minutes for 2 MB ones. Working
with ROM files directly is not affected.

## Edit a BIOS

1. Open a ROM or a Radeation JSON project in the desktop editor.
2. Edit clock and fan values directly in the Overclocking tables. Unsupported fields stay read-only.
3. Use **Undo**, **Redo**, and **Review changes** to check your edits.
4. Export the result as a new BIOS file or JSON document.

See the [editor guide](docs/qt-editor.md) for controls and supported edits.

JSON projects store the original ROM compressed with a context-mixing codec and encoded as printable
ASCII Base92, its SHA-256 digest, and a `diffs` object mapping changed field keys
to replacement values. The editor includes automatic edits. Import replays the
listed values together and regenerates derived bytes. Keep the firmware string
and digest intact. Older full-document saves are incompatible.

To edit from the CLI, use the field list as a reference only.

```sh
./radeation-cli inspect path/to/bios.rom
./radeation-cli export path/to/bios.rom edited.json
./radeation-cli export path/to/bios.rom fields.json --fields
# Copy only the keys you want to change from fields.json into edited.json's
# "diffs" object and set their new values.
./radeation-cli import edited.json edited.rom
./radeation-cli inspect edited.rom
```

Keep the original ROM. The default save mode preserves bytes outside edited fields and required related changes. Existing output files require `--force`; output must differ from input. Modern BIOSes are read-only and can be imported unchanged, except for [selected Navi 10 fields](docs/read-only-fields.md#navi-10-write-support).

## Tests

```sh
.venv/bin/python -m tests              # All tests, one process per core
.venv/bin/python -m tests test_rabit   # Only these modules, classes or methods
```

Failures are printed in full. Most tests need the BIOS files in `bios/`, which are not part of the repository.

## Subsystems

- **Desktop editor** — Qt tables, curves, undo/redo, and change review.
- **CLI** — BIOS inspection, JSON export, and import.
- **Firmware readers and writers** — COMBIOS, ATOMBIOS, PowerPlay, memory timings, and display tables.
- **Decompilers** — ATOMBIOS commands and legacy COMBIOS routines.
- **Verification tools** — format checks, round-trip tests, and comparisons with other BIOS tools.

See [early ATI BIOS support](docs/rabit.md) for more detail on older cards.


### Project compression

The codec and JSON conversion live in `radeation_cli/project/`. `context.py`
predicts each bit by mixing several context models, following the methods in
[Data Compression Explained](https://mattmahoney.net/dc/dce.html). The same
algorithm in `context.c` does the work: `native.py` compiles it on first use, in
about 0.2 seconds, and keeps the library in `~/.cache/radeation` (or
`$XDG_CACHE_HOME/radeation`). Without a C compiler, the Python version runs
instead, about 200 times slower. Both write identical streams. The model's table
size is part of the format: 15 MB of memory for a 128 KB image, 235 MB for 2 MB.
The editor reuses the original payload on later saves.
