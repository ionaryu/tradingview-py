from __future__ import annotations

import math
from typing import Any, Sequence

from .._types import AttrDict
from ..errors import TradingViewError
from .types import Bar, Costs, Direction, Entry, ExitModel, ExitReason, Segment, Trade


def split_segments(bar_count: int, warmup_bars: int, ratio: float) -> AttrDict:
    """
    Bars before `warmupBars` only warm indicators up. Remaining bars are split
    chronologically: in-sample `[start, splitBar)`, out-of-sample `[splitBar, end)`.
    """
    if not (0 < ratio < 1):
        raise TradingViewError("INVALID_ARGUMENT", "splitRatio must be between 0 and 1")
    start = min(max(0, warmup_bars), bar_count)
    split_bar = start + math.floor((bar_count - start) * ratio)
    return AttrDict(
        {
            "inSample": {"name": "IS", "start": start, "end": split_bar},
            "outOfSample": {"name": "OOS", "start": split_bar, "end": bar_count},
        }
    )


splitSegments = split_segments


def fill_price(side: str, direction: Direction, price: float, slippage: float) -> float:
    """Fill price after adverse slippage."""
    buying = (side == "entry") == (direction == "long")
    return price * (1.0 + slippage) if buying else price * (1.0 - slippage)


fillPrice = fill_price


def trade_return(direction: Direction, entry_fill: float, exit_fill: float, fee: float) -> float:
    """
    Return on equity of one trade (100% of equity, no leverage), after slippage on both
    fills and a fee on the notional of each side.
    """
    ratio = exit_fill / entry_fill
    gross = ratio - 1.0 if direction == "long" else 1.0 - ratio
    return gross - fee - fee * ratio


tradeReturn = trade_return


def _reached_stop(direction: Direction, price: float, stop: float) -> bool:
    return price <= stop if direction == "long" else price >= stop


def _reached_target(direction: Direction, price: float, target: float | None) -> bool:
    return target is not None and (price >= target if direction == "long" else price <= target)


def _gap_exit(bar: Bar, direction: Direction, stop: float, target: float | None) -> tuple[float, ExitReason] | None:
    if _reached_stop(direction, bar["open"], stop):
        return (bar["open"], "stop_gap")
    if _reached_target(direction, bar["open"], target):
        return (bar["open"], "target_gap")
    return None


def _intrabar_exit(
    bar: Bar,
    direction: Direction,
    stop: float,
    target: float | None,
    trailing: bool,
) -> tuple[float, ExitReason] | None:
    is_long = direction == "long"
    hit_stop = _reached_stop(direction, bar["low"] if is_long else bar["high"], stop)
    hit_target = _reached_target(direction, bar["high"] if is_long else bar["low"], target)
    if hit_stop and hit_target:
        return (stop, "stop_and_target_same_bar")
    if hit_stop:
        return (stop, "trailing_stop" if trailing else "stop")
    if hit_target:
        return (float(target), "target")  # type: ignore[arg-type]
    return None


def _bar_exit(i: int, trade: dict[str, Any]) -> tuple[float, ExitReason] | None:
    candles = trade["candles"]
    direction = trade["direction"]
    stop = trade["stop"]
    target = trade["target"]
    entry_bar = trade["entryBar"]
    end = trade["end"]
    trailing = trade["trailing"]
    bar = candles[i]
    if i > entry_bar:
        gap = _gap_exit(bar, direction, stop, target)
        if gap is not None:
            return gap
    intra = _intrabar_exit(bar, direction, stop, target, trailing)
    if intra is not None:
        return intra
    if i == end - 1:
        return (bar["close"], "segment_end")
    return None


def _closed_trade(
    entry: dict[str, Any],
    trade: dict[str, Any],
    i: int,
    level: float,
    reason: ExitReason,
    costs: dict[str, Any],
) -> Trade:
    exit_price = fill_price("exit", entry["direction"], level, costs["slippage"])
    result: dict[str, Any] = {
        **entry,
        "exitBar": i,
        "entryOpen": trade["entryOpen"],
        "entryPrice": trade["entryPrice"],
        "initialStop": trade["initialStop"],
        "target": trade["target"],
        "exitLevel": level,
        "exitPrice": exit_price,
        "reason": reason,
        "return": trade_return(entry["direction"], trade["entryPrice"], exit_price, costs["fee"]),
        "marks": trade["marks"],
    }
    if trade["stops"] is not None:
        result["stops"] = trade["stops"]
    return AttrDict(result)


def _open_trade(
    entry: dict[str, Any],
    exit_model: dict[str, Any],
    candles: Sequence[Bar],
    costs: dict[str, Any],
    end: int,
    trace: bool,
) -> dict[str, Any] | None:
    direction = entry["direction"]
    entry_bar = entry["entryBar"]
    entry_open = candles[entry_bar]["open"]
    levels = exit_model["levels"](
        AttrDict(
            {
                "direction": direction,
                "entryOpen": entry_open,
                "signalBar": entry["signalBar"],
                "candles": candles,
            }
        )
    )
    if not levels:
        return None
    stop = levels["stop"]
    if not isinstance(stop, (int, float)) or isinstance(stop, bool) or not math.isfinite(stop):
        return None
    return {
        "candles": candles,
        "direction": direction,
        "entryBar": entry_bar,
        "end": end,
        "entryOpen": entry_open,
        "entryPrice": fill_price("entry", direction, entry_open, costs["slippage"]),
        "initialStop": stop,
        "stop": stop,
        "target": levels.get("target"),
        "trailing": bool(exit_model.get("trail")),
        "stops": [] if trace else None,
        "marks": [],
    }


def _run_trade(
    entry: dict[str, Any],
    exit_model: dict[str, Any],
    candles: Sequence[Bar],
    costs: dict[str, Any],
    end: int,
    trace: bool,
) -> Trade | None:
    trade = _open_trade(entry, exit_model, candles, costs, end, trace)
    if trade is None:
        return None
    direction = trade["direction"]
    trail_fn = exit_model.get("trail")
    for i in range(trade["entryBar"], trade["end"]):
        if trade["stops"] is not None:
            trade["stops"].append(trade["stop"])
        exit_fill = _bar_exit(i, trade)
        if exit_fill is not None:
            level, reason = exit_fill
            return _closed_trade(entry, trade, i, level, reason, costs)
        mark_price = fill_price("exit", direction, candles[i]["close"], costs["slippage"])
        trade["marks"].append(trade_return(direction, trade["entryPrice"], mark_price, costs["fee"]))
        if callable(trail_fn):
            trade["stop"] = trail_fn(
                trade["stop"],
                i,
                AttrDict({"direction": direction, "candles": candles}),
            )
    return None


def simulate(options: dict[str, Any] | None = None, **kwargs: Any) -> AttrDict:
    """
    Simulates entries inside one segment, one position at a time, 100% of equity, no leverage.
    """
    opts = {**(options or {}), **kwargs}
    candles = opts["candles"]
    entries = opts["entries"]
    exit_model = opts["exit"]
    costs = opts["costs"]
    segment = opts["segment"]
    max_trades = opts.get("maxTrades") if "maxTrades" in opts else opts.get("max_trades", math.inf)
    trace = bool(opts.get("trace", False))

    trades: list[Trade] = []
    free_from = segment["start"]
    skipped_in_position = 0
    outside_segment = 0
    invalid_levels = 0

    for entry in entries:
        if len(trades) >= max_trades:
            break
        sig_bar = entry["signalBar"] if "signalBar" in entry else entry["signal_bar"]
        ent_bar = entry["entryBar"] if "entryBar" in entry else entry["entry_bar"]
        norm_entry = {**entry, "signalBar": sig_bar, "entryBar": ent_bar}
        if sig_bar < segment["start"] or ent_bar >= segment["end"]:
            outside_segment += 1
            continue
        if ent_bar < free_from:
            skipped_in_position += 1
            continue
        trade = _run_trade(norm_entry, exit_model, candles, costs, segment["end"], trace)
        if trade is None:
            invalid_levels += 1
            continue
        trades.append(trade)
        free_from = trade["exitBar"] + 1

    return AttrDict(
        {
            "trades": trades,
            "skippedInPosition": skipped_in_position,
            "outsideSegment": outside_segment,
            "invalidLevels": invalid_levels,
        }
    )
