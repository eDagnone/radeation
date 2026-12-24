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
