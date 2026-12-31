"""Loads thresholds.yaml and resolves log-parameter overrides."""
from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict

from engine.models import ThresholdUsed

DEFAULT_PATH = Path(__file__).with_name("thresholds.yaml")


Source = Literal["ardupilot_docs", "px4_flight_review", "defy_starting_value", "log_param"]


class Override(BaseModel):
    """A PX4 or DJI value for an entry: they measure some things on a different scale."""
    model_config = ConfigDict(extra="forbid")
    value: float | None
    source: Source
    param: str | list[str] | None = None
    note: str | None = None


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: float | None
    unit: str
    source: Source
    param: str | list[str] | None = None
    note: str | None = None
    px4: Override | None = None
    dji: Override | None = None


class ThresholdError(ValueError):
    pass


class Thresholds:
    def __init__(self, entries: dict[str, Entry], version: str):
        self._entries = entries
        self.version = version

    def for_autopilot(self, autopilot: str) -> Thresholds:
        """The table a log from this autopilot is judged against.

        For PX4 and DJI: entries with a `px4:` or `dji:` override use it. Other ArduPilot-documented values still
        apply but are marked as Defy's starting value, and ArduPilot parameter names are dropped.
        """
        if autopilot not in ("PX4", "DJI"):
            return self
        out: dict[str, Entry] = {}
        for k, e in self._entries.items():
            o = e.px4 if autopilot == "PX4" else e.dji
            if o is not None:
                out[k] = Entry(value=o.value, unit=e.unit, source=o.source, param=o.param, note=o.note)
            else:
                src = "defy_starting_value" if e.source in ("ardupilot_docs", "log_param") else e.source
                out[k] = Entry(value=e.value, unit=e.unit, source=src, note=e.note)
        return Thresholds(out, self.version)

    def keys(self) -> set[str]:
        return set(self._entries)

    def _entry(self, key: str) -> Entry:
        try:
            return self._entries[key]
        except KeyError as e:
            raise ThresholdError(f"unknown threshold key: {key}") from e

    def value(self, key: str) -> float:
        v = self._entry(key).value
        if v is None:
            raise ThresholdError(f"threshold {key} has no default value")
        return float(v)

    def get(self, key: str) -> ThresholdUsed:
        e = self._entry(key)
        src = "defy_starting_value" if e.source == "log_param" else e.source
        return ThresholdUsed(value=e.value, unit=e.unit, source=src)

    def resolve(self, key: str, params: dict[str, float]) -> ThresholdUsed:
        """The log's own parameter when the entry names one and it is set (> 0), else the default."""
        e = self._entry(key)
        names = [e.param] if isinstance(e.param, str) else (e.param or [])
        for name in names:
            v = params.get(name)
            if v is not None and v > 0:
                return ThresholdUsed(value=float(v), unit=e.unit, source="log_param", param=name)
        src = "defy_starting_value" if e.source == "log_param" else e.source
        return ThresholdUsed(value=e.value, unit=e.unit, source=src)


def parse_thresholds(raw: bytes) -> Thresholds:
    data = yaml.safe_load(raw) or {}
    entries: dict[str, Entry] = {}
    for group, items in data.items():
        for name, spec in (items or {}).items():
            entries[f"{group}.{name}"] = Entry(**spec)
    return Thresholds(entries, hashlib.sha256(raw).hexdigest()[:12])


@lru_cache(maxsize=4)
def load_thresholds(path: Path = DEFAULT_PATH) -> Thresholds:
    return parse_thresholds(Path(path).read_bytes())
