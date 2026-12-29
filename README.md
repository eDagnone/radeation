# Radeation - Splitting the ATOMBIOS!

Radeation reads and edits ATI and AMD video BIOS files with a Python CLI and a Qt desktop editor. It covers cards from the Radeon 7200 (released in 2000) to the RX 590 (released in 2018). It also edits clocks, memory timings and CRT modes of [PCI and AGP Rage cards and laptop chips, from the 3D Rage to the Rage 128 and Rage Mobility](docs/rage.md), and of [older cards, from the EGA Wonder 800+ to the Mach64](docs/early.md). Editable fields depend on the ROM. Newer BIOSes, up to the RX 9070 XT, are read-only except for [Navi 10 (RX 5700 series) memory timings and selected power, clock and fan limits](docs/read-only-fields.md#navi-10-write-support).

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
- Zeus and the netkas.org scripts, which [make PC cards work in Macs](docs/mac.md)

Plus some more added on, including the ability to edit more constants, and partial ATOMBIOS / COMBIOS decompilers.

Keep the original ROM. Radeation cannot regenerate AMD signatures and does not flash hardware.

## Run

Requires Bash and Python 3.10 or later with `venv` support. From the repository root:

```sh
./radeation                       # Open the desktop editor
./radeation path/to/bios.rom      # Open a BIOS directly
./radeation-cli --help            # List CLI commands
```

Both launchers create `.venv` if needed. The desktop launcher installs PySide6 Essentials on first use and needs internet access for the download.

On Windows, run the desktop editor from PowerShell with `./radeation.ps1`, which takes the same optional BIOS path. If PowerShell reports that running scripts is disabled, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.

## Edit a BIOS

1. Open a ROM or a Radeation JSON project in the desktop editor.
2. Edit clock and fan values directly in the **Overclocking** tables. Check the [automatic adjustments](docs/qt-editor.md#automatic-edit-adjustments) to clock and power limits and spread spectrum. **Tweaks** switches them on or off. **Memory Channels** [turns off part of the VRAM](docs/memory-channels.md) on some HD 5000 to RX 500 cards. **Shader Limits** is an [experimental option](docs/shader-limits.md) for the R9 285 and R9 290X.
3. Use **Undo**, **Redo**, and **Review changes** to check your edits.
4. Export the result as a new BIOS file or JSON project.

See the [editor guide](docs/qt-editor.md) for controls and supported edits.

JSON projects contain only three keys. `original` holds the LZMA-compressed ROM encoded in Base92. `sha256` is the digest of the uncompressed ROM. `diffs` maps changed field keys to new values, including automatic edits made by the editor. Import applies these changes together and regenerates derived bytes. JSON files in older formats are incompatible.

Edit only `diffs`. Use `export --fields` to list editable keys and values for reference.

```sh
./radeation-cli inspect path/to/bios.rom
./radeation-cli export path/to/bios.rom edited.json
./radeation-cli export path/to/bios.rom fields.json --fields
# Copy only the keys you want to change from fields.json into edited.json's
# "diffs" object and set their new values.
./radeation-cli import edited.json edited.rom
./radeation-cli inspect edited.rom
```

The default `lossless` mode preserves bytes outside edited fields and required related changes, such as the checksum. CLI output must differ from input. Replacing an existing output requires `--force`.

## Tests

```sh
.venv/bin/python -m tests              # All tests in parallel
.venv/bin/python -m tests test_rabit   # Run one module, class or method
```

Failures are printed in full. Many tests need the BIOS files in `bios/`, which are not part of the repository. `test_mach64_emulation` and `test_early_emulation` also need `pip install unicorn` and are skipped without it.

## Subsystems

- **Desktop editor** — Qt tables, undo/redo, and change review.
- **CLI** — BIOS inspection, JSON export, and import.
- **Firmware readers and writers** — COMBIOS, ATOMBIOS, PowerPlay, memory timings, and display tables.
- **Decompilers** — ATOMBIOS commands and legacy COMBIOS routines.
- **Verification tools** — format checks, round-trip tests, and comparisons with other BIOS tools.

See [early ATI BIOS support](docs/rabit.md), [Rage support](docs/rage.md), [support for cards before the Rage](docs/early.md), [COMBIOS analysis](docs/combios.md), [VBE7 compatibility](docs/vbe7.md), [PowerPlay](docs/powerplay.md), [Mac compatibility](docs/mac.md), [memory channels](docs/memory-channels.md), [shader limits](docs/shader-limits.md) and [memory timing conversions](docs/memory-timing-conversions.md).
