from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any, Sequence


def iso_time(seconds: int | float) -> str:
    """Unix seconds -> ISO 8601 UTC without milliseconds."""
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


isoTime = iso_time

BASE_COLUMNS = [
    "exit",
    "split",
    "direction",
    "signal_time",
    "entry_time",
    "entry_open",
    "entry_price",
    "initial_stop",
    "target",
    "exit_time",
    "exit_level",
    "exit_price",
    "exit_reason",
    "return_pct",
]


def _fmt_num(value: float | int | None) -> str:
    if value is None:
        return ""
    rounded = float(f"{value:.10g}")
    if rounded.is_integer() and abs(rounded) < 1e21:
        return str(int(rounded))
    return str(rounded)


def trades_to_csv(trades: Sequence[dict[str, Any]]) -> str:
    """
    Trades as CSV. Times are bar open times (ISO, UTC); prices include slippage.
    Each signal `refs` name becomes `<name>_time` before `signal_time`.
    """
    ref_names: list[str] = []
    seen_refs: set[str] = set()
    for t in trades:
        for name in (t.get("refs") or {}).keys():
            if name not in seen_refs:
                seen_refs.add(name)
                ref_names.append(name)

    def _time(value: int | float | None) -> str:
        return "" if value is None else iso_time(value)

    has_series = any(t.get("series") is not None for t in trades)
    header = [
        *(["series"] if has_series else []),
        *BASE_COLUMNS[:3],
        *(f"{n}_time" for n in ref_names),
        *BASE_COLUMNS[3:],
    ]
    lines: list[str] = []
    for t in trades:
        refs = t.get("refs") or {}
        row = [
            *([t.get("series") or ""] if has_series else []),
            t["exit"],
            t["split"],
            t["direction"],
            *(_time(refs.get(n)) for n in ref_names),
            _time(t["signalTime"]),
            _time(t["entryTime"]),
            _fmt_num(t["entryOpen"]),
            _fmt_num(t["entryPrice"]),
            _fmt_num(t["initialStop"]),
            _fmt_num(t.get("target")),
            _time(t["exitTime"]),
            _fmt_num(t["exitLevel"]),
            _fmt_num(t["exitPrice"]),
            t["reason"],
            f"{t['return'] * 100:.4f}",
        ]
        lines.append(",".join(row))
    return "\n".join([",".join(header), *lines]) + "\n"


tradesToCsv = trades_to_csv


def _pct(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "N/A"
    return f"{value * 100:.{digits}f}%"


def format_table(rows: Sequence[dict[str, Any]]) -> str:
    """Compact side-by-side table: one row per exit and split."""
    head = ["Exit", "Split", "Trades", "Net", "Win", "PF", "MaxDD", "Rand p5", "Rand p50", "Rand p95", "Pctl"]
    body: list[list[str]] = []
    for row in rows:
        m = row["metrics"]
        b = row.get("baseline")
        pf = m.get("profitFactor")
        pctl = row.get("percentile")
        body.append(
            [
                row["exit"],
                row["split"],
                str(m["trades"]),
                _pct(m["netReturn"]),
                _pct(m.get("winRate"), 0),
                "N/A" if pf is None else f"{pf:.2f}",
                _pct(m["maxDrawdown"]),
                _pct(b.get("p5") if b else None),
                _pct(b.get("p50") if b else None),
                _pct(b.get("p95") if b else None),
                "N/A" if pctl is None else f"{pctl:.1f}",
            ]
        )
    all_rows = [head, *body]
    widths = [max(len(r[c]) for r in all_rows) for c in range(len(head))]
    return "\n".join(
        "  ".join(r[c].ljust(widths[c]) if c < 2 else r[c].rjust(widths[c]) for c in range(len(head)))
        for r in all_rows
    )


formatTable = format_table


def format_warning(w: dict[str, Any]) -> str:
    """One warning as an English sentence."""
    code = w.get("code")
    if code == "short_history":
        return f"Only {w['years']:.2f} years of tradable history after warm-up ({w['wantedYears']} wanted): results are even less conclusive."
    if code == "no_signals":
        return "The signal returned no signal at all."
    if code == "few_trades":
        return f"As few as {w['trades']} trades in a row: with so few trades, net return and percentile are mostly noise."
    if code == "baseline_unmatched":
        return f"{w['exit']} {w['split']}: {w['matchedRuns']}/{w['runs']} random runs reached {w['trades']} trades (mean {w['meanTrades']:.1f})."
    if code == "causality_disabled":
        return "Causality check disabled: look-ahead in the signal would go unnoticed."
    if code == "data_gaps":
        return f"{w['gaps']} gap(s) in the data, {w['missingBars']} missing bars (market closures also count)."
    return json.dumps(w)


formatWarning = format_warning


def format_report(report: dict[str, Any]) -> str:
    """The whole report as plain text: data, split, signals, costs, results, definitions, warnings."""
    s = report["snapshot"]
    settings = report["settings"]
    segments = report["segments"]
    causality = report["causality"]

    def _range(seg: dict[str, Any]) -> str:
        if seg.get("startTime") is None or seg.get("endTime") is None:
            return "(empty)"
        return f"{iso_time(seg['startTime'])} -> {iso_time(seg['endTime'])} ({seg['bars']} bars)"

    def _count(split: str) -> str:
        lst = [sig for sig in report["signals"] if sig.get("split") == split]
        longs = sum(1 for sig in lst if sig["direction"] == "long")
        shorts = sum(1 for sig in lst if sig["direction"] == "short")
        return f"{len(lst)} ({longs} long, {shorts} short)"

    missing = sum(g["missingBars"] for g in s["gaps"])
    gap_lines = "".join(
        f"\n  {iso_time(g['afterTime'])} -> {iso_time(g['beforeTime'])} ({g['missingBars']} bars)"
        for g in s["gaps"][:5]
    )
    causality_line = (
        f"Causality: rule rerun on {causality['reruns']} truncated histories "
        f"({causality['checkedSignals']}/{causality['totalSignals']} signals checked at their own bar): no look-ahead found."
        if causality["reruns"]
        else "Causality: NOT checked."
    )
    sym_label = s["symbol"] or "candles"
    tf_label = s["timeframe"] or f"{s['barSeconds']}s"
    exits_desc = "; ".join(f"{e['id']} = {e['label']}" for e in settings["exits"])
    lines = [
        "== Data (frozen once, reused for every run) ==",
        f"{sym_label} {tf_label}: {s['count']} closed bars, "
        f"{iso_time(s['firstTime'])} -> {iso_time(s['lastTime'])} (bar open times, UTC)",
        f"Forming bar dropped: {'yes' if s['droppedFormingBar'] else 'no'}. sha256 {s['sha256'][:16]}",
        f"Gaps: {len(s['gaps'])} ({missing} missing bars){gap_lines}",
        f"History: {report['tradableYears']:.2f} years tradable after warm-up.",
        "",
        "== Split (chronological, no position crosses it) ==",
        f"Warm-up:       {_range(segments['warmup'])}, indicators only, never traded",
        f"In-sample:     {_range(segments['inSample'])}",
        f"Out-of-sample: {_range(segments['outOfSample'])}",
        "",
        "== Signals ==",
        f"Rule: {settings['signal']['label']}. Signal at a bar's close, entry at the NEXT bar's open.",
        f"IS signals: {_count('IS')}. OOS signals: {_count('OOS')}.",
        causality_line,
        f"Costs per side: fee {_pct(settings['fee'], 2)}, adverse slippage {_pct(settings['slippage'], 2)}. "
        "Sizing: 100% of equity, no leverage, one position at a time.",
        "Same-bar stop and target: counted as a stop. Gap through a level: filled at the open.",
        "",
        f"== Results (random baseline: {settings['runs']} seeded runs per row, seed {settings['seed']}) ==",
        format_table(report["rows"]),
        f"Exits: {exits_desc}.",
        "Net: compounded net return. Win: share of trades with a positive net return. PF: gross profit / gross loss (N/A without a losing trade).",
        "MaxDD: largest peak-to-trough equity fall, marked to market at bar closes. Pctl: 100 x share of random runs with a strictly lower net return.",
        *(f"WARNING: {format_warning(w)}" for w in report["warnings"]),
        "Read the OOS rows first. A percentile near 50, a negative OOS return or few trades is a valid, inconclusive outcome, not a bug.",
    ]
    return "\n".join(lines)


formatReport = format_report
