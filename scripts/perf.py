"""Performance check: build a ~100 MB synthetic log and time analyse() in a fresh process.

    python -m scripts.perf [--mb 100] [--keep /path/big.bin]

Budget (tech spec): under 60 s on the target VPS, under JOB_MEMORY_MB (1536) peak.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CHILD = """
import json, resource, sys, time
sys.path.insert(0, {root!r})
from engine import analyse
t = time.perf_counter()
r = analyse({path!r})
print(json.dumps({{"seconds": round(time.perf_counter() - t, 2),
                  "peak_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
                  "overall": r.overall.value}}))
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mb", type=float, default=100)
    ap.add_argument("--keep", type=Path)
    a = ap.parse_args()
    from tests.synth import make_flight

    path = a.keep or Path(tempfile.mkdtemp()) / "big.bin"
    duration = 1500.0
    filler_hz = max(0.0, (a.mb * 1e6 / 52 - duration * 10 * 15) / duration)  # IMU rows are 52 bytes
    t = time.perf_counter()
    make_flight(path, {"vibration"}, duration=duration, filler_hz=filler_hz)
    size = path.stat().st_size / 1e6
    print(f"built {size:.0f} MB log in {time.perf_counter() - t:.0f} s")
    out = subprocess.run([sys.executable, "-c", CHILD.format(root=str(ROOT), path=str(path))],
                         capture_output=True, text=True, check=True)
    res = json.loads(out.stdout.strip().splitlines()[-1])
    print(json.dumps({"file_mb": round(size), **res}))


if __name__ == "__main__":
    main()
