"""Golden tests: does each check's verdict match what an expert would say about the log?

Synthetic scenarios always run. Real logs run when present in tests/golden/logs (or $DEFY_TEST_LOGS),
with their expected statuses in labels.yaml.
"""
from pathlib import Path

import pytest
import yaml

from engine import analyse
from tests.conftest import REAL_LOGS
from tests.synth import EXPECTED
from tests.synth_px4 import PX4_EXPECTED

LABELS = yaml.safe_load((Path(__file__).with_name("labels.yaml")).read_text()) or {}


@pytest.mark.parametrize("scenario", sorted(EXPECTED))
def test_synthetic_scenario(synth_dir, scenario):
    report = analyse(synth_dir / f"{scenario}.bin")
    got = {c.id: c.status.value for c in report.checks}
    want = {k: EXPECTED[scenario].get(k, "pass") for k in got}
    assert got == want


@pytest.mark.parametrize("scenario", sorted(PX4_EXPECTED))
def test_px4_scenario(px4_dir, scenario):
    report = analyse(px4_dir / f"{scenario}.ulg")
    got = {c.id: c.status.value for c in report.checks}
    want = {k: PX4_EXPECTED[scenario].get(k, "pass") for k in got}
    assert got == want


@pytest.mark.parametrize("name", sorted(LABELS))
def test_real_log(name):
    path = REAL_LOGS / name
    if not path.exists():
        pytest.skip(f"{name} not present")
    report = analyse(path)
    got = {c.id: c.status.value for c in report.checks}
    expect = LABELS[name]["expect"]
    assert {k: got[k] for k in expect} == expect
    assert "fail" not in got.values() or LABELS[name]["problem"] != "healthy"
