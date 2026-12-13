"""Self-hosted observability. No third-party services.

    logs/app.log        every INFO+ line from the web process and the job processes (rotated, 10 MB x 5)
    logs/incidents.log  one block per error: what broke, where, the traceback, and the log lines
                        just before it (rotated, 5 MB x 5). `python -m scripts.incidents` summarises it.
    email (optional)    set ALERT_EMAIL_TO and SMTP_* to get an email when something breaks, at most
                        one per kind of problem every 15 minutes (later ones are counted in the next).

An incident is any ERROR or CRITICAL record on a "defy" logger, so `log.exception(...)` anywhere is
enough. Writes are locked, so the web process and job processes can share the files.
"""
from __future__ import annotations

import contextvars
import fcntl
import json
import logging
import smtplib
import sys
import threading
import time
import traceback
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path

APP_LOG, INCIDENT_LOG = "app.log", "incidents.log"
ALERT_EVERY_S = 15 * 60
RECENT_LINES = 40

_context: contextvars.ContextVar[dict] = contextvars.ContextVar("defy_log_context", default=None)
_STD_ATTRS = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


@dataclass(frozen=True)
class AlertConfig:
    to: str
    host: str
    port: int = 587
    user: str = ""
    password: str = field(default="", repr=False)
    sender: str = ""


@dataclass(frozen=True)
class ObsConfig:
    """Everything a job process needs to log the same way as the web process (picklable)."""
    log_dir: str
    level: str = "INFO"
    alert: AlertConfig | None = None


# --------------------------------------------------------------------------- context


@contextmanager
def context(**values):
    """Attach key=value pairs (report=..., path=...) to every log line inside the block."""
    token = _context.set({**(_context.get() or {}), **{k: v for k, v in values.items() if v not in (None, "")}})
    try:
        yield
    finally:
        _context.reset(token)


def set_context(**values) -> None:
    _context.set({**(_context.get() or {}), **{k: v for k, v in values.items() if v not in (None, "")}})


def _fields(record: logging.LogRecord) -> dict:
    out = dict(_context.get() or {})
    out.update({k: v for k, v in vars(record).items() if k not in _STD_ATTRS and not k.startswith("_")})
    return out


# --------------------------------------------------------------------------- files


class LockedFile:
    """Append-only text file shared by several processes, rotated by size under a lock."""

    def __init__(self, path: Path, max_bytes: int, backups: int):
        self.path, self.max_bytes, self.backups = Path(path), max_bytes, backups
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, text: str) -> None:
        with open(f"{self.path}.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                if self.path.exists() and self.path.stat().st_size + len(text) > self.max_bytes:
                    for i in range(self.backups - 1, 0, -1):
                        src = Path(f"{self.path}.{i}")
                        if src.exists():
                            src.replace(f"{self.path}.{i + 1}")
                    self.path.replace(f"{self.path}.1")
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(text)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def tail(self, max_bytes: int = 256 * 1024) -> list[str]:
        if not self.path.exists():
            return []
        with open(self.path, "rb") as fh:
            fh.seek(max(0, self.path.stat().st_size - max_bytes))
            return fh.read().decode("utf-8", "replace").splitlines()


def _utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class LineFormatter(logging.Formatter):
    """2026-12-13T10:36:49Z ERROR defy.jobs job failed report=abc pid=123"""

    def format(self, record: logging.LogRecord) -> str:
        extras = " ".join(f"{k}={v}" for k, v in _fields(record).items())
        line = f"{_utc(record.created)} {record.levelname:<7} {record.name} {record.getMessage()}"
        line += f" {extras}" if extras else ""
        if record.exc_info and record.exc_info[1] is not None:
            e = record.exc_info[1]
            line += f" exc={type(e).__name__}: {str(e)[:200]}"
        return f"{line} pid={record.process}"


class JsonFormatter(logging.Formatter):
    """For stdout (docker logs)."""

    def format(self, record: logging.LogRecord) -> str:
        out = {"ts": _utc(record.created), "level": record.levelname, "logger": record.name,
               "event": record.getMessage(), **{k: str(v) for k, v in _fields(record).items()}}
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out)


class FileHandler(logging.Handler):
    def __init__(self, file: LockedFile):
        super().__init__()
        self.file = file
        self.setFormatter(LineFormatter())

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.file.write(self.format(record) + "\n")
        except Exception:  # noqa: BLE001 - logging must never break the app
            self.handleError(record)


class RecentLines(logging.Handler):
    """Keeps this process's last lines in memory, to show what happened just before an error."""

    def __init__(self, n: int = RECENT_LINES):
        super().__init__()
        self.lines: deque[str] = deque(maxlen=n)
        self.setFormatter(LineFormatter())

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


# --------------------------------------------------------------------------- incidents


class IncidentHandler(logging.Handler):
    def __init__(self, incidents: LockedFile, app_log: LockedFile, recent: RecentLines, alerter: Alerter | None):
        super().__init__(level=logging.ERROR)
        self.incidents, self.app_log, self.recent, self.alerter = incidents, app_log, recent, alerter

    def emit(self, record: logging.LogRecord) -> None:
        try:
            block = self.render(record)
            self.incidents.write(block)
            if self.alerter:
                self.alerter.notify(f"{record.name}: {record.getMessage()[:80]}", block)
        except Exception:  # noqa: BLE001
            self.handleError(record)

    def render(self, record: logging.LogRecord) -> str:
        f = _fields(record)
        inc_id = f"{int(record.created * 1000):x}"[-8:]
        out = [f"=== {_utc(record.created)} | {record.levelname} | {record.name} | {record.getMessage()} | id={inc_id}"]
        out.append(f"where:   {record.pathname}:{record.lineno} ({record.funcName}), process {record.processName} "
                   f"pid={record.process}")
        if f:
            out.append("context: " + " ".join(f"{k}={v}" for k, v in f.items()))
        if record.exc_info:
            out.append("traceback:")
            out += ["  " + ln for ln in "".join(traceback.format_exception(*record.exc_info)).rstrip().splitlines()]
        own = self.recent.format(record)
        recent = [ln for ln in self.recent.lines if ln != own]
        # A job killed by the parent (timeout, out of memory) took its memory with it: use the shared log.
        report = f.get("report") or f.get("report_id")
        if report:
            shared = [ln for ln in self.app_log.tail() if f"report={report}" in ln or f"report_id={report}" in ln]
            recent = sorted(ln for ln in dict.fromkeys(shared[-RECENT_LINES:] + recent) if ln != own)
        out.append("log lines before it:" if recent else "log lines before it: (none)")
        out += ["  " + ln for ln in recent[-RECENT_LINES:]]
        return "\n".join(out) + "\n\n"


class Alerter:
    """Email per new kind of incident; repeats within ALERT_EVERY_S are counted, not sent."""

    def __init__(self, cfg: AlertConfig, state_path: Path):
        self.cfg, self.state = cfg, LockedFile(state_path, 1 << 20, 1)
        self.threads: list[threading.Thread] = []

    def _claim(self, kind: str) -> int | None:
        """Under the lock: None if an email for this kind went out recently, else the suppressed count."""
        path = self.state.path
        with open(f"{path}.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                data = json.loads(path.read_text()) if path.exists() else {}
                entry = data.get(kind, {"sent": 0.0, "suppressed": 0})
                now = time.time()
                if now - entry["sent"] < ALERT_EVERY_S:
                    entry["suppressed"] += 1
                    data[kind] = entry
                    path.write_text(json.dumps(data))
                    return None
                suppressed = entry["suppressed"]
                data[kind] = {"sent": now, "suppressed": 0}
                path.write_text(json.dumps(data))
                return suppressed
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def notify(self, kind: str, block: str) -> None:
        suppressed = self._claim(kind)
        if suppressed is None:
            return
        body = block + (f"\n(+{suppressed} more of this kind since the last email)\n" if suppressed else "")
        t = threading.Thread(target=self._send, args=(kind, body), daemon=True)
        t.start()
        self.threads.append(t)

    def _send(self, kind: str, body: str) -> None:
        c = self.cfg
        msg = EmailMessage()
        msg["Subject"] = f"[Defy] {kind}"[:150]
        msg["From"] = c.sender or c.user or c.to
        msg["To"] = c.to
        msg.set_content(body)
        try:
            with smtplib.SMTP(c.host, c.port, timeout=15) as s:
                s.starttls()
                if c.user:
                    s.login(c.user, c.password)
                s.send_message(msg)
        except Exception as e:  # noqa: BLE001 - a failed alert is logged to the file, never raised
            logging.getLogger("defy.alerts").warning("alert email failed: %s", e)

    def flush(self, timeout: float = 15) -> None:
        end = time.monotonic() + timeout
        for t in self.threads:
            t.join(max(0.0, end - time.monotonic()))
        self.threads = [t for t in self.threads if t.is_alive()]


# --------------------------------------------------------------------------- setup

_alerter: Alerter | None = None


def setup(cfg: ObsConfig, stdout: bool = True) -> None:
    """Configure the "defy" loggers in this process. Safe to call again (replaces handlers)."""
    global _alerter
    log_dir = Path(cfg.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    app_log = LockedFile(log_dir / APP_LOG, 10 << 20, 5)
    incidents = LockedFile(log_dir / INCIDENT_LOG, 5 << 20, 5)
    recent = RecentLines()
    _alerter = Alerter(cfg.alert, log_dir / "alert-state.json") if cfg.alert else None
    handlers: list[logging.Handler] = [FileHandler(app_log), recent,
                                       IncidentHandler(incidents, app_log, recent, _alerter)]
    if stdout:
        h = logging.StreamHandler(sys.stdout)
        h.setFormatter(JsonFormatter())
        handlers.append(h)
    root = logging.getLogger("defy")
    root.handlers[:] = handlers
    root.setLevel(cfg.level)
    root.propagate = False
    # Server errors uvicorn logs itself (e.g. a crash outside our middleware) are incidents too.
    uv = logging.getLogger("uvicorn.error")
    uv.handlers = [h for h in uv.handlers if not isinstance(h, IncidentHandler)]
    uv.addHandler(handlers[2])

    def hook(exc_type, exc, tb):
        logging.getLogger("defy.crash").critical("uncaught exception", exc_info=(exc_type, exc, tb))
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = hook
    threading.excepthook = lambda a: logging.getLogger("defy.crash").critical(
        "uncaught exception in thread %s", a.thread.name if a.thread else "?",
        exc_info=(a.exc_type, a.exc_value, a.exc_traceback))


def flush_alerts(timeout: float = 15) -> None:
    if _alerter:
        _alerter.flush(timeout)

