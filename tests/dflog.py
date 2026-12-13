"""Minimal ArduPilot DataFlash (.bin) writer, for building test logs.

Each message is 0xA3 0x95 <type id> <packed payload>. FMT (type 128) messages describe every
other type. Scaled format codes are encoded the way ArduPilot logs them, so pymavlink reads the
values back in natural units.
"""
from __future__ import annotations

import struct

# format char -> (struct code, multiplier applied when writing)
FORMATS: dict[str, tuple[str, float | None]] = {
    "a": ("32h", None), "b": ("b", None), "B": ("B", None), "h": ("h", None), "H": ("H", None),
    "i": ("i", None), "I": ("I", None), "f": ("f", None), "d": ("d", None), "n": ("4s", None),
    "N": ("16s", None), "Z": ("64s", None), "c": ("h", 100.0), "C": ("H", 100.0), "e": ("i", 100.0),
    "E": ("I", 100.0), "L": ("i", 1e7), "M": ("B", None), "q": ("q", None), "Q": ("Q", None),
}


class DataFlashWriter:
    def __init__(self):
        self.buf = bytearray()
        self.types: dict[str, tuple[int, str, list[str], struct.Struct]] = {}
        self._next = 129
        self._emit_fmt(128, "FMT", "BBnNZ", "Type,Length,Name,Format,Columns", register=True)

    def _struct(self, fmt: str) -> struct.Struct:
        return struct.Struct("<" + "".join(FORMATS[c][0] for c in fmt))

    def _emit_fmt(self, type_id: int, name: str, fmt: str, cols: str, register: bool = False):
        st = self._struct(fmt)
        length = 3 + st.size
        if register:
            self.types[name] = (type_id, fmt, cols.split(","), st)
        fmt_struct = self.types["FMT"][3]
        self.buf += b"\xa3\x95\x80" + fmt_struct.pack(
            type_id, length, name.encode()[:4], fmt.encode()[:16], cols.encode()[:64])

    def define(self, name: str, fmt: str, cols: str) -> None:
        assert len(fmt) == len(cols.split(",")), name
        type_id = self._next
        self._next += 1
        self._emit_fmt(type_id, name, fmt, cols, register=True)

    def write(self, name: str, *values) -> None:
        type_id, fmt, cols, st = self.types[name]
        packed = []
        for c, v in zip(fmt, values):
            mult = FORMATS[c][1]
            if c in "nNZ":
                packed.append(v.encode() if isinstance(v, str) else v)
            elif mult:
                packed.append(int(round(v * mult)))
            elif c in "fd":
                packed.append(float(v))
            else:
                packed.append(int(v))
        self.buf += bytes((0xA3, 0x95, type_id)) + st.pack(*packed)

    def save(self, path) -> None:
        with open(path, "wb") as fh:
            fh.write(self.buf)
