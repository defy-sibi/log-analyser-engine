"""Stand-in job for the timeout test (must be importable by a spawned child)."""
import time


def sleep_job(spec) -> None:
    import logging

    from app import observe

    if spec.obs:
        observe.setup(spec.obs, stdout=False)
    with observe.context(report=spec.report_id):
        logging.getLogger("defy.jobs").info("job started")
    time.sleep(60)


def crash_job(spec) -> None:
    raise SystemExit(3)
