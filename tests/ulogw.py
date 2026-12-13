"""Minimal PX4 ULog writer for tests (format: docs.px4.io/main/en/dev_log/ulog_file_format)."""
from __future__ import annotations

import struct
from pathlib import Path

MAGIC = b"ULog\x01\x12\x35"
_PACK = {
    "int8_t": "b", "uint8_t": "B", "int16_t": "h", "uint16_t": "H", "int32_t": "i", "uint32_t": "I",
    "int64_t": "q", "uint64_t": "Q", "float": "f", "double": "d", "bool": "?",
}


def _msg(kind: bytes, body: bytes) -> bytes:
    return struct.pack("<HB", len(body), kind[0]) + body


class ULogWriter:
    def __init__(self):
        self._defs: list[bytes] = []
        self._topics: dict[str, tuple[int, list[tuple[str, str, int]]]] = {}
        self._subs: list[bytes] = []
        self._data: list[tuple[int, int, bytes]] = []  # (timestamp, order, message)
        self._ids: dict[tuple[str, int], int] = {}

    def info(self, key: str, ctype: str, value) -> None:
        if ctype.startswith("char"):
            raw = value.encode()
            k = f"char[{len(raw)}] {key}".encode()
        else:
            raw = struct.pack("<" + _PACK[ctype], value)
            k = f"{ctype} {key}".encode()
        self._defs.append(_msg(b"I", struct.pack("<B", len(k)) + k + raw))

    def param(self, name: str, value) -> None:
        ctype = "int32_t" if isinstance(value, int) else "float"
        k = f"{ctype} {name}".encode()
        self._defs.append(_msg(b"P", struct.pack("<B", len(k)) + k + struct.pack("<" + _PACK[ctype], value)))

    def topic(self, name: str, fields: list[tuple[str, str]]) -> None:
        """fields: (type, name); arrays as ("float", "q[4]"). A uint64 timestamp is added first."""
        parsed = [("uint64_t", "timestamp", 1)]
        for ctype, fname in fields:
            n = 1
            if "[" in fname:
                fname, n = fname[:-1].split("[")[0], int(fname[:-1].split("[")[1])
            parsed.append((ctype, fname, n))
        spec = ";".join(f"{t}[{n}] {f}" if n > 1 else f"{t} {f}" for t, f, n in parsed) + ";"
        self._defs.append(_msg(b"F", f"{name}:{spec}".encode()))
        self._topics[name] = (len(self._topics), parsed)

    def data(self, name: str, timestamp_us: int, multi_id: int = 0, **values) -> None:
        key = (name, multi_id)
        if key not in self._ids:
            msg_id = len(self._ids)
            self._ids[key] = msg_id
            self._subs.append(_msg(b"A", struct.pack("<BH", multi_id, msg_id) + name.encode()))
        _, fields = self._topics[name]
        body = struct.pack("<H", self._ids[key])
        for ctype, fname, n in fields:
            v = timestamp_us if fname == "timestamp" else values.get(fname, [0] * n if n > 1 else 0)
            vals = list(v) if n > 1 else [v]
            body += struct.pack("<" + _PACK[ctype] * n, *vals)
        self._data.append((timestamp_us, len(self._data), _msg(b"D", body)))

    def log(self, level: int, timestamp_us: int, text: str) -> None:
        body = struct.pack("<BQ", ord("0") + level, timestamp_us) + text.encode()
        self._data.append((timestamp_us, len(self._data), _msg(b"L", body)))

    def save(self, path: Path, start_us: int = 0) -> None:
        out = bytearray(MAGIC + b"\x01" + struct.pack("<Q", start_us))
        out += _msg(b"B", bytes(8) + bytes(8) + bytes(3 * 8))  # flag bits: none set
        for d in self._defs:
            out += d
        out += b"".join(self._subs)
        for _, _, m in sorted(self._data):
            out += m
        Path(path).write_bytes(bytes(out))
