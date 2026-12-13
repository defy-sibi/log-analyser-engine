# Defy flight log analyzer: check engine v0.2

Upload an ArduPilot **Copter** log (`.bin`) or a **PX4 multicopter** log (`.ulg`) and get a health
report: 8 checks, each with a pass/warn/fail verdict, a plain-English finding, the threshold it
used and a chart of the signal.

```
engine/      pure analysis library: parse → flight context → 8 checks → report (no web code)
app/         FastAPI service: upload, job runner, SQLite, pages
tests/       unit, synthetic-log, golden real-log and API tests
scripts/     CLI, calibration, perf, test-log download, text→bin converter
```

## Run locally

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env    # then set DATABASE_URL/UPLOAD_DIR to local paths and a random IP_HASH_SALT
uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000 and drop a `.bin` or `.ulg` log on the page. Or just run `bash run-local.sh`.

## Analyse a log without the server

```bash
python -m scripts.analyse path/to/flight.bin            # report JSON to stdout
python -m scripts.analyse path/to/flight.bin --signals  # include chart series
python -m scripts.analyse path/to/flight.ulg            # PX4 logs work the same way
python -m scripts.text_to_bin flight.log flight.bin      # convert a Mission Planner text log first
```

## Tests

```bash
pytest -q                               # 98 tests; real-log tests skip when the logs aren't present
bash scripts/fetch_test_logs.sh         # download the public real logs into tests/golden/logs/
python -m scripts.calibrate             # table of every check on every golden log; exits 1 on a mismatch
python -m scripts.perf --mb 100         # time a 100 MB log
```

Measured on the dev box: 94 MB log analysed in 0.7 s, 265 MB peak memory.

## PX4 logs (.ulg)

`engine/parse_ulog.py` reads the log with pyulog and translates the PX4 topics into the tables the
checks already use, so all 8 checks run unchanged. Where PX4 measures differently, the thresholds
switch to PX4 values (the `px4:` entries in `thresholds.yaml`), and charts show PX4's own names.

| Check | PX4 source |
|---|---|
| Vibration | `vehicle_imu_status.accel_vibration_metric` (warn 0.5 g, fail 1 g: PX4 Flight Review's bands) and `accel_clipping` |
| GPS | `vehicle_gnss` / `vehicle_gps_position` / `sensor_gps`: satellites, HDOP, fix |
| EKF | `estimator_status` velocity/position/height/heading test ratios (above 1 = rejected), `filter_fault_flags` |
| Power | `system_power.voltage5v_v`; log ending armed in the air |
| Events and failsafes | `failsafe_flags` (1.14+) or `vehicle_status` flags, failure detector; only changes while armed count |
| Attitude | `vehicle_attitude` vs `vehicle_attitude_setpoint` |
| Motors | `actuator_motors` (1.13+, motor order from the log) or `actuator_outputs` PWM |
| Battery | `battery_status` voltage, current, cell count, warning level |

Flying time comes from PX4's land detector. Limits: PX4 older than 1.13 logs vibration in other
units, so its level isn't judged (clipping still is). VTOL and fixed-wing logs are rejected.
Tested on PX4 1.11 (rejected VTOL), 1.15 SITL, 1.16 hardware and 11 synthetic scenarios; a 92 MB
`.ulg` analyses in 2.4 s.

## When something breaks

Everything is logged to `LOG_DIR` (default `logs/` next to the database: `data/logs/` locally,
`/data/logs/` in Docker). No outside services.

- `app.log`: every line from the web server and the job processes.
- `incidents.log`: one block per error, with what broke, the report it was working on, the traceback
  and the log lines just before it. Errors include a crashed request, a job that failed, timed out or
  ran out of memory, a check that crashed, a restart mid-job, low disk space and a failed startup.
  A pilot's bad file (not a log, a plane, no flight) is a warning in `app.log`, not an incident.

```bash
python -m scripts.incidents              # last 24 h: counts by kind, newest 3 in full
python -m scripts.incidents --id 6f53d375
```

For a real-time email, set `ALERT_EMAIL_TO` and the `SMTP_*` settings (see `.env.example`; a Gmail
app password works). At most one email per kind of problem every 15 minutes; repeats are counted in
the next one. The one thing it can't report is the whole server being down: for that, an uptime
check from outside is needed.

## Deploy (single small VM)

```bash
docker build -t defy-logs .
docker run -d --name defy -p 127.0.0.1:8000:8000 -v defy-data:/data \
  -e IP_HASH_SALT="$(openssl rand -hex 24)" defy-logs
```

Put Caddy in front (`Caddyfile`, change the domain) for HTTPS. Keep `--workers 1`: the job queue
and its limits live in that one process. The Dockerfile has not been test-built yet.

## Thresholds

All limits live in `engine/thresholds.yaml`, each tagged `ardupilot_docs`, `log_param` (read from
the log's own parameters when set) or `defy_default` (our starting guess). The `defy_default` values
need calibrating against real flights: the golden set is only 5 real logs today.

## Where the build differs from the tech spec

- **Signals format:** `{"lines": [{"name", "t", "y"}], "windows": [[start, end, severity]]}`, so each
  line keeps its own timebase.
- **Feedback is off by default** (`FEEDBACK_ENABLED=false`), matching the PRD change.
- **Older firmware is read, with a note:** Copter 3.x battery from `CURR`, EKF from `EKF1/EKF4`
  (or `NKF*` for EKF2), `FS_BATT_VOLTAGE` as the low-voltage parameter, and motors assumed on the
  first busy outputs when `SERVOn_FUNCTION` isn't logged. Firmware older than 4.0 adds a note to the report.
- **Logs that start armed** (first ARM row is a disarm) are treated as armed from t=0.
- **Failsafes check skips** GPS (11), EKF (16, 17) and EKF primary (24) errors, because the GPS and
  EKF checks already report them.
- **GPS is judged over flying time** (armed time if no flight is detected), not the whole log.
- **Brownout is not flagged when a crash (ERR 12) is logged**, since a crash also ends the log armed.

## Licences

pymavlink is LGPL-3.0 (fine for a server-side service that doesn't modify it). pyulog is
BSD-3-Clause. Plotly.js and jsPDF (the report's "Download PDF", built in the browser) are MIT.
No AGPL dependencies. Not legal advice: check before redistributing anything.
