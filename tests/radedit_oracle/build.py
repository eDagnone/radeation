from pathlib import Path
import re
import subprocess
import sys

root, out = map(Path, sys.argv[1:3])
for name in ('ati_bios.h', 'ati_bios.cpp'):
    s = (root / name).read_text()
    s = s.replace('typedef unsigned long ul;', 'typedef unsigned int ul;')
    s = re.sub(r'\bconst (\w+) =', r'const int \1 =', s)
    s = s.replace('extern tv_num;', 'extern int tv_num;')
    s = re.sub(r'inline (getCRTon|getTVon)\(', r'inline int \1(', s)
    s = re.sub(r'inline (setCRTon|setTVon)\(', r'inline void \1(', s)
    s = s.replace('*(long*)', '*(int*)')
    s = s.replace('for( int i=0; i < num', 'int i; for( i=0; i < num').replace('for( word chip_init =', 'word chip_init; for( chip_init =').replace('for( int cc =', 'int cc; for( cc =').replace('inline word ati_bios::checksum', 'word ati_bios::checksum').replace('inline ul ati_bios::crc32', 'ul ati_bios::crc32')
    s = re.sub(r'#ifndef __WATCOMC__\s+#include <windows.h>.*?#endif', '', s, flags=re.S)
    (out / name).write_text(s)
subprocess.run(['clang++', '-std=c++98', '-fms-extensions', '-fms-compatibility', '-Wno-format', '-Wno-deprecated', '-w', '-I', str(out), str(out/'ati_bios.cpp'), str(Path(__file__).with_name('probe.cpp')), '-o', str(out/'probe')], check=True)
