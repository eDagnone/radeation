import sys

from . import cli
from ..__main__ import atomic_write


if __name__ == '__main__':
    sys.exit(cli(sys.argv[1:], atomic_write))
