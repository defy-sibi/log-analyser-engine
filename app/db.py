"""SQLite via SQLAlchemy Core: one engine per process, WAL mode, one transaction per request."""
from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import Connection, Engine, create_engine, event

_engines: dict[str, Engine] = {}


def make_engine(url: str) -> Engine:
    eng = create_engine(url, connect_args={"check_same_thread": False} if url.startswith("sqlite") else {},
                        pool_pre_ping=True)
    if url.startswith("sqlite"):
        @event.listens_for(eng, "connect")
        def _pragmas(dbapi_conn, _):  # noqa: ANN001
            cur = dbapi_conn.cursor()
            for p in ("journal_mode=WAL", "foreign_keys=ON", "busy_timeout=5000", "synchronous=NORMAL"):
                cur.execute(f"PRAGMA {p}")
            cur.close()
    return eng


def get_engine(url: str) -> Engine:
    """One engine per URL per process. Job processes call this after they start, never inherit it."""
    if url not in _engines:
        _engines[url] = make_engine(url)
    return _engines[url]


def connection(url: str) -> Iterator[Connection]:
    with get_engine(url).begin() as conn:
        yield conn
