"""Actual modern straps and conservative malformed/unknown handling."""
from pathlib import Path
import unittest
from radeation_cli.binary import Image
from radeation_cli.gcn_fields import Fields
from radeation_cli.modern import _instances
from radeation_cli.modern_memory import decode, decode_dram_info
from radeation_cli import engine

ROOT=Path(__file__).resolve().parents[1]

class ModernMemoryTests(unittest.TestCase):

    def sample(self,name) -> tuple:
        data=(ROOT/'bios'/f'{name}.rom').read_bytes()
        base,image,_=_instances(data)[0]
        fields=Fields(data)
        return data,base,image,fields

    def test_vega_actual_clock_ranges_and_hbm2_values(self) -> None:
        data,base,image,fields=self.sample('RXVega64.AMD.8192.170320')
        report=decode(data,image,base,fields)[0]
        self.assertEqual(report['status'],'decoded')
        self.assertEqual([r['clock_range_10khz'] for r in report['records']], [16700,30000,50000,80000,100000])
        self.assertEqual([f['value'] for f in fields.items if f['name']=='tCL'],[10,11,12,17,20])
        self.assertTrue(all(not f['editable'] and f['reason'] for f in fields.items))
        for record in report['records']:
            self.assertEqual(bytes.fromhex(record['raw_hex']), data[record['offset']:record['offset']+record['size']])

    def test_navi22_direct_struct_and_module_registers(self) -> None:
        data,base,image,fields=self.sample('RX6700XT.Biostar.12288.210125')
        report=decode(data,image,base,fields)[0]
        self.assertEqual(report['encoding'],'atom_gddr6_ac_timing_v2_5')
        self.assertEqual(len(report['records']),12)
        self.assertTrue(all(r['size']==64 for r in report['records']))
        first=report['records'][0]['offset']
        expected={'RL':(4,1),'WL':(5,1),'tREFI':(8,2),'tRCDRD':(13,1),'tXSH':(36,4),'VNDR':(54,1)}
        for name,(pos,size) in expected.items():
            f=next(f for f in fields.items if f['path'].endswith(f'/straps/0/{name}'))
            self.assertEqual(f['value'],int.from_bytes(data[first+pos:first+pos+size],'little'))
            self.assertEqual(f['offset'],first+pos)
        self.assertEqual(next(f['value'] for f in fields.items if f['path'].endswith('/straps/0/RL')),9)
        self.assertEqual(len([f for f in fields.items if '/modules/' in f['path']]),7)

    def test_navi10_gddr6_real_values_provenance_and_lossless_roundtrip(self) -> None:
        data,base,image,fields=self.sample('RX5700XT.Dicasver.8192.230213')
        report=decode(data,image,base,fields)[0]
        named=[f for f in fields.items if '/gddr6/' in f['path']]
        self.assertEqual(len(named),96*12)
        first={f['name']:f['value'] for f in named if '/straps/0/registers/5/' in f['path']}
        self.assertEqual(first,dict(tCL=9,tRAS=5,tRCDRD=3,tRCDWR=3))
        for f in named:
            self.assertFalse(f['editable'])
            self.assertEqual(f['source']['sha256'],'7d7c37674526a2f9a5de4e710d9c09ddeb161f8514beaa424d1d08e18cc9b0f4')
            self.assertIn('control_id',f['definition'])
            self.assertEqual(f['definition']['source_function'],'0x140006bb0')
        self.assertIn('not live timings',report['limitation'])
        self.assertEqual(engine.import_document(engine.export_document(data)),data)

    def test_navi10_names_require_exact_device_revision_and_all_module_types(self) -> None:
        data,base,image,_=self.sample('RX5700XT.Dicasver.8192.230213')
        table=image.table('data',28)['offset']
        for at,value in ((image.pcir+6,0x1e),(table+3,3),(table+24+23,0x60),(table+20,0)):
            changed=bytearray(data);changed[at]=value
            fields=Fields(changed)
            decode(changed,Image(changed),0,fields)
            self.assertFalse(any('/gddr6/' in f['path'] for f in fields.items))
        for name in ('RXVega64.AMD.8192.170320','RX6700XT.Biostar.12288.210125',
                     'RX7700XT.XFX.12288.230801','RX9070XT.PowerColor.16384.250813'):
            data,base,image,fields=self.sample(name)
            decode(data,image,base,fields)
            self.assertFalse(any('/gddr6/' in f['path'] for f in fields.items))

    def test_navi10_register_address_mapping_survives_reorder_and_unknowns(self) -> None:
        data,base,image,fields=self.sample('RX5700XT.Dicasver.8192.230213')
        decode(data,image,base,fields)
        address=next(f['offset'] for f in fields.items if f['path'].endswith('/registers/5/address'))
        changed=bytearray(data)
        changed[address:address+4],changed[address+4:address+8]=data[address+4:address+8],data[address:address+4]
        after=Fields(changed);decode(changed,Image(changed),0,after)
        self.assertEqual({f['name'] for f in after.items if '/straps/0/registers/5/gddr6/' in f['path']},
                         {'tRC_S','tRC_L','tRP_S','tRP_L'})
        changed[address:address+4]=(0xdeadbe).to_bytes(4,'little')
        after=Fields(changed);decode(changed,Image(changed),0,after)
        self.assertFalse(any('/registers/5/gddr6/' in f['path'] for f in after.items))
        self.assertEqual(len([f for f in after.items if '/registers/5/value' in f['path']]),12)

    def test_vram_info_3_records_and_ninth_timing_bits(self) -> None:
        for name, first in (('RX7700XT.XFX.12288.230801', 0x42e80), ('RX9070XT.PowerColor.16384.250813', 0xa88cc)):
            with self.subTest(name):
                data=(ROOT/'bios'/f'{name}.rom').read_bytes()
                document=engine.export_document(data)
                for rom in document['roms']:
                    records=rom['memory_timings'][0]['records']
                    self.assertEqual([r['module_index'] for r in records],[0]*16+[1]*12)
                    self.assertEqual([records[0]['clock_range_10khz'],records[15]['clock_range_10khz']],[25000,309000])
                self.assertEqual(document['roms'][0]['memory_timings'][0]['records'][0]['offset'],first)
                values={f['path']:f['value'] for f in document['fields']}
                straps='roms/40000/memory_timings/straps'
                for index in range(28):
                    row={name:values[f'{straps}/{index}/{name}'] for name in ('tRAS','tRP','tRC','tRFC','tRFCpb')}
                    self.assertLessEqual(abs(row['tRAS']+row['tRP']-row['tRC']),1)
                    # An eight-bit tRFC would wrap below tRFCpb from 2060 MHz.
                    self.assertAlmostEqual(row['tRFC'],2*row['tRFCpb'],delta=12)
                self.assertEqual(values[f'{straps}/15/tRFC'],360)
                self.assertEqual(engine.import_document(document),data)

    def test_vram_info_3_rejects_unknown_record_framing(self) -> None:
        data,base,image,_=self.sample('RX7700XT.XFX.12288.230801')
        start=base+image.table('data',28)['offset']
        size=image.table('data',28)['size']
        info=start+int.from_bytes(data[start+68:start+70],'little')
        for at,value in ((info+2,20),(info+4,0),(info+22,60),(info+24+64+1,0),(start+69,0xff)):
            with self.subTest(at=at-start):
                changed=bytearray(data);changed[at]=value
                fields=Fields(changed)
                self.assertEqual(decode_dram_info(changed,base,start,size,fields)['status'],'invalid')
                self.assertEqual(fields.items,[])

    def test_unknown_revision_and_bad_count_add_no_partial_fields(self) -> None:
        data,base,image,fields=self.sample('RXVega64.AMD.8192.170320')
        table=next(t for t in image.tables if t['kind']=='data' and t['index']==28)
        table['revision']=99
        self.assertEqual(decode(data,image,base,fields)[0]['status'],'unsupported')
        self.assertEqual(fields.items,[])
        table['revision']=3
        changed=bytearray(data)
        at=table['offset']+image.u16(table['offset']+6)
        changed[at:at+2]=b'\xff\xff'
        fields=Fields(changed)
        self.assertEqual(decode(changed,Image(changed),0,fields)[0]['status'],'invalid')
        self.assertEqual(fields.items,[])

    def test_missing_terminator_cannot_read_adjacent_subtable(self) -> None:
        data,base,image,fields=self.sample('RX6700XT.Biostar.12288.210125')
        report=decode(data,image,base,fields)[0]
        changed=bytearray(data)
        end=report['records'][-1]['offset']+64
        changed[end:end+4]=b'\x01\x00\x00\x00'
        fields=Fields(changed)
        result=decode(changed,Image(changed),0,fields)[0]
        self.assertEqual(result['status'],'invalid')
        self.assertEqual(fields.items,[])
