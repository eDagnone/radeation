"""Independent fixed-size ATOM board, voltage and display table layouts.

Layout references are AMD's ATOM BIOS structures (atombios.h). Counts, table
pointers and object identities stay immutable because they determine the graph.
"""
from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Any

from .binary import BiosError, Image
from .gcn_fields import Fields, bit_layout

STRUCTURAL = 'Layout metadata or graph reference; structural replacement is required'
UNKNOWN = 'Unrecognized layout or reserved storage is preserved without interpretation'


@lru_cache(maxsize=512)
def _declarations(specs: str) -> tuple[tuple[int, str, bool, bool], ...]:
    """Parse Table.layout declarations into size, name, reserved and immutable."""
    result = []
    for token in specs.split():
        size, name = token.split(':', 1)
        bare = name.lstrip('!')
        result.append((int(size), bare, bare.lower().startswith(('reserved', 'reserverd', 'padding')),
                       name.startswith('!')))
    return tuple(result)


@lru_cache(maxsize=512)
def _flags(specs: tuple[tuple[str, int, int], ...], size: int, editable: bool) -> tuple:
    return tuple(bit_layout(name, name, size, low=low, bits=bits, editable=editable,
                            reason=None if editable else STRUCTURAL) for name, low, bits in specs)


class Table:
    def __init__(self, image: Image, fields: Fields, table: dict, prefix: str, group: str) -> None:
        self.image, self.fields = image, fields
        self.base, self.end = table['offset'], table['offset'] + table['size']
        self.prefix, self.group = prefix, group

    def check(self, relative: int, size: int) -> bytes:
        if relative < 0 or size < 0 or self.base + relative + size > self.end:
            raise BiosError(f'{self.prefix}: field exceeds containing table')
        return self.image.span(self.base + relative, size)

    def num(self, relative: int, size: int = 1) -> int:
        return int.from_bytes(self.check(relative, size), 'little')

    def add(self, path: str, name: str, relative: int, size: int, **kwargs: Any) -> dict:
        self.check(relative, size)
        return self.fields.add(f'{self.prefix}/{path}', self.group, name,
                               self.base + relative, size, **kwargs)

    def readonly(self, path: str, name: str, relative: int, size: int,
                 reason: str = STRUCTURAL, **kwargs: Any) -> dict:
        return self.add(path, name, relative, size, editable=False, reason=reason, **kwargs)

    def layout(self, relative: int, specs: str, prefix: str = '', *,
               descriptions: Mapping[str, str] | None = None) -> int:
        """Read sequential scalar declarations. ! marks immutable metadata."""
        for size, name, reserved, immutable in _declarations(specs):
            path = prefix + name
            description = (descriptions or {}).get(name)
            if reserved:
                self.readonly(path, name, relative, size, UNKNOWN,
                              kind='bytes' if size not in (1, 2, 4) else 'int', description=description)
            elif immutable:
                self.readonly(path, name, relative, size, description=description)
            else:
                self.add(path, name, relative, size, description=description)
            relative += size
        return relative

    def flags(self, prefix: str, relative: int, size: int,
              specs: Iterable[tuple[str, int, int]], editable: bool = True) -> None:
        self.check(relative, size)
        self.fields.add_bits(f'{self.prefix}/{prefix}', self.group, self.base + relative, size,
                             _flags(tuple(specs), size, editable))

    def unknown(self, relative: int, size: int, path: str = 'unparsed') -> None:
        if size:
            self.readonly(path, 'Unparsed bytes', relative, size, UNKNOWN, kind='bytes')


def _board(image: Image, fields: Fields) -> None:
    data = image.data
    h, pcir = image.header, image.pcir
    for path, name, offset, size, editable in (
        ('rom_size', 'pci_rom_size_in_512', 2, 1, False),
        ('checksum', 'checksum', 0x21, 1, False),
        ('subsystem_vendor', 'SubsystemVendorID', h + 24, 2, True),
        ('subsystem_device', 'SubsystemID', h + 26, 2, True),
        ('pci_vendor', 'vendor_id', pcir + 4, 2, True),
        ('pci_device', 'device_id', pcir + 6, 2, True),
    ):
        fields.add('board/' + path, 'Board identification', name, offset, size, editable=editable)
    fields.add('board/boot_straps', 'Board identification', 'rom_based_boot_straps',
               0x70, 132, kind='bytes', editable=False,
               reason='GCN boot strap register mapping is not reconstructed')
    fields.add('board/build_timestamp', 'Board identification', 'build_timestamp', 0x50,
               20, kind='string')
    cursor = image.u16(0x6e)
    if not 0x70 <= cursor < h:
        raise BiosError('Invalid BIOS identification string area')
    names = ['BIOS Part Number', 'Controller Type', 'Bus Type', 'Memory Type',
             'Bootup Message', 'Additional Message', 'Copyright', 'BIOS Revision',
             'BIOS File Name', 'Changelist', 'Build number', 'Build Date', 'Config file']
    for index, name in enumerate(names):
        if cursor >= h or data[cursor] == 0:
            break
        end = data.find(b'\0', cursor, h)
        if end < 0:
            raise BiosError('Unterminated BIOS identification string')
        fields.add(f'board/strings/{index}', 'BIOS Identifications', name, cursor,
                   end + 1 - cursor, kind='string',
                   padding='spaces')
        cursor = end + 1


def _firmware(t: Table) -> None:
    t.check(0, 108)
    t.layout(4, '''4:FirmwareRevision 4:DefaultEngineClock 4:DefaultMemoryClock
        4:SPLL_OutputFreq 4:GPUPLL_OutputFreq 4:Reserved1 4:Reserved2
        4:MaxPixelClockPLL_Output 4:BinaryAlteredInfo 4:DefaultDispEngineClkFreq
        1:Reserved3 1:MinAllowedBL_Level 2:BootUpVDDCVoltage
        2:LcdMinPixelClockPLL_Output 2:LcdMaxPixelClockPLL_Output 4:Reserved4
        4:MinPixelClockPLL_Output 1:RemoteDisplayConfig 3:Reserved5
        4:Reserved6 4:Reserved7 2:MaxPixelClock 2:MinPixelClockPLL_Input
        2:MaxPixelClockPLL_Input 2:BootUpVDDCIVoltage 2:!FirmwareCapability
        2:CoreReferenceClock 2:MemoryReferenceClock 2:UniphyDPModeExtClkFreq
        1:!MemoryModule_ID 1:CoolingSolution_ID 1:!ProductBranding 1:Reserved9
        2:BootUpMVDDCVoltage 2:BootUpVDDGFXVoltage 12:Reserved10''')
    t.flags('FirmwareCapability', 80, 2, [(name, bit, 1) for name, bit in (
        ('FirmwarePosted', 0), ('DualCRTC_Support', 1), ('ExtendedDesktopSupport', 2),
        ('MemoryClockSS_Support', 3), ('EngineClockSS_Support', 4), ('GPUControlsBL', 5),
        ('WMI_SUPPORT', 6), ('PPMode_Assigned', 7), ('HyperMemory_Support', 8),
        ('PostWithoutModeSet', 13), ('SCL2Redefined', 14))] + [('HyperMemory_Size', 9, 4)])
    t.flags('ProductBranding', 90, 1, [('EMBEDDED_CAP', 0, 2), ('BRANDING_ID', 4, 4)])
    t.unknown(108, t.end - t.base - 108)
    for field in t.fields.items:
        if field['path'].startswith(t.prefix + '/'):
            name = field['name']
            if 'Voltage' in name:
                field['unit'] = 'mV'
            elif ('Clock' in name or 'Freq' in name) and field['kind'] == 'int':
                field['unit'] = 'MHz' if name.startswith(('LcdMin', 'LcdMax')) else '10 kHz'


def _i2c(t: Table, prefix: str, offset: int) -> None:
    t.readonly(prefix + '/i2c_id', 'i2c_id', offset, 1)
    t.flags(prefix + '/i2c_id', offset, 1,
            [('i2c_line_mux', 0, 4), ('hw_engine_id', 4, 3), ('hw_capable', 7, 1)])


def _voltage(t: Table) -> None:
    p, index = 4, 0
    while p < t.end - t.base:
        size = t.num(p + 2, 2)
        if size < 4:
            raise BiosError('Voltage object size is smaller than its header')
        t.check(p, size)
        mode, prefix = t.num(p + 1), f'objects/{index}/'
        t.layout(p, '1:!voltage_type 1:!voltage_mode 2:!object_size', prefix)
        if mode in (0, 4):
            if size < 12:
                raise BiosError('Truncated GPIO voltage object')
            t.layout(p + 4, '1:gpio_control_id 1:!gpio_entry_num 1:phase_delay_us 1:reserved 4:gpio_mask_val', prefix)
            count = t.num(p + 5)
            if 12 + 6 * count != size:
                raise BiosError('GPIO voltage LUT count disagrees with object size')
            for i in range(count):
                t.layout(p + 12 + 6 * i, '4:voltage_gpio_reg_val 2:voltage_level_mv', prefix + f'lut/{i}/')
        elif mode == 3:
            if size < 12:
                raise BiosError('Truncated I2C voltage object')
            t.layout(p + 4, '1:regulator_id 1:!i2c_id 1:i2c_slave_addr 1:i2c_control_offset 1:i2c_flag 1:i2c_speed 2:reserved', prefix)
            t.flags(prefix + 'i2c_id', p + 5, 1, [('i2c_line_mux', 0, 4), ('hw_engine_id', 4, 3), ('hw_capable', 7, 1)])
            count = (size - 12) // 4
            for i in range(count):
                off = p + 12 + 4 * i
                t.layout(off, '2:i2c_reg_index 2:i2c_reg_data', prefix + f'lut/{i}/')
            t.unknown(p + 12 + count * 4, (size - 12) % 4, prefix + 'terminator')
        elif mode == 7:
            if size != 12:
                raise BiosError('Invalid SVID2 voltage object size')
            t.layout(p + 4, '2:!loadline_psi0 1:SVDGpioId 1:SVCGpioId 4:Reserved', prefix)
            t.flags(prefix + 'loadline_psi0', p + 4, 2,
                    [('offset_trim', 0, 2), ('loadline_slope', 2, 3), ('PSI1', 5, 1),
                     ('PSI0_enable', 6, 1), ('PSI0_VID', 7, 8)])
        elif mode in (16, 17, 18):
            if size < 12:
                raise BiosError('Truncated leakage voltage object')
            t.layout(p + 4, '1:LeakageCntlId 1:!LeakageEntryNum 2:Reserved 4:MaxVoltageLevel', prefix)
            count = t.num(p + 5)
            if size != 12 + 6 * count:
                raise BiosError('Leakage LUT count disagrees with object size')
            for i in range(count):
                t.layout(p + 12 + 6 * i, '2:VoltageLevel 2:VoltageId 2:LeakageId', prefix + f'lut/{i}/')
        elif mode == 9 and size == 8:
            t.layout(p + 4, '1:!merged_powerrail_type 3:reserved', prefix)
        elif mode == 8 and size == 68:
            for i in range(8):
                t.layout(p + 4 + i * 8, '4:DPMSclk 2:VAdjOffset 1:!DPMTblVIndex 1:!DPMState', prefix + f'dpm/{i}/')
        else:
            t.unknown(p + 4, size - 4, prefix + 'unparsed')
        p += size
        index += 1


_DEVICE_FLAGS = [('CRT1_INDEX', 0, 1), ('LCD1_SUPPORT', 1, 1), ('TV1_INDEX', 2, 1),
    ('DFP1_SUPPORT', 3, 1), ('CRT2_INDEX', 4, 1), ('LCD2_SUPPORT', 5, 1),
    ('DFP6_SUPPORT', 6, 1), ('DFP2_SUPPORT', 7, 1), ('CV_SUPPORT', 8, 1),
    ('DFP3_SUPPORT', 9, 1), ('DFP4_SUPPORT', 10, 1), ('DFP5_SUPPORT', 11, 1)]


def _display(t: Table) -> None:
    t.check(0, 18)
    t.readonly('device_tag', 'device_tag', 4, 2)
    t.flags('device_tag', 4, 2, _DEVICE_FLAGS, editable=False)
    names = ['connectors', 'routers', 'encoders', 'protection', 'paths', 'misc']
    for section, pointer_slot in zip(names, range(6, 18, 2)):
        pointer = t.num(pointer_slot, 2)
        t.readonly(section + '/offset', section + ' offset', pointer_slot, 2)
        if not pointer:
            continue
        t.check(pointer, 4)
        count = t.num(pointer)
        if section == 'paths':
            t.layout(pointer, '1:!NumOfDispPath 1:!Version 2:Padding', 'paths/')
            cursor = pointer + 4
            for i in range(count):
                prefix = f'paths/{i}/'
                size = t.num(cursor + 2, 2)
                if size < 8 or size % 2:
                    raise BiosError('Invalid display path length')
                t.check(cursor, size)
                t.layout(cursor, '2:!DeviceTag 2:!Size 2:!connector_object_id 2:!object_id_template', prefix)
                for j in range((size - 8) // 2):
                    t.readonly(prefix + f'GraphicObjIds/{j}', 'encoder_object_id', cursor + 8 + 2*j, 2)
                cursor += size
            continue
        t.layout(pointer, '1:!NumberOfObjects 3:Padding', section + '/')
        t.check(pointer + 4, count * 8)
        for i in range(count):
            cursor, prefix = pointer + 4 + 8*i, f'{section}/{i}/'
            object_name = 'connector_object_id' if section == 'connectors' else 'encoder_object_id' if section == 'encoders' else 'object_id_template'
            t.layout(cursor, f'2:!{object_name} 2:!SrcDstTableOffset 2:!RecordOffset 2:Reserved', prefix)
            srcdst = t.num(cursor + 2, 2)
            if srcdst:
                for direction in ('sources', 'destinations'):
                    n = t.num(srcdst)
                    t.readonly(prefix + direction + '/count', 'num_of_objs', srcdst, 1)
                    t.check(srcdst + 1, 2*n)
                    for j in range(n):
                        object_offset = srcdst + 1 + j*2
                        object_type = t.num(object_offset, 2) >> 12
                        object_name = {1: 'object_id_template', 2: 'encoder_object_id', 3: 'connector_object_id'}.get(object_type, 'object_ids')
                        t.readonly(prefix + direction + f'/{j}', object_name, object_offset, 2)
                    srcdst += 1 + n*2
            record = t.num(cursor + 4, 2)
            ordinal = 0
            while record and t.num(record) != 255:
                kind, size = t.num(record), t.num(record + 1)
                if size < 2:
                    raise BiosError('Display record size is smaller than its header')
                t.check(record, size)
                _record(t, prefix + f'records/{ordinal}/', record, kind, size)
                record += size
                ordinal += 1


def _record(t: Table, prefix: str, p: int, kind: int, size: int) -> None:
    t.layout(p, '1:!record_type 1:!record_size', prefix)
    if kind == 1 and size == 4:
        _i2c(t, prefix.rstrip('/'), p + 2)
        t.add(prefix + 'i2c_slave_addr', 'i2c_slave_addr', p + 3, 1)
    elif kind == 2 and size == 4:
        t.layout(p + 2, '1:pin_id 1:plugin_pin_state', prefix, descriptions={
            'pin_id': 'Logical GPIO identifier for this hot-plug detection signal. Match it to GPIO_ID in GPIO_Pin_LUT to find the register index and bit position.',
            'plugin_pin_state': 'GPIO signal state that indicates a connected display.',
        })
    elif kind == 3 and size == 4:
        t.readonly(prefix + 'connector_caps', 'connector_caps', p + 2, 2)
        t.flags(prefix + 'connector_caps', p + 2, 2,
                [('internal_display_checked', 0, 1), ('internal_backlight_checked', 1, 1)])
    elif kind == 4:
        if size < 4:
            raise BiosError('Truncated display device tag record')
        t.layout(p + 2, '1:!NumberOfDevice 1:Reserved', prefix)
        count = t.num(p + 2)
        if size != 4 + 8*count:
            t.unknown(p + 4, size - 4, prefix + 'inconsistent_tags')
            return
        for i in range(count):
            t.layout(p + 4 + i*8, '4:ACPIDeviceEnum 2:!device_tag 2:Padding', prefix + f'tags/{i}/')
    elif kind == 20 and size in (4, 6):
        width = size - 2
        t.readonly(prefix + 'encodercaps', 'encodercaps', p + 2, width)
        t.flags(prefix + 'encodercaps', p + 2, width,
                [('HBR2__MST_enable', 0, 1), ('HBR2_enable', 1, 1),
                 ('HDMI6GBPS_enable', 2, 1), ('HBR3_enable', 3, 1)])
    elif kind == 10 and size == 8:
        t.layout(p + 2, '4:StrengthControl 2:Padding', prefix)
    elif kind == 11 and size == 8:
        t.layout(p + 2, '2:MaxPixClk 1:FlowCntlGpioId 1:SwapCntlGpioId 1:ConnectedDvoBundle 1:Padding', prefix)
    elif kind == 7 and size == 4:
        t.layout(p + 2, '1:GPIOID 1:ActiveState', prefix)
    elif kind == 12 and size == 30:
        _dtd(t, prefix + 'timing/', p + 2)
    else:
        t.unknown(p + 2, size - 2, prefix + 'unparsed')


def _dtd(t: Table, prefix: str, p: int, *, standard_vesa: bool = False) -> None:
    t.check(p, 28)
    t.layout(p, '''2:pixclk 2:h_active 2:h_blanking_time 2:v_active
        2:v_blanking_time 2:h_sync_offset 2:h_sync_width 2:v_sync_offset
        2:v_syncwidth 2:image_h_size 2:image_v_size 1:h_border 1:v_border
        2:!miscinfo 1:!mode_num''', prefix)
    add_refresh = t.add if standard_vesa else t.readonly
    add_refresh(prefix + 'refresh_rate', 'refresh_rate', p + 27, 1)
    t.flags(prefix + 'miscinfo', p + 24, 2,
            [(name, bit, 1) for bit, name in enumerate(('HORIZONTAL_CUTOFF',
             'HSYNC_POLARITY', 'VSYNC_POLARITY', 'VERTICAL_CUTOFF',
             'H_REPLICATIONBY2', 'V_REPLICATIONBY2', 'COMPOSITESYNC',
             'INTERLACE', 'DOUBLECLOCK', 'RGB888'))])


def _lcd(t: Table) -> None:
    t.check(0, 78)
    _dtd(t, 'timing/', 4)
    t.layout(32, '''2:!ExtInfoTableOffset 1:!supported_refresh_rate 1:MinRefreshRateForDRR
        4:Reserved0 1:!lcd_misc 1:PanelDefaultRefreshRate 1:PanelIdentification
        1:SS_Id 2:LCDVenderID 2:LCDProductID 1:!lcd_panel_special_handling_cap
        1:!PanelInfoSize 2:BacklightPWM 1:PowerSequenceDIGONtoDE_in4Ms
        1:PowerSequenceDEtoVARY_BL_in4Ms 1:PowerSequenceVARY_BLtoDE_in4Ms
        1:PowerSequenceDEtoDIGON_in4Ms 1:OffDelay_in4Ms
        1:PowerSequenceVARY_BLtoBLON_in4Ms 1:PowerSequenceBLONtoVARY_BL_in4Ms
        1:Reserved1 1:DPCD_eDP_CONFIGURATION_CAP 1:DPCD_MAX_LINK_RATE
        1:DPCD_MAX_LANE_COUNT 1:DPCD_MAX_DOWNSPREAD 2:MaxPclkFreqInSingleLink
        1:eDPToLVDSRxId 1:!LcdReservd 8:Reserved''')
    t.flags('supported_refresh_rate', 34, 1,
            [(name, bit, 1) for bit, name in ((2, '_30Hz'), (3, '_40Hz'),
             (4, '_50Hz'), (5, '_60Hz'), (6, '_48Hz'))])
    t.flags('lcd_misc', 40, 1,
            [('dual_link', 0, 1), ('FPDI', 1, 1), ('grey_level', 2, 2), ('color_depth', 4, 3)])
    t.flags('special_handling', 48, 1,
            [('read_edid', 0, 1), ('drr_supported', 1, 1), ('is_edp', 2, 1),
             ('color_depth', 4, 3), ('random_dither', 7, 1)])
    extra = t.num(32, 2)
    if extra:
        t.check(extra, 1)
        t.unknown(extra, t.end - t.base - extra, 'extended_info')
    t.unknown(78, t.end - t.base - 78)


def _gpio_i2c(t: Table) -> None:
    size = t.end - t.base - 4
    if size % 27:
        raise BiosError('GPIO I2C table length is not a whole number of assignments')
    for i in range(size // 27):
        p, prefix = 4 + i*27, f'assignments/{i}/'
        t.layout(p, '''2:ClkMaskRegisterIndex 2:ClkEnRegisterIndex 2:ClkY_RegisterIndex
            2:ClkA_RegisterIndex 2:DataMaskRegisterIndex 2:DataEnRegisterIndex
            2:DataY_RegisterIndex 2:DataA_RegisterIndex 1:!i2c_id
            1:ClkMaskShift 1:ClkEnShift 1:ClkY_Shift 1:ClkA_Shift
            1:DataMaskShift 1:DataEnShift 1:DataY_Shift 1:DataA_Shift
            1:Reserved1 1:Reserved2''', prefix)
        t.flags(prefix + 'i2c_id', p + 16, 1,
                [('i2c_line_mux', 0, 4), ('hw_engine_id', 4, 3), ('hw_capable', 7, 1)])


def _small(t: Table, index: int, version: tuple[int, int]) -> None:
    size = t.end - t.base
    if index == 3 and version == (1, 2):
        if (size - 4) % 28:
            raise BiosError('VESA timing array has an incomplete DTD')
        for i in range((size - 4) // 28):
            _dtd(t, f'timings/{i}/', 4 + i*28, standard_vesa=True)
    elif index == 10 and version == (1, 1):
        _gpio_i2c(t)
    elif index == 11 and version == (1, 5):
        if (size - 4) % 8:
            raise BiosError('Invalid firmware VRAM reservation array')
        for i in range((size - 4) // 8):
            t.layout(4 + i*8, '4:StartAddrUsedByFirmware 2:FirmwareUseInKb 2:FBUsedByDrvInKb', f'reservations/{i}/')
    elif index == 12 and version == (1, 1):
        if (size - 4) % 4:
            raise BiosError('Invalid GPIO pin LUT length')
        for i in range((size - 4) // 4):
            # Linux radeon_atombios.c: radeon_lookup_gpio and radeon_atom_get_hpd_info_from_gpio.
            t.layout(4 + 4*i, '2:GpioPin_AIndex 1:GpioPinBitShift 1:!GPIO_ID', f'pins/{i}/',
                     descriptions={
                         'GpioPin_AIndex': 'GPIO register index in 32-bit words. Multiply by 4 to obtain the register byte address; this is not an offset within the ROM.',
                         'GpioPinBitShift': 'Bit position of the GPIO signal within its register. The bit mask is 1 shifted left by this value.',
                         'GPIO_ID': 'Logical GPIO identifier used by display and other BIOS records to reference this pin assignment. Hot-plug channel identification also depends on the register and bit position.',
                     })
    elif index == 19 and version == (1, 1) and size == 5:
        _i2c(t, 'I2cId', 4)
    elif index == 26 and version == (3, 1):
        if (size - 4) % 12:
            raise BiosError('Invalid internal spread spectrum array')
        for i in range((size - 4) // 12):
            p, prefix = 4 + i*12, f'assignment/{i}/'
            t.layout(p, '4:TargetClockRange 2:percentage 2:rate 1:!ClockIndication 1:!spread_spectrum 2:Reserved', prefix)
            t.flags(prefix + 'spread_spectrum', p + 9, 1,
                    [('centre', 0, 1), ('external', 1, 1), ('PLL', 2, 2), ('div_by_1000', 4, 1)])
    elif index == 8 and version == (2, 1):
        t.layout(4, '1:!SclkEntryNum 1:!SMUVer 1:SharePowerSource 1:Reserved')
        count = t.num(4)
        if size != 8 + count*12:
            raise BiosError('SMU SCLK range count disagrees with table size')
        for i in range(count):
            t.layout(8 + i*12, '4:MaxSclkFreq 1:Vco_setting 1:Postdiv 2:ucFcw_pcc 2:ucFcw_trans_upper 2:ucRcw_trans_lower', f'ranges/{i}/')
    elif index == 14 and version in ((2, 1), (2, 3)):
        t.layout(4, '''1:!minor 1:!major 1:max_shader_engines 1:max_tile_pipes
            1:max_cu_per_sh 1:max_sh_per_se 1:max_backends_per_se 1:max_texture_channel_caches''')
        if version == (2, 3):
            t.layout(12, '2:HiLoLeakageThreshold 2:!EdcDidtLoDpm7TableOffset 2:!EdcDidtHiDpm7TableOffset 6:Reserverd')
        elif size > 12:
            t.unknown(12, size - 12)
    else:
        t.unknown(4, size - 4)


def parse(image: Image, fields: Fields) -> None:
    _board(image, fields)
    for table in image.tables:
        if table['kind'] != 'data' or table['index'] in (15, 28):
            continue
        index = table['index']
        prefix = {4: 'firmware', 22: 'display', 32: 'voltage', 6: 'display/lcd'}.get(index, f'board/tables/{index}')
        t = Table(image, fields, table, prefix, table_name(table))
        t.layout(0, '2:!structuresize 1:!format_revision 1:!content_revision', 'header/')
        version = table['format'], table['revision']
        if index == 4 and version == (2, 2):
            _firmware(t)
        elif index == 22 and version == (1, 3):
            _display(t)
        elif index == 32 and version == (3, 1):
            _voltage(t)
        elif index == 6 and version == (1, 3):
            _lcd(t)
        else:
            _small(t, index, version)


def table_name(table: dict) -> str:
    """GCN reuses several legacy data-table directory slots."""
    names = {8: 'SMU_Info', 14: 'GFX_Info', 16: 'GPUVirtualizationInfo'}
    if table['kind'] == 'data':
        return names.get(table['index'], table['name'])
    return table['name']


def _reference_state(fields) -> tuple:
    targets = {'I2C': {}, 'GPIO': {}}
    references = {'I2C': {}, 'GPIO': {}}
    gpio_names = {'pin_id', 'GPIOID', 'FlowCntlGpioId', 'SwapCntlGpioId'}
    for field in fields:
        path, name, value = field['path'], field['name'], field['value']
        if path.startswith('board/tables/10/assignments/') and path.endswith('/i2c_id'):
            targets['I2C'][path] = value
        elif path.startswith('board/tables/12/pins/') and name == 'GPIO_ID':
            targets['GPIO'][path] = value
        elif name == 'i2c_id':
            references['I2C'][path] = value
        elif path.startswith('display/') and name in gpio_names:
            references['GPIO'][path] = value
    return targets, references


def has_references(fields: Iterable[dict]) -> bool:
    """Whether any field can affect the outcome of validate_edits."""
    return any(entries for families in _reference_state(fields) for entries in families.values())


def _reference_errors(targets, references):
    errors = set()
    for family, entries in targets.items():
        by_value = {}
        for path, value in entries.items():
            for previous in by_value.get(value, []):
                errors.add((family, 'duplicate', previous, path, value))
            by_value.setdefault(value, []).append(path)
        for path, value in references[family].items():
            if value not in by_value:
                errors.add((family, 'dangling', path, None, value))
    return errors


def validate_edits(before_fields: Iterable[dict], after_fields: Iterable[dict]) -> None:
    """Reject new I2C/GPIO reference failures without rewriting existing ROM bugs.

    Both inputs must be discovered from bytes. The raw ID descriptors then
    include edits made through any of their overlapping bitfield aliases.
    """
    original = _reference_errors(*_reference_state(before_fields))
    proposed = _reference_errors(*_reference_state(after_fields))
    introduced = proposed - original
    if introduced:
        family, kind, path, target, value = min(introduced, key=lambda error: (error[1] != 'duplicate', str(error)))
        if kind == 'duplicate':
            raise BiosError(f'Duplicate {family} assignment IDs at {path} and {target}')
        raise BiosError(f'Dangling {family} reference {path} targets undefined ID {value:#x}')
