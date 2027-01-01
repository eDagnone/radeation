# Voltage controls

What you can change depends on how the card makes its voltages. The controls of the X1600 to X1950, the regulator levels and the signed cards have not been checked on real cards. Change a voltage in small steps and measure it.

In the Qt editor, all of them are under **Overclocking**. Several PowerPlay states can share one voltage, so a state shows a reference and its voltage, such as `Ref 3 · 1262.5`. Choose another reference in the state, or change the voltage of the reference for all states in the **voltage lookup** table below. The same fields are under **Registers**.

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

## Regulator levels

On these cards two pins select one of four voltages that the regulator chip holds. The BIOS writes the four voltages to the chip when the card starts. The PowerPlay states can only choose between them, so a voltage that is not one of the four needs a change to a level.

The fields are `voltage/regulator_levels/<rail>_level_<n>` up to the HD 6970, and `voltage/levels/<rail>_<n>` after it. They offer 800 to 1400 mV. The voltages come from the code in the BIOS and the formula of the chip. In the test set they are within 20 mV of the voltages that the same BIOS lists for the pins, except for three levels on two cards. 13 BIOSes have these fields:

| Cards | Regulator ID and I2C address |
| --- | --- |
| HD 4850, HD 4870, HD 4890, and the two Asus HD 5870 | 3 at 0xe0 or 0xe2 |
| HD 5770, HD 6770 | 3 at 0x80 |
| XFX HD 5870 | 3 at 0xa2 |
| HD 6970 | Core: 7 at 0xe0 (ATI) or 8 at 0x60 (PowerColor). VDDCI: 5 at 0xa6 |
| HD 7770 | 10 at 0x8e |
| HD 7870, R9 280X | 8 at 0x60 |

Other BIOSes of the same cards can have another regulator. The fields only appear for the ones in this table.

- The PowerPlay states store the name of a level, such as 1263 mV, and the driver looks for the pins with that name. It still shows this name after a change. The lookup table lists the names. A state without a reference has a voltage that is not in this list.
- `ID 0xff01` and `ID 0xff02` stand for a voltage that depends on the leakage of the chip. On the HD 7000 and R9 200 series, the lookup table has them too.
- Some levels have one value for chips with a certain leakage ID and one for all others. If you do not know the ID, change both.
- On the HD 7000 and R9 200 series, levels that depend on the leakage of the chip are not here. Use [`voltage/vddc_mv`](vbe7.md) for them.
- The HD 4890 BIOS does not say what its second regulator supplies. Its fields are `regulator_2_level_<n>`.
- The levels are also in the raw fields of the voltage table, such as `i2c_reg_data`. Change only one of the two.

In the emulator, a change to a level only changed the value that the BIOS sent to the chip for that level.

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
