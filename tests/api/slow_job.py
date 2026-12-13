"""Stand-in job for the timeout test (must be importable by a spawned child)."""
import time


def sleep_job(spec) -> None:
    time.sleep(60)


def crash_job(spec) -> None:
    raise SystemExit(3)
