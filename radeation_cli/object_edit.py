"""Display object graph reconstruction."""
import struct


def u16(data, offset):
    return struct.unpack_from('<H', data, offset)[0]


def put(data, offset, value) -> None:
    struct.pack_into('<H', data, offset, value)


def parse(data):
    if data[3] <= 1:
        raise ValueError('Legacy absolute display object graph is not supported')
    graph = {'revision':data[2:4], 'support':u16(data,4), 'paths':[]}
    p = u16(data,14)
    graph['path_version'] = data[p+1]
    count = data[p]
    p += 4
    for _ in range(count):
        size = u16(data,p+2)
        graph['paths'].append(list(struct.unpack_from('<'+'H'*(size//2),data,p)))
        p += size
    for name, offset in [('connectors',6),('encoders',10)]:
        p = u16(data,offset)
        objects = []
        for index in range(data[p] if p else 0):
            entry = p+4+index*8
            obj = {'id':u16(data,entry), 'sources':[], 'destinations':[], 'records':[]}
            cursor = u16(data,entry+2)
            if cursor:
                for section in ('sources','destinations'):
                    n = data[cursor]
                    obj[section] = [u16(data,cursor+1+i*2) for i in range(n)]
                    cursor += 1+2*n
            cursor = u16(data,entry+4)
            if cursor:
                while data[cursor] != 255:
                    kind = data[cursor]
                    if kind == 4:
                        size = 4+8*data[cursor+2]
                        record = bytearray(data[cursor:cursor+size])
                        record[1] = size
                        record[3] = 0
                        for i in range(record[2]):
                            record[10+i*8:12+i*8] = b'\0\0'
                    elif kind in (1,2,3,7,13):
                        size = 4
                        record = bytearray(data[cursor:cursor+size])
                        record[1] = size
                        if kind in (3,13):
                            record[3] = 0
                    elif kind == 9:
                        size = 4+2*max(1,data[cursor+3])
                        record = bytearray(data[cursor:cursor+4+2*data[cursor+3]])
                        record[1] = len(record)
                    elif kind in (10,11):
                        size = 8
                        record = bytearray(data[cursor:cursor+size])
                        record[1] = 8
                        record[6 if kind==10 else 7:8] = bytes(2 if kind==10 else 1)
                    elif kind > 13 or kind in (5,6,8,12):
                        end = data.index(255,cursor)
                        size = end-cursor
                        record = bytearray(data[cursor:end])
                    else:
                        raise ValueError(f'Unrecovered display record type {kind}')
                    obj['records'].append(record)
                    cursor += size
            objects.append(obj)
        graph[name] = objects
    return graph


def serialize(graph) -> bytes:
    data = bytearray(16)
    data[2:4] = graph['revision']
    put(data,4,graph['support'])
    put(data,14,16)
    data.extend(bytes([len(graph['paths']),graph['path_version'],0,0]))
    for path in graph['paths']:
        data.extend(struct.pack('<'+'H'*len(path),*path))
    for section, offset in [('connectors',6),('encoders',10)]:
        objects = graph[section]
        put(data,offset,len(data))
        data.extend(bytes([len(objects),0,0,0]))
        entries = len(data)
        data.extend(bytes(8*len(objects)))
        for i,obj in enumerate(objects):
            entry = entries+8*i
            put(data,entry,obj['id'])
            put(data,entry+2,len(data))
            for key in ('sources','destinations'):
                values = obj[key]
                data.append(len(values))
                data.extend(struct.pack('<'+'H'*len(values),*values) if values else b'\0\0')
            if obj['records']:
                put(data,entry+4,len(data))
                for record in obj['records']:
                    data.extend(record)
                data.append(255)
    put(data,0,len(data))
    return bytes(data)


def rebuild(original, modified):
    """Apply one scalar edit then regenerate the object graph table."""
    old, changed = parse(original), parse(modified)
    if old['support'] != changed['support']:
        delta = changed['support']-old['support']
        old['support'] = changed['support']
        if delta < 0:
            path = next((p for p in old['paths'] if p[0]==-delta),None)
            if path is not None:
                connector = next(o for o in old['connectors'] if o['id']==path[2])
                record = next(r for r in connector['records'] if r[0]==4)
                values = [record[i:i+8] for i in range(4,len(record),8) if u16(record,i+4)!=path[0]]
                if not values:
                    old['connectors'].remove(connector)
                    for obj in old['encoders']:
                        if obj['id'] in path[4:] and path[2] in obj['destinations']:
                            obj['destinations'].remove(path[2])
                else:
                    record[:] = bytes([4,4+8*len(values),len(values),0])+b''.join(values)
                if path[4:]:
                    if path[4] in connector['sources']:
                        connector['sources'].remove(path[4])
                    encoder = next(o for o in old['encoders'] if o['id']==path[4])
                    if path[2] in encoder['destinations']:
                        encoder['destinations'].remove(path[2])
                    if not encoder['destinations']:
                        old['encoders'].remove(encoder)
                old['paths'].remove(path)
        else:
            defaults = {1:(0x3202,0x2115),2:(0x310e,0x210f),4:(0x310f,0x2116),8:(0x3102,0x2102),16:(0x3102,0x2116),32:(0x310e,0x210f),64:(0x310f,0x2116),128:(0x3202,0x210f),256:(0x310f,0x2116),512:(0x3202,0x210f),1024:(0x3202,0x210f),2048:(0x3202,0x210f)}
            if delta not in defaults:
                raise ValueError('Native display path defaults are undefined for this support bit')
            connector_id,encoder_id = defaults[delta]
            connector = next((o for o in old['connectors'] if o['id']==connector_id),None)
            if connector is None:
                records = [bytearray([4,4,0,0])]
                if connector_id in (0x3102,0x3202):
                    records.extend([bytearray([1,4,0,0]),bytearray([2,4,0,0])])
                elif connector_id==0x310e:
                    records.append(bytearray([1,4,0,0]))
                connector = {'id':connector_id,'sources':[],'destinations':[],'records':records}
                old['connectors'].append(connector)
            record = next(r for r in connector['records'] if r[0]==4)
            record.extend(struct.pack('<IHH',0,delta,0));record[1]=len(record);record[2]+=1
            if encoder_id not in connector['sources']:
                connector['sources'].append(encoder_id)
            encoder = next((o for o in old['encoders'] if o['id']==encoder_id),None)
            if encoder is None:
                encoder = {'id':encoder_id,'sources':[0x1100],'destinations':[], 'records':[]}
                old['encoders'].append(encoder)
            if connector_id not in encoder['destinations']:
                encoder['destinations'].append(connector_id)
            old['paths'].append([delta,10,connector_id,0x1100,encoder_id])
        return serialize(old)
    for path, new_path in zip(old['paths'],changed['paths']):
        if path[2] != new_path[2]:
            tag, old_id, new_id = path[0],path[2],new_path[2]
            source = next(o for o in old['connectors'] if o['id']==old_id)
            destination = next((o for o in old['connectors'] if o['id']==new_id),None)
            record = next(r for r in source['records'] if r[0]==4)
            values = [record[i:i+8] for i in range(4,len(record),8) if u16(record,i+4)!=tag]
            if not values:
                old['connectors'].remove(source)
            else:
                record[:] = bytes([4,4+8*len(values),len(values),0])+b''.join(values)
            if destination is None:
                record_types = []
                if new_id in (0x3101,0x3102,0x3103,0x3104,0x310c,0x310d,0x3113,0x3201,0x3202,0x3213,0x3313,0x3413,0x3513):
                    record_types = [1,2]
                elif new_id in (0x3105,0x310e):
                    record_types = [1]
                elif new_id==0x310a:
                    record_types = [7]
                elif new_id in (0x3111,0x3211):
                    record_types = [11]
                records = [bytearray([4,4,0,0])]
                for kind in record_types:
                    donor = next((r for r in source['records'] if r[0]==kind),None)
                    size = 8 if kind==11 else 4
                    records.append(bytearray(donor) if donor is not None else bytearray([kind,size]+[0]*(size-2)))
                destination = {'id':new_id,'sources':[],'destinations':[],'records':records}
                old['connectors'].append(destination)
            record = next(r for r in destination['records'] if r[0]==4)
            record.extend(struct.pack('<IHH',0,tag,0))
            record[1] = len(record)
            record[2] += 1
            for encoder_id in path[4:]:
                if encoder_id not in destination['sources']:
                    destination['sources'].append(encoder_id)
                encoder = next(o for o in old['encoders'] if o['id']==encoder_id)
                if old_id in encoder['destinations']:
                    encoder['destinations'].remove(old_id)
                if new_id not in encoder['destinations']:
                    encoder['destinations'].append(new_id)
            path[2] = new_id
            return serialize(old)
        if path[4:] != new_path[4:]:
            index = next(i for i in range(4,len(path)) if path[i]!=new_path[i])
            old_id,new_id,connector_id = path[index],new_path[index],path[2]
            connector = next(o for o in old['connectors'] if o['id']==connector_id)
            if old_id in connector['sources']:
                connector['sources'].remove(old_id)
            if new_id not in connector['sources']:
                connector['sources'].append(new_id)
            encoder = next(o for o in old['encoders'] if o['id']==old_id)
            if connector_id in encoder['destinations']:
                encoder['destinations'].remove(connector_id)
            if not encoder['destinations']:
                old['encoders'].remove(encoder)
            encoder = next((o for o in old['encoders'] if o['id']==new_id),None)
            if encoder is None:
                records = [bytearray([1,4,0,0])] if new_id==0x210e else []
                if new_id==10:
                    records = [bytearray([10,8,0,0,0,0,0,0])]
                encoder = {'id':new_id,'sources':[0x1100],'destinations':[], 'records':records}
                old['encoders'].append(encoder)
            if connector_id not in encoder['destinations']:
                encoder['destinations'].append(connector_id)
            path[index] = new_id
            return serialize(old)
    for section in ('connectors','encoders'):
        for obj,new_obj in zip(old[section],changed[section]):
            obj['id'] = new_obj['id']
            obj['records'] = new_obj['records']
    return serialize(old)
