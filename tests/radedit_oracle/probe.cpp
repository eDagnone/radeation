#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "ati_bios.h"

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    ati_bios bios;
    FILE *input = fopen(argv[1], "rb");
    if (!input) return 2;
    bios.len = fread(bios.buf, 1, MAX_BIOS_LEN, input);
    fclose(input);
    int status = bios.check();
    printf("{\"check\":%d,\"gpu\":%ld,\"ram\":%ld,\"cas\":%u,\"ddr_div\":%u}\n",
           status, bios.gpu_clock ? long(bios.gpu_clock - bios.buf) : 0,
           bios.ram_clock ? long(bios.ram_clock - bios.buf) : 0, bios.cas, bios.ddr_div);
    if (argc < 5 || status) return status ? 1 : 0;
    const char *operation = argv[2];
    int value = atoi(argv[3]);
    if (!strcmp(operation, "cas") || !strcmp(operation, "ddr")) {
        int core = bios.getXCLK(), memory = bios.getMCLK();
        if (!strcmp(operation, "cas")) bios.cas = value;
        else bios.ddr_div = value;
        bios.updateTimings();
        bios.updateClocks(core, memory);
    }
    else if (!strcmp(operation, "core")) bios.updateClocks(atof(argv[3]) / 100, bios.getMCLK());
    else if (!strcmp(operation, "memory")) bios.updateClocks(bios.getXCLK(), atof(argv[3]) / 100);
    else if (!strcmp(operation, "crt")) bios.setCRTon(value);
    else if (!strcmp(operation, "font8")) bios.buf[bios.font8x8 + value] ^= 1;
    else if (!strcmp(operation, "font16")) { bios.buf[bios.font8x16 + value] ^= 1; bios.copy9x16(); }
    else if (!strncmp(operation, "refresh", 7)) bios.refresh[3 + 4 * atoi(operation + 7)] = value;
    else return 3;
    FILE *output = fopen(argv[4], "wb");
    if (!output) return 2;
    fwrite(bios.buf, 1, bios.len, output);
    fclose(output);
    return 0;
}
