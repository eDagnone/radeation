# Memory channels

The **Memory Channels** tab makes a card run without some of its memory chips. This can bypass a failing chip, or keep only the chips that overclock best.

**This editor's output has not been flashed to a card.** The edits follow the [MODBIOS procedure](https://modbios.io/отключение-каналов/), which its author tested on hardware. The tests also run the edited initialization code of one BIOS per GPU in an emulator and check the registers it writes. Keep a way to restore the original BIOS, such as a BIOS switch or a programmer.

## What can be turned off

A GDDR5 channel is 32 bits wide. It drives one chip, or two on boards with chips on both sides. The memory controller only supports certain channel counts, so one bad chip costs more than its own share of the VRAM.

| GPU | Example cards | Channels | Layouts | Evidence |
|---|---|---:|---|---|
| Cape Verde | HD 7750, HD 7770 | 4 | 2 | Emulator only |
| Pitcairn | HD 7850, HD 7870, R9 270, R7 370 | 8 | 4 or 2 | Published edits |
| Bonaire | R7 260, R7 260X | 4 | 2, in pairs | Emulator only |
| Tahiti | HD 7950, HD 7970, R9 280, R9 280X | 12 | 8, 6, 4 or 2 | Published edits |
| Hawaii | R9 290, R9 290X, R9 390, R9 390X | 16 | 8, 4 or 2, in pairs | Published edits |
| Polaris 10 and 20 | RX 470 to RX 590 | 8 | 4 or 2, in pairs | Published edits |

Pairs share a letter, such as A0 and A1. Single-channel layouts are not offered.

Not supported:

- Tonga (R9 285, R9 380, R9 380X) stores its controller setup as constants inside the initialization code.
- HD 6000 and older cards use another controller setup.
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

## Fields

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

- Some Polaris boards can replace the channel map from a second table in `ResetMemoryDevice`, depending on a strap. The editor does not change that table.
- The Mac and UEFI drivers were not checked.
