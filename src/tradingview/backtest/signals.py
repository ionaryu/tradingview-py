from __future__ import annotations

import math
from typing import Any, Sequence

from .._types import AttrDict
from .indicators import ema, find_pivots, rsi
from .types import Bar, Direction, Signal, SignalFunction


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def rsi_divergence(options: dict[str, Any] | None = None, **kwargs: Any) -> SignalFunction:
    """
    Regular RSI divergence with an EMA trend filter, the reference strategy of the protocol.
    Fires at the close of the confirmation bar (`pivot + pivotLookback`), never on the pivot itself.
    """
    opts = {**(options or {}), **kwargs}
    rsi_length = int(opts.get("rsiLength") if "rsiLength" in opts else opts.get("rsi_length", 14))
    ema_length = int(opts.get("emaLength") if "emaLength" in opts else opts.get("ema_length", 200))
    pivot_lookback = int(opts.get("pivotLookback") if "pivotLookback" in opts else opts.get("pivot_lookback", 5))
    min_pivot_dist = int(opts.get("minPivotDistance") if "minPivotDistance" in opts else opts.get("min_pivot_distance", 5))
    max_pivot_dist = int(opts.get("maxPivotDistance") if "maxPivotDistance" in opts else opts.get("max_pivot_distance", 60))
    trend_filter = bool(opts.get("trendFilter") if "trendFilter" in opts else opts.get("trend_filter", True))

    def find(candles: Sequence[Bar]) -> list[Signal]:
        closes = [c["close"] for c in candles]
        rsi_values = rsi(closes, rsi_length)
        trend = ema(closes, ema_length)
        signals: list[Signal] = []

        def scan(kind: str, direction: Direction) -> None:
            series = [c["low"] if kind == "low" else c["high"] for c in candles]
            pivots = find_pivots(series, pivot_lookback, kind)  # type: ignore[arg-type]
            for k in range(1, len(pivots)):
                prev = pivots[k - 1]
                cur = pivots[k]
                distance = cur["bar"] - prev["bar"]
                if distance < min_pivot_dist or distance > max_pivot_dist:
                    continue
                c = cur["confirmBar"]
                r1 = rsi_values[prev["bar"]]
                r2 = rsi_values[cur["bar"]]
                level = trend[c]
                close = candles[c]["close"]
                if not (_is_number(r1) and _is_number(r2)) or (trend_filter and not _is_number(level)):
                    continue
                divergence = (
                    (cur["price"] < prev["price"] and r2 > r1)
                    if kind == "low"
                    else (cur["price"] > prev["price"] and r2 < r1)
                )
                trend_ok = (not trend_filter) or (close > level if direction == "long" else close < level)
                if divergence and trend_ok:
                    signals.append(
                        AttrDict(
                            {
                                "bar": c,
                                "direction": direction,
                                "refs": {"prev_pivot": prev["bar"], "pivot": cur["bar"]},
                            }
                        )
                    )

        scan("low", "long")
        scan("high", "short")
        signals.sort(key=lambda s: s["bar"])
        return signals

    def _indicators(candles: Sequence[Bar]) -> dict[str, list[float]]:
        closes = [c["close"] for c in candles]
        return {"rsi": rsi(closes, rsi_length), "ema": ema(closes, ema_length)}

    warmup = max(rsi_length, ema_length - 1) if trend_filter else rsi_length
    trend_label = f", EMA({ema_length}) trend filter" if trend_filter else ""

    find.id = "rsi_divergence"  # type: ignore[attr-defined]
    find.params = AttrDict(  # type: ignore[attr-defined]
        {
            "rsiLength": rsi_length,
            "emaLength": ema_length,
            "pivotLookback": pivot_lookback,
            "minPivotDistance": min_pivot_dist,
            "maxPivotDistance": max_pivot_dist,
            "trendFilter": trend_filter,
        }
    )
    find.warmupBars = warmup  # type: ignore[attr-defined]
    find.warmup_bars = warmup  # type: ignore[attr-defined]
    find.label = (  # type: ignore[attr-defined]
        f"RSI({rsi_length}) divergence{trend_label}, pivot lookback {pivot_lookback}, "
        f"pivots {min_pivot_dist}-{max_pivot_dist} bars apart"
    )
    find.indicators = _indicators  # type: ignore[attr-defined]
    return find


rsiDivergence = rsi_divergence
