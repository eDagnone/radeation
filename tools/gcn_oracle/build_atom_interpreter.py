"""Build a concrete test oracle from Linux v6.12's original ATOM interpreter.

Usage: python3 tools/gcn_oracle/build_atom_interpreter.py atom.c atom.h OUTPUT_DIR
The generated executable runs a ROM command against deterministic mock hardware.
It prints physical writes and optional state/raw IO events; it never opens a device or executes native ROM code.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess


PRELUDE = r'''
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
typedef uint32_t u32;
struct mutex { int unused; };
static unsigned long jiffies;
static unsigned steps;
static size_t rom_size;
static unsigned seed;
static unsigned accesses;
static unsigned oracle_table, oracle_offset;
static int state_output;
static uint32_t *root_params;
static unsigned call_serial, call_depth, call_stack[16];
static unsigned hardware_sequence;
static uint32_t oracle_hardware(const char *event,const char *domain,unsigned address,uint32_t value) {
    if(state_output) printf("@{\"kind\":\"hardware\",\"event\":\"%s\",\"sequence\":%u,\"visit_index\":%u,"
        "\"call\":%u,\"parent_call\":%u,\"table\":%u,\"offset\":%u,\"domain\":\"%s\",\"address\":%u,\"value\":%u}\n",
        event,hardware_sequence++,steps-1,call_depth?call_stack[call_depth-1]:0,
        call_depth>1?call_stack[call_depth-2]:0,oracle_table,oracle_offset,domain,address,value);
    return value;
}
static unsigned oracle_enter(void) {
    if(call_depth>=16) { fprintf(stderr,"call depth limit\n"); exit(4); }
    unsigned id=++call_serial; call_stack[call_depth++]=id; return id;
}
static void oracle_visit(unsigned id,unsigned table,unsigned offset) {
    oracle_table=table; oracle_offset=offset;
    if(++steps>20000) { fprintf(stderr,"step limit\n"); exit(4); }
    if(state_output) printf("@{\"kind\":\"visit\",\"call\":%u,\"table\":%u,\"offset\":%u}\n",id,table,offset);
}
static uint32_t rd(void *data, unsigned p, unsigned n) {
    if ((size_t)p + n > rom_size) { fprintf(stderr, "ROM bounds\n"); exit(3); }
    uint32_t v=0; for(unsigned i=0;i<n;i++) v |= (uint32_t)((uint8_t*)data)[p+i] << (8*i);
    return v;
}
#define CU8(p) rd(ctx->bios,(p),1)
#define CU16(p) rd(ctx->bios,(p),2)
#define U8(p) rd(ctx->ctx->bios,(p),1)
#define U16(p) rd(ctx->ctx->bios,(p),2)
#define U32(p) rd(ctx->ctx->bios,(p),4)
#define GFP_KERNEL 0
#define kcalloc(n,s,f) calloc(n,s)
#define kzalloc(n,f) calloc(1,n)
#define kfree free
#define cpu_to_le32(x) (x)
#define get_unaligned_le32(p) (*(p))
#define lower_32_bits(x) ((uint32_t)(x))
#define upper_32_bits(x) ((uint32_t)((x)>>32))
#define do_div(n,b) ((n)/=(b))
#define mutex_lock(x) ((void)0)
#define mutex_unlock(x) ((void)0)
#define pr_info(...) ((void)0)
#define printk(...) ((void)0)
#define DRM_ERROR(...) ((void)0)
#define drm_can_sleep() 1
#define udelay(x) ((void)0)
#define mdelay(x) ((void)0)
#define msleep(x) ((void)0)
#define time_after(a,b) ((a)>(b))
#define jiffies_to_msecs(x) (x)
#define ATOM_TABLE_NAMES_CNT 0
#define ATOM_IO_NAMES_CNT 0
#define ATOM_OP_NAMES_CNT 0
'''

OBSERVATION = r'''
static void oracle_words(uint32_t *words,unsigned count) {
    printf("["); for(unsigned i=0;i<count;i++) printf("%s%u",i?",":"",words[i]); printf("]");
}
static void oracle_shared(struct atom_context *ctx) {
    printf("{\"quotient\":%u,\"remainder\":%u,\"data_block\":%u,\"shift\":%u,"
           "\"fb_base\":%u,\"io_attr\":%u,\"reg_block\":%u,\"io_mode\":%u,\"equal\":%u,\"above\":%u}",
           ctx->divmul[0],ctx->divmul[1],ctx->data_block,ctx->shift,ctx->fb_base,
           ctx->io_attr,ctx->reg_block,ctx->io_mode,ctx->cs_equal,ctx->cs_above);
}
static void oracle_return(unsigned id,unsigned table,struct atom_context *ctx,uint32_t *ps,unsigned count,uint32_t *ws,unsigned ws_count,int result) {
    if(state_output) {
        printf("@{\"kind\":\"return\",\"call\":%u,\"table\":%u,\"parameter_base\":%u,\"parameter_count\":%u,\"result\":%d,\"workspace\":",id,table,(unsigned)(ps-root_params),count,result);
        oracle_words(ws,ws_count); printf(",\"parameters\":"); oracle_words(ps,count);
        printf(",\"shared\":"); oracle_shared(ctx); printf("}\n");
    }
    --call_depth;
}
'''


MAIN = r'''
static uint32_t selectors[8];
struct read_override { char domain[8]; unsigned address, count, used, capacity; uint32_t *values; };
static struct read_override overrides[256];
static unsigned override_count;
static uint32_t mock_value(const char *domain,unsigned address) {
    ++accesses;
    for(unsigned i=0;i<override_count;i++) {
        struct read_override *r=&overrides[i];
        if(!strcmp(domain,r->domain) && address==r->address) {
            unsigned n=r->used++; return r->values[n<r->count?n:r->count-1];
        }
    }
    return (address * 2654435761u) ^ seed ^ (accesses * 0x9e3779b9u);
}
static uint32_t reg_read(struct card_info *c, uint32_t reg) {
    uint32_t value=(reg>=0x80 && reg<=0x8e && !(reg&1)) ? selectors[(reg-0x80)/2] : mock_value("MMIO",reg);
    return oracle_hardware("read","MMIO",reg,value);
}
static void reg_write(struct card_info *c, uint32_t reg, uint32_t val) {
    if (reg>=0x80 && reg<=0x8e && !(reg&1)) selectors[(reg-0x80)/2]=val;
    oracle_hardware("write","MMIO",reg,val);
    printf("%u %u MMIO %08x %08x\n",oracle_table,oracle_offset,reg,val);
}
static uint32_t pll_read(struct card_info *c, uint32_t reg) { return oracle_hardware("read","PLL",reg,mock_value("PLL",reg)); }
static uint32_t mc_read(struct card_info *c, uint32_t reg) { return oracle_hardware("read","MC",reg,mock_value("MC",reg)); }
static void pll_write(struct card_info *c, uint32_t reg, uint32_t val) { oracle_hardware("write","PLL",reg,val); printf("%u %u PLL %08x %08x\n",oracle_table,oracle_offset,reg,val); }
static void mc_write(struct card_info *c, uint32_t reg, uint32_t val) { oracle_hardware("write","MC",reg,val); printf("%u %u MC %08x %08x\n",oracle_table,oracle_offset,reg,val); }
int main(int argc, char **argv) {
    setvbuf(stdout,NULL,_IOLBF,0);
    if (argc<4) return 2;
    FILE *f=fopen(argv[1],"rb"); if(!f) return 2;
    fseek(f,0,SEEK_END); rom_size=ftell(f); rewind(f);
    uint8_t *bios=malloc(rom_size); if(fread(bios,1,rom_size,f)!=rom_size) return 2; fclose(f);
    seed=strtoul(argv[3],NULL,0);
    struct card_info card={.reg_write=reg_write,.reg_read=reg_read,.mc_write=mc_write,
        .mc_read=mc_read,.pll_write=pll_write,.pll_read=pll_read};
    struct atom_context context={.card=&card,.bios=bios};
    struct atom_context *ctx=&context;
    unsigned header=CU16(0x48);
    ctx->cmd_table=CU16(header+30); ctx->data_table=CU16(header+32);
    uint32_t scratch[4096]={0}, params[256];
    root_params=params; ctx->scratch=scratch; ctx->scratch_size_bytes=sizeof(scratch);
    for(unsigned i=0;i<256;i++) params[i]=seed+i;
    for(int i=4;i<argc;i++) {
        if(!strcmp(argv[i],"--state")) { state_output=1; continue; }
        if(!strncmp(argv[i],"--read=",7)) {
            if(override_count>=256) return 2;
            struct read_override *r=&overrides[override_count++];
            char *arg=strdup(argv[i]+7), *colon=strchr(arg,':'), *equal=strchr(arg,'=');
            if(!colon || !equal || colon>equal || colon-arg>=8) return 2;
            *colon=0; *equal=0; strcpy(r->domain,arg); r->address=strtoul(colon+1,NULL,0);
            if(strcmp(arg,"MMIO") && strcmp(arg,"PLL") && strcmp(arg,"MC")) return 2;
            for(char *v=strtok(equal+1,",");v;v=strtok(NULL,",")) {
                if(r->count==r->capacity) {
                    unsigned capacity=r->capacity ? r->capacity*2 : 256;
                    uint32_t *values=realloc(r->values,(size_t)capacity*sizeof(*values));
                    if(!values) return 2; r->values=values; r->capacity=capacity;
                }
                r->values[r->count++]=strtoul(v,NULL,0);
            }
            free(arg); if(!r->count) return 2; continue;
        }
        char *end; unsigned idx=strtoul(argv[i],&end,0);
        if(idx>=256 || *end!='=') return 2;
        params[idx]=strtoul(end+1,NULL,0);
    }
    unsigned iio=CU16(ctx->data_table+4+23*2);
    if(iio) atom_index_iio(ctx,iio+4);
    else ctx->iio=calloc(512,sizeof(uint16_t));
    if(state_output) printf("@{\"kind\":\"schema\",\"schema\":\"atombios-execution-v1\",\"capabilities\":[\"raw-hardware-events-v1\"]}\n");
    int result=amdgpu_atom_execute_table(ctx,strtoul(argv[2],NULL,0),params,256);
    if(state_output) {
        printf("@{\"kind\":\"final\",\"shared\":"); oracle_shared(ctx);
        printf(",\"parameters\":"); oracle_words(params,256);
        printf(",\"scratch\":"); oracle_words(scratch,4096);
        printf(",\"selectors\":"); oracle_words(selectors,8);
        printf(",\"accesses\":%u,\"result\":%d}\n",accesses,result);
    }
    fprintf(stderr,"steps=%u result=%d\n",steps,result);
    for(unsigned i=0;i<override_count;i++) free(overrides[i].values);
    free(ctx->iio); free(bios); return result ? 1 : 0;
}
'''


def build(atom_c: Path, atom_h: Path, output: Path) -> None:
    source, header = atom_c.read_text(), atom_h.read_text()
    constants = header[header.index('#define ATOM_BIOS_MAGIC'):header.index('extern int amdgpu_atom_debug;')]
    interpreter = source[source.index('#define ATOM_COND_ABOVE'):source.index('static void atom_get_vbios_name')]
    # Observe dispatch and completed frames without changing opcode handlers.
    interpreter = interpreter.replace('op = CU8(ptr++);',
        'oracle_visit(oracle_call,index,ptr-base); op = CU8(ptr++);')
    interpreter = interpreter.replace('ectx.ctx = ctx;', 'unsigned oracle_call=oracle_enter();\n\tectx.ctx = ctx;')
    interpreter = interpreter.replace('free:\n\tif (ws)',
        'free:\n\toracle_return(oracle_call,index,ctx,params,params_size,ectx.ws,ectx.ws_size,ret);\n\tif (ws)')
    output.mkdir(parents=True, exist_ok=True)
    c_path, executable = output / 'atom_oracle.c', output / 'atom_oracle'
    license_text = source[:source.index('#include')]
    c_path.write_text(license_text + PRELUDE + constants + OBSERVATION + interpreter + MAIN)
    subprocess.run(['cc', '-std=gnu11', '-O0', '-fsanitize=undefined', '-fno-sanitize-recover=all',
                    str(c_path), '-o', str(executable)], check=True)
    manifest = {'execution_schema': 'atombios-execution-v1',
                'capabilities': ['raw-hardware-events-v1'],
                'sources': {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in (atom_c, atom_h)},
                'generated_source_sha256': hashlib.sha256(c_path.read_bytes()).hexdigest(),
                'scope': 'Original opcode bodies with userspace shims, deterministic mock hardware, '
                         'dispatch budget, optional initialized semantic-state observations before workspace free, '
                         'and physical callback read/write events including selector latch reads. '
                         'Original opcode handlers are unchanged. Only trusted test ROMs; not hardware execution.'}
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('atom_c', type=Path)
    parser.add_argument('atom_h', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    build(args.atom_c, args.atom_h, args.output)
