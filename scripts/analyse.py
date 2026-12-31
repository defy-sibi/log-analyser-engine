"""Analyse one log from the command line and print the report JSON (without plot series).

    python -m scripts.analyse flight.bin [--signals]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from engine import analyse  # noqa: E402

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("log", type=Path)
    ap.add_argument("--signals", action="store_true", help="include plot series")
    a = ap.parse_args()
    report = analyse(a.log, dji_api_key=os.environ.get("DJI_API_KEY"))
    out = report.model_dump(mode="json") if a.signals else report.body()
    print(json.dumps(out, indent=2))
