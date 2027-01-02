# Shader limits (experimental)

**Shader limits** in the **Experimental** tab removes limits that the BIOS sets on the GPU each time the card starts. It can also remove only some of them, or turn off a faulty unit. The section appears only if the BIOS has such a limit.

The tests run the startup code of each edited BIOS in an emulator and check the registers it writes. This shows what the BIOS asks for, not what the card then does.

Before flashing, save the original BIOS and plan how to restore it without a picture. A BIOS switch, a programmer, or a second graphics card for the display all work.

## Supported BIOSes

A unit is a compute unit, or a SIMD unit on HD 5000 and 6000 cards. The last column applies to a chip whose fuses turned off no units.

| BIOS in the test set | Engines | Units left in each | Shaders |
|---|---|---|---|
| RX 460 | 2 | 7 of 8 | 896 to 1024 |
| RX 470 or 570, RX 580 2048SP | 4 | 8 of 9 | 2048 to 2304 |
| RX 550 (Lexa) | 2 | 4 of 5 | 512 to 640 |
| R9 290 or 390 | 4 | 10 of 11 | 2560 to 2816 |
| R9 285 | 4 | 7 of 8 | 1792 to 2048 |
| HP Topaz and Meso | 1 | 5 of 6 | 320 to 384 |
| HP FirePro Emerald | 2 | 6 of 7 | 768 to 896 |
| FirePro M4000, HP FirePro Chelsea | 2 arrays | 4 of 5 | 512 to 640 |
| HD 5750 | 1 | 9 of 10 | 720 to 800 |
| HD 5850 | 2 | 9 of 10 | 1440 to 1600 |
| HD 6850 | 2 | 6 of 7 | 960 to 1120 |

The R9 290, R9 290X and R9 390 BIOSes also limit double precision to 1/8 of the single precision speed. Without the limit it is probably 1/2.

The editor recognizes the startup code, not the card name. Another BIOS of the same card can have other code, and then the editor offers nothing. The R9 380X, RX 480, HD 7000 and other BIOSes in the test set have no such limit. The Radeon VII and Radeon Pro VII have one, but their BIOSes are signed, so the editor does not offer it.

The only HD 6950 BIOS in the test set is a modified one that already jumps over its limit, so the editor offers nothing for it. With the original jump restored, the same code turns off unit 3 in one engine and unit 11 in the other, which leaves 1408 of 1536 shaders. The editor recognizes this code, but no original BIOS was available to confirm that it is the same.

## What is known from real cards

- **RX 460:** [six of six cards](https://www.techpowerup.com/228601/amds-rx-460-unlocked-bios-update-liberates-8-tmus-128-stream-processors) worked with 1024 shaders and another modified BIOS.
- **HD 6950:** [many cards](https://www.techpowerup.com/articles/overclocking/vidcard/159) worked with 1536 shaders. Others stayed at 1408 or showed errors.
- **Others:** no report was found of a card where removing this limit worked.

Windows drivers reject an edited BIOS on RX 400 and 500 cards (error 43) unless the driver is patched.

AMD may have turned off a unit because it is faulty. Using it can cause wrong colors, crashes, or a black screen when the driver loads. The card also draws more power.

## Partial unlock

The BIOS cannot test units, and it cannot turn on a unit that the fuses turned off. These cases are possible:

| Case | HD 7000 to RX 500 | HD 5000 and 6000 |
|---|---|---|
| The fuses turned off units in some engines | Remove the limit. The other engines get their extra unit. | No gain. If the BIOS finds them, it turns off nothing. |
| The extra unit of one engine is faulty | Keep the limit of this engine only | Keep the limit of this engine only |
| A unit that the BIOS leaves on is faulty | Choose the unit that stays off. All limited engines use the same choice. | Choose the unit that stays off in each engine |
| Faulty units with different numbers in two engines | Not possible, unless they are the units that the BIOS turns off | Possible |
| Two faulty units in one engine | Not possible | Not possible |

Choosing a unit has no effect in an engine that already lost a unit to the fuses.

To find a faulty unit:

1. Start with a card that works with its original BIOS. Allow all units in one engine, flash, and test it with games or a benchmark.
2. If errors appear, the extra unit of this engine is faulty. Limit the engine again.
3. Repeat this for each engine. Each good one adds 64 shaders, or 80 on HD 5000 and 6800 cards.

If the card already has errors with the original BIOS, try each unit as the one that stays off.

For HD 7000 to RX 500 cards, the `amdgpu` driver of Linux can [turn off units](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/amdgpu/amdgpu_gfx.c#L107) without flashing. With `amdgpu.disable_cu=2.0.5`, it turns off unit 5 of array 0 in engine 2. The [code](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/amdgpu/gfx_v8_0.c) replaces the value that the BIOS wrote for this engine, so the unit that the BIOS turned off should come on. This was not tried on a card.

For R9 285, 290 and Fury cards, the [CUINFO tool](https://www.overclock.net/threads/activation-of-cores-in-hawaii-tonga-and-fiji-unlockability-tester-ver-1-6-and-atomtool.1567179/page-2) lists hardware and software locks. Only software locks can be removed. A forum post shows an R9 285 with 4 hardware locks and no software locks, so this edit would not help that card.

## How the limits work

On GCN cards, `CC_GC_SHADER_ARRAY_CONFIG` holds what the fuses of the chip turned off. `GC_USER_SHADER_ARRAY_CONFIG` can restrict the GPU further. On HD 5000 and 6000 cards, the names end in `SHADER_PIPE_CONFIG`. All limits are constants in the code that writes the second register, so an edit cannot override fuses.

**Command table 32** (most GCN cards). `ASIC_Init` calls it with the number of units to keep and the total. For each engine in a list at its end, the table counts the units that the fuses left on. If there are more than the limit, it turns off the last one, or the first one on the R9 290 and FirePro Emerald. The editor changes:

- the number to keep, to remove the limit from all engines.
- the list, to remove it from some. Their entries then name an engine that stays limited. The table handles that engine twice, with the same result, because it only reads the fuses.
- the operand that sets where the search for a unit starts.

A different unit for each engine would need a rewritten, longer table. The editor does not do this.

**FirePro M4000 and Chelsea.** A loop at the end of `ASIC_RegistersInit` has the number of units to turn off for each shader array. It subtracts those that the fuses turned off. The editor sets these numbers to 0, and can change the mask of the first unit.

**HD 5000 and 6000.** `ASIC_RegistersInit` checks if the fuses turned off any unit. If not, it writes a mask with one unit to each engine. The editor changes these masks. The code reads the fuses once, not for each engine, and it is not known which engine a real card then reports.

**Double precision.** `ASIC_Init` checks the `DPFP_RATE` field of the fuses. If it is 0, the code writes 2 to the same field of the user register. The edit writes 0 instead. The register headers do not explain the values. That 2 means 1/8 is inferred from the specified rate of the R9 290X. The FirePro W9100 has the same GPU and runs at 1/2. There is no known report of a card where this edit worked.

The [Linux driver](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/amdgpu/gfx_v8_0.c) reads both registers to count compute units. It writes the user register only if its `disable_cu` option is set. The Windows driver was not checked.

Some HD 5000 and 6000 BIOSes also have a digest and a second checksum. As with other edits of these cards, the editor updates only the normal checksum. The digest does not cover the startup code.
