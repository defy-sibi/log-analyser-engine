"""What broke? A summary of logs/incidents.log, for an end-of-day look.

    python -m scripts.incidents              # last 24 hours: counts by kind, then the newest 3 in full
    python -m scripts.incidents --hours 168  # last week
    python -m scripts.incidents --id 3f2a91c0
    python -m scripts.incidents --log-dir /data/logs
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def read_blocks(log_dir: Path) -> list[tuple[datetime, str, str, str]]:
    """(time, kind, id, block text), oldest first, across rotated files."""
    files = sorted(log_dir.glob("incidents.log*"), key=lambda p: -int(p.suffix[1:]) if p.suffix[1:].isdigit() else 0)
    blocks = []
    for f in files:
        for block in f.read_text(encoding="utf-8", errors="replace").split("\n\n"):
            block = block.strip("\n")
            if not block.startswith("=== "):
                continue
            head = [x.strip() for x in block.splitlines()[0][4:].split(" | ")]
            if len(head) < 5:
                continue
            ts = datetime.strptime(head[0], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
            blocks.append((ts, f"{head[2]}: {head[3]}", head[4].removeprefix("id="), block))
    return sorted(blocks, key=lambda b: b[0])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--id", help="print one incident in full")
    ap.add_argument("--show", type=int, default=3, help="how many of the newest to print in full")
    ap.add_argument("--log-dir", type=Path)
    a = ap.parse_args()
    if a.log_dir is None:
        from app.config import Settings

        a.log_dir = Settings(ip_hash_salt="-" * 16).resolved_log_dir  # salt unused; reads .env for paths
    blocks = read_blocks(a.log_dir)
    if a.id:
        hit = [b for b in blocks if b[2] == a.id]
        print(hit[0][3] if hit else f"No incident {a.id} in {a.log_dir}")
        return
    since = datetime.now(UTC) - timedelta(hours=a.hours)
    recent = [b for b in blocks if b[0] >= since]
    if not recent:
        print(f"No incidents in the last {a.hours:g} hours ({a.log_dir}). All good.")
        return
    print(f"{len(recent)} incident(s) in the last {a.hours:g} hours ({a.log_dir}):\n")
    for kind, n in Counter(b[1] for b in recent).most_common():
        last = max(b[0] for b in recent if b[1] == kind)
        print(f"  {n:>4} x  {kind}   (last {last:%Y-%m-%d %H:%M} UTC)")
    for b in recent[-a.show:][::-1]:
        print("\n" + b[3])


if __name__ == "__main__":
    main()
