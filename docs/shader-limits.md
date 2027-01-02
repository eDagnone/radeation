# Shader limits (experimental)

**Shader limits** in the **Experimental** tab removes a limit that the BIOS sets on the GPU each time the card starts. The section appears only if the BIOS has such a limit.

**No card is known where this worked.** The tests run the edited startup code in an emulator and check the registers it writes. This shows what the BIOS asks for, not what the card then does.

Before flashing, save the original BIOS and plan how to restore it without a picture. A BIOS switch, a programmer, or a second graphics card for the display all work.

## Supported BIOSes

| Card | Limit | Possible gain |
|---|---|---|
| R9 285 | 7 of the 8 compute units in each shader engine | 1792 to 2048 shaders |
| R9 290X | Double precision at 1/8 of the single precision speed | Probably 1/2 |

The editor recognizes the startup code, not the card name. The code must match these BIOSes from its first instruction to the limit, and so must the command table that selects the registers. The BIOSes checked were one R9 285 and one R9 290X. The R9 380X, R7 260X, HD 7000 and RX 400 and 500 BIOSes in the test set have no such limit. No BIOS of an R9 290, 380, 390 or Fury was available.

On the R9 290X, this does not add shaders, because the card already uses all of them. Changing an R9 290 into an R9 290X is a different edit, which the editor does not support.

## How the limits work

`CC_GC_SHADER_ARRAY_CONFIG` holds what the fuses of the chip turned off. `GC_USER_SHADER_ARRAY_CONFIG` can restrict the GPU further. Both limits are constants in the code that writes the second register, so an edit cannot override fuses.

**Compute units.** `ASIC_Init` calls command table 32 with a limit of 7 and a total of 8. For each of the four shader engines, the table counts the units that the fuses left on. If there are more than 7, it turns off the highest ones. The edit raises the limit to 8.

| Units turned off by fuses | Original BIOS | Edited BIOS |
|---|---|---|
| None | 1792 shaders | 2048 shaders |
| 1 per engine | 1792 shaders | 1792 shaders |

**Double precision.** `ASIC_Init` checks the `DPFP_RATE` field of the fuses. If it is 0, the code writes 2 to the same field of the user register. The edit writes 0 instead. The register headers do not explain the values. That 2 means 1/8 is inferred from the specified rate of the R9 290X. The FirePro W9100 has the same GPU and runs at 1/2.

The [Linux driver](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/amdgpu/gfx_v8_0.c) reads both registers to count compute units. It writes the user register only if its `disable_cu` option is set. The Windows driver was not checked.

## Before you flash an R9 285

The [CUINFO tool](https://www.overclock.net/threads/activation-of-cores-in-hawaii-tonga-and-fiji-unlockability-tester-ver-1-6-and-atomtool.1567179/page-2) lists hardware and software locks. Only software locks can be removed. A forum post shows an R9 285 with 4 hardware locks and no software locks, so this edit would not help that card.

AMD may have turned off a unit because it is faulty. Using it can cause wrong colors, crashes, or a black screen when the driver loads. The card also draws more power.
