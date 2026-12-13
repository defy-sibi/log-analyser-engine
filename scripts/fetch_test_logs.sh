#!/usr/bin/env bash
# Download the public real logs used by the golden tests into tests/golden/logs/.
set -euo pipefail
cd "$(dirname "$0")/.."
DEST=tests/golden/logs
mkdir -p "$DEST"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

# ArduCopter 4.7.0-dev fixture (MIT)
curl -fsSL -o "$DEST/largeprop-quad.bin" \
  https://raw.githubusercontent.com/geoffreyheller/ardupilot-log-tools/main/tests/fixtures/largeprop-quad.bin
# ArduPlane log from pymavlink's tests (LGPL-3.0): used to test vehicle rejection
curl -fsSL -o "$DEST/pymavlink-test.BIN" \
  https://raw.githubusercontent.com/ArduPilot/pymavlink/master/tests/test.BIN
# ArduCopter 3.3.2 text log (GPL-3.0), converted to .bin
curl -fsSL -o "$TMP/energy.log" \
  "https://raw.githubusercontent.com/ThomDietrich/ardupilot-energy-analysis/master/2016-02-28%2017-42-01.log"
python -m scripts.text_to_bin "$TMP/energy.log" "$DEST/copter-3.3.2-energy.bin"
# PX4 1.16 octocopter flight from foxglove/ulog's tests (MIT)
curl -fsSL -o "$DEST/position_setpoint_triplet.ulg" \
  https://raw.githubusercontent.com/foxglove/ulog/main/tests/position_setpoint_triplet.ulg
# PX4 1.15 SITL flight and a PX4 1.11 Cube Orange VTOL log, from pyulog's tests (BSD-3-Clause)
curl -fsSL -o "$DEST/sample_px4_events.ulg" \
  https://raw.githubusercontent.com/PX4/pyulog/main/test/sample_px4_events.ulg
curl -fsSL -o "$DEST/sample_log_small.ulg" \
  https://raw.githubusercontent.com/PX4/pyulog/main/test/sample_log_small.ulg
ls -la "$DEST"
