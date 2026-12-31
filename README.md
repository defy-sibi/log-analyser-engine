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

DJI flight records (`.txt`) work too, with `DJI_API_KEY` set for encrypted ones.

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

## CI (GitHub Actions)

- `.github/workflows/ci.yml`: on every push to `main` and every pull request: lint, the full test
  suite with the public real logs (downloaded once, then cached) and the calibration table. About
  1-2 minutes a run. Skips docs-only changes and cancels an older run on the same branch. On a `v*`
  tag it also publishes the release image (see Live server).
- `.github/workflows/docker.yml`: only when `Dockerfile`, `.dockerignore` or `requirements.txt`
  change (or run by hand from the Actions tab): builds the production image, starts it, analyses a
  synthetic log end to end and fails if anything lands in the incident log. About 3 minutes.
- `.github/dependabot.yml`: one grouped update PR a month each for Python packages, Actions and the
  Docker base image.

On a private repo this fits easily in GitHub Free's monthly Actions allowance (about 2,000 Linux
minutes). With no payment method on file, GitHub stops runs at the limit rather than billing.

## Paywall

Upload and the overall verdict are free; one payment unlocks that report's findings, charts, map, timeline and PDF for
anyone with its link. The server withholds the locked data, so it can't be read from the browser. Logs that fail to
analyse are never charged, and reports made before the paywall was switched on stay open.

- **Switch on (India):** set `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `PUBLIC_BASE_URL` and the `SELLER_`
  values (the phone is optional), then restart. If a needed one is missing or the GSTIN is wrong, payments and the
  policy pages stay off and the reason is logged as an incident. Blank keys
  switch it off. Start with test keys. In the Razorpay dashboard, make sure payment capture is automatic.
- **Price:** `REPORT_PRICE`, in rupees with Razorpay, plus `GST_RATE` percent on top.
- **Flow:** `app/payments.py` creates a Razorpay payment link that lasts 30 minutes and asks Razorpay whether it was
  paid when the buyer returns, whenever the locked report is opened, and hourly. There are no webhooks.
- **Refunds:** issue them in the provider's dashboard. The report stays open until it expires. With Razorpay, the hourly
  check finds completed refunds (up to 30 days back) and issues a GST credit note for each.
- **Records:** the `payments` table keeps the order and payment ids after the report itself has expired.
- **GST invoices:** the buyer gives a state (required), and optionally a name, or a GSTIN with business name and address.
  Paying issues a numbered invoice (`app/gst.py`), opened from the report page in the browser that paid; the link isn't
  in the shared report. `python -m app.invoices` lists every invoice and credit note as CSV with its link. Filing GST
  returns is on the seller, and so is keeping the records: the server's own backups only go back 14 days.
- **Policy pages:** `/contact`, `/terms`, `/privacy` and `/refunds` appear once the `SELLER_` values are set. After
  changing the wording, update `POLICIES_UPDATED` in `app/pages.py`.
- **Outside India:** `app/paypal.py` works the same way through PayPal. Only one provider can be on at a time.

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

## Live server (logs.defytech.org)

GCP `e2-micro` (us-central1, Ubuntu 24.04, 30 GB standard disk, static IP 34.28.125.181). DNS: an `A`
record `logs` in Hostinger's zone for defytech.org.

- **Releasing:** pushing to `main` only runs the tests; nothing ships. To release, bump
  `ENGINE_VERSION` in `engine/__init__.py`, commit, then `git tag v0.3.0 && git push origin main --tags`.
  CI checks the tag matches `ENGINE_VERSION`, runs the tests, and publishes
  `ghcr.io/defy-sibi/log-analyser-engine:v0.3.0` and `:stable`. Within the hour the server switches to it,
  but never while an analysis is running (it retries the next hour). The version shows in every report's
  footer and at `/api/health`.
- **Rolling back:** on the server, `sudo /opt/defy/use-version.sh v0.2.0` runs that release now and pins it;
  `sudo /opt/defy/use-version.sh stable` goes back to following releases. `/opt/defy/update.log` records
  every switch.
- **One-time setup:** `deploy/server-setup.sh`, run on the server (swap, Docker, app + Caddy for HTTPS,
  the hourly release check and nightly database backups). Two ways to get releases:
  `bash server-setup.sh --build` builds each `v*` tag on the server straight from the public GitHub repo
  (no Actions, registry or token needed; a release takes 3-6 minutes to build there), and
  `bash server-setup.sh` pulls the image CI publishes to ghcr.io (needs Actions and a read:packages
  token; required once the repo is private). Re-running in the other mode switches over.
- **On the server:** everything lives in `/opt/defy` (`compose.yaml`, `.env`, `data/` with the
  database and `logs/`, `backups/`). `sudo docker compose logs -f app` shows the live log.
- **Cost:** the VM and disk are in GCP's free tier; the public IPv4 is about $3.65/month. A ₹500
  monthly budget alert ("defy monthly", trial credits excluded) emails at 70, 90 and 100%.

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

**Public PX4 comparison** (`python -m scripts.compare_px4 fetch` then `run`): 200 Flight Review logs, half
owner-rated crashed or labelled faulty, half rated Good/Great. Owner labels are opinions, not expert verdicts.
v0.3.0 changes from it (PX4 1.10+ subset, 17 healthy / 54 problem logs): healthy logs flagged 17 -> 11,
healthy with a fail 12 -> 9, problem logs flagged 52 -> 46, problem with a fail 39 -> 38. The remaining
healthy fails were mostly real events (battery critical at 7%, an RC-loss test, 3 g vibration, a motor
saturated for 19 s, a miscalibrated battery). PX4 older than 1.10 raised many more false alarms and
gets a note in the report.

- "RC lost" set from the first sample is a state (joystick, offboard, mission without a radio), not a failsafe.
- PX4 PWM logs: motors are MAIN 1..N with N from `MAV_TYPE`, not "every busy output" (gimbals counted before).
- PX4 thresholds: satellites from `EKF2_REQ_NSATS` (default 6, was 12), 5 V rail range 0.5 V (was 0.15),
  motor imbalance 25% (was 10%).
- Attitude errors only join into one window when under 0.2 s apart (was 1 s), so separate spikes don't fail.
- GPS isn't judged when there was never a fix in flight (indoor, GPS not used).
- Battery: when `BAT1_N_CELLS`/`BAT_N_CELLS` doesn't fit the voltage, the report warns that the cell count or
  voltage calibration is wrong instead of judging low voltage.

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
- **Flight map (P1, built):** the armed GPS track (3D fix only, glitches over 2 km dropped, at most 1,000
  points, 6 decimals) is stored as plot series `map` and deleted with the report after 7 days. The spec's
  "no GPS coordinates in v0.1" no longer holds. The report page draws it on satellite imagery
  (`MAP_TILE_URL`, default Esri World Imagery; viewers' browsers fetch tiles from Esri), with warn/fail
  windows highlighted and events placed by time. Not in the PDF. Empty `MAP_TILE_URL` = no basemap.

## Licences

pymavlink is LGPL-3.0 (fine for a server-side service that doesn't modify it). pyulog is
BSD-3-Clause. Plotly.js and jsPDF (the report's "Download PDF", built in the browser) are MIT.
Map tiles: Esri World Imagery, shown with
Esri's attribution; for commercial use, switch to a keyed ArcGIS Location Platform URL. No AGPL dependencies. Not legal advice: check before redistributing anything.
