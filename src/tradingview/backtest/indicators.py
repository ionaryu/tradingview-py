from __future__ import annotations

import math
from typing import Any, Literal, Sequence

from .._types import AttrDict
from .types import Bar

# Causal indicators: the value at bar i only uses bars 0..i. math.nan until defined.


def sma(values: Sequence[float], length: int) -> list[float]:
    """Simple moving average. First value at index `length - 1`."""
    out = [math.nan] * len(values)
    total = 0.0
    for i, val in enumerate(values):
        total += val
        if i >= length:
            total -= values[i - length]
        if i >= length - 1:
            out[i] = total / length
    return out


def ema(values: Sequence[float], length: int) -> list[float]:
    """EMA seeded with the SMA of the first `length` values. First value at index `length - 1`."""
    n = len(values)
    out = [math.nan] * n
    if n < length:
        return out
    total = 0.0
    for i in range(length):
        total += values[i]
    out[length - 1] = total / length
    k = 2.0 / (length + 1)
    for i in range(length, n):
        out[i] = values[i] * k + out[i - 1] * (1.0 - k)
    return out


def rsi(closes: Sequence[float], length: int) -> list[float]:
    """Wilder RSI. First value at index `length`."""
    n = len(closes)
    out = [math.nan] * n
    if n <= length:
        return out
    gain = 0.0
    loss = 0.0
    for i in range(1, length + 1):
        change = closes[i] - closes[i - 1]
        if change > 0:
            gain += change
        elif change < 0:
            loss -= change
    gain /= length
    loss /= length

    def _rsi_val(g: float, l: float) -> float:
        if l == 0.0:
            return 50.0 if g == 0.0 else 100.0
        return 100.0 - 100.0 / (1.0 + g / l)

    out[length] = _rsi_val(gain, loss)
    for i in range(length + 1, n):
        change = closes[i] - closes[i - 1]
        g_cur = change if change > 0 else 0.0
        l_cur = -change if change < 0 else 0.0
        gain = (gain * (length - 1) + g_cur) / length
        loss = (loss * (length - 1) + l_cur) / length
        out[i] = _rsi_val(gain, loss)
    return out


def atr(candles: Sequence[Bar | dict[str, Any]], length: int) -> list[float]:
    """Wilder ATR. First value at index `length - 1`."""
    n = len(candles)
    out = [math.nan] * n
    if n < length:
        return out
    tr: list[float] = []
    for i, c in enumerate(candles):
        hi = c["high"]
        lo = c["low"]
        if i == 0:
            tr.append(hi - lo)
        else:
            prev_close = candles[i - 1]["close"]
            tr.append(max(hi - lo, abs(hi - prev_close), abs(lo - prev_close)))
    total = 0.0
    for i in range(length):
        total += tr[i]
    out[length - 1] = total / length
    for i in range(length, n):
        out[i] = (out[i - 1] * (length - 1) + tr[i]) / length
    return out


def find_pivots(
    values: Sequence[float],
    lookback: int,
    kind: Literal["low", "high"],
) -> list[AttrDict]:
    """
    A pivot low at bar p: lower than the `lookback` bars before it and not higher than the
    `lookback` bars after it (mirror for highs). Confirmed only at `confirmBar = p + lookback`.
    """
    pivots: list[AttrDict] = []
    n = len(values)
    for p in range(lookback, n - lookback):
        v = values[p]
        ok = True
        for j in range(p - lookback, p):
            ok = values[j] > v if kind == "low" else values[j] < v
            if not ok:
                break
        if ok:
            for j in range(p + 1, p + lookback + 1):
                ok = values[j] >= v if kind == "low" else values[j] <= v
                if not ok:
                    break
        if ok:
            pivots.append(AttrDict({"bar": p, "confirmBar": p + lookback, "price": v}))
    return pivots


findPivots = find_pivots


def cached_atr(candles: Sequence[Bar | dict[str, Any]], length: int) -> list[float]:
    """ATR memoised per frozen candle sequence, so several exits share one computation."""
    cache = getattr(candles, "_atr_cache", None)
    if isinstance(cache, dict):
        values = cache.get(length)
        if values is None:
            values = atr(candles, length)
            cache[length] = values
        return values
    return atr(candles, length)


cachedAtr = cached_atr
