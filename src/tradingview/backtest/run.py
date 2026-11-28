from __future__ import annotations

from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version as pkg_version
import math
import time
from typing import Any, Sequence

from .._types import AttrDict
from ..chart.timeframes import timeframe_seconds
from ..data.candles import get_candles
from ..errors import TradingViewError
from .exits import default_exits
from .simulate import fill_price, simulate, split_segments, trade_return
from .snapshot import FrozenDict, FrozenTuple, freeze_snapshot, snapshot_info
from .stats import compute_metrics, create_rng, derive_seed, percentile_rank, random_baseline
from .types import Bar, Costs, Direction, ExitModel, Segment, Signal, SignalFunction, Trade

BACKTEST_DEFAULTS = FrozenDict(
    {
        "fee": 0.001,
        "slippage": 0.0005,
        "splitRatio": 0.7,
        "runs": 1000,
        "seed": 42,
        "causalityChecks": 100,
        "signalWarmupBars": 200,
        "minYears": 2,
    }
)


def _library_info() -> dict[str, str]:
    try:
        ver = pkg_version("tradingview")
    except PackageNotFoundError:
        ver = "4.1.2"
    return {"name": "tradingview", "version": ver}


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _invalid(message: str) -> TradingViewError:
    return TradingViewError("INVALID_ARGUMENT", message)


def _check_option(name: str, value: Any, ok: bool) -> float | int:
    if not _is_number(value) or not ok:
        raise _invalid(f"{name} is out of range: {value}")
    return value


def _normalise_signals(raw: Any, bar_count: int) -> list[Signal]:
    if not isinstance(raw, (list, tuple)):
        raise _invalid("signal() must return an array of { bar, direction }")
    for i, s in enumerate(raw):
        if not isinstance(s, dict):
            raise _invalid(
                f"signal() returned an invalid bar at index {i}: None (expected an integer bar index from 0 to {bar_count - 1})"
            )
        bar = s.get("bar")
        if not _is_int(bar) or bar < 0 or bar >= bar_count:
            raise _invalid(
                f"signal() returned an invalid bar at index {i}: {bar} (expected an integer bar index from 0 to {bar_count - 1})"
            )
        direction = s.get("direction")
        if direction not in ("long", "short"):
            raise _invalid(f"signal() returned an invalid direction at index {i}: {direction}")
    return sorted((AttrDict(s) for s in raw), key=lambda s: s["bar"])


def _signal_counts(signals: Sequence[dict[str, Any]], before: int) -> dict[tuple[int, str], int]:
    counts: dict[tuple[int, str], int] = {}
    for s in signals:
        if s["bar"] >= before:
            break
        key = (s["bar"], s["direction"])
        counts[key] = counts.get(key, 0) + 1
    return counts


def _violations_at(
    cut: int,
    full: Sequence[dict[str, Any]],
    truncated: Sequence[dict[str, Any]],
) -> list[AttrDict]:
    expected = _signal_counts(full, cut)
    actual = _signal_counts(truncated, cut)
    out: list[AttrDict] = []

    def diff(a: dict[tuple[int, str], int], b: dict[tuple[int, str], int], kind: str) -> None:
        for (bar, direction), count in a.items():
            if b.get((bar, direction), 0) < count:
                out.append(AttrDict({"cut": cut, "bar": bar, "direction": direction, "kind": kind}))

    diff(expected, actual, "look_ahead")
    diff(actual, expected, "repaint")
    out.sort(key=lambda v: v["bar"])
    return out


def check_causality(
    signal: SignalFunction,
    candles: Sequence[Bar],
    options: dict[str, Any] | None = None,
    **kwargs: Any,
) -> AttrDict:
    """
    Reruns `signal` on truncated copies of the candles and checks whether any signal
    depends on future bars (`look_ahead`) or changes as new bars arrive (`repaint`).
    """
    opts = {**(options or {}), **kwargs}
    full_opt = opts.get("fullSignals") if "fullSignals" in opts else opts.get("full_signals")
    full = full_opt if full_opt is not None else _normalise_signals(signal(candles), len(candles))
    max_signals = opts.get("maxSignals") if "maxSignals" in opts else opts.get("max_signals", BACKTEST_DEFAULTS["causalityChecks"])
    from_bar = max(1, opts.get("fromBar") if "fromBar" in opts else opts.get("from_bar", 0))
    seed = opts.get("seed", BACKTEST_DEFAULTS["seed"])

    n = len(candles)
    candidates: list[int] = []
    seen_cuts: set[int] = set()
    for s in full:
        c = s["bar"] + 1
        if c < n and c not in seen_cuts:
            seen_cuts.add(c)
            candidates.append(c)

    signal_cuts = candidates
    if len(candidates) > max_signals:
        rng = create_rng(seed)
        picked: set[int] = set()
        while len(picked) < max_signals:
            picked.add(candidates[math.floor(rng() * len(candidates))])
        signal_cuts = list(picked)

    cuts = set(signal_cuts)
    if max_signals > 0:
        for j in range(1, 9):
            cut = from_bar + math.floor(((n - from_bar) * j) / 9.0 + 0.5)
            if 1 < cut < n:
                cuts.add(cut)

    violations: list[AttrDict] = []
    for cut in sorted(cuts):
        prefix = FrozenTuple(candles[:cut])
        violations.extend(_violations_at(cut, full, _normalise_signals(signal(prefix), cut)))

    checked_bars = {cut - 1 for cut in signal_cuts}
    return AttrDict(
        {
            "violations": violations,
            "check": {
                "reruns": len(cuts),
                "checkedSignals": sum(1 for s in full if s["bar"] in checked_bars),
                "totalSignals": len(full),
            },
        }
    )


checkCausality = check_causality


def _look_ahead_error(violations: Sequence[dict[str, Any]], candles: Sequence[Bar]) -> TradingViewError:
    first = violations[0]
    ts = candles[first["bar"]]["time"]
    iso = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    what = (
        f"appears with the full history but not when the history ends at bar {first['cut'] - 1}: it uses bars after its own bar"
        if first["kind"] == "look_ahead"
        else f"appears when the history ends at bar {first['cut'] - 1} but not with the full history: it changes when later bars arrive (repaint)"
    )
    msg = (
        f"The {first['direction']} signal at bar {first['bar']} ({iso}) {what}. "
        f"{len(violations)} causality violation(s) found. A signal decided at the close of bar i may only use bars 0..i "
        "(a pivot with lookback N is only known N bars later). Results would be unreliable, so the backtest stopped."
    )
    return TradingViewError("LOOK_AHEAD", msg, {"details": list(violations)})


def _to_snapshot(input_data: Any) -> FrozenDict:
    if isinstance(input_data, (list, tuple)):
        return freeze_snapshot(input_data)
    if (
        not isinstance(input_data, dict)
        or not isinstance(input_data.get("candles"), (list, tuple))
        or not getattr(input_data.get("candles"), "is_frozen", False)
        or not isinstance(input_data.get("sha256"), str)
    ):
        raise _invalid("runBacktest() expects candles or a snapshot from freezeSnapshot() / loadSnapshot()")
    return input_data  # type: ignore[return-value]


def _segment_info(segment: dict[str, Any], candles: Sequence[Bar], costs: dict[str, Any]) -> AttrDict:
    empty = segment["end"] <= segment["start"]
    buy_hold: float | None = None
    if not empty:
        buy_hold = trade_return(
            "long",
            fill_price("entry", "long", candles[segment["start"]]["open"], costs["slippage"]),
            fill_price("exit", "long", candles[segment["end"] - 1]["close"], costs["slippage"]),
            costs["fee"],
        )
    return AttrDict(
        {
            **segment,
            "bars": max(0, segment["end"] - segment["start"]),
            "startTime": None if empty else candles[segment["start"]]["time"],
            "endTime": None if empty else candles[segment["end"] - 1]["time"],
            "buyHold": buy_hold,
        }
    )


def _valid_refs(refs: dict[str, Any] | None, candles: Sequence[Bar]) -> list[tuple[str, int]]:
    if not refs:
        return []
    n = len(candles)
    return [(name, bar) for name, bar in refs.items() if _is_int(bar) and 0 <= bar < n]


def _ref_times(refs: dict[str, Any] | None, candles: Sequence[Bar]) -> dict[str, int | float]:
    return {name: candles[bar]["time"] for name, bar in _valid_refs(refs, candles)}


def _ref_bars(refs: dict[str, Any] | None, candles: Sequence[Bar]) -> dict[str, int]:
    return dict(_valid_refs(refs, candles))


def resolve_warmup_bars(
    signal: SignalFunction,
    exits: Sequence[ExitModel],
    warmup_bars: int | None = None,
) -> int:
    """Resolves the warm-up: explicit option, else the largest need of the signal and exits."""
    if warmup_bars is not None:
        return int(_check_option("warmupBars", warmup_bars, _is_int(warmup_bars) and warmup_bars >= 0))
    sig_warmup = getattr(signal, "warmupBars", None)
    if sig_warmup is None:
        sig_warmup = getattr(signal, "warmup_bars", None)
    if sig_warmup is None:
        sig_warmup = BACKTEST_DEFAULTS["signalWarmupBars"]
    exit_warmups = [
        (e.get("warmupBars") if e.get("warmupBars") is not None else e.get("warmup_bars")) or 0
        for e in exits
    ]
    return max(int(sig_warmup), *exit_warmups)


resolveWarmupBars = resolve_warmup_bars


def _resolve_options(options: dict[str, Any]) -> dict[str, Any]:
    signal = options.get("signal")
    if not callable(signal):
        raise _invalid("options.signal must be a function (candles) => [{ bar, direction }]")
    fee = options.get("fee", BACKTEST_DEFAULTS["fee"])
    slippage = options.get("slippage", BACKTEST_DEFAULTS["slippage"])
    split_ratio = options.get("splitRatio") if "splitRatio" in options else options.get("split_ratio", BACKTEST_DEFAULTS["splitRatio"])
    runs = options.get("runs", BACKTEST_DEFAULTS["runs"])
    seed = options.get("seed", BACKTEST_DEFAULTS["seed"])
    causality_checks = options.get("causalityChecks") if "causalityChecks" in options else options.get("causality_checks", BACKTEST_DEFAULTS["causalityChecks"])
    min_years = options.get("minYears") if "minYears" in options else options.get("min_years", BACKTEST_DEFAULTS["minYears"])
    warmup_opt = options.get("warmupBars") if "warmupBars" in options else options.get("warmup_bars")

    _check_option("fee", fee, 0 <= fee < 1)
    _check_option("slippage", slippage, 0 <= slippage < 1)
    _check_option("splitRatio", split_ratio, 0 < split_ratio < 1)
    _check_option("runs", runs, _is_int(runs) and runs >= 0)
    _check_option("seed", seed, _is_int(seed))
    _check_option("causalityChecks", causality_checks, _is_int(causality_checks) and causality_checks >= 0)

    exits = options.get("exits")
    if exits is None:
        exits = default_exits()
    if not isinstance(exits, (list, tuple)) or len(exits) == 0:
        raise _invalid("exits must be a non-empty array")
    if len({e["id"] for e in exits}) != len(exits):
        raise _invalid("exit ids must be unique")

    return {
        "signal": signal,
        "exits": list(exits),
        "fee": fee,
        "slippage": slippage,
        "splitRatio": split_ratio,
        "runs": int(runs),
        "seed": int(seed),
        "causalityChecks": int(causality_checks),
        "minYears": min_years,
        "warmupBars": resolve_warmup_bars(signal, exits, warmup_opt),
    }


def _causal_signals(o: dict[str, Any], candles: Sequence[Bar]) -> tuple[list[Signal], AttrDict]:
    signals = _normalise_signals(o["signal"](candles), len(candles))
    if o["causalityChecks"] == 0:
        return signals, AttrDict({"reruns": 0, "checkedSignals": 0, "totalSignals": len(signals)})
    res = check_causality(
        o["signal"],
        candles,
        {
            "fullSignals": signals,
            "maxSignals": o["causalityChecks"],
            "fromBar": o["warmupBars"],
            "seed": o["seed"],
        },
    )
    if res["violations"]:
        raise _look_ahead_error(res["violations"], candles)
    return signals, AttrDict(res["check"])


def _trade_record(t: dict[str, Any], exit_id: str, split: str, candles: Sequence[Bar]) -> AttrDict:
    refs = t.get("refs")
    return AttrDict(
        {
            "exit": exit_id,
            "split": split,
            "direction": t["direction"],
            "signalBar": t["signalBar"],
            "signalTime": candles[t["signalBar"]]["time"],
            "entryBar": t["entryBar"],
            "entryTime": candles[t["entryBar"]]["time"],
            "refs": _ref_times(refs, candles),
            "refBars": _ref_bars(refs, candles),
            "entryOpen": t["entryOpen"],
            "entryPrice": t["entryPrice"],
            "initialStop": t["initialStop"],
            "target": t.get("target"),
            "exitBar": t["exitBar"],
            "exitTime": candles[t["exitBar"]]["time"],
            "exitLevel": t["exitLevel"],
            "exitPrice": t["exitPrice"],
            "reason": t["reason"],
            "return": t["return"],
        }
    )


def _evaluate(
    o: dict[str, Any],
    candles: Sequence[Bar],
    entries: Sequence[dict[str, Any]],
    exit_model: ExitModel,
    segment: Segment,
) -> tuple[AttrDict, list[AttrDict]]:
    costs = {"fee": o["fee"], "slippage": o["slippage"]}
    res = simulate(
        {
            "candles": candles,
            "entries": entries,
            "exit": exit_model,
            "costs": costs,
            "segment": segment,
        }
    )
    metrics = compute_metrics(res["trades"])
    longs = sum(1 for t in res["trades"] if t["direction"] == "long")
    baseline = (
        random_baseline(
            {
                "candles": candles,
                "exit": exit_model,
                "costs": costs,
                "segment": segment,
                "tradeCount": metrics["trades"],
                "longShare": longs / metrics["trades"],
                "runs": o["runs"],
                "seed": derive_seed(o["seed"], exit_model["id"], segment["name"]),
            }
        )
        if metrics["trades"] > 0 and o["runs"] > 0
        else None
    )
    split = segment["name"]
    row = AttrDict(
        {
            "exit": exit_model["id"],
            "split": split,
            "metrics": metrics,
            "longs": longs,
            "shorts": metrics["trades"] - longs,
            "skippedInPosition": res["skippedInPosition"],
            "baseline": (
                {
                    "runs": baseline["runs"],
                    "seed": baseline["seed"],
                    "matchedRuns": baseline["matchedRuns"],
                    "meanTrades": baseline["meanTrades"],
                    "p5": baseline["p5"],
                    "p50": baseline["p50"],
                    "p95": baseline["p95"],
                }
                if baseline is not None
                else None
            ),
            "percentile": (
                percentile_rank(metrics["netReturn"], baseline["netReturns"])
                if baseline is not None
                else None
            ),
        }
    )
    records = [_trade_record(t, exit_model["id"], split, candles) for t in res["trades"]]
    return row, records


def _report_warnings(
    o: dict[str, Any],
    snapshot: dict[str, Any],
    tradable_years: float,
    signals: Sequence[dict[str, Any]],
    rows: Sequence[dict[str, Any]],
) -> list[AttrDict]:
    warnings: list[AttrDict] = []
    if tradable_years < o["minYears"]:
        warnings.append(AttrDict({"code": "short_history", "years": tradable_years, "wantedYears": o["minYears"]}))
    if len(signals) == 0:
        warnings.append(AttrDict({"code": "no_signals"}))
    fewest = min(r["metrics"]["trades"] for r in rows)
    if fewest < 30:
        warnings.append(AttrDict({"code": "few_trades", "trades": fewest}))
    for row in rows:
        b = row.get("baseline")
        if b is not None and b["matchedRuns"] < b["runs"]:
            warnings.append(
                AttrDict(
                    {
                        "code": "baseline_unmatched",
                        "exit": row["exit"],
                        "split": row["split"],
                        "matchedRuns": b["matchedRuns"],
                        "runs": b["runs"],
                        "trades": row["metrics"]["trades"],
                        "meanTrades": b["meanTrades"],
                    }
                )
            )
    if o["causalityChecks"] == 0:
        warnings.append(AttrDict({"code": "causality_disabled"}))
    if snapshot["gaps"]:
        warnings.append(
            AttrDict(
                {
                    "code": "data_gaps",
                    "gaps": len(snapshot["gaps"]),
                    "missingBars": sum(g["missingBars"] for g in snapshot["gaps"]),
                }
            )
        )
    return warnings


def _signal_record(s: dict[str, Any], candles: Sequence[Bar], segments: Sequence[dict[str, Any]]) -> AttrDict:
    seg = next((sg for sg in segments if sg["start"] <= s["bar"] and s["bar"] + 1 < sg["end"]), None)
    entry_bar = s["bar"] + 1
    refs = s.get("refs")
    return AttrDict(
        {
            "bar": s["bar"],
            "time": candles[s["bar"]]["time"],
            "direction": s["direction"],
            "entryBar": entry_bar,
            "entryTime": candles[entry_bar]["time"] if entry_bar < len(candles) else None,
            "split": seg["name"] if seg is not None else None,
            "refs": _ref_times(refs, candles),
            "refBars": _ref_bars(refs, candles),
        }
    )


def run_backtest(
    input_data: Any,
    options: dict[str, Any] | None = None,
    **kwargs: Any,
) -> AttrDict:
    """
    Runs the full protocol on frozen candles, synchronously and without network.
    Raises `TradingViewError("LOOK_AHEAD", ...)` if the signal uses future bars.
    """
    opts = {**(options or {}), **kwargs}
    o = _resolve_options(opts)
    snapshot = _to_snapshot(input_data)
    candles = snapshot["candles"]

    signals, causality = _causal_signals(o, candles)
    segments = split_segments(len(candles), o["warmupBars"], o["splitRatio"])
    in_sample = segments["inSample"]
    out_of_sample = segments["outOfSample"]

    entries = [
        {
            "direction": s["direction"],
            "signalBar": s["bar"],
            "entryBar": s["bar"] + 1,
            **({"refs": s["refs"]} if s.get("refs") is not None else {}),
        }
        for s in signals
    ]

    evals = [_evaluate(o, candles, entries, ex, seg) for ex in o["exits"] for seg in (in_sample, out_of_sample)]
    rows = [r for r, _ in evals]
    trades = [t for _, ts in evals for t in ts]
    tradable_years = ((len(candles) - in_sample["start"]) * snapshot["barSeconds"]) / (365.25 * 86_400)

    costs = {"fee": o["fee"], "slippage": o["slippage"]}
    fn_name = getattr(o["signal"], "__name__", "") or ""
    if fn_name == "<lambda>":
        fn_name = ""
    sig_id = getattr(o["signal"], "id", None) or (fn_name or "custom")
    sig_params = dict(getattr(o["signal"], "params", None) or {})
    sig_label = getattr(o["signal"], "label", None) or (fn_name or "custom signal")

    return AttrDict(
        {
            "createdAt": math.floor(time.time()),
            "library": _library_info(),
            "snapshot": snapshot_info(snapshot),
            "settings": {
                "signal": {"id": sig_id, "params": sig_params, "label": sig_label},
                "fee": o["fee"],
                "slippage": o["slippage"],
                "splitRatio": o["splitRatio"],
                "warmupBars": o["warmupBars"],
                "runs": o["runs"],
                "seed": o["seed"],
                "exits": [
                    {
                        "id": e["id"],
                        "kind": e.get("kind"),
                        "params": dict(e.get("params") or {}),
                        "label": e["label"],
                    }
                    for e in o["exits"]
                ],
            },
            "segments": {
                "warmup": _segment_info({"name": "warmup", "start": 0, "end": in_sample["start"]}, candles, costs),
                "inSample": _segment_info(in_sample, candles, costs),
                "outOfSample": _segment_info(out_of_sample, candles, costs),
            },
            "tradableYears": tradable_years,
            "signals": [_signal_record(s, candles, [in_sample, out_of_sample]) for s in signals],
            "rows": rows,
            "trades": trades,
            "causality": causality,
            "warnings": _report_warnings(o, snapshot, tradable_years, signals, rows),
        }
    )


runBacktest = run_backtest


async def fetch_snapshot(query: dict[str, Any] | None = None, **kwargs: Any) -> FrozenDict:
    """Downloads candles once with `get_candles` and freezes them."""
    q = {**(query or {}), **kwargs}
    symbol = q.get("symbol", "")
    timeframe = q.get("timeframe") or "240"
    bar_seconds = timeframe_seconds(timeframe)
    if not bar_seconds:
        raise _invalid(f"Backtests need a time-based timeframe, got {timeframe}")

    years = q.get("years") if q.get("years") is not None else BACKTEST_DEFAULTS["minYears"]
    warmup = q.get("warmupBars") if "warmupBars" in q else q.get("warmup_bars", BACKTEST_DEFAULTS["signalWarmupBars"])
    from_val = q.get("from") if "from" in q else q.get("from_")

    if from_val is not None:
        range_opts: dict[str, Any] = {"from": from_val, "to": q.get("to")}
    else:
        count = q.get("count")
        if count is None:
            count = math.ceil((years * 365.25 * 86_400) / bar_seconds) + int(warmup) + 1
        range_opts = {"count": count}

    candle_query: dict[str, Any] = {
        "symbol": symbol,
        "timeframe": timeframe,
        **range_opts,
        "timeoutMs": q.get("timeoutMs") if "timeoutMs" in q else q.get("timeout_ms", 120_000),
    }
    if q.get("credentials") is not None:
        candle_query["credentials"] = q["credentials"]
    if q.get("client") is not None:
        candle_query["client"] = q["client"]
    client_opts = q.get("clientOptions") if "clientOptions" in q else q.get("client_options")
    if client_opts is not None:
        candle_query["clientOptions"] = client_opts
    abort_sig = q.get("abortSignal") if "abortSignal" in q else q.get("abort_signal")
    if abort_sig is not None:
        candle_query["signal"] = abort_sig
    if q.get("session") is not None:
        candle_query["session"] = q["session"]
    use_settlement = q.get("useSettlementAsClose") if "useSettlementAsClose" in q else q.get("use_settlement_as_close")
    if use_settlement is not None:
        candle_query["useSettlementAsClose"] = use_settlement

    candles = await get_candles(candle_query, q.get("provider"))
    return freeze_snapshot(candles, {"symbol": symbol, "timeframe": timeframe, "barSeconds": bar_seconds})


fetchSnapshot = fetch_snapshot


async def backtest(query: dict[str, Any] | None = None, **kwargs: Any) -> AttrDict:
    """One call: download (or replay) candles, freeze them, and run the whole protocol."""
    q = {**(query or {}), **kwargs}
    signal = q.get("signal")
    if not callable(signal):
        raise _invalid("signal must be a function (candles) => [{ bar, direction }]")
    exits = q.get("exits")
    if exits is None:
        exits = default_exits()
    warmup_opt = q.get("warmupBars") if "warmupBars" in q else q.get("warmup_bars")
    warmup_bars = resolve_warmup_bars(signal, exits, warmup_opt)

    snapshot = q.get("snapshot")
    if snapshot is None:
        snapshot = await fetch_snapshot({**q, "warmupBars": warmup_bars})
    years = q.get("years") if q.get("years") is not None else BACKTEST_DEFAULTS["minYears"]
    report = run_backtest(snapshot, {**q, "exits": exits, "warmupBars": warmup_bars, "minYears": years})
    return AttrDict({"report": report, "snapshot": snapshot})


async def backtest_many(query: dict[str, Any] | None = None, **kwargs: Any) -> list[AttrDict]:
    """Runs the same signal across several markets sequentially, tagging each trade with `series`."""
    q = {**(query or {}), **kwargs}
    markets = q.get("markets")
    if not isinstance(markets, (list, tuple)) or len(markets) == 0:
        raise _invalid("markets must be a non-empty array of { symbol, timeframe }")

    results: list[AttrDict] = []
    seen_ids: set[str] = set()
    exits_opt = q.get("exits")
    base_q = {k: v for k, v in q.items() if k not in ("markets", "exits")}

    for market in markets:
        sym = market["symbol"]
        tf = market["timeframe"]
        mid = f"{sym}_{tf}"
        if mid in seen_ids:
            raise _invalid(f"Duplicate market {mid}")
        seen_ids.add(mid)
        market_exits = exits_opt(market) if callable(exits_opt) else exits_opt
        res = await backtest(
            {
                **base_q,
                "symbol": sym,
                "timeframe": tf,
                "exits": market_exits,
                "snapshot": market.get("snapshot"),
            }
        )
        for trade in res["report"]["trades"]:
            trade["series"] = mid
        results.append(
            AttrDict(
                {
                    "id": mid,
                    "symbol": sym,
                    "timeframe": tf,
                    "report": res["report"],
                    "snapshot": res["snapshot"],
                }
            )
        )
    return results


backtestMany = backtest_many
