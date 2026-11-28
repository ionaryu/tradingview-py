from __future__ import annotations

import hashlib
import json
import math
import time
from typing import Any, Sequence

from .._types import AttrDict
from ..errors import TradingViewError


class FrozenDict(AttrDict):
    """Immutable dict/AttrDict that raises TypeError on mutation and serializes as JSON."""

    is_frozen: bool = True

    def __init__(self, mapping: dict[str, Any] | None = None, **kwargs: Any) -> None:
        raw = dict(mapping or {}, **kwargs)
        dict.__init__(self, {k: _freeze_item(v) for k, v in raw.items()})
        object.__setattr__(self, "_frozen", True)

    def _blocked(self, *_: Any, **__: Any) -> Any:
        raise TypeError("Object is frozen")

    def __setitem__(self, key: Any, value: Any) -> None:
        if getattr(self, "_frozen", False):
            raise TypeError("Object is frozen")
        dict.__setitem__(self, key, value)

    def __delitem__(self, key: Any) -> None:
        raise TypeError("Object is frozen")

    def __setattr__(self, name: str, value: Any) -> None:
        if getattr(self, "_frozen", False):
            raise TypeError("Object is frozen")
        object.__setattr__(self, name, value)

    def __delattr__(self, name: str) -> None:
        raise TypeError("Object is frozen")

    pop = _blocked
    popitem = _blocked
    clear = _blocked
    update = _blocked
    setdefault = _blocked


class FrozenTuple(tuple):
    """Immutable sequence with per-sequence ATR cache."""

    is_frozen: bool = True

    def __new__(cls, items: Sequence[Any] = ()) -> FrozenTuple:
        instance = super().__new__(cls, (_freeze_item(v) for v in items))
        instance._atr_cache = {}
        return instance


def _freeze_item(value: Any) -> Any:
    if isinstance(value, FrozenDict) or isinstance(value, FrozenTuple):
        return value
    if isinstance(value, dict):
        return FrozenDict(value)
    if isinstance(value, (list, tuple)):
        return FrozenTuple(value)
    return value


def freeze_deep(value: Any) -> Any:
    """Recursively freezes dicts and lists into immutable structures."""
    return _freeze_item(value)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _invalid(message: str) -> TradingViewError:
    return TradingViewError("INVALID_ARGUMENT", message)


def _infer_bar_seconds(candles: list[dict[str, Any]]) -> float:
    counts: dict[float, int] = {}
    for i in range(1, len(candles)):
        diff = candles[i]["time"] - candles[i - 1]["time"]
        counts[diff] = counts.get(diff, 0) + 1
    best = 0.0
    best_count = 0
    for diff, count in counts.items():
        if count > best_count:
            best = diff
            best_count = count
    return best


def freeze_snapshot(
    raw_candles: Any,
    meta: dict[str, Any] | None = None,
    **kwargs: Any,
) -> FrozenDict:
    """
    Validates candles once and freezes them. Drops the forming bar when its close time
    exceeds `now`. Gaps are intervals longer than 1.5 bars.
    """
    m = {**(meta or {}), **kwargs}
    if not isinstance(raw_candles, (list, tuple)):
        raise _invalid("candles must be an array")

    candles: list[dict[str, Any]] = []
    for i, raw in enumerate(raw_candles):
        if not isinstance(raw, dict):
            raise _invalid(f"Invalid candle at index {i}")
        vol = raw.get("volume")
        c = {
            "time": raw.get("time"),
            "open": raw.get("open"),
            "high": raw.get("high"),
            "low": raw.get("low"),
            "close": raw.get("close"),
            "volume": 0 if vol is None else vol,
        }
        if not (_is_number(c["time"]) and _is_number(c["open"]) and _is_number(c["high"]) and _is_number(c["low"]) and _is_number(c["close"])):
            raise _invalid(f"Invalid candle at index {i}")
        if c["high"] < max(c["open"], c["close"]) or c["low"] > min(c["open"], c["close"]):
            raise _invalid(f"Inconsistent OHLC at index {i}")
        if i > 0 and c["time"] <= candles[i - 1]["time"]:
            raise _invalid(f"Candles are not strictly ordered at index {i}")
        candles.append(c)

    raw_bar_seconds = m["barSeconds"] if "barSeconds" in m else m.get("bar_seconds")
    bar_seconds = _infer_bar_seconds(candles) if raw_bar_seconds is None else raw_bar_seconds
    if not _is_number(bar_seconds) or bar_seconds <= 0:
        raise _invalid("barSeconds must be a positive number")

    now = time.time() if m.get("now") is None else m["now"]

    dropped_forming_bar = False
    if candles and candles[-1]["time"] + bar_seconds > now:
        candles.pop()
        dropped_forming_bar = True
    if len(candles) < 2:
        raise _invalid("Not enough closed candles")

    gaps: list[dict[str, Any]] = []
    for i in range(1, len(candles)):
        diff = candles[i]["time"] - candles[i - 1]["time"]
        if diff > bar_seconds * 1.5:
            gaps.append(
                {
                    "afterTime": candles[i - 1]["time"],
                    "beforeTime": candles[i]["time"],
                    "missingBars": math.floor(diff / bar_seconds + 0.5) - 1,
                }
            )

    first_time = candles[0]["time"]
    last_time = candles[-1]["time"]
    if "fetchedAt" in m:
        fetched_at = m["fetchedAt"]
    elif "fetched_at" in m:
        fetched_at = m["fetched_at"]
    else:
        fetched_at = math.floor(time.time())

    payload_bytes = json.dumps(candles, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(payload_bytes).hexdigest()

    return freeze_deep(
        {
            "symbol": m.get("symbol") or "",
            "timeframe": str(m.get("timeframe") or ""),
            "barSeconds": bar_seconds,
            "count": len(candles),
            "firstTime": first_time,
            "lastTime": last_time,
            "spanYears": (last_time + bar_seconds - first_time) / (365.25 * 86_400),
            "gaps": gaps,
            "droppedFormingBar": dropped_forming_bar,
            "fetchedAt": fetched_at,
            "sha256": digest,
            "candles": candles,
        }
    )


freezeSnapshot = freeze_snapshot


def load_snapshot(saved: dict[str, Any] | str) -> FrozenDict:
    """Restores a saved snapshot and verifies its SHA-256 checksum."""
    data = json.loads(saved) if isinstance(saved, str) else saved
    if not isinstance(data, dict) or not isinstance(data.get("candles"), (list, tuple)):
        raise _invalid("Not a saved snapshot")
    fetched_at = data.get("fetchedAt") if "fetchedAt" in data else data.get("fetched_at")
    snapshot = freeze_snapshot(
        data["candles"],
        {
            "symbol": data.get("symbol"),
            "timeframe": data.get("timeframe"),
            "barSeconds": data.get("barSeconds") if "barSeconds" in data else data.get("bar_seconds"),
            "now": math.inf,
            "fetchedAt": fetched_at,
        },
    )
    if snapshot["sha256"] != data.get("sha256"):
        raise _invalid("Snapshot checksum mismatch")
    dropped = bool(
        data.get("droppedFormingBar")
        if "droppedFormingBar" in data
        else data.get("dropped_forming_bar")
    )
    merged = dict(snapshot)
    merged["droppedFormingBar"] = dropped
    return freeze_deep(merged)


loadSnapshot = load_snapshot


def _unfreeze(value: Any) -> Any:
    if isinstance(value, dict):
        return AttrDict({k: _unfreeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return [_unfreeze(v) for v in value]
    return value


def snapshot_info(snapshot: dict[str, Any]) -> AttrDict:
    """Snapshot metadata without the candles."""
    info = dict(snapshot)
    info.pop("candles", None)
    return _unfreeze(info)


snapshotInfo = snapshot_info
