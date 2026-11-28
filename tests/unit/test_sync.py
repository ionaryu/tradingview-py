from tradingview import sync
from tests.helpers.fake_server import FakeServer


def test_sync_wrappers_execute_without_running_event_loop():
    server = FakeServer({"history": 20})
    client_opts = {"transport": server.transport}

    candles = sync.get_candles(
        {"symbol": "BINANCE:BTCUSDT", "timeframe": "60", "count": 3, "clientOptions": client_opts}
    )
    assert len(candles) == 3
    assert [c.close for c in candles] == [117, 118, 119]

    quote = sync.getQuote({"symbol": "BINANCE:BTCUSDT", "fields": "price", "clientOptions": client_opts})
    assert quote.lp == 100

    info = sync.get_symbol_info({"symbol": "NASDAQ:AAPL", "clientOptions": client_opts})
    assert info.full_name == "NASDAQ:AAPL"

    snapshot = sync.fetch_snapshot(
        {"symbol": "BINANCE:BTCUSDT", "timeframe": "60", "count": 10, "clientOptions": client_opts}
    )
    assert snapshot.symbol == "BINANCE:BTCUSDT"
    res = sync.backtest(
        {
            "snapshot": snapshot,
            "signal": lambda candles: [{"bar": 2, "direction": "long"}] if len(candles) > 2 else [],
            "warmupBars": 1,
            "runs": 5,
        }
    )
    assert res.snapshot.sha256 == snapshot.sha256
    assert len(res.report.rows) == 8
