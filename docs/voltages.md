# Voltage controls

What you can change depends on how the card makes its voltages. The controls of the X1600 to X1950, the regulator levels and the signed cards have not been checked on real cards. Change a voltage in small steps and measure it.

In the Qt editor, all of them are under **Overclocking**. Several PowerPlay states can share one voltage, so a state shows the name of a level and its voltage, such as `VDDC-3 · 1262.5`. Each name has its own color, which is the same in all tables. Choose another level in the state, or change the voltage of the level for all states in the **voltage lookup** table below. The same fields are under **Registers**.

`ID 0xff01` and similar values stand for a voltage that the driver sets for each chip. Type a number in mV over one to use the same voltage on all chips. Choose the ID from the list, or clear the cell, to go back to it. This follows the source of the Linux driver. The Windows driver and real cards were not checked.

| Cards | Result of a number instead of an ID |
| --- | --- |
| R9 285, R9 380X | The number is the core voltage. |
| R7 260X, R9 290X | The number is the core voltage. The memory, video and audio tables use the same IDs, so they follow the core voltage. |
| HD 7970 | Pins select the voltage. The driver takes the next one in the list that is not lower than the number, such as `1100 → 1125`. |
| HD 5870, HD 6970, HD 7770, HD 7870, R9 280X | The editor sets a [regulator level](#exact-voltages) to the number. If none is free, `1100 → VDDC-2 · 1150` means that the BIOS stores 1100 mV and the card gets the 1150 mV of VDDC-2. |
| RX 480, RX 580 | **Not certain.** These chips can adjust their own voltage (AVFS). The driver turns this off for a table that it loads from a file, but not for the table in the BIOS. |

The editor does not accept a number that the driver would not use as a fixed voltage:

- It selects a level that depends on the chip, and no level is free for an [exact voltage](#exact-voltages).
- It is above all voltages of the card, and no level is free.
- On the HD 6000 and later, the [driver would use another voltage](#voltages-that-the-driver-changes). This also applies to VDDCI.
- It is not between 500 and 2000 mV, or is an ID that the BIOS does not use.

A state can also ask for another voltage than the driver uses, in the source BIOS or after a change under **Registers**. `850 → VDDC-0 · 1000` shows both.

Some cells with an ID are read-only, because a change there alone has no effect. In the dependency tables, the ID follows the clock records or the core voltage, and a changed one is yellow. The driver does not use the voltage of a record that is only for startup or video encoding (VCE).

| Cards | Control |
| --- | --- |
| Desktop cards up to the X850, X1300, X1650, X1950 GT and Pro | [None](#cards-without-controls) |
| Mobility Radeon | [Voltage pin](combios.md#voltage-and-power-tables) of each PowerPlay state |
| X1600 | [Possible voltage pin](#x1600) |
| X1800, X1900, X1950 XT and XTX | [Core and memory voltages](rabit.md#x1800-and-x1900-voltages) |
| HD 2000 and HD 3000 | Core voltage of each PowerPlay state, if the BIOS has a voltage table. See [cards without controls](#cards-without-controls) |
| HD 4000 to R9 280X | Core voltage of each PowerPlay state, and on many cards the [regulator levels](#regulator-levels) |
| HD 7000 and R9 200 | Also the [VBE7 voltages](vbe7.md) |
| R9 290X to RX 590 | Voltage tables in PowerPlay |
| Vega 64, RX 5700 series, RX 6700 XT | [Voltage tables and limits](#signed-cards) |
| RX 7000 and RX 9000 | None. Their tables are read-only |

## Voltages that the driver changes

On the HD 6000 to R9 280X, the Linux driver compares the clock records of a state before it uses them. The editor follows these rules for VDDC and VDDCI, and the tooltip of a cell says which one applies:

- **HD 6000:** a level gets at least the voltage of the lower levels of the same state.
- **HD 7000 to R9 280X:** a level gets at most the VDDC of the higher levels, and at least the VDDCI of the lower ones. During video playback, all levels use the voltages of the highest one.
- A level gets at least the voltage that the dependency tables have for its clocks, but the fastest state limits this: if a table asks for more than both, the level gets the voltage of the fastest state. On the HD 6000, clocks above a table need the voltage of the fastest state.
- An ID in a dependency table counts as more than any voltage, so the level gets the voltage of the fastest state. The driver replaces these IDs before it reads the tables, which has no effect. Only the HD 6900 replaces them correctly.
- VDDC and VDDCI can be at most 200 mV apart. The driver raises the lower one.

An ID can give each chip another voltage. `≤ 1200` is the highest one in the BIOS, also for a number that the driver replaces with an ID on some chips. The voltages come from the bytes of the BIOS, so `1153 → 1150` means that the regulator has no step for 1153 mV.

Two states can share a record. `VDDC-3 · 950 (video ≤ 1200)` means 950 mV in normal states, and up to 1200 mV during video playback.

This is for normal use with one display. The driver uses more for several displays, a fast display clock or video encoding. It also changes some uncommon combinations of core and memory clocks, which the editor does not follow.

## Regulator levels

On these cards two pins select one of four voltages that the regulator chip holds. The BIOS writes the four voltages to the chip when the card starts. The PowerPlay states can only choose between them, so a voltage that is not one of the four needs a change to a level.

The fields are `voltage/regulator_levels/<rail>_level_<n>` up to the HD 6970, and `voltage/levels/<rail>_<n>` after it. They offer 800 to 1400 mV. The voltages come from the code in the BIOS and the formula of the chip. In the test set they are within 20 mV of the voltages that the same BIOS lists for the pins, except for three levels on two cards. 13 BIOSes of the test set have these fields. The HD 7770 with regulator 13 and the R7 240 are from other sources:

| Cards | Regulator ID and I2C address |
| --- | --- |
| HD 4850, HD 4870, HD 4890, and the two Asus HD 5870 | 3 at 0xe0 or 0xe2 |
| HD 5770, HD 6770 | 3 at 0x80 |
| XFX HD 5870 | 3 at 0xa2 |
| HD 6970 | Core: 7 at 0xe0 (ATI) or 8 at 0x60 (PowerColor). VDDCI: 5 at 0xa6 |
| HD 7770 | 10 at 0x8e, or 13 at 0x80 on some |
| HD 7870, R9 280X | 8 at 0x60 |
| R7 240 | 12 at 0xa2 |

Other BIOSes of the same cards can have another regulator. The fields only appear for the ones in this table.

- The PowerPlay states store the name of a level, such as 1263 mV, and the driver looks for the pins with that name. It still shows this name after a change. The lookup table lists the names.
- The Linux driver takes the first level in the BIOS with at least the stored voltage. It does not accept a voltage above all levels, which the editor shows as `→ none`. At startup, the BIOS of the HD 4870 and HD 4890 rounds down instead.
- On the ATI HD 6970, VDDCI-2 and VDDCI-3 have the same name, 1150. VDDCI-3 comes first, so VDDCI-2 is never used.
- On the HD 7000 and R9 200 series, the lookup table also has `ID 0xff01` and `ID 0xff02`. They are only there while a clock record uses them, and a changed voltage of an ID blocks the removal of its last use.
- Some levels have one value for chips with a certain leakage ID and one for all others. If you do not know the ID, change both.
- On the HD 7000 and R9 200 series, levels that depend on the leakage of the chip are not here. Use [`voltage/vddc_mv`](vbe7.md) for them.
- The HD 4890 BIOS does not say what its second regulator supplies. Its fields are `regulator_2_level_<n>`.
- The levels are also in the raw fields of the voltage table, such as `i2c_reg_data`. Change only one of the two. The other one follows.

In the emulator, a change to a level only changed the value that the BIOS sent to the chip for that level.

### Exact voltages

Type any voltage from 800 to 1400 mV into the VDDC of a clock record. If the regulator has no level for it, the editor sets one:

1. It takes the level that only this record uses, or one that nothing uses. It never takes a level that you changed in the lookup table.
2. It writes the code of the nearest voltage that the chip can give. `1137` becomes 1137.5 mV on the HD 7870.
3. It gives the level the same name, so the driver knows the real voltage. The rows with the names stay in rising order.

The editor does not change the voltage of another clock record to make room. The driver itself can still [raise or lower other levels](#voltages-that-the-driver-changes) of the same state, and gives some records the voltage of the fastest state. The table shows both. If the highest voltage falls, higher numbers in the dependency tables follow. The editor does not change one that you entered yourself, and sets no exact voltage that would leave it without a level. In a saved project, it cannot tell such a number from its own change if it equals the highest voltage, so clearing the clock record can then restore the source value.

Undo takes all of it back at once. To return to the source voltage or ID, clear the cell. This also restores the level. After you open a saved project of an HD 4850 to HD 4890, the editor cannot tell which levels you changed yourself, so it changes none of them. Use the lookup table.

The chip has only four levels, so a card can have at most four core voltages. The level for the startup voltage never changes. The cell shows `1000 → VDDC-0 · 1100` if no level is free, and its tooltip has the reason. Clock records with the same voltage can share a level. If several records have an ID, replace all of them, then enter the number again in those that still show `→`.

| Cards | Steps | Limits |
| --- | --- | --- |
| HD 4850, HD 4870, HD 4890 | 12.5 mV | Their levels have fixed names. The voltage must be between those of the next levels, and the driver shows the old name |
| HD 5770, HD 6770, Asus HD 5870, HD 7770 with regulator 13 | 12.5 mV | |
| XFX HD 5870, other HD 7770, R7 240 | 5 mV | |
| HD 6970 | 10 mV (ATI), 6.25 mV (PowerColor) | |
| HD 7870, R9 280X | 6.25 mV | |

The R7 260X, R9 285, R9 290X and R9 380X do not need this. Their GPU sends the voltage itself to the regulator, in steps of 6.25 mV. HD 7970 BIOSes without regulator levels can only use the voltages that the pins select.

The real voltage at the GPU is lower under load, because the board and the regulator let it drop.

The editor finds the chip by its regulator ID and I2C address in the BIOS, not by the card. Another chip could have the same two numbers. The editor therefore only sets exact voltages if at least two levels are within 5 mV of the voltages that the source BIOS lists for them. All BIOSes with these fields pass, and none of the 13 in the test set passes with the formula of another chip. If you changed levels in the source BIOS before, it may not pass.

Sources: the formula of the HD 7870, R9 280X and PowerColor HD 6970 regulator is in the [CHL8225/CHL8228 datasheet](https://pf.unikeyic.com/datasheet/bd/82/1574/bd/5b138b2b050d4e76d274175913afec92.pdf). The formulas of the other chips come from the voltages that the BIOSes list. The register numbers of the chips match the [hardware database of MSI Afterburner](https://pdfcoffee.com/hardware-database-format-reference-pdf-free.html). In the emulator, the edited BIOSes sent the new codes to the chip and no other register changed, except one that only holds data of the BIOS. No real card was tested.

## X1600

`boot.voltage_pin` is the level of GPIO 15 when the card starts. The BIOS of each X1600 in the test set sets it high, and no X1300 BIOS sets it. Mobility Radeon BIOSes use the same pin for the core voltage, where high is the lower voltage. **Low** may therefore raise the voltage, but this is a guess: it may also do nothing. The BIOS does not say what the voltages are.

## Signed cards

Radeation can change the voltages in the PowerPlay table of the Vega 64, RX 5700 series and RX 6700 XT. It cannot sign the edited ROM, so the card may refuse it. On Linux you can give the table to the driver instead. This needs no flash, and a restart removes it:

```sh
./radeation-cli extract-table edited.rom data 15 pp_table.bin
sudo cp pp_table.bin /sys/class/drm/card0/device/pp_table
```

Use the BIOS of your own card. The number after `card` can differ if you have more than one. Navi cards store these voltages in 0.25 mV, so `4800` is 1200 mV. See the [fields and limits](read-only-fields.md#signed-cards-write-support).

## Cards without controls

The BIOS has nothing to change on these cards. A different voltage needs a change to the board.

- **Radeon desktop cards up to the X850:** the BIOS has no command that sets a voltage and describes no voltage pin.
- **X1300, X1650, X1950 GT and Pro:** the BIOS has the voltage tables of the X1800 and X1900, but not the chips they are for.
- **Some HD 2000 and HD 3000 cards:** the HD 2400 XT, HD 2600 XT AGP, HD 3450 and HD 3650 AGP BIOSes in the test set have an empty voltage table. All their PowerPlay states have the same voltage, and a change to it does nothing.
