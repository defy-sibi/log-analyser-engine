"""Convert a text DataFlash log (Mission Planner .log) into a .bin the engine can read.

    python -m scripts.text_to_bin "2016-02-28 17-42-01.log" out.bin [--all]

By default only the message types the engine uses are kept, which keeps the output small.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pymavlink import DFReader

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from engine.parse import NEEDED_TYPES  # noqa: E402
from tests.dflog import FORMATS, DataFlashWriter  # noqa: E402


def convert(src: Path, dst: Path, keep_all: bool = False) -> int:
    reader = DFReader.DFReader_text(str(src))
    w = DataFlashWriter()
    defined: set[str] = set()
    written = 0
    while True:
        m = reader.recv_msg()
        if m is None:
            break
        name = m.get_type()
        if name in ("FMT", "BAD_DATA") or (not keep_all and name not in NEEDED_TYPES):
            continue
        fmt = m.fmt
        if any(c not in FORMATS or c == "a" for c in fmt.format):
            continue
        if name not in defined:
            w.define(name, fmt.format, ",".join(fmt.columns))
            defined.add(name)
        vals = []
        for col in fmt.columns:
            v = getattr(m, col)
            vals.append(v if not isinstance(v, bytes) else v.decode(errors="replace"))
        try:
            w.write(name, *vals)
            written += 1
        except Exception:  # noqa: BLE001 - skip rows the writer can't pack
            continue
    w.save(dst)
    return written


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("src", type=Path)
    ap.add_argument("dst", type=Path)
    ap.add_argument("--all", action="store_true", help="keep every message type")
    a = ap.parse_args()
    n = convert(a.src, a.dst, a.all)
    print(f"wrote {n} messages to {a.dst}")
