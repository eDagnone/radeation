# Radeation - Splitting the ATOMBIOS!

An overkill VBIOS editor, covering the vast majority of ATI/AMD cards from the EGA Wonder in 1987 to the 9070XT in 2025. On the best-suplorted cards (Radeon 7200 from 2000 to the RX 590 from 2018), you can generally edit clocks, memory timings, voltages, VESA modes, TV outputs, and sometimes more (ex. macOS support). Editable fields depend on the ROM.

This collects and extends the functionality of the following tools:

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

Other fields here made available through the reasonably thorough ATOMBIOS / COMBIOS decompilers implemented here.

## Run

Requires Bash and Python 3.10 or later with `venv` support. From the repository root:

```sh
./radeation                       # Open the desktop editor
./radeation path/to/bios.rom      # Open a BIOS directly
./radeation-cli --help            # List CLI commands
```

Both launchers create `.venv` if needed. They install the [Unicorn](https://www.unicorn-engine.org/) processor emulator on first use, and the desktop launcher also PySide6 Essentials. This needs internet access for the download.

On Windows, run the desktop editor from PowerShell with `./radeation.ps1`, which takes the same optional BIOS path. If PowerShell reports that running scripts is disabled, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.

## Edit a BIOS

1. Open a ROM or a Radeation JSON project in the desktop editor.
2. Edit clock and fan values directly in the **Overclocking** tables. Check the [automatic adjustments](docs/qt-editor.md#automatic-edit-adjustments) to clock and power limits and spread spectrum. **Tweaks** switches them on or off. [Voltage controls](docs/voltages.md) depend on the card. **Memory Channels** [turns off part of the VRAM](docs/memory-channels.md) on some HD 5000 to RX 500 cards. **Experimental** removes all or part of the [shader limits](docs/shader-limits.md) on some HD 5000 to RX 500 cards, and turns on [pixel pipes](docs/pixel-pipes.md) of some X800 to X1900 cards.
3. Use **Undo**, **Redo**, and **Review changes** to check your edits. [**Test in emulator**](docs/qt-editor.md#test-in-emulator) compares startup and the display modes with the original BIOS.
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

Failures are printed in full. Many tests need the BIOS files in `bios/`, which are not part of the repository. `test_mach64_emulation`, `test_early_emulation` and parts of `test_combios_modes` and `test_atombios_modes` also need Unicorn, which the launchers install, and are skipped without it.

## Subsystems

- **Desktop editor** — Qt tables, undo/redo, and change review.
- **CLI** — BIOS inspection, JSON export, and import.
- **Firmware readers and writers** — COMBIOS, ATOMBIOS, PowerPlay, memory timings, and display tables.
- **Decompilers** — ATOMBIOS commands and legacy COMBIOS routines.
- **COMBIOS compiler** — [change the code, scripts and tables](docs/combios.md#edit-the-source-and-compile-it) of a Radeon 7200 to X600 BIOS, or [add display modes](docs/combios.md#add-display-modes) such as 1920x1080 and test them in an emulator.
- **ATOMBIOS compiler** — [the same](docs/atombios.md) for the X700, X800 and later cards, with command tables as source code.
- **Verification tools** — format checks, round-trip tests, and comparisons with other BIOS tools.

See [early ATI BIOS support](docs/rabit.md), [Rage support](docs/rage.md), [support for cards before the Rage](docs/early.md), [COMBIOS analysis](docs/combios.md), [ATOMBIOS source code](docs/atombios.md), [VBE7 compatibility](docs/vbe7.md), [PowerPlay](docs/powerplay.md), [Mac compatibility](docs/mac.md), [memory channels](docs/memory-channels.md), [shader limits](docs/shader-limits.md) and [memory timing conversions](docs/memory-timing-conversions.md).
