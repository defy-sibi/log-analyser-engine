"""The number formatting shared by the report page and its PDF, run in Node as the browser would."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "app/static/format.js"


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
def test_readings_keep_the_decimals_their_unit_needs():
    cases = [
        ("reading(116.82, 'A')", "116.8 A"), ("reading(12, 'V')", "12.00 V"), ("reading(1617, 'mAh')", "1617 mAh"),
        ("reading(0.035, 'V', 'max_cell_difference')", "0.035 V"), ("reading(0.004, 'ratio')", "<0.01 ratio"),
        ("reading(-0.001, 'deg')", "0.0 deg"), ("reading(0, 'count')", "0 count"), ("reading(null, 'm')", "—"),
        ("reading(250, 'm')", "250.0 m"), ("reading(3, 'of 5')", "3 of 5"),
        ("clock(-54)", "-0:54"), ("clock(-0.4)", "0:00"), ("clock(-114.2)", "-1:54"), ("clock(59.6)", "1:00"), ("clock(7322)", "122:02"),
        ("limit(0.800000011920929)", "0.8"), ("limit(0.15)", "0.15"), ("limit(12)", "12")]
    js = f"globalThis.window = {{}}; {SCRIPT.read_text()}; const {{ reading, limit, clock }} = window.DefyFormat;"
    js += f"console.log(JSON.stringify([{', '.join(c for c, _ in cases)}]))"
    out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert dict(zip([c for c, _ in cases], out, strict=True)) == dict(cases)
