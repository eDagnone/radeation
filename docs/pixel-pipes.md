# Pixel pipes (experimental)

**Pixel pipes** in the **Unlocking** tab lists the pixel pipes of some X800 to X1950 cards. Click a group of 4 pipes to disable or enable it. The GPU can only turn off whole groups.

Before flashing, save the original BIOS and plan how to restore it without a picture, such as a programmer or a second graphics card.

## Supported BIOSes

| Card | Chip | This BIOS | Can be set to | Known from real cards |
|---|---|---|---|---|
| X800 GTO, GTO² | R430, R480 | 12 pipes | 16 | Some cards got 16 |
| X800 GT | R430, R480 | 8 | 12 or 16 | No success known |
| X1800 GTO | R520 | 12 | 16 | Some cards got 16 |
| X1900 GT | R580 | 12 (36 shaders) | 16 (48 shaders) | A few reports of 16 |
| X1650 XT | RV560 | 8 (24 shaders) | 12 (36 shaders) | Not tried |

The editor reads the chip name and the value from the BIOS, not from the card name. It also lists the pipes of X800 XL, X850 XT, X1800 XT and X1900 XT BIOSes, which disable none, if the BIOS has space for the added code. Some X800 GT BIOSes disable none either. Readouts from [two](https://web.archive.org/web/2009/http://forums.techpowerup.com/showthread.php?t=12582) [owners](https://www.techpowerup.com/forums/threads/guide-to-radeon-x800-x850-bios-modding.8060/page-46) show that the chip and its package then leave 8 pipes on.

The editor offers nothing for:

- **Complete chips:** X1300 (4 pipes), X1600 and X1650 Pro (4), X700 (8), and X1950 Pro and GT (12).
- **X800 Pro AGP (R420):** The one BIOS checked turns nothing off. An owner's [readout](https://www.techpowerup.com/forums/threads/guide-to-radeon-x800-x850-bios-modding.8060/page-46) shows the same, with 4 pipes turned off by the chip and its package.
- **Other chips**, such as the R423, R481 and the X700 SE, because no BIOS was available to check.

## How it works

The GPU reads the start of the ROM at reset. The low two bits of one byte hold how many groups of 4 pipes to turn off, counted from 16 pipes. The byte is at `0x7A` for the X800, and at `0x7C` for the X1000 cards. An edit changes these two bits and the checksums. For some choices it also [adds code](#choosing-groups).

For the X800, this comes from a [guide](https://www.techpowerup.com/forums/threads/guide-to-radeon-x800-x850-bios-modding.8060/) and a [forum post](https://forums.tomshardware.com/threads/unlocking-pipelines-for-these-x800-gtos.845086/page-2). The BIOS of the Sapphire X800 GTO² limited edition, which has 16 pipes, also differs in this way from the other GTO² BIOSes.

For the X1800 GTO, it comes from a [forum post](https://www.techpowerup.com/forums/threads/radeon-x1800gto-xt-mod-12p-to-16p.12138/) that says to change `19` to `18` in line `00000070`. Its author wrote that ATITool then showed 16 pipes instead of 12. The [X1900 GT thread](https://www.techpowerup.com/forums/threads/x1900gt-unlock-bios-found.13191/) refers to the same steps. For the X1650 XT, the value is only inferred from the other BIOSes:

| Card | `0x7C` | Pipes |
|---|---|---|
| X1800 XL, X1800 XT, X1900 XT, X1950 XT | `0x18` | 16 |
| X1800 GTO, X1900 GT, X1950 Pro, X1950 GT | `0x19` | 12 |
| X1650 XT | `0x1A` | 8 |
| X1300 | `0x1B` | 4 |

RaBiT also clears these bits when it changes the Device ID. A `rabit` save does the same, unless it also edits the pipes. The X1600 has `0x18` but only 4 pipes, so the value cannot add pipes that a chip does not have.

The RV560 of the X1650 XT and the RV570 of the X1950 Pro are the same chip in different packages, according to [iXBT](http://ixbtlabs.com/articles2/video/spravka-r5xx.html) and [Rage3D](https://web.archive.org/web/2008/http://www.rage3d.com/reviews/video/atix1650xt/). iXBT [does not expect](http://ixbtlabs.com/articles2/video/rv570-f.html) that the X1650 XT can be unlocked.

## What the fuses decide

Fuses in the chip and bridges on its package can also turn off pipes. The guide says that the higher of the two numbers counts, so the BIOS cannot turn these pipes on. Reports show both results:

- **X800 GTO:** Some owners [got 16 pipes](https://forums.tomshardware.com/threads/unlocking-pipelines-for-these-x800-gtos.845086/page-2), and [others could not](https://forums.tomshardware.com/threads/unlocking-pipelines-for-these-x800-gtos.845086/).
- **X800 GT:** iXBT flashed BIOSes of faster cards on [two cards](http://ixbtlabs.com/articles2/video/x800-3.html). Neither gained pipes, and the last attempt left only 4.
- **X1800 GTO:** [Bjorn3D](https://bjorn3d.com/2006/06/powercolor-x1800-gto/) writes that most chips are laser cut, but some cards have a complete chip and a BIOS that turns off 4 pipes. Owners [got 16 pipes](https://www.techpowerup.com/forums/threads/radeon-x1800gto-xt-mod-12p-to-16p.12138/) on such cards.
- **X1900 GT:** Owners in a [forum thread](https://www.techpowerup.com/forums/threads/x1900gt-unlock-bios-found.13191/) reported 16 pipes. One member wrote that most of these chips are locked.

## Before you flash

In ATITool, hold Shift and click Settings.

**X800.** Count the digits after `0x` from the left. The lower result of these two rows is what the card can reach.

| Value | 16 pipes | 12 pipes | 8 pipes |
|---|---|---|---|
| 5th digit of `CONFIG_DIE_FUSES` | F | E, D, B, 7 | C, A, 9, 6, 5, 3 |
| Last digit of `CONFIG_SUBSTRATE_FUSES` | F | E | D |

The rule for F is from the [forum](https://forums.tomshardware.com/threads/unlocking-pipelines-for-these-x800-gtos.845086/page-2). The other digits are our reading of about ten values that owners posted. In the 5th digit, each missing bit is a group of 4 pipes. One posted value, with an 8 there on a card with 12 pipes, does not fit.

**X1000.** Only `GB_PIPE_SELECT` is known. In the values that X800 owners posted, bits 14 to 17 mark the groups that fuses turned off. They are 0 in `0x3FE4` and `0x2724`, which a [forum member](https://www.techpowerup.com/forums/threads/x1900gt-unlock-bios-found.13191/) gave as the chips that may reach 16 pipes. No check is known for the X1650 XT, whose chip never has 16.

Pipes may be off because they are faulty. Using them can cause wrong colors or crashes, and the card draws more power. After flashing, compare the number of active pipes in ATITool.

## Choosing groups

The bits at the start of the ROM only set how many groups are off. The GPU then chooses them, and shows the result in `GB_PIPE_SELECT` (`0x402C`). Values that [owners posted](https://www.techpowerup.com/forums/threads/guide-to-radeon-x800-x850-bios-modding.8060/) explain its bits:

| Bits | Meaning |
|---|---|
| 0–7 | The logical number of each group, 2 bits each |
| 8–11 | The groups in use |
| 12–13 | The number of groups, minus 1 |
| 14–17 | The groups that fuses turned off |

For example, `0x12B84` is a chip that lost group 2 to the fuses and uses groups 0, 1 and 3.

`ASIC_RegistersInit` sets bit 18. AMD's [manual](https://r500.idk.st/doc/R5xx_Acceleration_v1.5.pdf) for the X1000 says that the GPU then ignores bits 0 to 11 and chooses the groups itself.

To disable other groups than the GPU would, an edit adds a small command table in free space. `ASIC_RegistersInit` calls it. The table also sets bit 18, and then writes bits 0 to 11 with the values that the GPU itself uses for the same groups. It does nothing if fuses turned off a group, or if the number of groups is not the expected one. The GPU then keeps its own choice, which already leaves out the fused groups.

X700 BIOSes do this in the same order: they set bit 18, and for some cards then write `0x1611`, which uses groups 1 and 2. The manual also asks for a reset of the 3D engine after a change. The edit leaves this to the driver, as X700 BIOSes do. The choice of groups was not tried on a card.

- If 1 or 2 groups stay on, or others than the first 3, the edit adds the table. To enable all groups, it only changes the number.
- No posted value shows groups 1 and 3, groups 2 and 3, or a single group. Their logical numbers follow from the others.
- X800 GT BIOSes that disable pipes, and X1650 XT BIOSes, leave 2 groups on. The editor shows these as groups 0 and 2. This is what the GPU chooses in the posted values of chips where groups 0, 1 and 2 work. It was not confirmed for these two cards.
