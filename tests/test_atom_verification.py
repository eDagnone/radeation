"""Differential behavior tests for semantic-state observation and controls."""
from pathlib import Path
import shutil
import struct
from collections.abc import Mapping
import subprocess
import tempfile
import unittest

from radeation_cli.atom_decompile import decompile_rom
from tools.gcn_oracle.build_atom_interpreter import build as build_reference
from tools.gcn_oracle.build_decompiled_atom import build as build_rendered
from tools.gcn_oracle.execute_atom_ir import Machine
from tools.gcn_oracle.verify_atom_decompile import (control_checks, difference, edges,
    execute, execution_difference, parse_trace, run_binary)


ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / 'analysis/atom-symbolic/reference'


def command(body: str, ws: int = 2, ps: int = 0) -> bytes:
    body=bytes.fromhex(body)
    return struct.pack('<HBBBB', len(body)+6, 1, 1, ws, ps)+body


def fixture(commands: Mapping[int, bytes]) -> bytes:
    data=bytearray(0x4000)
    data[:3]=b'\x55\xaa\x20'
    struct.pack_into('<H',data,0x18,0x80)
    data[0x80:0x84]=b'PCIR'
    struct.pack_into('<HH',data,0x84,0x1002,0x67b0)
    struct.pack_into('<H',data,0x48,0xa0)
    struct.pack_into('<H', data, 0x90, len(data) // 512)
    struct.pack_into('<H', data, 0xa0, 36)
    data[0xa4:0xa8]=b'ATOM'
    struct.pack_into('<HH',data,0xbe,0x100,0x200)
    struct.pack_into('<HBB',data,0x100,4+2*(max(commands)+1),1,1)
    struct.pack_into('<HBB',data,0x200,4,1,1)
    offset=0x400
    for index, raw in commands.items():
        struct.pack_into('<H',data,0x104+2*index,offset)
        data[offset:offset+len(raw)]=raw
        offset+=len(raw)+16
    return bytes(data)


class StateExecutionTests(unittest.TestCase):
    def test_per_invocation_workspace_and_shifted_parameters(self) -> None:
        data=fixture({0:command('03 05 00 09000000 02 05 01 03000000 52 01 02 02 02 00 5b',ps=4),
                      1:command('03 05 00 05000000 2c 05 00 04000000 3a 2000 5b')})
        result=execute(data,decompile_rom(data).to_dict(),0,0)
        self.assertIsNone(result.error)
        self.assertEqual(result.final['parameters'][1:3],[7,9])
        self.assertEqual([(f['table'],f['workspace'],f['parameter_base']) for f in result.calls],
                         [(1,[5,0],1),(0,[9,0],0)])
        self.assertEqual(result.final['shared']['reg_block'],32)
        self.assertTrue(all(c['rejected'] for c in control_checks(result)))
        self.assertEqual(len(control_checks(result)),5)
        self.assertNotIn((0,24,6),edges(result))


    def test_read_override_sequences_and_selector_state(self) -> None:
        data=fixture({0:command('01 05 8200 34120000 02 00 00 8300 02 00 01 8300 02 00 02 8300 5b')})
        inputs={'reads':[dict(domain='MMIO',address=0x83,values=[9,4])]}
        result=execute(data,decompile_rom(data).to_dict(),0,0,inputs)
        self.assertEqual(result.final['parameters'][:3],[9,4,4])
        self.assertEqual(result.final['selectors'][1],0x1234)
        self.assertEqual(result.final['accesses'],3)







    def test_jump_and_eot_visits_include_both_branch_edges(self) -> None:
        data=fixture({0:command('3d 05 00 03000000 44 1a00 2c 05 00 01000000 43 0600 5b')})
        result=execute(data,decompile_rom(data).to_dict(),0,0)
        self.assertEqual(result.final['parameters'][0],3)
        self.assertIn((0,13,26),edges(result))
        self.assertIn((0,13,16),edges(result))
        self.assertEqual(result.visits[-1]['offset'],26)


@unittest.skipUnless(shutil.which('cc') and (REFERENCE/'atom.c').exists(), 'C compiler and saved Linux reference required')
class ThreeExecutorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp=tempfile.TemporaryDirectory()
        cls.directory=Path(cls.tmp.name)
        build_reference(REFERENCE/'atom.c',REFERENCE/'atom.h',cls.directory/'oracle')

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def compare(self,data,inputs=None):
        rom=self.directory/'fixture.rom'
        rom.write_bytes(data)
        build_rendered(rom,self.directory/'oracle/atom_oracle.c',self.directory/'compiled')
        program=decompile_rom(data).to_dict()
        results=[execute(data,program,0,0,inputs)]
        for binary in (self.directory/'oracle/atom_oracle',self.directory/'compiled/decompiled_atom'):
            result,_=run_binary(binary,rom,0,0,inputs or {})
            results.append(result)
        for result in results:
            self.assertIsNone(result.error)
            self.assertIsNone(difference(results[0].semantic(),result.semantic()))
            self.assertEqual(results[0].visits,result.visits)
            self.assertIsNone(execution_difference(results[0], result, require_reads=True))
        return results[0]

    def test_all_executors_capture_child_workspace_before_free(self) -> None:
        data=fixture({0:command('03 05 00 09000000 02 05 01 03000000 52 01 02 02 02 00 5b',ps=4),
                      1:command('03 05 00 05000000 2c 05 00 04000000 3a 2000 5b')})
        result=self.compare(data)
        self.assertEqual(result.calls[0]['workspace'],[5,0])
        self.assertEqual(result.calls[1]['workspace'],[9,0])

    def test_all_executors_capture_scratch_selectors_and_read_sequence(self) -> None:
        data=fixture({0:command('04 05 00 efbeadde 01 05 8200 34120000 02 00 00 8300 02 00 01 8300 5b')})
        result=self.compare(data,{'reads':[dict(domain='MMIO',address=0x83,values=[9,4])]})
        self.assertEqual(result.final['scratch'][0],0xdeadbeef)
        self.assertEqual(result.final['selectors'][1],0x1234)
        self.assertEqual(result.final['parameters'][:2],[9,4])

    def test_all_executors_preserve_loop_instruction_visits(self) -> None:
        self.compare(fixture({0:command('3d 05 00 03000000 44 1a00 2c 05 00 01000000 43 0600 5b')}))

    def test_undefined_shift_keeps_prefix_and_never_matches(self) -> None:
        for shift in (31,32,255):
            data=fixture({0:command(f'02 00 00 8300 03 05 43 {shift:02x}000000 02 02 00 44 5b')})
            rom=self.directory/'undefined.rom'
            rom.write_bytes(data)
            build_rendered(rom,self.directory/'oracle/atom_oracle.c',self.directory/'compiled')
            result=execute(data,decompile_rom(data).to_dict(),0,0)
            self.assertEqual(result.classification,'undefined-behavior')
            self.assertIsNone(result.final)
            for binary in (self.directory/'oracle/atom_oracle',self.directory/'compiled/decompiled_atom'):
                observed,_=run_binary(binary,rom,0,0,{})
                self.assertEqual(observed.classification,'undefined-behavior')
                self.assertIsNone(observed.final)
                self.assertEqual(observed.visits,result.visits)
                self.assertEqual(observed.hardware_events,result.hardware_events)
                self.assertEqual(len(observed.physical_reads),1)

    def test_pll_and_mc_overrides_are_separate_domains(self) -> None:
        data=fixture({0:command('02 06 00 10 02 07 01 10 5b')})
        result=self.compare(data,{'reads':[dict(domain='PLL',address=16,values=[9]),
                                          dict(domain='MC',address=16,values=[4])]})
        self.assertEqual(result.final['parameters'][:2],[9,4])

    def test_raw_selector_reads_and_nested_repeated_calls_have_call_identity(self) -> None:
        data=fixture({0:command('01 05 8200 34120000 52 01 52 01 02 00 02 8200 5b'),
                      1:command('02 00 00 8200 02 00 01 8300 5b')})
        result=self.compare(data)
        self.assertEqual(len(result.physical_reads),5)
        self.assertEqual(len(result.reads),2)
        self.assertEqual(result.final['accesses'],2)
        self.assertEqual([(r['call'],r['parent_call']) for r in result.physical_reads],
                         [(2,1),(2,1),(3,1),(3,1),(1,0)])
        self.assertEqual([r['value'] for r in result.physical_reads if r['address']==0x82],[0x1234]*3)

    def test_iio_selector_reads_are_independent_physical_events(self) -> None:
        data=bytearray(fixture({0:command('01 05 8200 78563412 37 0500 02 00 00 1000 01 05 1000 05000000 5b')}))
        methods=bytes.fromhex('01 05 02 8200 03 8400 02 8300 09 0000 01 85 02 8200 03 8600 09 0000')
        struct.pack_into('<HBB',data,0x200,4+24*2,1,1)
        struct.pack_into('<H',data,0x204+23*2,0x300)
        struct.pack_into('<HBB',data,0x300,4+len(methods),1,1)
        data[0x304:0x304+len(methods)]=methods
        result=self.compare(bytes(data))
        self.assertEqual([r['address'] for r in result.physical_reads],[0x82,0x83,0x82])
        self.assertEqual([e['event'] for e in result.hardware_events],['write','read','write','read','read','write'])
        self.assertEqual(result.final['accesses'],1)
        self.assertEqual(len(result.reads),1)

    def test_long_poll_read_override_is_not_truncated_at_256_values(self) -> None:
        data=fixture({0:command('02 00 00 8300 3d 05 00 00000000 49 0600 5b')})
        values=[1]*300+[0]
        result=self.compare(data,{'reads':[dict(domain='MMIO',address=0x83,values=values)]})
        self.assertEqual([r['value'] for r in result.physical_reads],values)
        self.assertEqual(result.final['accesses'],301)

    def test_legacy_write_protocol_is_unchanged_without_state_option(self) -> None:
        rom=self.directory/'legacy.rom'
        rom.write_bytes(fixture({0:command('01 05 1000 07000000 5b')}))
        build_rendered(rom,self.directory/'oracle/atom_oracle.c',self.directory/'compiled')
        for binary in (self.directory/'oracle/atom_oracle',self.directory/'compiled/decompiled_atom'):
            process=subprocess.run([str(binary),str(rom),'0','0'],capture_output=True,text=True,check=True)
            self.assertEqual(parse_trace(process.stdout),[(0,6,'MMIO',16,7)])
            self.assertNotIn('@',process.stdout)


if __name__=='__main__':
    unittest.main()
