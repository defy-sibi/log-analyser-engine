"""Per-IP upload limit. IPs are only ever stored as salted hashes."""
from __future__ import annotations

import hashlib
from datetime import timedelta

from sqlalchemy import Connection

from app import repo


def hash_ip(ip: str, salt: str) -> str:
    return hashlib.sha256(f"{salt}:{ip}".encode()).hexdigest()


def allow_upload(conn: Connection, ip_hash: str, per_hour: int) -> bool:
    return repo.uploads_since(conn, ip_hash, repo.now() - timedelta(hours=1)) < per_hour
