# Shader limits (experimental)

**Shaders** in the **Unlocking** tab lists the shader units of the GPU. Click a unit to disable or enable it. The section appears only if the startup code of the BIOS can disable units. **Full rate** under **Double precision** removes the limit of some R9 290 and 290X BIOSes.

The tests run the startup code of each edited BIOS in an emulator and check the registers that it writes. This shows what the BIOS asks for, not what the card then does.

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

## Choosing units

You can disable any combination of units. One unit in each engine must stay on. The BIOS cannot turn on a unit that the fuses turned off, and the editor cannot see which ones these are. Leave at least two units of an engine on, in case the fuses turned off one of them.

To find a faulty unit, enable all units in one engine, flash, and test the card with games or a benchmark. If errors appear, disable the unit again. Repeat this for each engine.

An engine that you do not change keeps the original rule: its unit stays on if the fuses already turned off another one. A unit that you disable is always off. HD 5000 and 6000 cards have one rule for all engines, so disabling another unit there also makes the original limits permanent.

For HD 7000 to RX 500 cards, the `amdgpu` driver of Linux can [turn off units](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/amdgpu/amdgpu_gfx.c#L107) without flashing. With `amdgpu.disable_cu=2.0.5`, it turns off unit 5 of array 0 in engine 2. The [code](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/amdgpu/gfx_v8_0.c) replaces the value that the BIOS wrote for this engine, so the unit that the BIOS turned off should come on. This was not tried on a card.

For R9 285, 290 and Fury cards, the [CUINFO tool](https://www.overclock.net/threads/activation-of-cores-in-hawaii-tonga-and-fiji-unlockability-tester-ver-1-6-and-atomtool.1567179/page-2) lists hardware and software locks. Only software locks can be removed. A forum post shows an R9 285 with 4 hardware locks and no software locks, so this edit would not help that card.

## How the limits work

On GCN cards, `CC_GC_SHADER_ARRAY_CONFIG` holds what the fuses of the chip turned off. `GC_USER_SHADER_ARRAY_CONFIG` can restrict the GPU further. On HD 5000 and 6000 cards, the names end in `SHADER_PIPE_CONFIG`. All limits are constants in the code that writes the second register, so an edit cannot override fuses.

**Command table 32** (most GCN cards). `ASIC_Init` calls it with the number of units to keep and the total. For each engine in a list at its end, the table counts the units that the fuses left on. If there are more than the limit, it turns off the last one, or the first one on the R9 290 and FirePro Emerald. An edit replaces the code that counts the units. The new code reads a mask for each engine from the table and adds it to the units that the fuses turned off. The highest bit of a mask keeps the original rule. The table keeps its size, and the masks replace the addresses of registers that it never uses.

**FirePro M4000 and Chelsea.** A loop at the end of `ASIC_RegistersInit` has the number of units to turn off for each shader array. It subtracts those that the fuses turned off. An edit replaces this count with masks in the same way.

**HD 5000 and 6000.** `ASIC_RegistersInit` checks if the fuses turned off any unit. If not, it writes a mask with one unit to each engine. An edit changes these masks. If it disables another unit, it also removes the check. The code reads the fuses once, not for each engine, and it is not known which engine a real card then reports.

**Double precision.** `ASIC_Init` checks the `DPFP_RATE` field of the fuses. If it is 0, the code writes 2 to the same field of the user register. The edit writes 0 instead. The register headers do not explain the values. That 2 means 1/8 is inferred from the specified rate of the R9 290X. The FirePro W9100 has the same GPU and runs at 1/2. There is no known report of a card where this edit worked.

The [Linux driver](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/amdgpu/gfx_v8_0.c) reads both registers to count compute units. It writes the user register only if its `disable_cu` option is set. The Windows driver was not checked.

Some HD 5000 and 6000 BIOSes also have a digest and a second checksum. As with other edits of these cards, the editor updates only the normal checksum. The digest does not cover the startup code.
