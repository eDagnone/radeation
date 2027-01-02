# Memory channels

**Memory channels** in the **Unlocking** tab makes a card run without some of its memory chips. The section appears only if the BIOS is supported. This can bypass a failing chip, or keep only the chips that overclock best.

**This editor's output has not been flashed to a card.** The edits for HD 7800 and newer cards follow the [MODBIOS procedure](https://modbios.io/отключение-каналов/), which its author tested on hardware. The tests also run the edited initialization code in an emulator and check the registers it writes. This shows that the card is programmed as intended, not that a damaged card works.

Before flashing, save the original BIOS and plan how to restore it without a picture. A BIOS switch, a programmer, or a second graphics card for the display all work.

## What can be turned off

A channel is 32 bits wide. It drives one GDDR5 chip, or two on boards with chips on both sides. DDR3 chips are narrower, so a channel has two or more. The memory controller only supports certain channel counts, so one bad chip costs more than its own share of the VRAM.

| GPU | Example cards | Channels | Layouts | Evidence |
|---|---|---:|---|---|
| Cedar | HD 5450 | 2 | 1 | Emulator only |
| Redwood | HD 5550, HD 5570, HD 5670 | 4 | 2 | Emulator only |
| Juniper | HD 5750, HD 5770 | 4 | 2 | Emulator only |
| Cypress | HD 5850, HD 5870 | 8 | 4 or 2 | Emulator only |
| Barts | HD 6870 | 8 | 4 or 2 | Emulator only |
| Cayman | HD 6950, HD 6970 | 8 | 4 or 2 | Emulator only |
| Cape Verde | HD 7750, HD 7770 | 4 | 2 | Emulator only |
| Pitcairn | HD 7850, HD 7870, R9 270, R7 370 | 8 | 4 or 2 | Published edits |
| Bonaire | R7 260, R7 260X | 4 | 2, in pairs | Emulator only |
| Tahiti | HD 7950, HD 7970, R9 280, R9 280X | 12 | 8, 6, 4 or 2 | Published edits |
| Hawaii | R9 290, R9 290X, R9 390, R9 390X | 16 | 8, 4 or 2, in pairs | Published edits |
| Polaris 10 and 20 | RX 470 to RX 590 | 8 | 4 or 2, in pairs | Published edits |

Pairs share a letter, such as A0 and A1. Single-channel layouts are only offered on the HD 5450, which has no other choice.

The editor recognizes a BIOS by its initialization code, not by the card name. Other cards that share the code also work, such as the FirePro V4800. Two of four tested HD 6870 BIOSes are recognized. The tested HD 6850, HD 6670 and FirePro V4900 BIOSes are not. The HD 6770 is a renamed HD 5770. BIOSes that support several chip sizes show each possible VRAM size, because a board strap selects the chip.

AMD uses these settings too. One Mobility HD 5450 BIOS runs a single channel and maps it to A1, with the same fields that this editor changes.

Not supported:

- Tonga (R9 285, R9 380, R9 380X) stores its controller setup as constants inside the initialization code.
- HD 4000 cards choose settings by channel count like the HD 5000. They are not supported yet. The HD 4870 has no settings for 4 channels.
- HD 2000 and HD 3000 cards use another controller setup.
- Polaris 11 and 12 (RX 460, RX 550, RX 560) have only 4 channels, and no published procedure.
- HBM cards and newer signed BIOSes.
- BIOSes that already have channels turned off. Open the original BIOS to choose other channels.

## Find the bad channel

Use a memory test that reports errors per channel, such as TSERVER. A marginal chip may only fail at higher memory clocks. On Pitcairn cards, that tool's A to H mean A0, A1, B0, B1, C0, C1, D0 and D1.

## Speed

The **Benchmark** column shows a Superposition score in percent of the stock BIOS, from the [MODBIOS measurements](https://docs.google.com/spreadsheets/d/1AZB2LnDv7mCgHjbsGncUh0AxI5f2le6nUhfrGD6UOs8/). They come from one card of each GPU family, so use them to compare layouts. The order of the channels in the map also matters: the same four Hawaii pairs scored 54% or 74.5%. The editor uses the fastest published order.

On the RX 470 to 590, layouts with only C and D channels keep the memory at 300 MHz.

## Driver checks

Windows drivers reject modified BIOSes on RX 400 and RX 500 cards with error 43. A patched driver is needed there. This applies to every BIOS edit, not only to this one.

## HD 5000, HD 6800 and HD 6900 fields

| Field | Change |
|---|---|
| `number_of_channel` | Selects a row of `BankMapCfg` and `MC_SHARED_CHMAP` in `MemoryControllerInit`. AMD's table already has the rows for fewer channels. The memory size follows this field. |
| `channel_map_configuration` | Lists the kept channels first, then the others. Goes to `MC_SHARED_CHREMAP`. |
| `disabled_channels` | One bit per unused channel, for `CHANNEL_DISABLE` of `MC_SEQ_CNTL`. `SetMemoryClock` applies it after memory training if the channel count is below that of the GPU. The HD 5450 and HD 6900 have no such table. |

No other command table of the sample BIOSes writes the channel map or count.

## HD 7000 and newer fields

| Field | Change |
|---|---|
| `ChannelMapCfg` | Lists the kept channels first, then the others. Goes to `MC_SHARED_CHREMAP`. On Tahiti it orders the controllers instead. |
| `ChannelNum` | Channel count code, the same as `NOOFCHAN` in [the Linux driver](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/amdgpu/gmc_v6_0.c). |
| `EnableChannels` | One bit per kept channel. Unchanged on Polaris, as in the published procedure. Its code uses the field only to power down unused channels. |
| `MemorySize`, `MemorySizeHigh` | VRAM of the kept channels. |
| `BankMapCfg` (Polaris) | `0x75432` for 4 channels, `0x74321` for 2. |
| `McPhyTileNum` (Polaris) | Half the channel count, as in the published procedure. No command table reads it. |
| `vram/channel_map` (Hawaii) | The second copy of the channel map. The initialization code reads this one. |
| `vram/two_channel_rows` (Tahiti) | Six rows inside `MemoryControllerInit`. Each holds the ports of the four controllers and an `EnableChannels` mask. A board strap selects the row, so all six change. |

Every memory module of the BIOS gets the same change, because a board strap selects the module.

## Known limits

- On the HD 5000 and HD 6900, memory training still covers every chip and waits for each memory controller. A chip that fails training could still stop the card from starting.
- On the HD 5450 and HD 6900, unused chips get no data but are not switched off.
- Some Polaris boards can replace the channel map from a second table in `ResetMemoryDevice`, depending on a strap. The editor does not change that table.
- The Mac and UEFI drivers were not checked.
