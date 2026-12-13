"""Run every golden log (synthetic + real) and print expected vs actual status per check.

    python -m scripts.calibrate

Tune thresholds.yaml until this table is clean, and note why beside each changed value.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engine import analyse  # noqa: E402
from tests.synth import EXPECTED, make_flight  # noqa: E402
from tests.synth_px4 import PX4_EXPECTED, make_px4_flight  # noqa: E402

LOGS = ROOT / "tests" / "golden" / "logs"
LABELS = yaml.safe_load((ROOT / "tests" / "golden" / "labels.yaml").read_text()) or {}
CHECKS = ["vibration", "gps", "ekf", "power", "failsafes", "attitude", "motors", "battery"]


def row(name: str, got: dict, want: dict) -> tuple[str, int]:
    cells, bad = [], 0
    for c in CHECKS:
        g, w = got.get(c, "-"), want.get(c)
        if w is None or g == w:
            cells.append(f"{g:<10}")
        else:
            cells.append(f"{g}!={w}"[:10].ljust(10))
            bad += 1
    return f"{name[:26]:<26} " + " ".join(cells), bad


def main() -> None:
    print(f"{'log':<26} " + " ".join(f"{c[:10]:<10}" for c in CHECKS))
    total = 0
    with tempfile.TemporaryDirectory() as d:
        for name, exp in EXPECTED.items():
            p = Path(d) / f"{name}.bin"
            make_flight(p, set() if name == "healthy" else {name})
            got = {c.id: c.status.value for c in analyse(p).checks}
            line, bad = row(f"synth:{name}", got, {k: exp.get(k, "pass") for k in CHECKS})
            print(line)
            total += bad
        for name, exp in PX4_EXPECTED.items():
            p = Path(d) / f"{name}.ulg"
            make_px4_flight(p, set() if name == "healthy" else {name})
            got = {c.id: c.status.value for c in analyse(p).checks}
            line, bad = row(f"px4:{name}", got, {k: exp.get(k, "pass") for k in CHECKS})
            print(line)
            total += bad
    for name, spec in LABELS.items():
        p = LOGS / name
        if not p.exists():
            print(f"{name:<26} (not present)")
            continue
        got = {c.id: c.status.value for c in analyse(p).checks}
        line, bad = row(name, got, spec["expect"])
        print(line)
        total += bad
    print(f"\n{total} mismatch(es)")
    sys.exit(1 if total else 0)


if __name__ == "__main__":
    main()
