#!/usr/bin/env python3
"""Single-invocation, dependency-free CLI entrypoint. No installation into the host."""
import os
from pathlib import Path
import sys

if __name__ == '__main__':
    if sys.version_info < (3, 10):
        sys.exit('open-pa-go requires Python 3.10+')
    os.umask(0o077)
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parent / 'engine'))
    import commands
    sys.exit(commands.main(sys.argv[1:]))
