"""Semantic locations for display paths and object records after graph rebuilds."""
import copy
from .object_edit import u16


def refresh_access(data, base, fields) -> None:
    """Allow stored ACPI enumerations only within validated device-tag records."""
    positions = locations(data)
    for field in fields:
        anchor = field.get('object_anchor', [])
        if (len(anchor) != 6 or anchor[2:4] != ['record', 4]
                or anchor[5] < 4 or (anchor[5] - 4) % 8
                or field['kind'] != 'u32' or not field['supported']):
            continue
        record = positions.get(tuple(anchor[:5] + [0]))
        if record is None or record + 4 > len(data):
            continue
        size, count = data[record + 1:record + 3]
        if size != 4 + 8 * count or anchor[5] + 4 > size:
            continue
        offset = record + anchor[5]
        if field['offset'] == base + offset and offset + 4 <= len(data):
            field.update(read_only=False, description='Stored ACPI display enumeration; device tags and object references remain unchanged.')


def locations(data):
    result = {}
    p = u16(data,14)
    cursor = p+4
    for _ in range(data[p]):
        tag,size = u16(data,cursor),u16(data,cursor+2)
        for i in range(size):
            result[('path',tag,i)] = cursor+i
        cursor += size
    for section,offset in [('connectors',6),('encoders',10)]:
        p = u16(data,offset)
        if not p:
            continue
        for i in range(data[p]):
            entry=p+4+i*8
            ident=u16(data,entry)
            for j in range(8):
                result[(section,ident,'entry',j)] = entry+j
            cursor=u16(data,entry+2)
            if cursor:
                for direction in ('sources','destinations'):
                    n=data[cursor]
                    for j in range(n*2):
                        result[(section,ident,direction,j)] = cursor+1+j
                    cursor += 1+n*2
            cursor=u16(data,entry+4)
            if cursor:
                seen={}
                while cursor<len(data) and data[cursor]!=255:
                    kind,size=data[cursor:cursor+2]
                    if size<2 or cursor+size>len(data):
                        break
                    ordinal=seen.get(kind,0);seen[kind]=ordinal+1
                    for j in range(size):
                        result[(section,ident,'record',kind,ordinal,j)] = cursor+j
                    cursor+=size
    return result


def anchor_fields(data,base,fields) -> None:
    reverse={offset:key for key,offset in locations(data).items()}
    owners={}
    for field in fields:
        if field['path'][0]==6 and field['path'][1] in (2,3):
            section='connectors' if field['path'][1]==2 else 'encoders'
            if field['name'].startswith(('Connector <','Encoder <')):
                owners[section]=u16(data,field['offset']-base)
            if section in owners:
                field['object_owner']=[section,owners[section]]
        relative=field['offset']-base
        if relative in reverse:
            field['object_anchor']=list(reverse[relative])
        if field.get('internal_flags',0)&8 and field['kind'] in ('bits','u16'):
            field['supported']=True
            field.pop('unsupported_reason',None)


def refresh_fields(data,base,fields):
    positions=locations(data)
    refreshed=[]
    for field in fields:
        owner=field.get('object_owner')
        if owner and (owner[0],owner[1],'entry',0) not in positions:
            continue
        anchor=field.get('object_anchor')
        if anchor:
            key=tuple(anchor)
            if key not in positions:
                continue
            field['offset']=base+positions[key]
        refreshed.append(field)
    # Paths can be added or removed. Rebuild path definitions in serialization order.
    templates={}
    for field in fields:
        anchor=field.get('object_anchor')
        if anchor and anchor[0]=='path':
            templates.setdefault(anchor[2],field)
    path_fields=[]
    cursor=u16(data,14)+4
    tags={1:'CRT1',2:'LCD1',4:'TV1',8:'DFP1',16:'CRT2',32:'LCD2',64:'TV2',128:'DFP2',256:'CV',512:'DFP3',1024:'DFP4',2048:'DFP5',4096:'DFP6'}
    for _ in range(data[u16(data,14)]):
        tag,size=u16(data,cursor),u16(data,cursor+2)
        for displacement in [0,6,*range(8,size,2),4]:
            template=templates.get(displacement,templates.get(8))
            if template is None:
                continue
            field=copy.deepcopy(template)
            field['offset']=base+cursor+displacement
            field['object_anchor']=['path',tag,displacement]
            field['path']=[6,1,len(path_fields)]
            label=tags.get(tag,f'{tag:#x}')
            suffix='device' if displacement==0 else 'GPU Object ID' if displacement==6 else 'connector' if displacement==4 else f'encoder #{(displacement-6)//2}'
            field['name']=f'{label} {suffix}'
            path_fields.append(field)
        cursor+=size
    refreshed=[f for f in refreshed if not (f.get('object_anchor') and f['object_anchor'][0]=='path')]
    represented={tuple(f['object_owner']) for f in refreshed if 'object_owner' in f}
    template=next((f for f in fields if f['kind']=='u16'),None)
    for key,relative in positions.items():
        if len(key)!=4 or key[2]!='entry' or key[3]!=0 or (key[0],key[1]) in represented:
            continue
        section,ident=key[:2]
        function=2 if section=='connectors' else 3
        index=1+max((f['path'][2] for f in refreshed if f['path'][:2]==[6,function]),default=-1)
        def append_field(name,kind,offset,read_only) -> None:
            nonlocal index
            field=copy.deepcopy(template)
            field.update(path=[6,function,index],name=name,kind=kind,offset=base+offset,
                         read_only=read_only,supported=True,choices=[],internal_flags=0,
                         object_owner=[section,ident],function=section,tab='Object table')
            field.pop('object_anchor',None);field.pop('anchor',None)
            field.pop('unsupported_reason',None)
            refreshed.append(field);index+=1
        append_field(f'{section[:-1]} {ident:#x}', 'u16',relative,True)
        for record_key,record_offset in positions.items():
            if len(record_key)==6 and record_key[:3]==(section,ident,'record'):
                kind,ordinal,byte=record_key[3:]
                append_field(f'{ident:#x} record {kind} byte {byte}', 'u8',record_offset,byte<2 or kind==4)
    return sorted(refreshed+path_fields,key=lambda f:f['path'])
