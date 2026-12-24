#!/usr/bin/env python3
"""Generate scalar PowerPlay layouts from pinned AMD MIT Linux headers.

Supply atom-types.h, atomfirmware{,id}.h and the policy/SMU headers named
in SPECS, from Linux v6.18, except smu11_driver_if_sienna_cichlid.h from
v5.10 drivers/gpu/drm/amd/pm/inc (SMU version 6). Save the v6.18 Sienna
header beside it as smu11_driver_if_sienna_cichlid_v6_18.h. The generator
hash-checks every input. Requires clang and cc.

Navi24 uses the unmodified v6.18 Beige Goby type via a preprocessor member-type
substitution while including the common wrapper header. Its accepted SMU
versions 5 and 6 come from the stock policy fixtures, not the Sienna macro 7.
No third-party editor is a runtime dependency.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

BASE = 'https://github.com/torvalds/linux/blob/v6.18/drivers/gpu/drm/amd/'
SPECS = [
    ('vega10', None, 'vega10_pptable.h', 'struct _ATOM_Vega10_POWERPLAYTABLE', [8,1]),
    ('vega20', 'smu11_driver_if.h', 'vega20_pptable.h', 'ATOM_Vega20_POWERPLAYTABLE', [11,0]),
    ('navi10','smu11_driver_if_navi10.h','smu_v11_0_pptable.h','struct smu_11_0_powerplay_table',[12,0]),
    ('navi22','smu11_driver_if_sienna_cichlid.h','smu_v11_0_7_pptable.h','struct smu_11_0_7_powerplay_table',[16,0]),
    ('navi22-supplement','smu11_driver_if_sienna_cichlid_v6_18.h','smu_v11_0_7_pptable.h','struct smu_11_0_7_powerplay_table',[]),
    ('navi24','smu11_driver_if_sienna_cichlid_v6_18.h','smu_v11_0_7_pptable.h','struct smu_11_0_7_powerplay_table',[19,0]),
    ('navi32','smu13_driver_if_v13_0_7.h','smu_v13_0_7_pptable.h','struct smu_13_0_7_powerplay_table',[20,0]),
    ('navi48','smu14_driver_if_v14_0.h','smu_v14_0_2_pptable.h','struct smu_14_0_2_powerplay_table',[23,0]),
]

for record in ('State', 'CLK_Dependency_Record', 'GFXCLK_Dependency_Record',
               'GFXCLK_Dependency_Record_V2', 'MCLK_Dependency_Record',
               'MM_Dependency_Record', 'PCIE_Record', 'Voltage_Lookup_Record',
               'Thermal_Controller', 'Fan_Table', 'Fan_Table_V2',
               'PowerTune_Table', 'PowerTune_Table_V2', 'Hard_Limit_Record'):
    SPECS.append(('vega10/'+record,None,'vega10_pptable.h',
                  'ATOM_Vega10_'+record,[]))


HEADER_SHA256 = {
    'atom-types.h': 'ca242c70b270fa2fe3e182dce87e7838fe909c44ec8ddefd0df546b1f851e223',
    'atomfirmware.h': 'be8817aba46ed37ad412da72e5cf07d3777c850aa98f0463f85b1db7a8a53c10',
    'atomfirmwareid.h': '9e6bd22e466b4b0d608a61ffb9a424c1b8fcf8b9430fefa2b8671ef356387817',
    'vega10_pptable.h': '29f48b7b828b115fe7a955e73a2ca6db955c830ed6deea233bea79069003547c',
    'smu_v11_0_pptable.h': '2a2975d08ce2b4f9b8867d77b32e3b3930e975929d7a7ede8f46c84a24da5fea',
    'smu_v11_0_7_pptable.h': '20f17a93917bc24ca40dbbbf78bbb5ea54521f505f88039fff96f498aea6731b',
    'smu_v13_0_7_pptable.h': '49a82d4c6460b459dd3c5866182658ee2e52e3df2752d2fa816d31b0f52dc6f6',
    'smu_v14_0_2_pptable.h': 'e7a91fe273cd4be9708d8a9b7a996d304ce4811bcd8c0d92c5c8b953c061a825',
    'smu11_driver_if_navi10.h': '44edd47e4e9fd94cd5dc62c4de754f586507b90beceb9cb860a9983466b5191f',
    'smu11_driver_if_sienna_cichlid.h': '41ecf48996b11daba5280c50a18132156f0044df6c621fdf29235261a2cfe6b3',
    'smu13_driver_if_v13_0_7.h': '8d2c64ee81d893c9dad5582564a189a663137c5ca4b20f3829a2e0ecce2aa96a',
    'smu14_driver_if_v14_0.h': 'c2ffa9a87012f56cd420fec3823ad42a3dfc74d10800cc89446d3acbb57988bf',
    'smu11_driver_if.h': '1e982b1726bfbd1b3f7718009b6b606b9e93f25b045ad024875023feadc5e041',
    'vega20_pptable.h': '8a3bcc31062b3b808e6d1856a0afe510f7d0f29583d2656581ccaac95d9c7f3d',
    'smu11_driver_if_sienna_cichlid_v6_18.h': 'c722e379588e75090e7a42c63c42b403ce305545485d02bc6853264584bb0076',
}

# These revisions are independent. Vega20's usTableSize describes the whole
# table; later wrappers use table_size for the start of their SMU section.
POLICY_VERSIONS = {
    'vega10': dict(wrapper_revision=0),
    'vega20': dict(legacy=False, wrapper_revision=2, nested_revisions={'power_saving_clock/revision': 1, 'overdrive_table/revision': 1}, table_size_field='usTableSize', table_size_kind='total'),
    'navi10': dict(wrapper_revision=1, nested_revisions={'power_saving_clock/revision': 1, 'overdrive_table/revision': 0x80}, table_size_field='table_size'),
    'navi22': dict(revisions=[[16, 0], [15, 0], [18, 0]], revision_families={'15.0': 'navi21', '18.0': 'navi23'}, wrapper_revision=2, nested_revisions={'power_saving_clock/revision': 1, 'overdrive_table/revision': 0x81}, table_size_field='table_size'),
    'navi24': dict(legacy=False, wrapper_revision=2, nested_revisions={'power_saving_clock/revision': 1, 'overdrive_table/revision': 0x81}, table_size_field='table_size', smu_versions=[5, 6]),
    'navi32': dict(wrapper_revision=3, nested_revisions={'overdrive_table/revision': 0x83}, table_size_field='table_size'),
    'navi48': dict(wrapper_revision=5, nested_revisions={'overdrive_table/revision': 1}),
}
VEGA20_NAMES = {'sHeader': 'header', 'PowerSavingClockTable': 'power_saving_clock',
                'OverDrive8Table': 'overdrive_table', 'smcPPTable': 'smc_pptable'}


def generate(headers) -> dict:
    for name, expected in HEADER_SHA256.items():
        if hashlib.sha256((headers/name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"Header {name} differs from its pinned source")
    layouts = []
    for family, smu, header, root, revision in SPECS:
        includes = '#include <stdint.h>\n#include <stddef.h>\n#include <stdio.h>\n#define __counted_by(x)\n#include "atom-types.h"\n#include "atomfirmware.h"\n'
        for name in [smu,header]:
            if family == 'navi24' and name == header:
                includes += '#define PPTable_t PPTable_beige_goby_t\n'
            if name: includes += f'#include "{name}"\n'
        if family == 'navi24':
            includes += '#undef PPTable_t\n'
        with tempfile.TemporaryDirectory() as temporary:
            probe=Path(temporary)/'probe.c'; executable=Path(temporary)/'probe'
            probe.write_text(includes)
            ast=json.loads(subprocess.check_output(['clang','-I',str(headers),'-Xclang','-ast-dump=json','-fsyntax-only',str(probe)]))
            nodes={}; records={}; aliases={}
            def visit(node) -> None:
                if 'id' in node: nodes[node['id']]=node
                if node.get('kind')=='RecordDecl' and node.get('completeDefinition') and node.get('name'):
                    records['struct '+node['name']]=node
                for child in node.get('inner',[]): visit(child)
            visit(ast)
            for node in nodes.values():
                if node.get('kind')=='TypedefDecl':
                    def find_record(n):
                        if n.get('kind')=='RecordType': return nodes.get(n['decl']['id'])
                        for child in n.get('inner',[]):
                            found=find_record(child)
                            if found: return found
                    record=find_record(node)
                    if record: aliases[node['name']]=record
            source_lines=[line for source_name in [header,smu,'atomfirmware.h'] if source_name for line in (headers/source_name).read_text().splitlines()]
            comments={}
            for line in source_lines:
                match=re.search(r'\b(\w+)\s*(?:\[[^;]*\])?\s*;\s*(.*)',line)
                if match and match[2]: comments[match[1]]=match[2].removeprefix('//').removeprefix('/*').removesuffix('*/').strip()
            # Resolve encoding from the declaration's own source offset. A
            # global member-name lookup confuses QuadraticFixedPoint_t.a with
            # QuadraticInt_t.a, which have different numeric encodings.
            def float32_declaration(field) -> bool:
                if field['type']['qualType'] == 'float':
                    return True
                offset = field.get('loc', {}).get('offset')
                if offset is None:
                    return False
                for source_name in (header, smu):
                    if not source_name:
                        continue
                    tail = (headers/source_name).read_text()[offset:].split('\n', 1)[0]
                    if re.match(re.escape(field['name']) + r'\b', tail) and re.search(r'IEEE.*float', tail, re.I):
                        return True
                return False
            fields=[]
            def walk(type_name, expression='', path='', encoding=None) -> None:
                array=re.fullmatch(r'([^\[]+)\[(\d+)\](.*)',type_name)
                if array:
                    for i in range(int(array[2])): walk(array[1]+array[3],f'{expression}[{i}]',f'{path}/{i}', encoding)
                    return
                record=records.get(type_name) or aliases.get(type_name)
                if record:
                    for field in record.get('inner',[]):
                        name=field.get('name','')
                        if field['kind']!='FieldDecl' or re.search('reserve|padding|spare|mmhub',name,re.I): continue
                        qual=field['type']['qualType']
                        walk(qual,expression+('.' if expression else '')+name,path+('/' if path else '')+name, 'float32' if float32_declaration(field) else encoding)
                else:
                    if '*' in type_name or '[' in type_name: raise ValueError(type_name)
                    name=next(part for part in reversed(path.split('/')) if not part.isdigit())
                    comment=''
                    comment=comments.get(name,'')
                    fields.append(dict(name=path,expression=expression,type=type_name,description=comment))
                    if encoding:
                        fields[-1]['encoding'] = encoding
            walk(root)
            lines=[includes,'int main(void) {',f'printf("SIZE %zu\\n",sizeof({root}));']
            sections=[('smcPPTable' if family == 'vega20' else 'smc_pptable')] if smu else []
            if family in ('navi32','navi48'): sections += ['smc_pptable.SkuTable','smc_pptable.BoardTable']
            if family=='navi48': sections += ['smc_pptable.CustomSkuTable']
            for section in sections:
                lines.append(f'printf("SECTION {section} %zu %zu\\n",offsetof({root},{section}),sizeof((({root}*)0)->{section}));')
            for i,f in enumerate(fields):
                exp=f['expression']
                lines.append(f'printf("{i} %zu %zu\\n",offsetof({root},{exp}),sizeof((({root}*)0)->{exp}));')
            lines.append('return 0;}');probe.write_text('\n'.join(lines))
            subprocess.run(['cc','-I',str(headers),str(probe),'-o',str(executable)],check=True)
            output=subprocess.check_output([str(executable)],text=True).splitlines()
            size=int(output[0].split()[1])
            section_layouts={}
            for line in output[1:]:
                if line.startswith('SECTION '):
                    _,name,offset,width=line.split();section_layouts[name]=dict(offset=int(offset),size=int(width));continue
                i,offset,width=map(int,line.split());fields[i].update(offset=offset,size=width)
            for f in fields:
                f.pop('expression')
                if family == 'vega20':
                    parts = f['name'].split('/')
                    parts[0] = VEGA20_NAMES.get(parts[0], parts[0])
                    if len(parts) > 1 and parts[0] in ('power_saving_clock', 'overdrive_table') and parts[1] in ('ucTableRevision', 'ucODTableRevision'):
                        parts[1] = 'revision'
                    f['name'] = '/'.join(parts)
            if family == 'vega20':
                section_layouts['smc_pptable'] = section_layouts.pop('smcPPTable')
        header_reference = BASE + ('pm/powerplay/hwmgr/' if family.startswith(('vega10', 'vega20')) else 'pm/swsmu/inc/') + header
        smu_reference = (BASE + 'pm/swsmu/inc/pmfw_if/' + smu) if smu else None
        if family in ('navi24', 'navi22-supplement'): smu_reference=BASE + 'pm/swsmu/inc/pmfw_if/smu11_driver_if_sienna_cichlid.h'
        if family=='vega20': smu_reference=BASE + 'pm/powerplay/inc/smu11_driver_if.h'
        if family=='navi22': smu_reference='https://github.com/torvalds/linux/blob/v5.10/drivers/gpu/drm/amd/pm/inc/smu11_driver_if_sienna_cichlid.h'
        layout=dict(reference=header_reference, smu_reference=smu_reference,family=family,revision=revision,structure=root,size=size,sections=section_layouts,header=header,smu_header=smu,fields=fields)
        if family in POLICY_VERSIONS:
            layout.update(POLICY_VERSIONS[family])
        if smu:
            source=(headers/smu).read_text()
            match=re.search(r'#define\s+(?:PPTABLE_VERSION|PPTABLE_\w+_SMU_VERSION)\s+(0x[0-9A-Fa-f]+|\d+)',source)
            layout['smu_version']=int(match[1],0)
            if family == 'navi24':
                layout['smu_header_version'] = layout['smu_version']
                layout['smu_version'] = 6
        layouts.append(layout)
    supplement = next(item for item in layouts if item['family'] == 'navi22-supplement')
    target = next(item for item in layouts if item['family'] == 'navi22')
    # MPT's scalar accesses prove the meaning of these formerly omitted bytes
    # in the SMU6 policy. Do not import unrelated SMU7 fields or revision gates.
    for member in supplement['fields']:
        if not member['name'].startswith(('smc_pptable/PerPartDroopVsetGfxDfll/', 'smc_pptable/PerPartDroopModelGfxDfll/')):
            continue
        assert not any(existing['offset'] < member['offset'] + member['size'] and member['offset'] < existing['offset'] + existing['size'] for existing in target['fields'])
        target['fields'].append(dict(member, legacy=False, reference=supplement['smu_reference']))
    target['fields'].sort(key=lambda member: member['offset'])
    layouts.remove(supplement)
    manifest = json.loads(Path(__file__).with_name('mpt_field_manifest.json').read_text())
    captures = dict(manifest['families'], navi24=manifest['families']['navi22'])
    for family, capture in captures.items():
        layout = next(item for item in layouts if item['family'] == family)
        for access in capture['accesses']:
            if access['encoding'] != 'float32':
                continue
            member = next(item for item in layout['fields'] if item['offset'] == access['offset'] and item['size'] == access['size'])
            member['encoding'] = 'float32'
        for member in layout['fields']:
            if member['name'].startswith('smc_pptable/FeaturesToRun/'):
                word = int(member['name'].rsplit('/', 1)[1])
                member['bit_names'] = {str(item['bit'] % 32): item['label'] for item in capture['feature_labels'] if item['bit'] // 32 == word}
    license_text='\n\n'.join(dict.fromkeys((headers/name).read_text().split('*/',1)[0]+'*/' for spec in SPECS for name in (spec[1],spec[2]) if name))
    return dict(reference=BASE,source_sha256=HEADER_SHA256,license=license_text,provenance='Leaf paths from clang AST; byte offsets and widths measured by compiling offsetof/sizeof against hash-pinned AMD MIT Linux v6.18 headers, with the v5.10 SMU6 Sienna header retained for existing fields. Navi24 substitutes the v6.18 Beige Goby member type in the common wrapper at preprocessing time. Reserved/padding/spare fields omitted except MPT-proven supplemental PerPartDroop leaves, compiled from the newer header. MPT-proven float32 encodings and feature labels use mpt_field_manifest.json.',layouts=layouts)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('headers',type=Path);parser.add_argument('output',type=Path)
    args=parser.parse_args();args.output.write_text(json.dumps(generate(args.headers.resolve()),indent=2)+'\n')
