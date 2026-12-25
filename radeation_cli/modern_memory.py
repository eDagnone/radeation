"""Read-only, revision-gated modern memory straps.

Structure offsets: Linux atomfirmware.h (MIT), v6.18. Vega HBM2 bit
positions: Eliovp/amdmemorytweak linux/AmdMemTweak.cpp HBM2_TIMINGS (MIT).
Register meanings are restricted to source-gated Vega 10 HBM2 and Navi 10 GDDR6.
VRAM_Info 3.x stores the direct GDDR6 records of revision 2.5 for each module.
"""

# AMD Memory Tweak by Elio VP <elio@eliovp.be>, A. Solodovnikov.
# Copyright (c) 2019 Eliovp, BVBA. All rights reserved.
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute and/or sublicense
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
# THE SOFTWARE.
from collections.abc import Callable
import json
from pathlib import Path
from typing import Any

from .binary import BiosError, Image
from .gcn_fields import Fields
from .memory_timing_names import (
    HBM_TIMING_NAMES, MODE_REGISTER_TIMING_NAMES, timing_name,
    stored_timing_description,
)

_GDDR6 = json.loads(Path(__file__).with_name('modern_gddr6_layouts.json').read_text())
_GDDR6_REGISTERS = {int(address, 0): members for address, members in _GDDR6['registers'].items()}

REFERENCE = 'https://github.com/torvalds/linux/blob/v6.18/drivers/gpu/drm/amd/include/atomfirmware.h'
HBM_REFERENCE = 'https://github.com/Eliovp/amdmemorytweak/blob/616184b07bcae346f67c5d71d263e315d4b6b422/linux/AmdMemTweak.cpp'
REASON = 'Read-only firmware timing; signed firmware editing is not supported.'
# (register number after 0x14080, (name, low bit, width)...)
_HBM = {
    1: [('CL',0,8),('RAS',8,8),('RCDRD',16,8),('RCDWR',24,8)],
    2: [('RCAb',0,8),('RCPb',8,8),('RPAb',16,8),('RPPb',24,8)],
    3: [('RRDS',0,8),('RRDL',8,8),('RTP',24,8)], 4: [('FAW',0,8)],
    5: [('CWL',0,8),('WTRS',8,8),('WTRL',16,8)], 6: [('WR',0,8)],
    7: [('RREFD',8,8)],
    8: [('RDRDDD',0,8),('RDRDSD',8,8),('RDRDSC',16,8),('RDRDSCL',24,6)],
    9: [('WRWRDD',0,8),('WRWRSD',8,8),('WRWRSC',16,8),('WRWRSCL',24,6)],
    10: [('WRRD',0,8),('RDWR',8,8)],12: [('REF',0,16)],
    13: [('MRD',0,8),('MOD',8,8)],14: [('XS',0,16)],16: [('XSMRS',0,16)],
    17: [('PD',0,4),('CKSRE',4,6),('CKSRX',10,6)],
    20: [('RFCPB',0,16),('STAG',16,8)],
    21: [('XP',0,8),('CPDED',16,8),('CKE',24,8)],
    22: [('RDDATA',0,8),('WRLAT',8,8),('RDLAT',16,8),('WRDATA',24,4)],
    23: [('CKESTAG',16,8)],24: [('RFC',0,16)],
}
_AC = [('RL',4,1),('WL',5,1),('tRAS',6,1),('tRC',7,1),('tREFI',8,2)]
_AC += [(name,10+i,1) for i,name in enumerate('tRFC tRFCpb tRREFD tRCDRD tRCDWR tRP tRRDS tRRDL tWR tWTRS tWTRL tFAW tCCDS tCCDL tCRCRL tCRCWL tCKE tCKSRE tCKSRX tRTPS tRTPL tMRD tMOD tXS tXHP tXSMRS'.split())]
_AC += [('tXSH',36,4)]
_AC += [(name,40+i,1) for i,name in enumerate('tPD tXP tCPDED tACTPDE tPREPDE tREFPDE tMRSPDEN tRDSRE tWRSRE tPPD tCCDMW tWTRTR tLTLTR tREFTR VNDR'.split())]


# VRAM_Info 3.x keeps bit 8 of these byte-wide timings later in the record.
_AC_BIT8 = {'tRFC': 55, 'tXS': 56, 'tXSMRS': 57}


def _add_ac_timings(add: Callable[..., dict], prefix: str, offset: int, record: bytes | None = None) -> None:
    """Add one atom_gddr6_ac_timing_v2_5 record. A given 3.x record supplies the ninth bits."""
    for name,pos,size in _AC:
        label = {'RL': 'tRL', 'WL': 'tWL'}.get(name, timing_name(name))
        source = f'{REFERENCE} atom_gddr6_ac_timing_v2_5.{name}'
        description = (stored_timing_description(label, source) if name != 'VNDR'
                       else f'Vendor-specific control; no time conversion established. Evidence: {source}.')
        field = add(f'{prefix}/{name}',offset+pos,size,description)
        field['name'] = label
        if record and name in _AC_BIT8:
            field['value'] += (record[_AC_BIT8[name]] & 1) << 8
            field['description'] += f' Includes bit 8 from byte {_AC_BIT8[name]} of the record.'


def decode_dram_info(data: bytes | bytearray, base: int, start: int, size: int, fields: Fields) -> dict:
    """Decode VRAM_Info 3.0 or 3.3 at an absolute offset. base names the ROM in field paths."""
    version = (data[start+2], data[start+3])
    descriptor = dict(name='memory_timings', offset=start, revision='%d.%d'%version,
                      source=REFERENCE, read_only=True, records=[])
    # Linux declares atom_vram_module_v3_0; the 3.3 header was recovered from RX 9070 XT firmware.
    count_offset, modules_offset = {(3,0): (20,64), (3,3): (4,44)}[version]

    def u(offset: int, width: int) -> int:
        if offset+width > size:
            raise BiosError('DRAM timing range exceeds VRAM table')
        return int.from_bytes(data[start+offset:start+offset+width],'little')

    rows = []
    try:
        for module in range(u(count_offset,1)):
            info = u(modules_offset+68*module+4,2)
            header, count, stride = u(info+2,1), u(info+4,2), u(info+22,1)
            if (header,stride) != (24,64) or not 0 < count <= 64:
                raise BiosError('Unknown DRAM timing record framing')
            offsets = [info+header+stride*i for i in range(count)]
            clocks = [u(offset,4) for offset in offsets]
            u(offsets[-1],stride)
            if any(low >= high for low,high in zip(clocks,clocks[1:])) or clocks[-1] >= 1<<24:
                raise BiosError('DRAM timing clocks are not ascending')
            rows += [(module,offset,clock) for offset,clock in zip(offsets,clocks)]
    except BiosError as error:
        descriptor.update(status='invalid',limitation=str(error))
        return descriptor

    def add(path: str, offset: int, width: int, description: str, **kwargs: Any) -> dict:
        return fields.add(f'roms/{base:x}/memory_timings/{path}', 'memory_timings',
                          timing_name(path.rsplit('/',1)[-1]),start+offset,width,editable=False,
                          reason=REASON,description=description,**kwargs)

    for i,(module,offset,clock) in enumerate(rows):
        record = bytes(data[start+offset:start+offset+64])
        descriptor['records'].append(dict(index=i,offset=start+offset,size=64,raw_hex=record.hex(),
                                          clock_range_10khz=clock,module_index=module))
        add(f'straps/{i}/clock_range',offset,4,
            f'Stored clock of a VRAM module {module} record; selection boundary semantics are firmware dependent.',
            unit='10 kHz')
        _add_ac_timings(add,f'straps/{i}',offset,record)
    descriptor.update(status='decoded',encoding='atom_gddr6_ac_timing_v2_5',
                      limitation='Stored straps, not live timings; active clock/module selection is not inferred.')
    return descriptor


def decode(data: bytes | bytearray, image: Image, base: int, fields: Fields) -> list[dict]:
    """Return descriptors; every exported offset addresses the full input dump."""
    tables = [t for t in image.tables if t['kind']=='data' and t['index']==28]
    if not tables:
        return []
    table = tables[0]
    version = (table['format'],table['revision'])
    start,end = table['offset'],table['offset']+table['size']
    descriptor = dict(name='memory_timings', offset=base+start, revision='%d.%d'%version,
                      source=REFERENCE, read_only=True, records=[])
    if version == (3,0):
        return [decode_dram_info(data,base,base+start,table['size'],fields)]
    if version not in ((2,3),(2,4),(2,5)):
        descriptor.update(status='unsupported', limitation='Timing framing for this VRAM table revision is not decoded.')
        return [descriptor]
    def u(offset: int, size: int) -> int:
        if offset<start or offset+size>end:
            raise BiosError('Modern memory timing range exceeds VRAM table')
        return int.from_bytes(image.span(offset,size),'little')
    def add(path: str, offset: int, size: int, description: str, **kwargs: Any) -> dict:
        return fields.add(f'roms/{base:x}/memory_timings/{path}', 'memory_timings',
                          timing_name(path.rsplit('/',1)[-1]),base+offset,size,editable=False,
                          reason=REASON,description=description,**kwargs)
    try:
        relative=u(start+6,2)
        if not relative:
            descriptor.update(status='absent',limitation='No memory clock timing pointer.')
            return [descriptor]
        cursor=start+relative
        pointers=[u(start+p,2) for p in range(4,20,2)]
        limit=min([start+p for p in pointers if relative<p<table['size']]+[end])
        rows=[]
        addresses=[]
        if version==(2,5):
            stride=64
        else:
            count=u(cursor,2)
            if not 0<count<=256 or cursor+4+count*4>limit:
                raise BiosError('Invalid UMC timing register count')
            addresses=[u(cursor+4+4*i,4) for i in range(count)]
            register_start=cursor+4
            cursor+=4+4*count
            stride=4+4*count
        while cursor+4<=limit:
            block=u(cursor,4)
            if block==0:
                break
            if cursor+stride>limit:
                raise BiosError('Truncated memory timing record')
            rows.append((cursor,block))
            cursor+=stride
        else:
            raise BiosError('Missing memory timing terminator')
        modules=[]
        mc=start+24
        for i in range(u(start+20,1)):
            length=u(mc+(10 if version==(2,5) else 20),2)
            minimum=44 if version==(2,5) else (40 if version==(2,4) else 32)
            if length<minimum or mc+length>end:
                raise BiosError('Invalid memory timing module size')
            modules.append(mc)
            mc+=length
    except BiosError as error:
        descriptor.update(status='invalid',limitation=str(error))
        return [descriptor]
    hbm=(version==(2,3) and image.u16(image.pcir+6)==0x687f
         and modules and all(u(m+23,1)==0x60 for m in modules))
    gate = _GDDR6['gate']
    gddr6=(version==tuple(gate['vram_revision']) and image.u16(image.pcir+6)==gate['pci_device_id']
           and modules and all(u(m+23,1)==gate['memory_type'] for m in modules))
    if gddr6:
        descriptor['register_profile'] = _GDDR6['profile']
    for i,address in enumerate(addresses):
        add(f'registers/{i}/address',register_start+i*4,4,
            'Raw UMC register address descriptor; low 24 bits are the address, bit 24 is indirect access.')
    for i,(offset,block) in enumerate(rows):
        prefix=f'straps/{i}'
        record=dict(index=i,offset=base+offset,size=stride,raw_hex=image.span(offset,stride).hex(),
                    clock_range_10khz=block&0xffffff,module_selector=block>>24)
        descriptor['records'].append(record)
        add(f'{prefix}/block_id',offset,4,'Raw UMC clock range and module selector.')
        add(f'{prefix}/clock_range',offset,4,'Stored clock range in 10 kHz; selection boundary semantics are firmware dependent.',bits=24,unit='10 kHz')
        add(f'{prefix}/module_selector',offset,4,'UMC memory block ID; do not infer a module array index.',low=24,bits=8)
        if version==(2,5):
            _add_ac_timings(add,prefix,offset)
        else:
            for j,address in enumerate(addresses):
                pos=offset+4+j*4
                add(f'{prefix}/registers/{j}/value',pos,4,'Raw UMC register value paired with the register descriptor at the same index.')
                if hbm and address==(address&0xffffff):
                    for name,low,bits in _HBM.get(address-0x14080,[]):
                        field=add(f'{prefix}/hbm2/{name}',pos,4,
                            f'Vega 10 HBM2 {name} stored register encoding; AMD Memory Tweak HBM2_TIMINGS.',low=low,bits=bits)
                        field['name']=HBM_TIMING_NAMES.get(name, name)
                        field['source']=HBM_REFERENCE
                        if name in HBM_TIMING_NAMES or name == 'REF':
                            field['description'] = stored_timing_description(
                                field['name'], f'{HBM_REFERENCE} HBM2_TIMINGS.{name}')
                        else:
                            field['description'] += ' Controller-specific control; no time conversion established.'
                if gddr6:
                    for member in _GDDR6_REGISTERS.get(address, []):
                        field=add(f"{prefix}/registers/{j}/gddr6/{member['name']}",pos,4,
                            f"Navi 10 GDDR6 {member['name']} stored register encoding; Red BIOS Editor 1.0.9. No live cycle conversion inferred.",
                            low=member['low'],bits=member['bits'])
                        if address >= 0x14c00:
                            field['name']=MODE_REGISTER_TIMING_NAMES.get(member['name'], field['name'])
                        if field['name'].startswith('t'):
                            field['description'] = stored_timing_description(
                                field['name'],
                                f"Red BIOS Editor 1.0.9 getter {_GDDR6['source']['getter_va']}; "
                                f"field {member['name']} at register {address:#x}, "
                                f"bits {member['low']}:{member['low'] + member['bits'] - 1}",
                                mode_register=address >= 0x14c00)
                        else:
                            field['description'] += ' Controller-specific control; no time conversion established.'
                        field['source']=dict(_GDDR6['source'])
                        field['definition']=dict(member,register_address=address,profile=_GDDR6['profile'])
    if version in ((2,4),(2,5)):
        names=(10,1,2,7) if version==(2,4) else (10,0,1,2,4,7,8)
        for i,mc in enumerate(modules):
            for j,mr in enumerate(names):
                add(f'modules/{i}/gddr6_mr{mr}',mc+(32 if version==(2,4) else 30)+2*j,2,
                    f'GDDR6 mode register {mr} stored encoding; device-specific bit meanings are not inferred.')
    descriptor.update(status='decoded',encoding='atom_gddr6_ac_timing_v2_5' if version==(2,5) else 'atom_umc_init_reg_block',
        limitation='Stored straps, not live timings; active clock/module selection is not inferred. '+
        ('Named HBM2 fields apply only to Vega 10 HBM2.' if hbm else
         'Named GDDR6 fields apply only to the validated Navi 10 profile; unknown bits remain raw.' if gddr6 else
         'Unknown register and mode-register bit meanings remain raw.'))
    return [descriptor]
