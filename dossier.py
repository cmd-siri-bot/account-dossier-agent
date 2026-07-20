#!/usr/bin/env python
"""Entry point: python dossier.py "Company Name" [--refetch] [--include-unverified / --no-include-unverified]"""

import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8")

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from dossier_agent.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
