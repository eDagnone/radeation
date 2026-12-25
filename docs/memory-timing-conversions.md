# Memory timing names and conversions

The Qt editor gets timing names and descriptions from the BIOS decoders. Opening a [JSON project](../README.md#edit-a-bios) decodes the embedded ROM and applies the saved values.

Standard timing symbols preserve their casing, such as `tCL`, `tRCDRD`, `tRFCpb`, and HBM `tRCab`. The GDDR6 AC structure's `RL` and `WL` display as `tRL` and `tWL`. Controller-specific controls retain their source names. For example, HBM `REF` controls refresh rate, but its available definition does not establish a JEDEC `tREFI` conversion.

## Conversion evidence

A time conversion requires both a decoded cycle count and its clock domain. In general, `time_seconds = decoded_cycles / command_clock_Hz`. The denominator is the actual clock for those cycles in Hz. A data transfer rate, BIOS boot clock, or strap selection boundary does not establish the active command clock. Multiply seconds by `1e9` to obtain nanoseconds.

| Decoder | Evidence | Conversion shown |
| --- | --- | --- |
| COMBIOS (Radeon 7200 to X600) and X700 to X1950 ATOM | [RaBiT mapping and controller evidence](rabit.md#other-timing-conversions) | Existing family-specific cycle offsets, CAS-relative expressions, and unresolved biases |
| GCN SEQ_RAS `tRCDRD`, `tRCDWR`, `tRCDRA`, `tRCDWA`, `tRRD`, `tRC` | [AMD Memory Tweak, SEQ_RAS_TIMING](https://github.com/Eliovp/amdmemorytweak/blob/616184b07bcae346f67c5d71d263e315d4b6b422/linux/AmdMemTweak.cpp#L391) explicitly describes cycle counts | `value / command_clock_Hz`, assuming the documented cycles use that clock |
| GCN SEQ_CAS `tNOPW`, `tNOPR`, `tCCDL` | [SEQ_CAS_TIMING](https://github.com/Eliovp/amdmemorytweak/blob/616184b07bcae346f67c5d71d263e315d4b6b422/linux/AmdMemTweak.cpp#L406) describes extra cycles or cycles between commands | `value / command_clock_Hz`; NOP values describe extra delay, not the whole burst interval |
| Other GCN timings and mode registers | [GCN register layouts](../radeation_cli/gcn_vram_layouts.json) establish stored bitfields | `decoded_cycles / command_clock_Hz`; the encoding-to-cycle mapping is unknown. Split mode-register fields require reconstruction |
| Vega 10 HBM2 | [AMD Memory Tweak HBM2_TIMINGS](https://github.com/Eliovp/amdmemorytweak/blob/616184b07bcae346f67c5d71d263e315d4b6b422/linux/AmdMemTweak.cpp#L155) establishes names and bits | Conditional candidate `value / command_clock_Hz`; scale, bias, and clock domain remain unverified |
| Navi 10 GDDR6 | [GDDR6 register layouts](../radeation_cli/modern_gddr6_layouts.json) define labels and bit ranges | Conditional candidate for controller timings; mode-register timings require the fitted memory's decoding table |
| GDDR6 AC timing revision 2.5, also stored by VRAM_Info 3.0 (RX 7700 XT) and 3.3 (RX 9070 XT) | [Linux v6.18 atomfirmware.h, atom_gddr6_ac_timing_v2_5](https://github.com/torvalds/linux/blob/v6.18/drivers/gpu/drm/amd/include/atomfirmware.h#L3416) establishes structure members but provides no cycle units | Conditional candidate `value / command_clock_Hz`; scale, bias, and clock domain remain unverified |

The VRAM_Info 3.3 table of the RX 9070 XT is inside its signed memory firmware, not in the ATOM tables. In VRAM_Info 3.x records, bytes 55 to 57 hold bit 8 of `tRFC`, `tXS` and `tXSMRS`. This was found from the values: without that bit, `tRFC` drops below `tRFCpb` at high clocks. The editor shows the combined value.

A conditional candidate applies only if the stored field directly counts command-clock cycles. The layout evidence alone does not prove that condition. Descriptions state this limit instead of presenting the candidate as a confirmed physical delay. Reserved codes, split fields, controller multipliers, and mode-register lookup tables can invalidate a direct conversion. Unknown register layouts and vendor controls receive no invented formula.

The editor retains encoded values. It does not calculate or display a numerical live delay. A controller specification or hardware timing trace is still required to resolve the unverified mappings.
