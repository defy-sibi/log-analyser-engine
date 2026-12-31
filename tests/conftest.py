from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.update(DJI_API_KEY="", PAYPAL_CLIENT_ID="", PAYPAL_CLIENT_SECRET="", RAZORPAY_KEY_ID="", RAZORPAY_KEY_SECRET="", SELLER_NAME="",
                  SELLER_GSTIN="", SELLER_ADDRESS="", SELLER_EMAIL="", SELLER_PHONE="")  # never use real credentials from a local .env

# Real logs used by parser and golden tests. Private: never committed (see tests/golden/README.md).
REAL_LOGS = Path(os.environ.get("DEFY_TEST_LOGS", ROOT / "tests" / "golden" / "logs"))


@pytest.fixture(scope="session")
def synth_dir(tmp_path_factory) -> Path:
    """Every synthetic scenario, generated once per test session."""
    from tests.synth import EXPECTED, make_flight

    d = tmp_path_factory.mktemp("synth")
    for name in EXPECTED:
        make_flight(d / f"{name}.bin", set() if name == "healthy" else {name})
    return d


@pytest.fixture(scope="session")
def px4_dir(tmp_path_factory) -> Path:
    """Every synthetic PX4 scenario (.ulg), generated once per test session."""
    from tests.synth_px4 import PX4_EXPECTED, make_px4_flight

    d = tmp_path_factory.mktemp("px4")
    for name in PX4_EXPECTED:
        make_px4_flight(d / f"{name}.ulg", set() if name == "healthy" else {name})
    return d


def real_log(name: str) -> Path:
    p = REAL_LOGS / name
    if not p.exists():
        pytest.skip(f"real log {name} not present in {REAL_LOGS}")
    return p
