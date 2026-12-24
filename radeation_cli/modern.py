"""Atomfirmware exports, including embedded option ROM instances.

Layouts follow Linux v6.18 drivers/gpu/drm/amd/include/atomfirmware.h.
Signed firmware and flash-container redundancy are preserved without editing.
Everything is read-only except the Navi 10 fields selected by modern_edit.
"""
import base64
import binascii
from collections import deque
import copy
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

from .binary import BiosError, Image
from . import modern_edit
from .gcn import checksum, encode_field, pci_images
from .gcn_fields import Fields

SCHEMA = 'atombios-bios-v3'
REFERENCE = 'https://github.com/torvalds/linux/blob/v6.18/drivers/gpu/drm/amd/include/atomfirmware.h'
_LAYOUTS = json.loads(Path(__file__).with_name('modern_layouts.json').read_text())['layouts']
REASON = 'Read-only modern firmware; signatures and flash-container updates are not implemented'
_NAMES = ('UtilityPipeline', 'Multimedia_Info', 'SMC_DPM_Info', 'SW_DataTable3',
          'FirmwareInfo', 'SW_DataTable5', 'LCD_Info', 'SW_DataTable7', 'SMU_Info',
          'SW_DataTable9', 'SW_DataTable10', 'VRAM_UsageByFirmware', 'GPIO_Pin_LUT',
          'SW_DataTable13', 'GFX_Info', 'PowerPlayInfo', 'SW_DataTable16',
          'SW_DataTable17', 'SW_DataTable18', 'SW_DataTable19', 'SW_DataTable20',
          'SW_DataTable21', 'DisplayObjectInfo', 'IndirectIOAccess', 'UMC_Info',
          'SW_DataTable25', 'SW_DataTable26', 'DCE_Info', 'VRAM_Info',
          'SW_DataTable29', 'IntegratedSystemInfo', 'ASIC_Profiling_Info',
          'VoltageObject_Info', 'SW_DataTable33', 'SW_DataTable34')


def _instances(data):
    # Flash dumps can contain multiple distinct, valid ROMs. Report every
    # validated aligned instance; no primary/backup selection is inferred.
    if data[:2] == b'\x55\xaa':
        offsets = [0]
    elif data[:4] == b'\xaa\x55\xaa\x55':
        offsets = range(0, len(data) - 511, 512)
    else:
        return []
    result = []
    for offset in offsets:
        if data[offset:offset + 2] != b'\x55\xaa':
            continue
        try:
            image = Image(data[offset:])
            if tuple(image.span(image.header + 2, 2)) not in ((2, 2), (2, 3)):
                continue
            masters = [image.u16(image.header + slot) for slot in (30, 32)]
            if not masters[1] or any(master and image.span(master + 2, 2) != b'\x02\x01'
                                     for master in masters):
                continue
            firmware = image.table('data', 4)
            if firmware['format'] != 3:
                continue
            images = pci_images(data[offset:])
            legacy_end = images[0]['size']
            if images[0]['code_type'] != 0:
                continue
            ranges = [(image.header, image.u16(image.header))]
            for slot in (30, 32):
                master = image.u16(image.header + slot)
                if master:
                    ranges.append((master, image.u16(master)))
            ranges.extend((t['offset'], t['size']) for t in image.tables)
            if any(start + size > legacy_end for start, size in ranges):
                continue
        except BiosError:
            continue
        chain_size = images[-1]['offset'] + images[-1]['size']
        result.append((offset, Image(data[offset:offset + chain_size]), images))
    return result


def supports(data) -> bool:
    return bool(_instances(data))


def _decode(image, base, fields) -> None:
    prefix = f'roms/{base:x}'

    def add(group, name, offset, size, description=None, unit=None, kind='int', *, low=0, bits=None):
        field = fields.add(f'{prefix}/{group}/{name}', group, name, base + offset,
                           size, editable=False, reason=REASON, kind=kind, unit=unit,
                           low=low, bits=bits,
                           description=description or f'{name} as stored in atomfirmware {group}; reserved bits retain their raw encoding.')
        if name in ('memory_type', 'vram_type'):
            field['choices'] = [dict(value=value, label=label) for value,label in
                                ((0x50,'GDDR5'),(0x60,'HBM2'),(0x61,'HBM2E'),
                                 (0x70,'GDDR6'),(0x80,'HBM3'),(0x81,'HBM3E'))]
            field['description'] += ' AMD atom_dgpu_vram_type encoding; unknown values remain numeric.'
        return field

    def layout(table, minimum, members) -> None:
        if table['size'] < minimum:
            raise BiosError(f"Truncated modern {table['name']} {table['format']}.{table['revision']}")
        for name, relative, size, unit, description in members:
            add(table['name'], name, table['offset'] + relative, size, description, unit)

    header = image.header
    if image.u16(header) < 40:
        raise BiosError('Truncated atomfirmware ROM header')
    for name, relative, size in [('subsystem_vendor_id',24,2),('subsystem_id',26,2),
                                ('pspdirtableoffset',36,4)]:
        add('ROM_Header', name, header + relative, size)
    for name, relative, size in [('vendor_id',4,2),('device_id',6,2),('revision',12,1)]:
        add('PCI', name, image.pcir + relative, size)
    for name, pointer in [('bios_part_number', 0x6e), ('boot_message', header + 16)]:
        start = image.u16(pointer)
        if not start:
            continue
        limit = min(header, image.pcir, image.image_size)
        if not 0x70 <= start < limit:
            raise BiosError(f'Invalid modern {name} string pointer')
        end = image.data.find(b'\0', start, limit)
        if end < 0:
            raise BiosError(f'Unterminated modern {name} string before ROM header/PCIR')
        add('ROM_Header', name, start, end - start + 1,
            f'NUL-terminated {name.replace("_", " ")} addressed by the ROM-relative u16 pointer at {pointer:#x}; bounded before the ATOM header and PCIR.',
            kind='string')
    for table in image.tables:
        if table['kind'] != 'data':
            continue
        index, fmt, rev = table['index'], table['format'], table['revision']
        table = dict(table, name=_NAMES[index] if index < len(_NAMES) else f'Data_{index}')
        if index == 32 and (fmt, rev) == (4, 2):
            cursor, end, number = table['offset'] + 4, table['offset'] + table['size'], 0
            while cursor < end:
                if cursor + 4 > end:
                    raise BiosError('Truncated modern voltage object header')
                size = image.u16(cursor + 2)
                if size < 4 or cursor + size > end:
                    raise BiosError('Invalid modern voltage object size')
                if image.span(cursor + 1, 1)[0] == 7:
                    if size != 12:
                        raise BiosError('Invalid modern SVID2 voltage object size')
                    group = f'VoltageObject_Info/objects/{number}'
                    voltage_type = add(group, 'voltage_type', cursor, 1,
                                       'atom_voltage_type stored rail identifier; unknown values remain numeric.')
                    voltage_type['choices'] = [dict(value=value, label=label) for value, label in
                                               ((1, 'VDDC'), (2, 'MVDDC'), (3, 'MVDDQ'),
                                                (4, 'VDDCI'), (5, 'VDDGFX'), (6, 'PCC'),
                                                (7, 'MVPP'), (8, 'LEDDPM'), (9, 'PCC_MVDD'),
                                                (10, 'PCIE_VDDC'), (11, 'PCIE_VDDR'))]
                    add(group, 'voltage_mode', cursor + 1, 1,
                        'atom_voltage_object_header_v4.voltage_mode; 7 identifies SVID2.')
                    add(group, 'object_size', cursor + 2, 2,
                        'atom_voltage_object_header_v4.object_size, including the four-byte header.', 'bytes')
                    for name, low, bits in [('offset_trim', 0, 2), ('loadline_slope', 2, 3)]:
                        add(group, name, cursor + 4, 1,
                            f'{name} stored encoding in atom_svid2_voltage_object_v4.loadline_psi1 bits {low}..{low + bits - 1}, as decoded by Red BIOS Editor. No physical voltage conversion is inferred.',
                            low=low, bits=bits)
                cursor += size
                number += 1
        structure_prefix = {8:'atom_smu_info', 14:'atom_gfx_info', 27:'atom_display_controller_info'}.get(index)
        structure = f'{structure_prefix}_v{fmt}_{rev}'
        definition = next((item for item in _LAYOUTS if item['struct'] == structure), None)
        if definition and table['size'] >= definition['size']:
            for member in definition['fields']:
                name = member['name']
                unit = '10 kHz' if name.endswith('_10khz') else '10 Hz' if name.endswith('_10hz') else None
                description = member['description'] or f'{structure}.{name}: unsigned stored encoding.'
                field = add(table['name'], name, table['offset'] + member['offset'], member['size'], description, unit)
                field['definition'] = dict(structure=structure, member=name, relative_offset=member['offset'])
        if index == 4 and fmt == 3 and rev in (1, 2, 3, 4, 5):
            members = [('firmware_revision',4,4,None,'Firmware revision encoding.'),
                       ('firmware_capability',16,4,'bitmask','Firmware capability flags; unknown bits remain raw.'),
                       ('bios_scratch_reg_startaddr',24,4,'dword register address','First BIOS scratch register dword address.'),
                       ('mem_module_id',36,1,None,'Selected memory module identifier.'),
                       ('coolingsolution_id',37,1,None,'Cooling solution identifier: 0 air, 1 liquid.'),
                       ('mc_baseaddr_high',40,4,None,'High 32 bits of memory-controller base address.'),
                       ('mc_baseaddr_low',44,4,None,'Low 32 bits of memory-controller base address.')]
            if rev <= 4:
                members += [('bootup_sclk',8,4,'10 kHz','Boot engine clock; this is a startup value, not a boost limit.'),
                            ('bootup_mclk',12,4,'10 kHz','Boot memory clock; this is a startup value, not a boost limit.'),
                            ('main_call_parser_entry',20,4,'ROM address','Direct address of main parser call in VBIOS.')]
                for n, pos in [('vddc',28),('vddci',30),('mvddc',32),('vddgfx',34)]:
                    members.append((f'bootup_{n}',pos,2,'mV',f'Boot {n} voltage in millivolts.'))
            else:
                members += [('fw_protect_region_size',20,4,'KiB','Write-protected framebuffer region reserved by firmware.'),
                            ('hw_blt_mode',38,1,None,'Hardware BLT mode: 0 DMA PIO, 1 lite SDMA, 2 PCI I/O.')]
            if rev >= 2:
                for n, pos in [('board_i2c_feature_id',48),('board_i2c_feature_gpio_id',49),('board_i2c_feature_slave_addr',50)]:
                    members.append((n,pos,1,None,None))
                if rev <= 4:
                    members += [('bootup_mvddq',52,2,'mV','Boot memory I/O voltage.'),('bootup_mvpp',54,2,'mV','Boot memory programming voltage.'),
                                ('zfbstartaddr',56,4,'16 MiB','Zero-framebuffer start address encoding.')]
            if rev >= 3:
                members.append(('pplib_pptable_id',60,4,None,'When nonzero the driver selects its own PowerPlay table instead of the VBIOS table.'))
            if rev >= 4:
                members += [('ras_rom_i2c_slave_addr',51,1,None,None),('maco_pwrlimit',76,4,'mW','BOMACO mode power limit.'),
                            ('usb_pwrlimit',80,4,'mW','Power limit with USB enabled.'),('fw_reserved_size',84,4,'KiB','Additional framebuffer firmware reservation.')]
                if rev == 4:
                    members += [('mvdd_ratio',64,4,'1/1000','Memory power-rail voltage divided by SVI2 output, multiplied by 1000.'),
                                ('pspbl_init_done_reg_addr',88,4,None,None),('pspbl_init_done_value',92,4,None,None),
                                ('pspbl_init_done_check_timeout',96,4,'us','PSP bootloader initialization polling timeout.')]
                    for n,pos in [('vddgfx',68),('vddc',70),('mvddc',72),('vddci',74)]:
                        members.append((f'hw_bootup_{n}',pos,2,'mV','Hardware boot voltage selected by board straps.'))
                else:
                    members += [('spi_rom_size',100,4,None,'GPU SPI ROM size encoding.'),('support_dev_in_objinfo',104,2,'bitmask',None),('disp_phy_tunning_size',106,2,'bytes',None)]
            layout(table, {1:72,2:72,3:72,4:108,5:172}[rev], members)
        if index == 24 and (fmt, rev) in ((3,1),(3,2),(3,3),(4,0)):
            members = [(n,24+i,1,None,d) for i,(n,d) in enumerate([
                ('umcip_min_ver','UMC IP minor version.'),('umcip_max_ver','UMC IP major version.'),
                ('vram_type','Memory type enumeration.'),('umc_config','UMC configuration flags; unknown bits remain raw.')])]
            members.append(('mem_refclk_10khz',28,4,'10 kHz','Memory reference clock.'))
            if fmt == 3:
                members += [('ucode_rom_startaddr',8,4,'ROM address','Memory-controller microcode start address.'),
                            ('ucode_length',12,4,'bytes','Memory-controller microcode length.'),
                            ('umc_reg_init_offset',16,2,'table-relative offset','UMC initialization register block offset.'),
                            ('customer_ucode_name_offset',18,2,'table-relative offset',None),
                            ('mclk_ss_percentage',20,2,None,'Memory clock spread-spectrum percentage encoding.'),
                            ('mclk_ss_rate_10hz',22,2,'10 Hz','Memory clock spread-spectrum rate.')]
                if rev <= 2:
                    members.append(('ucode_version',4,4,None,'Memory-controller microcode version.'))
                if rev >= 2:
                    members += [(f'pstate_uclk_10khz/{i}',32+4*i,4,'10 kHz','Memory-controller P-state clock.') for i in range(4)]
                    members += [('umcgoldenoffset',48,2,'table-relative offset',None),('densitygoldenoffset',50,2,'table-relative offset',None)]
                if rev == 3:
                    members += [('umc_config1',52,4,'bitmask','Additional UMC configuration flags.'),('bist_data_startaddr',56,4,None,'BIST data start address.')]
            else:
                members += [('umc_config1',52,4,'bitmask','Additional UMC configuration flags.'),('channel_num',64,1,None,'Memory channel count.'),('channel_width',65,1,None,'Memory channel width encoding.')]
            layout(table, {(3,1):32,(3,2):52,(3,3):68,(4,0):84}[(fmt,rev)],members)
        if index == 28 and (fmt, rev) in ((2,3),(2,4),(2,5),(3,0)):
            members = [(n,20+i,1,None,d) for i,(n,d) in enumerate([
                ('vram_module_num','Number of memory module records.'),('umcip_min_ver','UMC IP minor version.'),
                ('umcip_max_ver','UMC IP major version.'),('mc_phy_tile_num','Memory-controller PHY tile count.')])]
            if fmt == 3:
                members += [(n,24+i,1,None,None) for i,n in enumerate(['memory_type','channel_num','channel_width'])]
                members += [(n,28+i*4,4,None,None) for i,n in enumerate(['channel_enable','channel1_enable','feature_enable','feature1_enable','hardcode_mem_size'])]
            layout(table,64 if fmt == 3 else 24,members)
            count = image.span(table['offset']+20,1)[0]
            cursor = table['offset'] + (64 if fmt == 3 else 24)
            for module in range(count):
                if fmt == 3:
                    length, minimum = 68, 68
                    spec=[('density',0,1,None),('tunningset_id',1,1,None),('ext_memory_id',2,1,None),('dram_vendor_id',3,1,None),('dram_size_per_ch',12,4,None)]
                    pn, pnsize = 28,40
                elif rev in (3,4):
                    if cursor+22>table['offset']+table['size']:
                        raise BiosError('VRAM module header exceeds its table')
                    length, minimum = image.u16(cursor+20), 33 if rev==3 else 41
                    spec=[('memory_size',0,4,'MiB'),('channel_enable',4,4,'bitmask'),('max_mem_clk',8,4,'10 kHz'),('mem_voltage',18,2,'mV')]
                    spec += [(n,22+i,1,None) for i,n in enumerate(['ext_memory_id','memory_type','channel_num','channel_width','density','tunningset_id','vender_rev_id','refreshrate'])]
                    pn,pnsize=(32,20) if rev==3 else (40,20)
                else:
                    if cursor+12>table['offset']+table['size']:
                        raise BiosError('VRAM module header exceeds its table')
                    length,minimum=image.u16(cursor+10),45
                    spec=[('memory_size',0,4,'MiB'),('channel_enable',4,4,'bitmask'),('mem_voltage',8,2,'mV')]
                    spec += [(n,12+i,1,None) for i,n in enumerate(['ext_memory_id','memory_type','channel_num','channel_width','density','tunningset_id'])]
                    spec += [('vender_rev_id',26,1,None),('refreshrate',27,1,None)]
                    pn,pnsize=44,40
                if length<minimum or cursor+length>table['offset']+table['size']:
                    raise BiosError('Invalid modern VRAM module size')
                for n,pos,size,unit in spec:
                    add(f'VRAM_Info/modules/{module}',n,cursor+pos,size,unit=unit)
                add(f'VRAM_Info/modules/{module}','dram_pnstring',cursor+pn,min(pnsize,length-pn),'Memory chip part number (bounded by the stored module size).',kind='string')
                cursor += length


_ENTRY_CONTEXT = dict(data_block=0, reg_block=0, fb_base=0, quotient=0, remainder=0, io_mode=0)


@dataclass(frozen=True)
class _Analysis:
    """Command analysis that holds for every ROM of this size with these bytes at these offsets."""
    size: int
    dependencies: tuple[tuple[int, bytes], ...]
    bytecode_complete: bool
    coverage: dict
    functions: tuple[tuple[int, tuple[str, ...]], ...]
    reads: tuple  # RomRead items; their source_sha256 is that of the ROM analyzed first.

    def covers(self, rom: bytes) -> bool:
        return len(rom) == self.size and all(rom.startswith(raw, offset) for offset, raw in self.dependencies)


def _dependencies(image, reads) -> tuple[tuple[int, bytes], ...]:
    """Return every byte the analysis read.

    Image reads the signature, PCIR, ATOM header, directories and table headers. The decompiler reads the command
    tables. The meaning analysis reads only through its rom_value(), which records every read; one that fails depends
    on the ROM size alone. Only the checksum diagnostic and the ROM hash use other bytes, and neither is in the result.
    """
    header = image.header
    spans = {(0, 2), (0x18, 2), (0x48, 2), (image.pcir, 0x16), (header, image.u16(header))}
    for slot in (30, 32):
        master = image.u16(header + slot)
        if master:
            spans.add((master, image.u16(master)))
    spans.update((t['offset'], t['size'] if t['kind'] == 'command' else 4) for t in image.tables)
    spans.update((read.rom_offset, read.size) for read in reads)
    return tuple((offset, image.data[offset:offset + size]) for offset, size in sorted(spans))


# Edits rarely touch the bytes that command tables use, so an edited ROM shares its source's analysis.
_analyses: deque[_Analysis] = deque(maxlen=4)


def _analyze(image) -> _Analysis:
    rom = image.data
    for known in tuple(_analyses):
        if known.covers(rom):
            return known
    from .atom_decompile import decompile_rom
    from .atom_meaning import analyze_rom_reads
    program = decompile_rom(rom)
    meaning = analyze_rom_reads(program, rom=rom, max_steps=100, entry_context=_ENTRY_CONTEXT)
    result = _Analysis(len(rom), _dependencies(image, meaning.reads), program.complete, program.coverage,
                       meaning.functions, meaning.reads)
    _analyses.append(result)
    return result


_analyze.cache_clear = _analyses.clear


def _decompiler(image, base, fields) -> dict:
    try:
        analysis = _analyze(image)
    except BiosError as error:
        return dict(available=False, reason=str(error))
    digest = hashlib.sha256(image.data).hexdigest()
    used = {base + offset for read in analysis.reads for offset in range(read.rom_offset, read.rom_offset + read.size)}
    consumed = [field for field in fields.items if base <= field['offset'] < base + len(image.data)
                and not used.isdisjoint(range(field['offset'], field['offset'] + field['size']))]
    reads = []
    for read in analysis.reads:
        source = read.source
        start, end = base + read.rom_offset, base + read.rom_offset + read.size
        entry = dict(source=source.key, source_sha256=digest, rom_offset=start, size=read.size, raw=read.raw,
                     value=read.value, containers=list(read.containers), purpose=read.purpose, claim=read.claim,
                     id=read.key, relative_rom_offset=read.rom_offset, offset=start,
                     instruction_offset=base + source.rom_offset, table_index=source.table_index)
        reads.append(entry)
        for field in consumed:
            if field['offset'] < end and start < field['offset'] + field['size']:
                field.setdefault('command_consumers', []).append(dict(
                    table_index=source.table_index, instruction_offset=entry['instruction_offset'],
                    read_offset=start, read_size=read.size, claim=read.claim))
    return dict(available=True, bytecode_complete=analysis.bytecode_complete, analysis_step_limit=100, coverage=dict(analysis.coverage),
                entry_context=dict(_ENTRY_CONTEXT),
                function_analysis=[dict(table_index=index, complete=not limitations, limitations=list(limitations))
                                   for index, limitations in analysis.functions],
                rom_reads=reads, note='Conditional static may-read evidence from the repository decompiler, analyzing each root with the listed public-entry reset context; internal calls can inherit different contexts; offset and rom_offset are absolute source offsets; relative_rom_offset is relative to the embedded ROM chain. Read source_sha256 identifies that chain. Bytecode completeness does not imply semantic analysis completeness. This does not execute hardware or infer SMU policy.')


def export_document(data) -> dict:
    instances = _instances(data)
    if not instances:
        raise BiosError('No supported modern ATOM firmware instance')
    fields, roms, policies = Fields(data), [], []
    for base,image,images in instances:
        _decode(image,base,fields)
        from . import modern_memory
        memory_timings = modern_memory.decode(data,image,base,fields)
        policies.extend(dict(offset=base+t['offset'], size=t['size'], provenance=dict(kind='ATOM master data table',rom_offset=base,table_index=15))
                        for t in image.tables if t['kind']=='data' and t['index']==15)
        tables=[]
        for t in image.tables:
            name = (_NAMES[t['index']] if t['index']<len(_NAMES) else f"Data_{t['index']}") if t['kind']=='data' else t['name']
            tables.append(dict(t,name=name,offset=base+t['offset'],raw_hex=image.span(t['offset'],t['size']).hex()))
        roms.append(dict(offset=base,size=len(image.data),sha256=hashlib.sha256(image.data).hexdigest(),
                         atom_header_offset=base+image.header,
                         pci_images=[dict(t,offset=base+t['offset'],pcir=base+t['pcir']) for t in images],
                         tables=tables,memory_timings=memory_timings,decompiler=_decompiler(image,base,fields)))
    from .powerplay import modern_policy, modern_psp
    policies.extend(modern_psp.discover(data))
    powerplay = modern_policy.decode(data, policies, fields)
    document = dict(format=SCHEMA,backend='independent',read_only=True,read_only_reason=REASON,
                source=dict(sha256=hashlib.sha256(data).hexdigest(),size=len(data),image_base64=base64.b64encode(data).decode()),
                references=[REFERENCE, modern_policy.REFERENCE],roms=roms,powerplay=powerplay,fields=fields.items,
                limitations=['Only explicitly supported table revisions receive named fields; every discovered table is also retained raw.',
                             'Only identified PowerPlay wrapper and SMU versions are decoded; unsupported policy bytes remain raw.',
                             'Multiple embedded ROMs are exported independently without selecting an active instance.'])
    if modern_edit.unlock(data, instances, powerplay, fields.items):
        document['read_only'] = False
        del document['read_only_reason']
        document['limitations'].append(modern_edit.SIGNATURE_NOTE)
        straps_writable = any(f['editable'] for f in fields.items if f['group'] == 'memory_timings')
        for rom in roms:
            for table in rom['memory_timings']:
                table['read_only'] = not straps_writable
    return document


def _all_fields(document):
    """Yield listed fields, then the copies nested in PowerPlay records."""
    yield from document['fields']
    for policy in document['powerplay']:
        for section in policy.get('sections', {}).values():
            for record in section['records']:
                yield from record['fields'].values()


def _locked(document) -> dict:
    """Return the export as it was before any modern field became writable."""
    from . import modern_memory
    from .powerplay import modern_policy
    document = copy.deepcopy(document)
    if not document.get('read_only', True):
        document.update(read_only=True, read_only_reason=REASON)
        document['limitations'].remove(modern_edit.SIGNATURE_NOTE)
        for rom in document['roms']:
            for table in rom['memory_timings']:
                table['read_only'] = True
        for field in _all_fields(document):
            if field['editable']:
                policy = field['path'].startswith('powerplay/')
                field.update(editable=False, reason=modern_policy.REASON if policy else modern_memory.REASON)
    return document


def source_bytes(document) -> bytes:
    source=document.get('source')
    if not isinstance(source,dict):
        raise BiosError('Missing BIOS source identity')
    try:
        data=base64.b64decode(source['image_base64'],validate=True)
    except (KeyError,TypeError,ValueError,binascii.Error) as error:
        raise BiosError('Invalid embedded BIOS image') from error
    if len(data)!=source.get('size') or hashlib.sha256(data).hexdigest()!=source.get('sha256'):
        raise BiosError('Embedded BIOS does not match source identity')
    return data


def _take_edits(document, baseline) -> tuple[dict, dict[str, int]]:
    """Split a document into its unedited form and the requested values."""
    originals = {field['path']: field for field in baseline['fields']}
    edits, restored = {}, {}

    def restore(field, *, nested: bool) -> dict:
        # In memory the nested copies can be the same objects as the listed fields.
        if id(field) in restored:
            return restored[id(field)]
        path, value = field['path'], field['value']
        original = originals.get(path)
        if original is not None and not (value == original['value'] and type(value) is type(original['value'])):
            if not original['editable']:
                raise BiosError(f'{path} is read-only')
            if nested and (path not in edits or edits[path] != value):
                raise BiosError(f'{path} differs from its entry in fields; edit that entry')
            edits[path] = value
            restored[id(field)] = field = dict(field, value=original['value'])
        return field

    def restore_policy(policy) -> dict:
        sections = policy.get('sections', {})
        return policy if sections == {} else dict(policy, sections={
            name: dict(section, records=[
                dict(record, fields={key: restore(field, nested=True) for key, field in record['fields'].items()})
                for record in section['records']])
            for name, section in sections.items()})

    try:
        listed = [restore(field, nested=False) for field in document['fields']]
        document = dict(document, fields=listed, powerplay=[restore_policy(p) for p in document['powerplay']])
    except (KeyError, TypeError, AttributeError) as error:
        raise BiosError('Edit values in a complete modern BIOS export') from error
    return document, edits


def _apply(data: bytes, baseline: dict, edits: dict[str, int]) -> bytes:
    result = bytearray(data)
    for field in baseline['fields']:
        if field['path'] in edits:
            start, end = field['offset'], field['offset'] + field['size']
            # Bitfields share registers, so encode against the bytes edited so far.
            result[start:end], _ = encode_field(field, edits[field['path']], bytes(result[start:end]))
    modern_edit.validate(baseline['fields'], edits)
    return checksum(result, baseline['roms'][0]['pci_images'])


def import_document(document, *, save_mode='lossless', timestamp=None, baseline=None):
    if save_mode!='lossless' or timestamp is not None:
        raise BiosError('Modern BIOS imports support lossless saves only')
    data = source_bytes(document)
    if baseline is None:
        baseline = export_document(data)
    # Exports made before write support have no writable fields and carry no edits.
    if not baseline.get('read_only', True) and document.get('read_only') is False:
        unedited, edits = _take_edits(document, baseline)
        if not _matches_import(unedited, baseline):
            raise BiosError('BIOS source or field metadata changed; edit values only')
        return _apply(data, baseline, edits) if edits else data
    if _matches_import(document, baseline):
        return data
    baseline = _locked(baseline)
    if _matches_import(document, baseline):
        return data
    from .powerplay import modern_policy
    fields = Fields(data)
    descriptor_keys = {'format', 'revision', 'raw_hex', 'sections', 'decoded_sections',
                       'limitations', 'family', 'smu_version', 'supported_smu_version', 'supported_smu_versions'}
    descriptors = [{key: value for key, value in policy.items() if key not in descriptor_keys}
                   for policy in baseline['powerplay']]
    baseline['powerplay'] = modern_policy.decode(data, descriptors, fields, _legacy=True)
    baseline['fields'] = [field for field in baseline['fields']
                          if not field['path'].startswith('powerplay/')] + fields.items
    if _matches_import(document, baseline):
        return data
    raise BiosError('Modern BIOS document is read-only; fields and metadata must remain unchanged')


def _identical(a, b) -> bool:
    """Whether two documents have the same JSON text. False can also mean that only the text can tell."""
    if a is b:
        return True
    kind = type(a)
    if kind is not type(b):
        return False
    if kind is dict:
        if len(a) != len(b):
            return False
        for key, value in a.items():
            if type(key) is not str or key not in b:
                return False
            other = b[key]
            if value is not other and not _identical(value, other):
                return False
        return True
    if kind is list:
        return len(a) == len(b) and all(map(_identical, a, b))
    # Zero and negative zero are equal floats with different text.
    return a == b and kind in (str, int, bool, float) and (kind is not float or a != 0)


def _matches_import(document, baseline) -> bool:
    baseline = dict(baseline)
    baseline['powerplay'] = [dict(policy) for policy in baseline['powerplay']]
    supplied_fields = document.get('fields')
    if isinstance(supplied_fields, list):
        supplied_paths = {field.get('path') for field in supplied_fields if isinstance(field, dict)
                          and isinstance(field.get('path'), str)}
        baseline['fields'] = [field for field in baseline['fields']
                              if field['path'] in supplied_paths or not (
                                  (field['group'] == 'ROM_Header' and field['name'] in
                                   ('bios_part_number', 'boot_message')) or
                                  (field['group'].startswith('VoltageObject_Info/objects/') and
                                   field['name'] in ('voltage_type', 'voltage_mode', 'object_size',
                                                     'offset_trim', 'loadline_slope')))]
    policies = document.get('powerplay')
    if isinstance(policies, list) and len(policies) == len(baseline['powerplay']):
        for supplied, expected in zip(policies, baseline['powerplay']):
            if isinstance(supplied, dict) and 'sections' not in supplied:
                del expected['sections']
    return (_identical(document, baseline)
            or json.dumps(document, sort_keys=True) == json.dumps(baseline, sort_keys=True))
