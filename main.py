#!/usr/bin/env python3
import sys

import ATRI

if "--check" in sys.argv[1:]:
    from ATRI.selfcheck import run_cli

    raise SystemExit(run_cli())

ATRI.init()

if __name__ == "__main__":
    ATRI.run()
