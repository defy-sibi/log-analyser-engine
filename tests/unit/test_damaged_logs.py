"""Blank, infinite or garbled data must never crash a report or pass as healthy, and has to be explained."""
import copy
import random
import re

import numpy as np
import pandas as pd
import pytest

import engine.parse
from engine import analyse
from engine.checks.vibration import VibrationCheck
from engine.clean import believable_times
from engine.parse import parse_log
from engine.windows import union
from tests.djilog import make_dji_flight
from tests.factories import const, make_ctx, range_s, series
from tests.synth import make_flight
from tests.synth_px4 import make_px4_flight

# Blank these and the check has nothing left to judge.
NEEDS = {
    "ardupilot": {"vibration": ("VIBE", ["VibeX", "VibeY", "VibeZ"]), "gps": ("GPS", ["NSats", "HDop"]),
                  "ekf": ("XKF4", ["SV", "SP", "SH", "SM"]), "attitude": ("ATT", ["Roll", "Pitch"]),
                  "motors": ("RCOU", ["C1", "C2", "C3", "C4"]), "battery": ("BAT", ["Volt"])},
    "px4": {"vibration": ("VIBE", ["Vibe"]), "gps": ("GPS", ["NSats", "HDop"]), "ekf": ("XKF4", ["SV", "SP", "SH", "SM"]),
            "attitude": ("ATT", ["DesRoll", "DesPitch"]), "battery": ("BAT", ["Volt"])},
    "dji": {"gps": ("GPS", ["NSats", "Level"]), "battery": ("BAT", ["Volt"])},
}


@pytest.fixture(scope="module")
def logs(tmp_path_factory):
    d = tmp_path_factory.mktemp("logs")
    make_flight(d / "a.bin", duration=90, rate=4)
    make_px4_flight(d / "p.ulg", duration=90, rate=4)
    make_dji_flight(d / "d.txt", version=10, seconds=90)
    return {"ardupilot": d / "a.bin", "px4": d / "p.ulg", "dji": d / "d.txt"}


@pytest.fixture(scope="module")
def parsed(logs):
    return {k: parse_log(p) for k, p in logs.items()}


def report(monkeypatch, data, table, cols, how):
    """The report for a log with some of its columns spoiled."""
    data = copy.copy(data)
    data.tables = {k: v.copy() for k, v in data.tables.items()}
    df = data.tables[table]
    for c in cols:
        df[c] = df[c].astype(float)
        rows = {"all": slice(None), "some": slice(0, None, 5), "first": slice(0, 1), "inf": slice(0, None, 50)}[how]
        df.iloc[rows, df.columns.get_loc(c)] = np.inf if how == "inf" else np.nan
    monkeypatch.setattr(engine.parse, "parse_log", lambda *a, **k: data)
    return analyse("x")


@pytest.mark.parametrize("kind", ["ardupilot", "px4", "dji"])
def test_no_spoiled_column_crashes_a_check_or_shows_nan(monkeypatch, parsed, kind):
    data, problems = parsed[kind], []
    for table, df in data.tables.items():
        for col in df.select_dtypes("number").columns:
            if table == "PARM" or col in ("t", "TimeUS"):
                continue
            for how in ("all", "some", "first", "inf"):
                for c in report(monkeypatch, data, table, [col], how).checks:
                    if c.status.value == "error" or re.search(r"\b(nan|inf)\b", c.finding) \
                            or not all(np.isfinite(v) for v, _ in c.metrics.values()):
                        problems.append(f"{table}.{col} {how}: {c.id} {c.status.value} {c.finding} {c.metrics}")
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("kind,check", [(k, c) for k, v in NEEDS.items() for c in v])
def test_blank_readings_are_not_a_pass_and_say_why(monkeypatch, parsed, kind, check):
    table, cols = NEEDS[kind][check]
    c = next(c for c in report(monkeypatch, parsed[kind], table, cols, "all").checks if c.id == check)
    assert c.status.value == "not_logged" and not c.unavailable
    assert re.search("blank|had no GPS", c.finding)  # what is wrong
    assert re.search("Likely cause|This is normal", c.finding)  # why
    assert re.search("[Cc]heck|Record|fly part", c.finding)  # what to do


def test_partly_blank_readings_are_judged_and_mentioned(monkeypatch, parsed):
    r = report(monkeypatch, parsed["ardupilot"], "VIBE", ["VibeY"], "all")
    f = next(c for c in r.checks if c.id == "vibration")
    assert f.status.value == "pass" and "X axis and Z axis under" in f.finding and "Not judged: Y axis" in f.finding
    r = report(monkeypatch, parsed["ardupilot"], "BAT", ["Volt"], "some")
    assert "20% of battery voltage" in next(c for c in r.checks if c.id == "battery").finding


def test_blank_voltage_still_reports_a_battery_failsafe(monkeypatch, tmp_path):
    make_flight(tmp_path / "b.bin", {"battery_low"})
    data = parse_log(tmp_path / "b.bin")
    data.tables["ERR"] = pd.DataFrame({"t": [60.0], "Subsys": [6.0], "ECode": [1.0]})
    c = next(c for c in report(monkeypatch, data, "BAT", ["Volt"], "all").checks if c.id == "battery")
    assert c.status.value == "fail" and "Battery failsafe at 1:00" in c.finding and "blank" in c.finding


def test_errors_with_blank_codes_are_not_called_no_errors(monkeypatch, parsed):
    data = copy.copy(parsed["ardupilot"])
    data.tables = {**data.tables, "ERR": pd.DataFrame({"t": [20.0, 30.0], "Subsys": [5.0, 6.0], "ECode": [1.0, 1.0]})}
    c = next(c for c in report(monkeypatch, data, "ERR", ["ECode"], "all").checks if c.id == "failsafes")
    assert c.status.value == "not_logged" and "reported 2 errors" in c.finding and "Likely cause" in c.finding
    c = next(c for c in report(monkeypatch, data, "ERR", ["ECode"], "first").checks if c.id == "failsafes")
    assert c.status.value == "fail" and "1 more error couldn't be identified" in c.finding


def test_one_blank_reading_keeps_the_vibration_finding(monkeypatch, tmp_path):
    make_flight(tmp_path / "v.bin", {"vibration"})
    data = parse_log(tmp_path / "v.bin")
    c = next(c for c in report(monkeypatch, data, "VIBE", ["VibeX", "VibeY", "VibeZ"], "first").checks if c.id == "vibration")
    assert c.status.value in ("warn", "fail") and "peaked at" in c.finding


def test_time_over_the_limit_is_not_added_up_across_axes():
    assert union([(1, 5), (2, 6), (1, 5), (8, 9)]) == [(1, 6), (8, 9)]
    t = range_s(0, 100, hz=10)
    vibe = series(t, IMU=0, VibeX=const(70), VibeY=const(70), VibeZ=const(80), Clip=0)
    assert "above 30 for 100 s" in VibrationCheck().run(make_ctx({"VIBE": vibe})).finding


# ---------------------------------------------------------------- garbled times
def test_garbled_times_are_dropped_and_real_gaps_kept():
    steady = np.arange(0, 300, 0.1)
    spiked = steady.copy()
    spiked[[100, 2000]] = [1e12, 3.0]
    ok = believable_times({"A": spiked, "EV": np.array([5.0, 250.0, 9e9])})
    assert list(np.flatnonzero(~ok["A"])) == [100, 2000] and list(ok["EV"]) == [True, True, False]
    two_flights = np.concatenate([steady, steady + 7200])  # two hours on the ground in between
    assert believable_times({"A": two_flights})["A"].all()
    assert believable_times({"EV": np.array([1.0, 2.0, 3.0, 4.0, 500.0])})["EV"].all()


@pytest.mark.parametrize("kind", ["ardupilot", "px4"])
def test_damaged_file_keeps_its_length_and_says_so(logs, parsed, tmp_path, kind):
    raw, length, notes = logs[kind].read_bytes(), parsed[kind].meta.duration_s, 0
    for seed in range(12):
        b, r = bytearray(raw), random.Random(seed)
        for _ in range(40):
            b[r.randrange(len(b) // 4, len(b))] = r.randrange(256)
        (tmp_path / "x").write_bytes(b)
        rep = analyse(tmp_path / "x")
        assert rep.summary.duration_s <= length + 2
        notes += any("damaged" in n for n in rep.notes)
    assert notes
    assert not parsed[kind].notes  # and an undamaged log isn't accused
