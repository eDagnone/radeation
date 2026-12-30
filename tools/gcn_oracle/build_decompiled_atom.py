"""Compile rendered ATOM pseudocode with the reference's hardware-free IO helpers.

Only declaration syntax, intrinsic spelling, and source-marker instrumentation
are adapted. Branches, loops, expressions and operation ordering come from the
renderer. Original ATOM opcode handlers are not dispatched by the lifted entry.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

from radeation_cli.atombios.ir import Function
from radeation_cli.atombios.decompile import decompile_rom, render_function


RUNTIME = r'''
static struct atom_context *lifted_ctx;
#define u8(x) ((uint8_t)(x))
#define u16(x) ((uint16_t)(x))
#define u32(x) ((uint32_t)(x))
#define u64(x) ((uint64_t)(x))
#define abort_on_error(x) do { if(x) return (x); } while(0)
static uint32_t extract(uint32_t x,unsigned lo,unsigned bits) { return (x>>lo) & (bits==32 ? 0xffffffffu : (1u<<bits)-1); }
static uint32_t insert(uint32_t old,uint32_t x,unsigned lo,unsigned bits) {
    uint32_t mask=(bits==32 ? 0xffffffffu : (1u<<bits)-1)<<lo;
    return (old & ~mask) | ((x<<lo)&mask);
}
static uint32_t shl32(uint32_t x,unsigned n) { return x<<n; }
static uint32_t shr32(uint32_t x,unsigned n) { return x>>n; }
static uint32_t ws_bit(unsigned n) { return 1<<n; }
static uint32_t ps_read(uint32_t *p,unsigned i,unsigned n) { return i<n ? p[i] : 0xcdcdcdcdu; }
static uint32_t ws_read(uint32_t *p,unsigned i,unsigned n) { return ps_read(p,i,n); }
static void ps_write(uint32_t *p,unsigned i,unsigned n,uint32_t x) { if(i<n) p[i]=x; }
static void ws_write(uint32_t *p,unsigned i,unsigned n,uint32_t x) { ps_write(p,i,n,x); }
static uint32_t fb_read(uint32_t base,unsigned i,unsigned n) { return base+4*i>n ? 0 : lifted_ctx->scratch[base/4+i]; }
static void fb_write(uint32_t base,unsigned i,unsigned n,uint32_t x) { if(base+4*i<=n) lifted_ctx->scratch[base/4+i]=x; }
static uint32_t rom_read32le(unsigned address) { return rd(lifted_ctx->bios,address,4); }
static uint16_t rom_data_table_offset(unsigned index) { return rd(lifted_ctx->bios,lifted_ctx->data_table+4+2*index,2); }
static uint32_t lifted_reg_read(unsigned mode,unsigned index,unsigned attr) {
    if(mode==0) return reg_read(lifted_ctx->card,index);
    if((mode&0x80) && lifted_ctx->iio[mode&0x7f]) return atom_iio_execute(lifted_ctx,lifted_ctx->iio[mode&0x7f],index,0);
    return 0;
}
static void lifted_reg_write(unsigned mode,unsigned index,unsigned attr,uint32_t value) {
    if(mode==0) reg_write(lifted_ctx->card,index,index==0 ? value<<2 : value);
    else if((mode&0x80) && lifted_ctx->iio[mode&0xff]) atom_iio_execute(lifted_ctx,lifted_ctx->iio[mode&0xff],index,value);
}
static uint32_t lifted_pll_read(unsigned index) { return pll_read(lifted_ctx->card,index); }
static uint32_t lifted_mc_read(unsigned index) { return mc_read(lifted_ctx->card,index); }
static void lifted_pll_write(unsigned index,uint32_t value) { pll_write(lifted_ctx->card,index,value); }
static void lifted_mc_write(unsigned index,uint32_t value) { mc_write(lifted_ctx->card,index,value); }
static void discard(uint32_t x) {}
static void delay_ms(unsigned x) {}
static void delay_us(unsigned x) {}
static void post_card(unsigned x) {}
static void debug_output(unsigned x) {}
static void beep(void) {}
static int call_table(unsigned index,struct atom_context *ctx,uint32_t *PS,unsigned PS_count);
'''


def adapt(function: Function) -> str:
    text = render_function(function)
    if not function.complete:
        raise ValueError('cannot compile incomplete decompilation')
    text = text.replace(f'function {function.name}(ctx, PS, PS_count)',
                        f'static int lifted_{function.table["index"]}(struct atom_context *ctx,uint32_t *PS,unsigned PS_count)')
    text = text.replace(f'WS = zeroed_dwords({function.workspace_dwords});',
                        f'uint32_t WS[{max(1, function.workspace_dwords)}] = {{0}};\n  unsigned scratch_size_bytes=ctx->scratch_size_bytes;\n  unsigned oracle_call=oracle_enter();')
    variables = {}
    for block in function.blocks:
        for op in block.operations:
            if op.target and not op.target.value.startswith('ctx.'):
                variables[op.target.value] = op.target.bits
    declarations = '\n'.join(f'  uint{64 if bits>32 else 32}_t {name};' for name, bits in variables.items())
    start = text.index('{', text.index('static int')) + 1
    text = text[:start] + '\n' + declarations + text[start:]
    fields = dict(quotient='divmul[0]', remainder='divmul[1]', equal='cs_equal', above='cs_above')
    text = re.sub(r'ctx\.(\w+)', lambda m: 'ctx->' + fields.get(m[1], m[1]), text)
    text = re.sub(r'\b(reg_read|reg_write|pll_read|pll_write|mc_read|mc_write)\(', r'lifted_\1(', text)
    text = re.sub(r'/\* @source t=(\d+) \+(0x[0-9a-f]+) rom=0x[0-9a-f]+ \*/',
                  lambda m: f'oracle_visit(oracle_call,{m[1]},{m[2]});', text)
    text = text.replace('return 0;', f'oracle_return(oracle_call,{function.table["index"]},ctx,PS,PS_count,WS,{function.workspace_dwords},0); return 0;')
    return text


def build(rom: Path, oracle_source: Path, output: Path) -> None:
    program = decompile_rom(rom.read_bytes())
    functions = '\n\n'.join(adapt(f) for f in program.functions)
    dispatch = '\nstatic int call_table(unsigned index,struct atom_context *ctx,uint32_t *PS,unsigned PS_count) {\n switch(index) {\n'
    dispatch += ''.join(f'case {f.table["index"]}: return lifted_{f.table["index"]}(ctx,PS,PS_count);\n' for f in program.functions)
    dispatch += 'default: return 0;\n }\n}\n'
    source = oracle_source.read_text()
    main = source.index('int main(int argc, char **argv)')
    source = source[:main] + RUNTIME + functions + dispatch + source[main:]
    original = 'int result=amdgpu_atom_execute_table(ctx,strtoul(argv[2],NULL,0),params,256);'
    if source.count(original) != 1:
        raise ValueError('reference main dispatch not found exactly once')
    source = source.replace(original, 'lifted_ctx=ctx; int result=call_table(strtoul(argv[2],NULL,0),ctx,params,256);')
    output.mkdir(parents=True, exist_ok=True)
    path = output / 'decompiled_atom.c'
    path.write_text(source)
    subprocess.run(['cc','-std=gnu11','-O0','-fsanitize=undefined','-fno-sanitize-recover=all',str(path),'-o',str(output/'decompiled_atom')],check=True)
    report = dict(source_sha256=hashlib.sha256(rom.read_bytes()).hexdigest(),
                  reference_c_sha256=hashlib.sha256(oracle_source.read_bytes()).hexdigest(),
                  compiled_c_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                  scope='Renderer control flow and expressions compiled with declaration/intrinsic adaptation. '
                        'Original IIO helper and deterministic mock hardware retained. Original command opcode dispatch unused.')
    (output/'manifest.json').write_text(json.dumps(report,indent=2)+'\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rom', type=Path)
    parser.add_argument('oracle_source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    build(args.rom,args.oracle_source,args.output)
