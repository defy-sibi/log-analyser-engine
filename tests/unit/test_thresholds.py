import pytest
from pydantic import ValidationError

from engine.checks.base import Check
from engine.registry import CHECKS, validate
from engine.thresholds import ThresholdError, load_thresholds, parse_thresholds


def test_every_declared_key_exists():
    validate(load_thresholds())


def test_missing_key_fails_at_validation():
    class Bad(Check):
        threshold_keys = ["vibration.nope"]
    with pytest.raises(ThresholdError):
        validate(load_thresholds(), CHECKS + [Bad()])


def test_log_param_override_and_fallback():
    cfg = load_thresholds()
    used = cfg.resolve("ekf.variance", {"FS_EKF_THRESH": 0.6})
    assert used.value == 0.6 and used.source == "log_param" and used.param == "FS_EKF_THRESH"
    used = cfg.resolve("ekf.variance", {"FS_EKF_THRESH": 0})  # 0 disables the failsafe: use the default
    assert used.value == 0.8 and used.source == "ardupilot_docs"


def test_param_list_takes_first_set():
    cfg = load_thresholds()
    assert cfg.resolve("battery.low_volt", {"FS_BATT_VOLTAGE": 10.5}).param == "FS_BATT_VOLTAGE"
    assert cfg.resolve("battery.low_volt", {"BATT_LOW_VOLT": 14, "FS_BATT_VOLTAGE": 10.5}).value == 14


def test_yaml_rejects_unknown_fields_and_versions_change():
    with pytest.raises((ValidationError, ThresholdError)):
        parse_thresholds(b"g:\n  k: {value: 1, unit: s, source: ardupilot_docs, bogus: 1}\n")
    a = parse_thresholds(b"g:\n  k: {value: 1, unit: s, source: ardupilot_docs}\n")
    b = parse_thresholds(b"g:\n  k: {value: 2, unit: s, source: ardupilot_docs}\n")
    assert a.version != b.version
