"""Offline broker transaction and execution regression checks."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["USTRADE_NOTIFY_OFF"] = "1"

from broker.base import OrderRequest, OrderStatus, Side
from broker.paper import PaperBroker


def check_engine_liquidity(tmp):
    import pandas as pd
    import live_engine as engine
    from broker.guardrail import KillSwitch
    quote = {"last": 100, "timestamp": 1.0, "volume": 100}
    broker = PaperBroker(cash=100000, price_fn=lambda s: quote,
                         commission=0, spread=0, slippage=0, participation_rate=.01)
    cfg = engine.RunConfig(strategy="momentum", top_n=3, vol_target=0,
                           fill_timeout=1, fill_poll_interval=.01)
    prices = pd.DataFrame({s: [100.0] * 5 for s in ("AAA", "BBB", "CCC")},
                          index=pd.date_range("2026-09-03", periods=5, freq="B"))
    prepared = {"weights": {s: .3 for s in prices}, "selection": {"final": list(prices)}, "risk": {}}
    state = Path(tmp) / "engine"
    with patch.object(engine.time, "sleep", side_effect=AssertionError("synchronous paper fill polled")):
        for attempt in range(4):
            quote["timestamp"] = float(attempt + 1)
            result = engine._run_once_locked(prices, broker, cfg, "2026-09-09", False, False,
                                             "paper_check", prepared=prepared, state_dir=state)
            assert result["status"] == "partial", result
            assert broker.get_position("AAA").qty == attempt + 1
        # Repeating the same minute is a normal capacity miss, not a rolling error.
        result = engine._run_once_locked(prices, broker, cfg, "2026-09-09", False, False,
                                         "paper_check", prepared=prepared, state_dir=state)
        assert result["status"] == "partial" and broker.get_position("AAA").qty == 4
    guard = KillSwitch(today="2026-09-09", namespace="paper_check", state_dir=state)
    assert not guard.is_halted()[0] and guard.state.get("errors", 0) == 0
    cfg.strategy = "canslim"
    with patch.dict(engine._STRATEGIES, {"canslim": None}):
        unavailable = engine._run_once_locked(prices, broker, cfg, "2026-09-09", False, False,
                                              "paper_check", state_dir=state)
    assert unavailable["status"] == "error" and "사용 불가" in unavailable["reason"]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        check_engine_liquidity(tmp)
        fee_broker = PaperBroker(cash=1000, price_fn=lambda s: 100, commission=.001,
                                 spread=0, slippage=0, free_below=10)
        fee_broker.place_order(OrderRequest("AAA", Side.BUY, .08))
        boundary = fee_broker.place_order(OrderRequest("AAA", Side.BUY, .101))
        assert boundary.filled_qty == .10 and boundary.fee == 0
        assert fee_broker._cash == 982 and fee_broker.get_position("AAA").qty == .18
        charged = fee_broker.place_order(OrderRequest("AAA", Side.BUY, .11))
        assert charged.filled_qty == .11 and abs(charged.fee - .011) < 1e-12
        assert abs(fee_broker._cash - 970.989) < 1e-9
        book = Path(tmp) / "book.json"
        prices = {"AAA": 100.0}
        broker = PaperBroker(cash=1000, price_fn=lambda s: prices[s], commission=0,
                             spread=0, slippage=0, state_file=book)
        first = broker.place_order(OrderRequest("AAA", Side.BUY, 1))
        prices["AAA"] = 50
        assert broker.get_account().equity == 950
        del prices["AAA"]
        try:
            broker.place_order(OrderRequest("AAA", Side.SELL, 1))
            raise AssertionError("missing quote filled")
        except KeyError:
            pass
        assert broker.get_account().cash == 900 and broker.get_position("AAA").qty == 1
        prices["AAA"] = 100
        saved = book.read_bytes()
        for action in (lambda: broker.place_order(OrderRequest("AAA", Side.BUY, 1)),
                       lambda: broker.place_order(OrderRequest("AAA", Side.SELL, 1)),
                       lambda: broker.credit_cash(10),
                       lambda: broker.apply_corporate_action("split", "AAA", 2)):
            with patch("paths.atomic_replace", return_value=False):
                try:
                    action()
                    raise AssertionError("save failure swallowed")
                except OSError:
                    pass
            assert broker._cash == 900 and broker.get_position("AAA").qty == 1
            assert broker._revision == 1 and book.read_bytes() == saved
        with patch("os.fsync", side_effect=OSError("disk error")):
            try:
                broker.credit_cash(2)
                raise AssertionError("fsync failure swallowed")
            except OSError:
                pass
        assert broker._cash == 900 and book.read_bytes() == saved
        assert broker.apply_corporate_action("split-div", "AAA", 2, 1)
        assert broker._cash == 902 and broker.get_position("AAA").qty == 2
        assert broker.get_position("AAA").avg_price == 50
        other = PaperBroker(price_fn=lambda s: 50, state_file=book, commission=0, spread=0, slippage=0)
        assert not other.apply_corporate_action("split-div", "AAA", 2, 1)
        second = other.place_order(OrderRequest("AAA", Side.SELL, 1))
        assert first.order_id != second.order_id and other._revision == 3
        disk = json.loads(book.read_text())
        assert disk["transactions"][-1]["after"]["cash"] == other._cash == 952
        assert disk["journal_base"]["cash"] == 1000
        book.write_text("{broken", encoding="utf-8")
        try:
            other.reload()
            raise AssertionError("corrupt reload accepted")
        except ValueError:
            pass
        assert other._cash == 952
        corrupt = PaperBroker(state_file=book, price_fn=lambda s: 10)
        try:
            corrupt.credit_cash(1)
            raise AssertionError("corrupt constructor overwrote book")
        except ValueError:
            pass
        assert book.read_text() == "{broken"
        legacy = {"cash": 500, "positions": [{"symbol": "AAA", "qty": 2, "avg_price": 10}]}
        book.write_text(json.dumps(legacy), encoding="utf-8")
        legacy_bytes = book.read_bytes()
        legacy_broker = PaperBroker(state_file=book, price_fn=lambda s: 10)
        assert legacy_broker._cash == 500 and book.read_bytes() == legacy_bytes
        stamp = time.time()
        quote = {"last": 10, "timestamp": stamp, "volume": 100}
        partial = PaperBroker(cash=1000, price_fn=lambda s: quote, state_file=Path(tmp) / "partial.json",
                              commission=0, spread=0, slippage=0,
                              max_quote_age_seconds=180, participation_rate=.01)
        fill = partial.place_order(OrderRequest("AAA", Side.BUY, 3))
        assert fill.status == OrderStatus.PARTIAL and fill.filled_qty == 1 and partial._cash == 990
        assert partial.place_order(OrderRequest("AAA", Side.BUY, 3)).status == OrderStatus.REJECTED
        partial.reload()
        assert partial.place_order(OrderRequest("AAA", Side.BUY, 3)).status == OrderStatus.REJECTED
        quote["timestamp"] = stamp - 300
        try:
            partial.place_order(OrderRequest("AAA", Side.SELL, 1))
            raise AssertionError("stale quote filled")
        except ValueError:
            pass
        assert partial._cash == 990 and partial.get_position("AAA").qty == 1
        quote["timestamp"] = stamp + 1
        fill = partial.place_order(OrderRequest("AAA", Side.BUY, 0, amount=25))
        assert fill.status == OrderStatus.PARTIAL and fill.filled_qty == 1
        assert partial._cash == 980
        bounded = PaperBroker(cash=0, price_fn=lambda s: 10)
        for _ in range(1002):
            bounded.credit_cash(1)
        assert len(bounded._transactions) == 1000 and bounded._journal_base["revision"] == 2
        bounded._state_file = Path(tmp) / "bounded.json"
        bounded._save()
        restored = PaperBroker(state_file=bounded._state_file, price_fn=lambda s: 10)
        assert restored._revision == 1002 and restored._cash == 1002
    print("PASS paper integrity: missing/stale quotes, rollback, restart, actions, legacy, liquidity")
    return 0


if __name__ == "__main__":
    sys.exit(main())
