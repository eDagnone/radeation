"""PowerPlay revision gates and real BIOS values independently checked with UPP."""
from pathlib import Path
import unittest

from radeation_cli.powerplay import modern_policy, modern_psp
from radeation_cli.binary import BiosError, Image
from radeation_cli.gcn_fields import Fields

ROOT=Path(__file__).resolve().parents[1]
NAMES=('RXVega64.AMD.8192.170320','RX5700XT.Dicasver.8192.230213',
       'RX6700XT.Biostar.12288.210125','RX7700XT.XFX.12288.230801',
       'RX9070XT.PowerColor.16384.250813')


class ModernPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.samples=[]
        for name in NAMES:
            data=(ROOT/'bios'/(name+'.rom')).read_bytes()
            if data[:2]==b'\x55\xaa':
                table=Image(data).table('data',15)
                descriptors=[dict(offset=table['offset'],size=table['size'])]
            else: descriptors=modern_psp.discover(data)
            fields=Fields(data)
            policies=modern_policy.decode(data,descriptors,fields)
            cls.samples.append((data,descriptors,policies,fields.items))

    def test_proven_policy_values_and_read_only_ranges(self) -> None:
        expectations=[('PowerTuneTable/usSocketPowerLimit',300),('smc_pptable/FanMaximumRpm',3500),
                      ('smc_pptable/FanMaximumRpm',3400),('table_size',832),
                      ('smc_pptable/CustomSkuTable/FanMaximumRpm',3650)]
        for sample,(name,value) in zip(self.samples,expectations):
            data,descriptors,policies,fields=sample
            with self.subTest(name=name):
                self.assertEqual(next(f['value'] for f in fields if f['name']==name),value)
                self.assertTrue(all(not f['editable'] for f in fields))
                self.assertTrue(all(f['description'] for f in fields))
                for policy in policies:
                    self.assertEqual(bytes.fromhex(policy['raw_hex']),data[policy['offset']:policy['offset']+policy['size']])
                    for f in fields:
                        if f['path'].startswith(f"powerplay/{policy['offset']:x}/"):
                            self.assertGreaterEqual(f['offset'],policy['offset'])
                            self.assertLessEqual(f['offset']+f['size'],policy['offset']+policy['size'])

    def test_unknown_smu_does_not_borrow_neighbor_layout(self) -> None:
        _,_,policies,fields=self.samples[3]
        self.assertEqual(policies[0]['smu_version'],44)
        self.assertEqual(policies[0]['decoded_sections'],['wrapper'])
        self.assertFalse(any(f['name'].startswith('smc_pptable/') for f in fields))

    def test_records_preserve_every_field_and_its_metadata(self) -> None:
        for sample_name, (_, _, policies, fields) in zip(NAMES, self.samples):
            with self.subTest(sample=sample_name):
                normalized = {}
                for policy in policies:
                    for section in policy['sections'].values():
                        for record in section['records']:
                            for field in record['fields'].values():
                                self.assertNotIn(field['path'], normalized)
                                normalized[field['path']] = field
                self.assertEqual(set(normalized), {f['path'] for f in fields})
                for field in fields:
                    self.assertIs(normalized[field['path']], field)

    def test_record_identity_for_dependencies_arrays_and_nested_structures(self) -> None:
        vega = self.samples[0][2][0]['sections']
        clock = vega['GfxclkDependencyTable.entries']['records'][1]['fields']['ulClk']
        self.assertEqual(clock['name'], 'GfxclkDependencyTable/entries/1/ulClk')
        navi10 = self.samples[1][2][0]['sections']
        clock = navi10['smc_pptable.FreqTableGfx']['records'][1]['fields']['value']
        self.assertEqual(clock['name'], 'smc_pptable/FreqTableGfx/1')
        descriptor = navi10['smc_pptable.DpmDescriptor']['records'][1]['fields']
        self.assertEqual(descriptor['ConversionToAvfsClk.m']['name'],
                         'smc_pptable/DpmDescriptor/1/ConversionToAvfsClk/m')
        self.assertIn('VoltageMode', descriptor)
        navi48 = self.samples[4][2][0]['sections']
        override = navi48['smc_pptable.SkuTable.SocAvfsFuseOverride']['records'][0]['fields']
        self.assertEqual(override['AvfsTemp.0']['name'],
                         'smc_pptable/SkuTable/SocAvfsFuseOverride/0/AvfsTemp/0')
        self.assertIn('AvfsTemp.1', override)
        self.assertIn('table_revision', navi48['wrapper']['records'][0]['fields'])
        self.assertIn('structuresize', navi48['header']['records'][0]['fields'])

    def test_normalization_rejects_collisions(self) -> None:
        sections = {}
        modern_policy._record_field(sections, {'name': 'wrapper/value'})
        with self.assertRaises(BiosError):
            modern_policy._record_field(sections, {'name': 'value'})

    def test_psp_instances_decode_both_physical_copies(self) -> None:
        for data,descriptors,policies,fields in self.samples[3:]:
            self.assertEqual(len(policies),2)
            self.assertEqual(policies[1]['offset']-policies[0]['offset'],0xe0000)

    def test_unknown_table_and_nested_versions_stay_raw(self) -> None:
        data,descriptors,_,_=self.samples[1]
        descriptor=descriptors[0]
        for where in (2,4,482):
            bad=bytearray(data);bad[descriptor['offset']+where]=99
            fields=Fields(bad);policies=modern_policy.decode(bad,descriptors,fields)
            with self.subTest(where=where):
                self.assertFalse(any(f['name'].startswith('smc_pptable/') for f in fields.items))
                self.assertTrue(policies[0]['limitations'])
                if where in (2, 4):
                    self.assertEqual(policies[0]['sections'], {})

    def test_unknown_overdrive_revision_does_not_decode_limits(self) -> None:
        data,descriptors,_,_=self.samples[1]
        layout=modern_policy.LAYOUTS['navi10']
        revision=next(m for m in layout['fields'] if m['name']=='overdrive_table/revision')
        bad=bytearray(data);bad[descriptors[0]['offset']+revision['offset']]=99
        fields=Fields(bad);policies=modern_policy.decode(bad,descriptors,fields)
        self.assertFalse(any(f['name'].startswith('overdrive_table/') and f['name']!='overdrive_table/revision' for f in fields.items))
        self.assertTrue(any(f['name'].startswith('smc_pptable/') for f in fields.items))
        self.assertTrue(policies[0]['limitations'])

    def test_generated_layout_fields_stay_inside_compiled_structure(self) -> None:
        for layout in modern_policy.LAYOUTS.values():
            for member in layout['fields']:
                with self.subTest(family=layout['family'],member=member['name']):
                    self.assertLessEqual(member['offset']+member['size'],layout['size'])

    def test_header_and_field_truncations_rejected(self) -> None:
        data,descriptors,_,_=self.samples[1]
        start=descriptors[0]['offset']
        for size in (3,32,484):
            bad=bytearray(data[:start+size]);bad[start:start+2]=size.to_bytes(2,'little')
            with self.subTest(size=size),self.assertRaises(BiosError):
                modern_policy.decode(bad,[dict(offset=start,size=size)],Fields(bad))

    def test_vega_offset_count_and_unknown_revision(self) -> None:
        data,descriptors,_,_=self.samples[0];start=descriptors[0]['offset']
        for case in ('offset','count','revision'):
            bad=bytearray(data)
            if case=='offset':bad[start+50:start+52]=b'\xff\xff'
            elif case=='count':bad[start+149]=255
            else:bad[start+148]=99
            if case=='revision':
                fields=Fields(bad);p=modern_policy.decode(bad,descriptors,fields)
                self.assertFalse(any(f['name'].startswith('SocclkDependencyTable/') for f in fields.items))
                self.assertTrue(p[0]['limitations'])
            else:
                with self.subTest(case=case),self.assertRaises(BiosError):modern_policy.decode(bad,descriptors,Fields(bad))
