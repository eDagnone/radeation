"""Compile context.c with the system compiler and load it through ctypes.

The library is kept in the user cache directory. Its name is a digest of the
source, the flags, the compiler and the machine, so a change to any of them
compiles it again.
"""
import ctypes
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from functools import cache
from pathlib import Path

SOURCE = Path(__file__).with_name('context.c')
FLAGS = '-std=c99', '-O2', '-fwrapv', '-fPIC', '-shared'


def _open(library):
    kernel = ctypes.CDLL(str(library)).radeation_codec
    kernel.restype = ctypes.c_int64
    kernel.argtypes = [ctypes.c_void_p, ctypes.c_int64, ctypes.c_void_p, ctypes.c_int64,
                       ctypes.c_int, ctypes.c_int, *[ctypes.c_void_p] * 3]
    return kernel


def _build(compiler, source):
    status = os.stat(compiler)
    identity = (source, FLAGS, os.path.realpath(compiler), status.st_size, status.st_mtime_ns,
                sys.platform, platform.machine())
    name = f'context-{hashlib.sha256(repr(identity).encode()).hexdigest()[:32]}.so'
    parents = [None]  # The system temporary directory, if the cache is unusable.
    folder = os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache')
    if os.path.isabs(folder):
        folder = Path(folder, 'radeation')
        try:
            return _open(folder / name)
        except OSError:
            parents.insert(0, folder)
    for parent in parents:
        try:
            if parent:
                parent.mkdir(0o700, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=parent) as scratch:
                library = Path(scratch, name)
                subprocess.run([compiler, *FLAGS, '-o', library, '-x', 'c', '-'], input=source,
                               capture_output=True, check=True, timeout=60)
                kernel = _open(library)
                if parent:
                    os.replace(library, parent / name)
                    for old in parent.glob('context-*.so'):
                        if old.name != name:
                            old.unlink(missing_ok=True)
                return kernel
        except (OSError, subprocess.SubprocessError):
            continue
    return None


@cache
def load():
    """Return the compiled kernel, or None without a working C compiler."""
    compiler = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
    kernel = compiler and _build(compiler, SOURCE.read_bytes())
    if not kernel:
        print('No working C compiler (cc) found. Reading and writing JSON projects will be slow.',
              file=sys.stderr)
    return kernel or None
