"""Writes synthetic DJI flight records, encrypted (version 13+) or not, for tests.

The layouts mirror pydjirecord's readers, so these files check our translation and the decryption route. They can't
prove that real files decode correctly: only real logs do.
"""
from __future__ import annotations

import base64
import math
import struct
from pathlib import Path

START_MS = 1_760_000_000_000  # 2025-10-09
LAT, LON = 12.97, 77.59
KEYS = {fp: (bytes([fp]) * 32, bytes([fp + 100]) * 16) for fp in range(1, 16)}


def _xor(payload: bytes, record_type: int, first: int = 7) -> bytes:
    from pydjirecord.decoder import xor_decode

    return bytes([first]) + xor_decode(bytes([first]) + payload, record_type)  # XOR undoes itself


class DjiWriter:
    def __init__(self, version: int = 14, product: int = 126):
        self.version, self.product, self.body = version, product, b""
        self.iv = {fp: iv for fp, (_, iv) in KEYS.items()}

    def record(self, kind: int, payload: bytes) -> None:
        from Crypto.Cipher import AES
        from Crypto.Util.Padding import pad
        from pydjirecord.keychain.feature_point import FeaturePoint, feature_point_for_record

        if self.version >= 13:
            fp = feature_point_for_record(kind, self.version)
            if fp != FeaturePoint.PLAINTEXT:
                payload = AES.new(KEYS[fp][0], AES.MODE_CBC, self.iv[fp]).encrypt(pad(payload, 16))
                self.iv[fp] = payload[-16:]
                payload += b"\0"
        if self.version >= 7:
            payload = _xor(payload, kind)
        self.body += bytes([kind]) + struct.pack("<H", len(payload)) + payload + b"\xff"

    def osd(self, *, lat=LAT, lon=LON, alt=0.0, vx=0.0, vy=0.0, mode=6, sky=True, motors=True, level=5, sats=18, gps_used=True,
            action=0, blocked=False, compass=False, vibrating=False) -> None:
        self.record(1, struct.pack(
            "<ddhhhhhhhBBBBBBBBBBBBHBHBBB", math.radians(lon), math.radians(lat), int(alt * 10), int(vx * 10), int(vy * 10),
            0, 0, 0, 0, mode, 0, (4 if sky else 0) | (8 if motors else 0), 0x80 if gps_used else 0,
            (1 if compass else 0) | level << 2, (8 if blocked else 0) | (0x40 if vibrating else 0), sats, action, 0, 0, 80, 0, 0,
            0, 0, 0, 126, 0))

    def clock(self, seconds: float) -> None:
        self.record(5, struct.pack("<BBffq", 0, 0, 0.0, 0.0, START_MS + int(seconds * 1000)))

    def battery(self, cells: list[float], *, amps=6.0, remain=2000, temp=30.0, index=1) -> None:
        self.record(22, struct.pack("<BBiiIIhBBQ", 2, index, int(sum(cells) * 1000), int(-amps * 1000), 2500, remain,
                                    int(temp * 10), len(cells), 80, 0))
        self.record(22, struct.pack(f"<BBB{len(cells)}H", 3, index, len(cells), *(int(c * 1000) for c in cells)))

    def battery_info(self, cycles=12, health=97, index=1) -> None:
        self.record(22, struct.pack("<BBxIHIHH15x8sBB", 1, index, 2590, cycles, 7700, 0, 1, b"v1", health, 0))

    def warn(self, text: str) -> None:
        self.record(10, text.encode() + b"\0")

    def _details(self) -> bytes:
        b = bytearray(400)
        struct.pack_into("<q", b, 91, START_MS)
        b[91 + 8 + 16 + 5 * 4 + 4 + 8 + 32 + 64 + 8 + 16 + 4] = self.product
        return bytes(b)

    def save(self, path: Path) -> Path:
        if self.version < 12:
            head = struct.pack("<QHB", 100 + len(self.body), 400, self.version).ljust(100, b"\0")
            path.write_bytes(head + self.body + self._details())
            return path
        d = self._details()
        info = _xor(b"\x01" + struct.pack("<H", len(d)) + d + struct.pack("<H", 0), 0)
        aux = b"\0" + struct.pack("<H", len(info)) + info + b"\x01" + struct.pack("<HHB", 3, 4, 3)
        keys = b""
        for fp in KEYS:
            k = _xor(struct.pack("<HH", fp, 4) + b"lock", 56)
            keys += b"\x38" + struct.pack("<H", len(k)) + k + b"\xff"
        path.write_bytes(struct.pack("<QHB", 100 + len(aux), 400, self.version).ljust(100, b"\0") + aux + keys + self.body)
        return path


def dji_reply(skip: tuple[int, ...] = ()) -> dict:
    """What DJI's key service answers for a log written above."""
    return {"result": {"code": 0}, "data": [[
        {"featurePoint": f"FR_Standardization_Feature_X_{fp}", "aesKey": base64.b64encode(k).decode(),
         "aesIv": base64.b64encode(iv).decode()} for fp, (k, iv) in KEYS.items() if fp not in skip]]}


def make_dji_flight(path: Path, faults: frozenset | set = frozenset(), version: int = 14, seconds: int = 120,
                    product: int = 126) -> Path:
    """On the ground 0-5 s, flying to 10 s before the end. Faults: cells, hot, low_volt, signal_lost, weak_gps, indoor,
    motor_blocked, vibrating, cut (log stops in the air), two_packs."""
    w = DjiWriter(version, product)
    w.battery_info()
    for i in range(seconds * 10):
        t = i / 10
        up = 5 <= t and ("cut" in faults or t < seconds - 10)
        mid = 50 <= t < 62
        w.osd(lat=LAT + max(0, t - 5) * 1e-5, alt=30.0 if up else 0.0, vx=3.0 if up else 0.0, sky=up,
              motors=2 <= t and ("cut" in faults or t < seconds - 5), level=1 if "weak_gps" in faults and mid else 5,
              sats=5 if "weak_gps" in faults and mid else 18, gps_used="indoor" not in faults,
              mode=15 if "signal_lost" in faults and t >= 60 else 6,
              action=15 if "signal_lost" in faults and t >= 60 else 0,
              blocked="motor_blocked" in faults and mid, vibrating="vibrating" in faults and mid)
        w.clock(t)
        if i % 10 == 0:
            v = 4.1 - 0.4 * t / seconds - (0.6 if "low_volt" in faults and mid else 0)
            pack = dict(remain=2400 - int(8 * t * min(1, 120 / seconds)), temp=65 if "hot" in faults and mid else 32)
            w.battery([v, v - (0.2 if "cells" in faults and mid else 0.01)], **pack)
            if "two_packs" in faults:
                w.battery([v - 0.1, v - 0.1], index=2, **pack)
        if t == 60.0 and "signal_lost" in faults:
            w.warn("Remote controller signal lost")
    return w.save(path)
