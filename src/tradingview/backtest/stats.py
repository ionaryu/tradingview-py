from __future__ import annotations

import math
from typing import Any, Callable, Sequence

from .._types import AttrDict
from .simulate import simulate
from .types import Bar, Baseline, Costs, Direction, ExitModel, Metrics, Segment, Trade


def compute_metrics(trades: Sequence[Trade | dict[str, Any]]) -> Metrics:
    """Computes netReturn, winRate, profitFactor, and marked-to-market maxDrawdown."""
    equity = 1.0
    peak = 1.0
    max_drawdown = 0.0
    gross_profit = 0.0
    gross_loss = 0.0
    wins = 0

    def visit(value: float) -> None:
        nonlocal peak, max_drawdown
        if value > peak:
            peak = value
        dd = (peak - value) / peak
        if dd > max_drawdown:
            max_drawdown = dd

    for trade in trades:
        for mark in trade.get("marks") or ():
            visit(equity * (1.0 + mark))
        pnl = equity * trade["return"]
        if pnl > 0:
            gross_profit += pnl
            wins += 1
        else:
            gross_loss -= pnl
        equity += pnl
        visit(equity)

    n = len(trades)
    return AttrDict(
        {
            "trades": n,
            "netReturn": equity - 1.0,
            "winRate": wins / n if n else None,
            "profitFactor": (gross_profit / gross_loss) if (n and gross_loss > 0) else None,
            "maxDrawdown": max_drawdown,
        }
    )


computeMetrics = compute_metrics


def create_rng(seed: int) -> Callable[[], float]:
    """mulberry32: small, fast, seedable PRNG returning floats in [0, 1)."""
    a = int(seed) & 0xFFFFFFFF

    def _rng() -> float:
        nonlocal a
        a = (a + 0x6D2B79F5) & 0xFFFFFFFF
        t = a
        t = ((t ^ (t >> 15)) * (t | 1)) & 0xFFFFFFFF
        t = (t ^ ((t + (((t ^ (t >> 7)) * (t | 61)) & 0xFFFFFFFF)) & 0xFFFFFFFF)) & 0xFFFFFFFF
        return ((t ^ (t >> 14)) & 0xFFFFFFFF) / 4_294_967_296.0

    return _rng


createRng = create_rng


def derive_seed(*parts: str | int | float) -> int:
    """Deterministic 32-bit seed for one (base seed, variant, split) combination (FNV-1a)."""
    h = 0x811C9DC5
    joined = "|".join(str(p) for p in parts)
    for ch in joined:
        h = ((h ^ ord(ch)) * 0x01000193) & 0xFFFFFFFF
    return h


deriveSeed = derive_seed


def _sample(pool: Sequence[int], k: int, rng: Callable[[], float]) -> list[int]:
    copy = list(pool)
    n = min(k, len(copy))
    for i in range(n):
        j = i + math.floor(rng() * (len(copy) - i))
        copy[i], copy[j] = copy[j], copy[i]
    return copy[:n]


def quantile(sorted_values: Sequence[float], q: float) -> float | None:
    """Linear-interpolated quantile of an ascending array (q in [0, 1])."""
    n = len(sorted_values)
    if n == 0:
        return None
    pos = (n - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def random_baseline(options: dict[str, Any] | None = None, **kwargs: Any) -> Baseline:
    """
    Random entries on the same eligible bars as the strategy, with the same exit, costs,
    sizing and one-position rule.
    """
    opts = {**(options or {}), **kwargs}
    candles: Sequence[Bar] = opts["candles"]
    exit_model: ExitModel = opts["exit"]
    costs: Costs = opts["costs"]
    segment: Segment = opts["segment"]
    trade_count = int(opts["tradeCount"] if "tradeCount" in opts else opts["trade_count"])
    long_share = float(opts["longShare"] if "longShare" in opts else opts["long_share"])
    runs = int(opts["runs"])
    seed = int(opts["seed"])

    eligible = list(range(segment["start"] + 1, segment["end"]))
    rng = create_rng(seed)
    net_returns: list[float] = []
    matched_runs = 0
    total_trades = 0

    for _ in range(runs):
        direction_map: dict[int, Direction] = {}

        def draw(bars: Sequence[int]) -> None:
            for bar in bars:
                direction_map[bar] = "long" if rng() < long_share else "short"

        draw(_sample(eligible, trade_count, rng))
        trades: list[Trade] = []
        for _round in range(20):
            entries = [
                {"direction": direction_map[bar], "signalBar": bar - 1, "entryBar": bar}
                for bar in sorted(direction_map.keys())
            ]
            trades = simulate(
                {
                    "candles": candles,
                    "entries": entries,
                    "exit": exit_model,
                    "costs": costs,
                    "segment": segment,
                    "maxTrades": trade_count,
                }
            )["trades"]
            missing = trade_count - len(trades)
            if missing <= 0:
                break
            busy = set(direction_map.keys())
            for t in trades:
                for b in range(t["entryBar"], t["exitBar"] + 1):
                    busy.add(b)
            free = [b for b in eligible if b not in busy]
            if not free:
                break
            draw(_sample(free, missing, rng))

        if len(trades) == trade_count:
            matched_runs += 1
        total_trades += len(trades)
        net_returns.append(compute_metrics(trades)["netReturn"])

    sorted_returns = sorted(net_returns)
    return AttrDict(
        {
            "runs": runs,
            "seed": seed,
            "netReturns": net_returns,
            "matchedRuns": matched_runs,
            "meanTrades": total_trades / runs if runs else 0.0,
            "p5": quantile(sorted_returns, 0.05),
            "p50": quantile(sorted_returns, 0.5),
            "p95": quantile(sorted_returns, 0.95),
        }
    )


randomBaseline = random_baseline


def percentile_rank(value: float, random_returns: Sequence[float]) -> float | None:
    """100 x share of random runs with a strictly lower net return than the strategy."""
    n = len(random_returns)
    if n == 0:
        return None
    lower = sum(1 for r in random_returns if r < value)
    return (100.0 * lower) / n


percentileRank = percentile_rank
