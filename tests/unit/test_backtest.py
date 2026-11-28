import copy
import json
import math
import re
import time
import pytest

from tradingview import TradingViewError
from tradingview.backtest import (
    atrExit,
    atrTrailingExit,
    backtest,
    backtestMany,
    chartData,
    checkCausality,
    computeMetrics,
    createRng,
    defaultExits,
    ema,
    fillPrice,
    findPivots,
    fixedExit,
    formatReport,
    formatWarning,
    freezeSnapshot,
    loadSnapshot,
    percentileRank,
    quantile,
    randomBaseline,
    rsiDivergence,
    runBacktest,
    simulate,
    sma,
    splitSegments,
    tradeReturn,
    tradesToCsv,
)

HOUR = 3_600
NO_COSTS = {"fee": 0, "slippage": 0}


def flat_bars(n: int) -> list[dict]:
    return [
        {"time": i * 4 * HOUR, "open": 100, "high": 101, "low": 99, "close": 100, "volume": 1}
        for i in range(n)
    ]


def random_walk(n: int, seed: int) -> list[dict]:
    rng = createRng(seed)
    price = 100.0
    out = []
    for i in range(n):
        open_p = price * (1.0 + (rng() - 0.5) * 0.002)
        close_p = open_p * (1.0 + (rng() - 0.5) * 0.04)
        price = close_p
        out.append(
            {
                "time": i * 4 * HOUR,
                "open": open_p,
                "close": close_p,
                "high": max(open_p, close_p) * (1.0 + rng() * 0.01),
                "low": min(open_p, close_p) * (1.0 - rng() * 0.01),
                "volume": 1,
            }
        )
    return out


def long_at(entry_bar: int) -> dict:
    return {"direction": "long", "signalBar": entry_bar - 1, "entryBar": entry_bar}


def whole(bars: list) -> dict:
    return {"name": "ALL", "start": 0, "end": len(bars)}


fixed_2R = fixedExit({"stopPct": 0.02, "targetR": 2})
SMALL = {"rsiLength": 14, "emaLength": 50, "pivotLookback": 3}


def sma_cross(candles):
    closes = [c["close"] for c in candles]
    avg = sma(closes, 20)
    out = []
    for i in range(20, len(candles)):
        if closes[i - 1] <= avg[i - 1] and closes[i] > avg[i]:
            out.append({"bar": i, "direction": "long", "refs": {"cross": i}})
    return out


sma_cross.warmupBars = 19
sma_cross.label = "SMA(20) cross"


def test_snapshot_drops_forming_bar_records_gaps_and_freezes():
    bars = [b for i, b in enumerate(flat_bars(10)) if i not in (4, 5)]
    last = bars[-1]
    snapshot = freezeSnapshot(
        bars,
        {"symbol": "X:Y", "timeframe": "240", "barSeconds": 4 * HOUR, "now": last["time"] + HOUR},
    )
    assert snapshot["droppedFormingBar"] is True
    assert snapshot["count"] == 7
    assert snapshot["lastTime"] == 8 * 4 * HOUR
    assert snapshot["gaps"] == (
        {"afterTime": 3 * 4 * HOUR, "beforeTime": 6 * 4 * HOUR, "missingBars": 2},
    )
    assert getattr(snapshot["candles"], "is_frozen", False) is True
    assert getattr(snapshot["candles"][0], "is_frozen", False) is True
    with pytest.raises(TypeError, match="frozen"):
        snapshot["candles"][0]["close"] = 999
    assert re.match(r"^[0-9a-f]{64}$", snapshot["sha256"])


def test_snapshot_rejects_unordered_or_inconsistent_candles():
    bars = flat_bars(5)
    bars[1], bars[2] = bars[2], bars[1]
    with pytest.raises(Exception, match="ordered"):
        freezeSnapshot(bars, {"barSeconds": 4 * HOUR, "now": 1e12})
    broken = flat_bars(5)
    broken[2] = {**broken[2], "high": 50}
    with pytest.raises(Exception, match="OHLC"):
        freezeSnapshot(broken, {"now": 1e12})


def test_snapshot_infers_bar_duration_and_verifies_checksum():
    snapshot = freezeSnapshot(flat_bars(20), {"symbol": "X:Y", "timeframe": "240", "now": 1e12})
    assert snapshot["barSeconds"] == 4 * HOUR
    saved = json.dumps(snapshot)
    replay = loadSnapshot(saved)
    assert replay["sha256"] == snapshot["sha256"]
    assert replay["candles"] == snapshot["candles"]
    tampered = json.loads(saved)
    tampered["candles"][3]["close"] = 100.5
    with pytest.raises(Exception, match="checksum"):
        loadSnapshot(tampered)


def test_no_look_ahead_confirms_pivot_only_lookback_bars_later():
    lows = [10, 9, 8, 7, 6, 5, 6, 7, 8, 9, 10, 11]
    assert findPivots(lows, 3, "low") == [{"bar": 5, "confirmBar": 8, "price": 5}]
    assert findPivots(lows[:8], 3, "low") == []


def test_no_look_ahead_fires_divergence_on_confirmation_bar():
    bars = freezeSnapshot(random_walk(1500, 11), {"now": 1e12})["candles"]
    signal = rsiDivergence(SMALL)
    signals = signal(bars)
    assert len(signals) > 5
    for s in signals:
        assert s["bar"] == s["refs"]["pivot"] + 3
        assert any(x["bar"] == s["bar"] and x["direction"] == s["direction"] for x in signal(bars[: s["bar"] + 1]))
        assert not any(x["bar"] == s["bar"] and x["direction"] == s["direction"] for x in signal(bars[: s["bar"]]))


def test_no_look_ahead_enters_at_open_of_bar_after_signal():
    report = runBacktest(random_walk(1200, 7), {"signal": rsiDivergence(SMALL), "runs": 0})
    candles = freezeSnapshot(random_walk(1200, 7))["candles"]
    assert len(report["trades"]) > 0
    for trade in report["trades"]:
        assert trade["entryBar"] == trade["signalBar"] + 1
        assert trade["entryOpen"] == candles[trade["entryBar"]]["open"]
        assert trade["entryOpen"] != candles[trade["signalBar"]]["close"]

    costs = {"fee": 0, "slippage": 0.0005}
    bars = random_walk(40, 1)
    trades = simulate({"candles": bars, "entries": [long_at(24)], "exit": fixed_2R, "costs": costs, "segment": whole(bars)})["trades"]
    assert trades[0]["entryOpen"] == bars[24]["open"]
    assert trades[0]["entryPrice"] == pytest.approx(bars[24]["open"] * 1.0005, abs=1e-10)


def test_no_look_ahead_stops_run_with_look_ahead_error():
    bars = random_walk(1200, 7)
    honest = rsiDivergence(SMALL)

    def backdated(candles):
        return [{**s, "bar": s["refs"]["pivot"]} for s in honest(candles)]

    with pytest.raises(TradingViewError) as exc_info:
        runBacktest(bars, {"signal": backdated, "runs": 0})
    assert exc_info.value.code == "LOOK_AHEAD"
    assert "uses bars after its own bar" in exc_info.value.message

    def peek(candles):
        return [
            {"bar": i, "direction": "long"}
            for i, c in enumerate(candles)
            if i + 1 < len(candles) and candles[i + 1]["close"] > c["close"] * 1.015
        ]

    with pytest.raises(TradingViewError) as exc2:
        runBacktest(bars, {"signal": peek, "runs": 0, "warmupBars": 10})
    assert exc2.value.code == "LOOK_AHEAD"


def test_no_look_ahead_flags_repainting_signal():
    candles = freezeSnapshot(random_walk(400, 5), {"now": 1e12})["candles"]

    def repaint(bars):
        tail = bars[-10:]
        return [{"bar": len(bars) - 10 + k, "direction": "long"} for k in range(len(tail))]

    violations = checkCausality(repaint, candles, {"fromBar": 50})["violations"]
    assert any(v["kind"] == "repaint" for v in violations)
    assert checkCausality(sma_cross, candles)["violations"] == []


def test_no_look_ahead_validates_signal_outputs():
    bars = flat_bars(300)
    with pytest.raises(Exception, match="invalid bar"):
        runBacktest(bars, {"signal": lambda *_: [{"bar": 1.5, "direction": "long"}]})
    with pytest.raises(Exception, match="invalid bar"):
        runBacktest(bars, {"signal": lambda *_: [{"bar": 400, "direction": "long"}]})
    with pytest.raises(Exception, match="invalid direction"):
        runBacktest(bars, {"signal": lambda *_: [{"bar": 10, "direction": "up"}]})
    with pytest.raises(Exception, match="array"):
        runBacktest(bars, {"signal": lambda *_: "long"})
    with pytest.raises(Exception, match="signal must be a function"):
        runBacktest(bars, {})


def test_fills_counts_same_bar_target_and_stop_as_loss():
    bars = flat_bars(10)
    bars[3] = {**bars[3], "high": 110, "low": 90}
    trades = simulate({"candles": bars, "entries": [long_at(2)], "exit": fixed_2R, "costs": NO_COSTS, "segment": whole(bars)})["trades"]
    assert trades[0]["exitBar"] == 3
    assert trades[0]["exitLevel"] == 98
    assert trades[0]["reason"] == "stop_and_target_same_bar"
    assert trades[0]["return"] == pytest.approx(-0.02, abs=1e-12)


def test_fills_gap_through_stop_and_target_at_open():
    bars = flat_bars(10)
    bars[3] = {**bars[3], "open": 95, "high": 96, "low": 94, "close": 95}
    trades = simulate({"candles": bars, "entries": [long_at(2)], "exit": fixed_2R, "costs": NO_COSTS, "segment": whole(bars)})["trades"]
    assert trades[0]["exitBar"] == 3
    assert trades[0]["exitLevel"] == 95
    assert trades[0]["reason"] == "stop_gap"

    up = flat_bars(10)
    up[3] = {**up[3], "open": 106, "high": 107, "low": 105, "close": 106}
    win = simulate({"candles": up, "entries": [long_at(2)], "exit": fixed_2R, "costs": NO_COSTS, "segment": whole(up)})["trades"][0]
    assert win["exitBar"] == 3
    assert win["exitLevel"] == 106
    assert win["reason"] == "target_gap"


def test_fills_applies_fee_and_adverse_slippage():
    fee = 0.001
    slippage = 0.0005
    bars = flat_bars(10)
    bars[3] = {**bars[3], "high": 105}
    long_t = simulate({"candles": bars, "entries": [long_at(2)], "exit": fixed_2R, "costs": {"fee": fee, "slippage": slippage}, "segment": whole(bars)})["trades"][0]
    assert long_t["entryPrice"] == pytest.approx(100.05, abs=1e-10)
    assert long_t["exitPrice"] == pytest.approx(104 * 0.9995, abs=1e-10)
    assert long_t["return"] == pytest.approx(103.948 / 100.05 - 1 - fee - fee * (103.948 / 100.05), abs=1e-12)

    short_bars = flat_bars(10)
    short_bars[3] = {**short_bars[3], "low": 95}
    short_t = simulate({"candles": short_bars, "entries": [{**long_at(2), "direction": "short"}], "exit": fixed_2R, "costs": {"fee": fee, "slippage": slippage}, "segment": whole(short_bars)})["trades"][0]
    assert short_t["entryPrice"] == pytest.approx(99.95, abs=1e-10)
    assert short_t["exitPrice"] == pytest.approx(96 * 1.0005, abs=1e-10)
    assert short_t["return"] == pytest.approx(1 - 96.048 / 99.95 - fee - fee * (96.048 / 99.95), abs=1e-12)
    assert fillPrice("exit", "short", 100, slippage) == pytest.approx(100.05, abs=1e-10)


def test_fills_charges_same_costs_in_random_baseline():
    bars = flat_bars(30)
    costs = {"fee": 0.001, "slippage": 0.0005}
    baseline = randomBaseline(
        {"candles": bars, "exit": fixed_2R, "costs": costs, "segment": whole(bars), "tradeCount": 1, "longShare": 1, "runs": 20, "seed": 1}
    )
    expected = tradeReturn("long", 100.05, 100 * 0.9995, costs["fee"])
    assert expected < -0.002
    assert len(baseline["netReturns"]) == 20
    for value in baseline["netReturns"]:
        assert value == pytest.approx(expected, abs=1e-12)


def test_fills_passes_fee_and_slippage_through_full_run():
    bars = random_walk(800, 21)
    free = runBacktest(bars, {"signal": sma_cross, "runs": 0, "fee": 0, "slippage": 0})
    paid = runBacktest(bars, {"signal": sma_cross, "runs": 0, "fee": 0.002, "slippage": 0.001})
    assert paid["settings"]["fee"] == 0.002
    assert paid["settings"]["slippage"] == 0.001
    first_free = next(t for t in free["trades"] if t["exit"] == "fixed_2R")
    first_paid = next(t for t in paid["trades"] if t["exit"] == "fixed_2R")
    assert first_paid["entryPrice"] == pytest.approx(first_free["entryOpen"] * 1.001, abs=1e-10)
    assert first_paid["return"] < first_free["return"]


def test_split_never_lets_position_cross_boundary():
    bars = flat_bars(20)
    segments = splitSegments(20, 0, 0.5)
    straddling = long_at(10)
    assert simulate({"candles": bars, "entries": [straddling], "exit": fixed_2R, "costs": NO_COSTS, "segment": segments["inSample"]})["trades"] == []
    assert simulate({"candles": bars, "entries": [straddling], "exit": fixed_2R, "costs": NO_COSTS, "segment": segments["outOfSample"]})["trades"] == []
    trades = simulate({"candles": bars, "entries": [long_at(5)], "exit": fixed_2R, "costs": NO_COSTS, "segment": segments["inSample"]})["trades"]
    assert trades[0]["exitBar"] == 9
    assert trades[0]["reason"] == "segment_end"


def test_split_keeps_every_trade_inside_segment_after_warmup():
    bars = random_walk(1200, 7)
    report = runBacktest(bars, {"signal": rsiDivergence(SMALL), "runs": 10})
    warmup = report["segments"]["warmup"]
    in_sample = report["segments"]["inSample"]
    out_of_sample = report["segments"]["outOfSample"]
    assert report["settings"]["warmupBars"] == 49
    assert warmup["start"] == 0
    assert warmup["end"] == 49
    assert warmup["bars"] == 49
    assert in_sample["start"] == 49
    assert in_sample["end"] == out_of_sample["start"]
    assert out_of_sample["end"] == len(bars)
    assert in_sample["startTime"] == bars[49]["time"]
    assert len(report["trades"]) > 0
    for trade in report["trades"]:
        seg = in_sample if trade["split"] == "IS" else out_of_sample
        assert trade["signalBar"] >= seg["start"]
        assert trade["exitBar"] < seg["end"]
        assert trade["exitTime"] == bars[trade["exitBar"]]["time"]
    assert len(report["rows"]) == 8
    assert [f"{r['exit']}/{r['split']}" for r in report["rows"]] == [
        "fixed_1.5R/IS",
        "fixed_1.5R/OOS",
        "fixed_2R/IS",
        "fixed_2R/OOS",
        "atr1.5_2R/IS",
        "atr1.5_2R/OOS",
        "trail_atr3/IS",
        "trail_atr3/OOS",
    ]
    for sig in report["signals"]:
        if sig["split"] is not None:
            seg = in_sample if sig["split"] == "IS" else out_of_sample
            assert sig["bar"] >= seg["start"] and sig["entryBar"] < seg["end"]


def test_trailing_stop_ratchets_from_closed_bars_only():
    def rising(n: int) -> list[dict]:
        return [
            {"time": i * 4 * HOUR, "open": 100 + i, "high": 101 + i, "low": 99.5 + i, "close": 100.5 + i, "volume": 1}
            for i in range(n)
        ]

    exit_model = atrTrailingExit({"mult": 2, "length": 1})

    def atr_of(bars: list[dict], i: int) -> float:
        hi_lo = bars[i]["high"] - bars[i]["low"]
        if i == 0:
            return hi_lo
        return max(hi_lo, abs(bars[i]["high"] - bars[i - 1]["close"]))

    bars = rising(30)
    trades = simulate({"candles": bars, "entries": [long_at(5)], "exit": exit_model, "costs": NO_COSTS, "segment": whole(bars), "trace": True})["trades"]
    stops = trades[0]["stops"]
    assert stops[0] == bars[5]["open"] - 2 * atr_of(bars, 4)
    for j in range(1, len(stops)):
        assert stops[j] == max(stops[j - 1], bars[5 + j - 1]["close"] - 2 * atr_of(bars, 5 + j - 1))

    a = rising(30)
    b = [
        {**bar, "high": bar["high"] + 500, "close": bar["close"] + 400, "open": bar["open"] + 300}
        if i >= 12
        else bar
        for i, bar in enumerate(rising(30))
    ]
    stops_a = simulate({"candles": a, "entries": [long_at(5)], "exit": exit_model, "costs": NO_COSTS, "segment": whole(a), "trace": True})["trades"][0]["stops"]
    stops_b = simulate({"candles": b, "entries": [long_at(5)], "exit": exit_model, "costs": NO_COSTS, "segment": whole(b), "trace": True})["trades"][0]["stops"]
    assert stops_b[: 12 - 5 + 1] == stops_a[: 12 - 5 + 1]
    assert stops_b[13 - 5] != stops_a[13 - 5]


def test_exits_builds_reference_exits_and_validates_options():
    assert [e["id"] for e in defaultExits()] == ["fixed_1.5R", "fixed_2R", "atr1.5_2R", "trail_atr3"]
    bars = flat_bars(30)
    ctx = {"direction": "short", "entryOpen": 100, "signalBar": 20, "candles": bars}
    assert fixedExit({"stopPct": 0.05, "targetR": None})["levels"](ctx) == {"stop": 105, "target": None}
    assert atrExit({"mult": 2, "targetR": 3, "length": 14})["levels"](ctx) == {"stop": 104, "target": 88}
    assert atrExit({"mult": 2, "targetR": 3, "length": 14})["levels"]({**ctx, "signalBar": 5}) is None
    with pytest.raises(Exception, match="stopPct"):
        fixedExit({"stopPct": -1, "targetR": 2})

    bars300 = flat_bars(300)
    with pytest.raises(Exception, match="unique"):
        runBacktest(bars300, {"signal": sma_cross, "exits": [fixed_2R, fixed_2R]})
    with pytest.raises(Exception, match="splitRatio"):
        runBacktest(bars300, {"signal": sma_cross, "splitRatio": 1})
    with pytest.raises(Exception, match="runs"):
        runBacktest(bars300, {"signal": sma_cross, "runs": -1})


def test_random_baseline_determinism_and_metrics():
    bars = random_walk(600, 3)
    inp = {
        "candles": bars,
        "exit": fixedExit({"stopPct": 0.02, "targetR": 1.5}),
        "costs": {"fee": 0.001, "slippage": 0.0005},
        "segment": {"name": "IS", "start": 50, "end": 600},
        "tradeCount": 12,
        "longShare": 0.5,
        "runs": 50,
    }
    first = randomBaseline({**inp, "seed": 123})
    second = randomBaseline({**inp, "seed": 123})
    other = randomBaseline({**inp, "seed": 124})
    assert second["netReturns"] == first["netReturns"]
    assert other["netReturns"] != first["netReturns"]
    assert first["matchedRuns"] == 50
    assert first["meanTrades"] == 12

    assert percentileRank(0.1, [0, 0.1, 0.2, -0.1]) == 50
    assert quantile([1, 2, 3, 4, 5], 0.5) == 3
    assert quantile([0, 10], 0.05) == pytest.approx(0.5, abs=1e-12)
    assert computeMetrics([])["profitFactor"] is None
    assert computeMetrics([])["winRate"] is None
    assert computeMetrics([{"return": 0.1, "marks": []}])["profitFactor"] is None
    m = computeMetrics([{"return": 0.1, "marks": []}, {"return": -0.05, "marks": [-0.2]}])
    assert m["netReturn"] == pytest.approx(1.1 * 0.95 - 1, abs=1e-12)
    assert m["profitFactor"] == pytest.approx(0.1 / (1.1 * 0.05), abs=1e-12)
    assert m["maxDrawdown"] == pytest.approx(0.2, abs=1e-12)
    assert m["winRate"] == 0.5

    def stable(r):
        d = copy.deepcopy(json.loads(json.dumps(r)))
        d["createdAt"] = 0
        d["snapshot"]["fetchedAt"] = 0
        return json.dumps(d)

    a = runBacktest(random_walk(900, 9), {"signal": sma_cross, "runs": 30})
    b = runBacktest(random_walk(900, 9), {"signal": sma_cross, "runs": 30})
    assert stable(b) == stable(a)
    for row in a["rows"]:
        if row["metrics"]["trades"] > 0:
            assert row["baseline"]["runs"] == 30
            assert "netReturns" not in row["baseline"]
            assert row["percentile"] >= 0
    none = runBacktest(random_walk(900, 9), {"signal": sma_cross, "runs": 0})
    assert all(r["baseline"] is None and r["percentile"] is None for r in none["rows"])


@pytest.mark.asyncio
async def test_report_and_one_call_api():
    bars = random_walk(900, 9)
    report = runBacktest(bars, {"signal": sma_cross, "runs": 10})
    assert json.loads(json.dumps(report)) == report
    assert report["settings"]["signal"] == {"id": "sma_cross", "params": {}, "label": "SMA(20) cross"}
    assert report["causality"]["reruns"] > 0
    assert report["causality"]["checkedSignals"] == min(100, report["causality"]["totalSignals"])
    text = formatReport(report)
    for part in ("== Split", "Out-of-sample:", "no look-ahead found", "Rand p50", "WARNING: Only"):
        assert part in text
    csv_lines = tradesToCsv(report["trades"]).strip().split("\n")
    assert (
        csv_lines[0]
        == "exit,split,direction,cross_time,signal_time,entry_time,entry_open,entry_price,initial_stop,target,exit_time,exit_level,exit_price,exit_reason,return_pct"
    )
    assert len(csv_lines) == len(report["trades"]) + 1
    assert csv_lines[1].split(",")[3] == csv_lines[1].split(",")[4]

    now = math.floor(time.time())
    dl_bars = [
        {**bar, "time": now - (899 - i) * 4 * HOUR - 60, "volume": 1}
        for i, bar in enumerate(random_walk(900, 4))
    ]
    queries = []

    async def stop():
        return None

    class FakeProvider:
        async def watchCandles(self, query, handlers):
            queries.append(query)
            handlers.onData(dl_bars)
            return {"latest": dl_bars, "symbolInfo": None, "stop": stop}

    res = await backtest(
        {"symbol": "TEST:X", "timeframe": "240", "years": 0.1, "signal": sma_cross, "runs": 5, "provider": FakeProvider()}
    )
    snap = res["snapshot"]
    rep = res["report"]
    assert len(queries) == 1
    assert queries[0]["symbol"] == "TEST:X"
    assert queries[0]["timeframe"] == "240"
    assert queries[0]["count"] == math.ceil((0.1 * 365.25 * 86_400) / (4 * HOUR)) + 19 + 1
    assert snap["droppedFormingBar"] is True
    assert snap["count"] == 899
    assert rep["snapshot"]["symbol"] == "TEST:X"
    assert rep["snapshot"]["timeframe"] == "240"
    assert rep["snapshot"]["sha256"] == snap["sha256"]
    assert "candles" not in rep["snapshot"]

    replay = await backtest({"symbol": "TEST:X", "snapshot": loadSnapshot(json.dumps(snap)), "signal": sma_cross, "runs": 5})
    assert replay["report"]["rows"] == rep["rows"]
    with pytest.raises(Exception, match="time-based"):
        await backtest({"symbol": "TEST:X", "timeframe": "1T", "signal": sma_cross})

    values = [1, 2, 3, 4, 5, 6, 7, 8]
    assert sma(values, 3)[2:] == [2, 3, 4, 5, 6, 7]
    assert ema(values[:5], 3) == ema(values, 3)[:5]


@pytest.mark.asyncio
async def test_page_chart_data_and_backtest_many():
    bars = random_walk(1200, 7)
    signal = rsiDivergence(SMALL)
    report = runBacktest(bars, {"signal": signal, "runs": 5})

    assert report["library"]["name"] == "tradingview"
    assert report["library"]["version"].startswith("4.")
    assert report["createdAt"] > 1.7e9
    assert report["snapshot"]["fetchedAt"] > 1.7e9
    assert report["settings"]["signal"]["id"] == "rsi_divergence"
    assert report["settings"]["signal"]["params"] == {
        "rsiLength": 14,
        "emaLength": 50,
        "pivotLookback": 3,
        "minPivotDistance": 5,
        "maxPivotDistance": 60,
        "trendFilter": True,
    }
    assert [(e["id"], e["kind"], e["params"]) for e in report["settings"]["exits"]] == [
        ("fixed_1.5R", "fixed", {"stopPct": 0.02, "targetR": 1.5}),
        ("fixed_2R", "fixed", {"stopPct": 0.02, "targetR": 2}),
        ("atr1.5_2R", "atr", {"mult": 1.5, "targetR": 2, "length": 14}),
        ("trail_atr3", "atr_trailing", {"mult": 3, "length": 14}),
    ]
    assert "exitLabel" not in report["rows"][0]
    assert "short_history" in [w["code"] for w in report["warnings"]]
    for w in report["warnings"]:
        assert not formatWarning(w).startswith("{")
    assert len({t["reason"] for t in report["trades"]}) > 0

    in_sample = report["segments"]["inSample"]
    out_of_sample = report["segments"]["outOfSample"]

    def expected_bh(seg):
        entry_f = bars[seg["start"]]["open"] * 1.0005
        exit_f = bars[seg["end"] - 1]["close"] * 0.9995
        ratio = exit_f / entry_f
        return ratio - 1 - 0.001 - 0.001 * ratio

    assert in_sample["buyHold"] == pytest.approx(expected_bh(in_sample), abs=1e-12)
    assert out_of_sample["buyHold"] == pytest.approx(expected_bh(out_of_sample), abs=1e-12)
    for t in report["trades"]:
        assert t["refBars"]["pivot"] == t["signalBar"] - 3
        assert t["refs"]["pivot"] == bars[t["refBars"]["pivot"]]["time"]
    raw_len = len(rsiDivergence({**SMALL, "trendFilter": False})(freezeSnapshot(bars)["candles"]))
    assert raw_len >= len(report["signals"])

    snapshot = freezeSnapshot(bars)
    report2 = runBacktest(snapshot, {"signal": signal, "runs": 5})
    chart = chartData(report2, snapshot, signal)
    assert len(chart["bars"]) == snapshot["count"]
    assert list(chart["indicators"].keys()) == ["rsi", "ema"]
    assert chart["indicators"]["ema"][10] is None
    assert chart["indicators"]["ema"][100] == pytest.approx(
        ema([c["close"] for c in snapshot["candles"]], 50)[100], abs=1e-12
    )
    assert chart["splitTime"] == bars[report2["segments"]["outOfSample"]["start"]]["time"]
    assert chart["warmupEndTime"] == bars[49]["time"]
    assert list(chart["trades"].keys()) == ["fixed_1.5R", "fixed_2R", "atr1.5_2R", "trail_atr3"]
    assert sum(len(lst) for lst in chart["trades"].values()) == len(report2["trades"])
    assert json.loads(json.dumps(chart)) == chart
    assert chartData(report2, snapshot)["indicators"] == {}
    with pytest.raises(Exception, match="not the one"):
        chartData(report2, freezeSnapshot(random_walk(300, 1)))

    now = math.floor(time.time())

    def series(seed: int, step: int) -> list[dict]:
        return [
            {**bar, "time": now - (700 - i) * step, "volume": 1}
            for i, bar in enumerate(random_walk(700, seed))
        ]

    async def stop():
        return None

    class MultiProvider:
        async def watchCandles(self, query, handlers):
            data = series(1 if query["symbol"] == "TEST:A" else 2, 86_400 if query["timeframe"] == "D" else 4 * HOUR)
            handlers.onData(data)
            return {"latest": data, "symbolInfo": None, "stop": stop}

    results = await backtestMany(
        {
            "markets": [{"symbol": "TEST:A", "timeframe": "240"}, {"symbol": "TEST:B", "timeframe": "D"}],
            "exits": lambda m: [fixedExit({"stopPct": 0.07 if m["timeframe"] == "D" else 0.03, "targetR": 2})],
            "signal": sma_cross,
            "runs": 5,
            "provider": MultiProvider(),
        }
    )
    assert [r["id"] for r in results] == ["TEST:A_240", "TEST:B_D"]
    assert results[1]["report"]["settings"]["exits"][0]["params"] == {"stopPct": 0.07, "targetR": 2}
    all_trades = [t for r in results for t in r["report"]["trades"]]
    assert all(t["series"] in ("TEST:A_240", "TEST:B_D") for t in all_trades)
    csv_header = tradesToCsv(all_trades).split("\n")[0]
    assert csv_header.startswith("series,exit,split,direction,cross_time")
    with pytest.raises(Exception, match="markets"):
        await backtestMany({"markets": [], "signal": sma_cross})
