from __future__ import annotations

import math
from typing import Any

from .._types import AttrDict
from ..errors import TradingViewError
from .types import SignalFunction

ChartData = AttrDict


def _is_finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def chart_data(
    report: dict[str, Any],
    snapshot: dict[str, Any],
    signal: SignalFunction | None = None,
) -> ChartData:
    """
    Everything a price chart needs, in one JSON object: candles, indicator lines,
    warm-up and split times, signals with `refBars`, and trades by exit id.
    """
    if snapshot["sha256"] != report["snapshot"]["sha256"]:
        raise TradingViewError("INVALID_ARGUMENT", "chartData(): the snapshot is not the one this report ran on")

    ind_fn = getattr(signal, "indicators", None) if signal is not None else None
    raw_inds = ind_fn(snapshot["candles"]) if callable(ind_fn) else {}
    n = len(snapshot["candles"])
    indicators = {
        name: [values[i] if i < len(values) and _is_finite(values[i]) else None for i in range(n)]
        for name, values in raw_inds.items()
    }

    trades: dict[str, list[Any]] = {e["id"]: [] for e in report["settings"]["exits"]}
    for trade in report["trades"]:
        trades.setdefault(trade["exit"], []).append(trade)
    for lst in trades.values():
        lst.sort(key=lambda t: t["entryBar"])

    bars = [
        {
            "time": c["time"],
            "open": c["open"],
            "high": c["high"],
            "low": c["low"],
            "close": c["close"],
            "volume": c["volume"],
        }
        for c in snapshot["candles"]
    ]
    return AttrDict(
        {
            "bars": bars,
            "indicators": indicators,
            "warmupEndTime": report["segments"]["inSample"]["startTime"],
            "splitTime": report["segments"]["outOfSample"]["startTime"],
            "signals": report["signals"],
            "trades": trades,
        }
    )


chartData = chart_data
