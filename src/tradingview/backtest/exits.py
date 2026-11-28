from __future__ import annotations

import math
from typing import Any

from .._types import AttrDict
from ..errors import TradingViewError
from .indicators import cached_atr
from .types import Direction, ExitModel


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _offset(direction: Direction, price: float, distance: float) -> float:
    return price + distance if direction == "long" else price - distance


def _positive(name: str, value: Any) -> float:
    if not _is_number(value) or value <= 0:
        raise TradingViewError("INVALID_ARGUMENT", f"{name} must be a positive number")
    return value


def _js_num(value: int | float) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def fixed_exit(options: dict[str, Any] | None = None, **kwargs: Any) -> ExitModel:
    """Fixed stop at `stopPct` from entry open, target at `targetR` times that distance."""
    opts = {**(options or {}), **kwargs}
    stop_pct = opts.get("stopPct") if "stopPct" in opts else opts.get("stop_pct")
    target_r = opts.get("targetR") if "targetR" in opts else opts.get("target_r")
    _positive("stopPct", stop_pct)
    if target_r is not None:
        _positive("targetR", target_r)

    def _levels(ctx: dict[str, Any]) -> dict[str, Any]:
        direction = ctx["direction"]
        entry_open = ctx["entryOpen"]
        d = entry_open * stop_pct
        return AttrDict(
            {
                "stop": _offset(direction, entry_open, -d),
                "target": None if target_r is None else _offset(direction, entry_open, target_r * d),
            }
        )

    return AttrDict(
        {
            "id": f"fixed_stop{_js_num(stop_pct * 100)}%" if target_r is None else f"fixed_{_js_num(target_r)}R",
            "label": f"Fixed {stop_pct * 100:.1f}% stop, {'no target' if target_r is None else f'{_js_num(target_r)}:1 target'}",
            "kind": "fixed",
            "params": {"stopPct": stop_pct, "targetR": target_r},
            "levels": _levels,
        }
    )


fixedExit = fixed_exit


def atr_exit(options: dict[str, Any] | None = None, **kwargs: Any) -> ExitModel:
    """Stop at `mult` x ATR of the signal bar, target at `targetR` R."""
    opts = {**(options or {}), **kwargs}
    mult = opts.get("mult")
    target_r = opts.get("targetR") if "targetR" in opts else opts.get("target_r")
    length = opts.get("length", 14)
    _positive("mult", mult)
    _positive("length", length)
    if target_r is not None:
        _positive("targetR", target_r)

    def _levels(ctx: dict[str, Any]) -> dict[str, Any] | None:
        direction = ctx["direction"]
        entry_open = ctx["entryOpen"]
        signal_bar = ctx["signalBar"]
        candles = ctx["candles"]
        d = mult * cached_atr(candles, length)[signal_bar]
        if not _is_number(d) or d <= 0:
            return None
        return AttrDict(
            {
                "stop": _offset(direction, entry_open, -d),
                "target": None if target_r is None else _offset(direction, entry_open, target_r * d),
            }
        )

    return AttrDict(
        {
            "id": f"atr{_js_num(mult)}_{'stop' if target_r is None else f'{_js_num(target_r)}R'}",
            "label": f"ATR({_js_num(length)}) x{_js_num(mult)} stop, {'no target' if target_r is None else f'{_js_num(target_r)}R target'}",
            "kind": "atr",
            "params": {"mult": mult, "targetR": target_r, "length": length},
            "warmupBars": length - 1,
            "levels": _levels,
        }
    )


atrExit = atr_exit


def atr_trailing_exit(options: dict[str, Any] | None = None, **kwargs: Any) -> ExitModel:
    """ATR trailing stop, no target. Ratchets after each CLOSED bar."""
    opts = {**(options or {}), **kwargs}
    mult = opts.get("mult")
    length = opts.get("length", 14)
    _positive("mult", mult)
    _positive("length", length)

    def _levels(ctx: dict[str, Any]) -> dict[str, Any] | None:
        direction = ctx["direction"]
        entry_open = ctx["entryOpen"]
        signal_bar = ctx["signalBar"]
        candles = ctx["candles"]
        d = mult * cached_atr(candles, length)[signal_bar]
        if not _is_number(d) or d <= 0:
            return None
        return AttrDict({"stop": _offset(direction, entry_open, -d), "target": None})

    def _trail(stop: float, bar: int, ctx: dict[str, Any]) -> float:
        direction = ctx["direction"]
        candles = ctx["candles"]
        candidate = _offset(direction, candles[bar]["close"], -mult * cached_atr(candles, length)[bar])
        if not _is_number(candidate):
            return stop
        return max(stop, candidate) if direction == "long" else min(stop, candidate)

    return AttrDict(
        {
            "id": f"trail_atr{_js_num(mult)}",
            "label": f"ATR({_js_num(length)}) x{_js_num(mult)} trailing stop",
            "kind": "atr_trailing",
            "params": {"mult": mult, "length": length},
            "warmupBars": length - 1,
            "levels": _levels,
            "trail": _trail,
        }
    )


atrTrailingExit = atr_trailing_exit


def default_exits(options: dict[str, Any] | None = None, **kwargs: Any) -> list[ExitModel]:
    """The four reference exits: fixed 2% stop with 1.5R and 2R targets, 1.5x ATR with 2R, and 3x ATR trailing."""
    opts = {**(options or {}), **kwargs}
    stop_pct = opts.get("stopPct") if "stopPct" in opts else opts.get("stop_pct", 0.02)
    atr_stop_mult = opts.get("atrStopMult") if "atrStopMult" in opts else opts.get("atr_stop_mult", 1.5)
    atr_target_r = opts.get("atrTargetR") if "atrTargetR" in opts else opts.get("atr_target_r", 2)
    trail_atr_mult = opts.get("trailAtrMult") if "trailAtrMult" in opts else opts.get("trail_atr_mult", 3)
    atr_length = opts.get("atrLength") if "atrLength" in opts else opts.get("atr_length", 14)
    return [
        fixed_exit({"stopPct": stop_pct, "targetR": 1.5}),
        fixed_exit({"stopPct": stop_pct, "targetR": 2}),
        atr_exit({"mult": atr_stop_mult, "targetR": atr_target_r, "length": atr_length}),
        atr_trailing_exit({"mult": trail_atr_mult, "length": atr_length}),
    ]


defaultExits = default_exits
