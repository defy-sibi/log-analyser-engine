# Golden logs

`labels.yaml` lists real logs and the verdict an expert would give each check. The logs live in
`tests/golden/logs/`, which is git-ignored: customer and forum logs are private, and public ones
are downloaded rather than committed (`scripts/fetch_test_logs.sh`).

Adding a log: drop it in `logs/`, add an entry with `problem` (or `healthy`) and `expect`, then run
`python -m scripts.calibrate`. Logs taken from forum posts need the poster's permission first.

Synthetic scenarios (`tests/synth.py`) always run and need no files.
