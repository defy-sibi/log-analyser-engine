"""Compare Defy's verdicts with owner labels on public PX4 Flight Review logs.

    python -m scripts.compare_px4 fetch --per-group 100   # pick and download logs (~10 per minute)
    python -m scripts.compare_px4 run                     # analyse them and write the comparison

Logs come from review.px4.io (public logs, CC-BY PX4). Each has the owner's rating (great, good,
unsatisfactory, crash_pilot, crash_sw_hw) and optional error labels (Vibration, Sensor-error,
Component-failure, ...). These are owners' opinions, not expert verdicts, so the output is a list of
agreements and disagreements to review, not a score to optimise blindly.

Everything lands in tests/public/px4/ (git-ignored): dbinfo.json, logs/, picked.json, results.csv,
summary.md.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import random
import shutil
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / "tests" / "public" / "px4"
LOGS = OUT / "logs"
DBINFO_URL = "https://review.px4.io/dbinfo"
DOWNLOAD_URL = "https://review.px4.io/download"
PLOT_URL = "https://review.px4.io/plot_app?log="
DELAY_S = 6  # Flight Review asks for at most 10 requests a minute



def _tls() -> ssl.SSLContext:
    """Use certifi's CA bundle when installed: Homebrew/python.org Pythons often can't find the system one."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


TLS = _tls()


def _gunzip_if_needed(path: Path) -> None:
    """Flight Review can send gzip bodies without saying so; store them uncompressed."""
    with path.open("rb") as f:
        if f.read(2) != b"\x1f\x8b":
            return
    tmp = path.with_suffix(path.suffix + ".tmp")
    with gzip.open(path, "rb") as src, tmp.open("wb") as dst:
        shutil.copyfileobj(src, dst, 1 << 20)
    tmp.replace(path)
LABELS = {1: "Other", 2: "Vibration", 3: "Airframe-design", 4: "Sensor-error", 5: "Component-failure",
          6: "Software", 7: "Human-error", 8: "External-conditions"}
MULTIROTOR = {"quadrotor", "hexarotor", "octorotor", "tricopter", "coaxial", "dodecarotor"}
CHECKS = ["vibration", "gps", "ekf", "power", "failsafes", "attitude", "motors", "battery"]
# Which Defy checks should react to which owner label.
LABEL_CHECKS = {"Vibration": ["vibration"], "Sensor-error": ["gps", "ekf", "vibration"],
                "Component-failure": ["motors", "power", "battery", "failsafes", "attitude"]}
BAD_LABELS = set(LABEL_CHECKS)


def group_of(e: dict) -> str | None:
    labels = {LABELS.get(i, "") for i in e.get("error_labels") or []}
    rating = (e.get("rating") or "").lower()
    if rating == "crash_sw_hw" or labels & BAD_LABELS:
        return "problem"
    if rating in ("good", "great") and not labels:
        return "healthy"
    return None


def fetch(per_group: int, seed: int, max_minutes: int) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(exist_ok=True)
    db = OUT / "dbinfo.json"
    if not db.exists():
        print("downloading the public log list (large, takes a minute)...")
        with urllib.request.urlopen(DBINFO_URL, timeout=600, context=TLS) as r:
            db.write_bytes(r.read())
    _gunzip_if_needed(db)
    entries = json.loads(db.read_text())
    print(f"{len(entries)} public logs")

    by_group: dict[str, dict[str, dict]] = defaultdict(dict)  # one log per vehicle per group
    for e in entries:
        if (e.get("mav_type") or "").lower() not in MULTIROTOR:
            continue
        if not 60 <= (e.get("duration_s") or 0) <= max_minutes * 60:
            continue
        g = group_of(e)
        if g:
            key = e.get("vehicle_uuid") or e["log_id"]
            by_group[g].setdefault(key, e)
    rng = random.Random(seed)
    picked = []
    for g in ("problem", "healthy"):
        pool = list(by_group[g].values())
        rng.shuffle(pool)
        print(f"{g}: {len(pool)} candidate vehicles, taking {min(per_group, len(pool))}")
        for e in pool[:per_group]:
            picked.append({"group": g, **{k: e.get(k) for k in (
                "log_id", "rating", "error_labels", "description", "feedback", "mav_type", "sys_hw",
                "ver_sw_release", "duration_s", "log_date", "airframe_name")}})
    (OUT / "picked.json").write_text(json.dumps(picked, indent=1))

    for i, e in enumerate(picked, 1):
        dest = LOGS / f"{e['log_id']}.ulg"
        if dest.exists():
            continue
        print(f"[{i}/{len(picked)}] {e['log_id']} ({e['group']})", flush=True)
        url = DOWNLOAD_URL + "?" + urllib.parse.urlencode({"log": e["log_id"]})
        try:
            tmp = dest.with_suffix(".part")
            with urllib.request.urlopen(url, timeout=600, context=TLS) as r, tmp.open("wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
            _gunzip_if_needed(tmp)
            tmp.rename(dest)
        except (urllib.error.URLError, OSError) as ex:
            print(f"  failed, skipped: {ex}")
        time.sleep(DELAY_S)


def analyse_one(path: Path) -> dict:
    from engine import analyse
    try:
        rep = analyse(path)
    except Exception as ex:  # a public log the engine rejects is itself a finding
        return {"overall": "rejected", "error": f"{type(ex).__name__}: {ex}"[:200]}
    out = {"overall": rep.overall.value, "error": "",
           "took_off": rep.summary.took_off, "notes": " | ".join(rep.notes)[:200]}
    out.update({c.id: c.status.value for c in rep.checks})
    out["findings"] = " | ".join(f"{c.id}: {c.finding}" for c in rep.checks
                                 if c.status.value in ("warn", "fail"))[:600]
    return out


def run() -> None:
    picked = json.loads((OUT / "picked.json").read_text())
    rows = []
    for i, e in enumerate(picked, 1):
        p = LOGS / f"{e['log_id']}.ulg"
        if not p.exists():
            continue
        print(f"[{i}/{len(picked)}] {e['log_id']}", flush=True)
        labels = [LABELS.get(x, str(x)) for x in e.get("error_labels") or []]
        rows.append({"log_id": e["log_id"], "group": e["group"], "rating": e["rating"],
                     "labels": ",".join(labels), "px4": e.get("ver_sw_release"), "hw": e.get("sys_hw"),
                     "description": (e.get("description") or "").replace("\n", " ")[:200],
                     **analyse_one(p)})
    cols = ["log_id", "group", "rating", "labels", "overall", *CHECKS, "took_off", "error", "findings",
            "notes", "px4", "hw", "description"]
    with (OUT / "results.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    (OUT / "summary.md").write_text(summarise(rows))
    print((OUT / "summary.md").read_text())


def pct(n: int, d: int) -> str:
    return f"{n}/{d} ({100 * n / d:.0f}%)" if d else "0/0"


def summarise(rows: list[dict]) -> str:
    ok = [r for r in rows if r["overall"] != "rejected"]
    healthy = [r for r in ok if r["group"] == "healthy"]
    problem = [r for r in ok if r["group"] == "problem"]
    flagged = lambda r: r["overall"] in ("warn", "fail")  # noqa: E731
    L = ["# Defy vs PX4 Flight Review owner labels", "",
         f"Logs analysed: {len(ok)} ({len(rows) - len(ok)} rejected by the engine).", "",
         "## Headline", "",
         f"- Problem logs flagged warn/fail: {pct(sum(map(flagged, problem)), len(problem))}",
         f"- Healthy logs with any fail: {pct(sum(r['overall'] == 'fail' for r in healthy), len(healthy))}",
         f"- Healthy logs with any warn or fail: {pct(sum(map(flagged, healthy)), len(healthy))}", "",
         "## Per check (warn / fail)", "", "| check | healthy | problem |", "|---|---|---|"]
    def wf(rs, c):
        n = [r for r in rs if r.get(c) not in (None, "not_logged")]
        return f"{sum(r[c] == 'warn' for r in n)} / {sum(r[c] == 'fail' for r in n)} of {len(n)}"
    for c in CHECKS:
        L.append(f"| {c} | {wf(healthy, c)} | {wf(problem, c)} |")
    L += ["", "## Owner label vs the checks that should react", "",
          "| label | logs | a matching check warned/failed |", "|---|---|---|"]
    for label, checks in LABEL_CHECKS.items():
        rs = [r for r in problem if label in r["labels"].split(",")]
        hit = sum(any(r.get(c) in ("warn", "fail") for c in checks) for r in rs)
        L.append(f"| {label} | {len(rs)} | {pct(hit, len(rs))} |")
    rs = [r for r in problem if r["rating"] == "crash_sw_hw"]
    L.append(f"| crash_sw_hw rating | {len(rs)} | {pct(sum(map(flagged, rs)), len(rs))} (any check) |")
    L += ["", "## To review", "", "Problem logs Defy passed:", ""]
    L += [f"- [{r['log_id'][:8]}]({PLOT_URL}{r['log_id']}) {r['rating']} {r['labels']}: "
          f"{r['description'][:100]}" for r in problem if not flagged(r)]
    L += ["", "Healthy logs Defy failed:", ""]
    L += [f"- [{r['log_id'][:8]}]({PLOT_URL}{r['log_id']}) {r['findings'][:160]}"
          for r in healthy if r["overall"] == "fail"]
    rej = Counter(r["error"].split(":")[0] for r in rows if r["overall"] == "rejected")
    if rej:
        L += ["", "Rejected by the engine: " + ", ".join(f"{k} x{v}" for k, v in rej.items())]
    L += ["", "Logs: review.px4.io public database, CC-BY PX4."]
    return "\n".join(L) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--per-group", type=int, default=100)
    f.add_argument("--seed", type=int, default=7)
    f.add_argument("--max-minutes", type=int, default=20, help="skip flights longer than this")
    sub.add_parser("run")
    a = ap.parse_args()
    if a.cmd == "fetch":
        fetch(a.per_group, a.seed, a.max_minutes)
    else:
        run()


if __name__ == "__main__":
    main()
