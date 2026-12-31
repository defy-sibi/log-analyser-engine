"""Streams an upload to disk in 1 MB chunks, stopping as soon as a limit is broken."""
from __future__ import annotations

from pathlib import Path

from fastapi import UploadFile

from engine.parse import SNIFF_BYTES, log_format

CHUNK = 1024 * 1024


class UploadError(Exception):
    def __init__(self, code: str, status: int):
        super().__init__(code)
        self.code, self.status = code, status


async def save_upload(file: UploadFile | None, dest: Path, max_bytes: int, dji: bool = False) -> int:
    if file is None or not file.filename:
        raise UploadError("NO_FILE", 400)
    if not file.filename.lower().endswith((".bin", ".ulg", ".txt") if dji else (".bin", ".ulg")):
        raise UploadError("NOT_BIN", 400)
    dest.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    try:
        with open(dest, "wb") as out:
            while chunk := await file.read(CHUNK):
                if size == 0 and log_format(chunk[:SNIFF_BYTES]) not in (("dataflash", "ulog", "dji") if dji else ("dataflash", "ulog")):
                    raise UploadError("NOT_DATAFLASH", 415)
                size += len(chunk)
                if size > max_bytes:
                    raise UploadError("TOO_LARGE", 413)
                out.write(chunk)
        if size == 0:
            raise UploadError("NO_FILE", 400)
        dest.chmod(0o600)
        return size
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
