"""2026-12-28 주간 점검: opus 장중 깨우기가 일1런 레짐 OFF(전량 현금)를 우회해 매수하던 결함."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tests_opus as T
import llm.intraday as I

SESSION = "2026-10-28"


def _act(sym, action, tw=0.0):
    return {"symbol": sym, "action": action, "fraction": 0, "target_weight": tw, "thesis": "미체결 보충"}


class RegimeGate(unittest.TestCase):
    def _run(self, d, risk, actions, held=()):
        px = {s: 100.0 for s in ["AAA", "BBB", "^GSPC", "^VIX"]}
        market = SimpleNamespace(quote=T._quote_fn(px))
        home = T._seed_home(d, SESSION, ["AAA", "BBB"], {}, [{"symbol": "AAA", "weight": 0.5, "thesis": "ta"}])
        path = home / "state" / "pending_decision.json"
        pending = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**pending, "risk": risk}), encoding="utf-8")
        if held:
            from broker.base import OrderRequest, OrderType, Side
            from broker.paper import PaperBroker
            broker = PaperBroker(cash=100000.0, state_file=home / "state" / "paper_book_opus.json", price_fn=market.quote,
                                 commission=0.001, free_below=10, max_quote_age_seconds=180, participation_rate=.01)
            for sym in held:
                broker.place_order(OrderRequest(sym, Side.BUY, qty=10.0, order_type=OrderType.MARKET))
        call = T._fake_intraday(actions)
        res = I.run("opus", "10:30", home=Path(d), now_fn=lambda: datetime(2026, 10, 28, 15, 0, tzinfo=timezone.utc),
                    market=market, client_call=call, bars_fn=lambda syms: T._bars(syms, px),
                    news_fn=lambda s, days=1, n=3: [], wait=False)
        return res, call.packet

    def test_regime_off_blocks_buys_but_keeps_exits(self):
        with tempfile.TemporaryDirectory() as d:
            res, packet = self._run(d, {"regime": "OFF", "scale": 0.0},
                                    [_act("AAA", "BUY", 0.2), _act("BBB", "EXIT")], held=["BBB"])
        self.assertEqual([(r["symbol"], r["action"]) for r in res["executed"]], [("BBB", "SELL_ALL")])
        self.assertIn("레짐 OFF", {x["symbol"]: x["why"] for x in res["dropped"]}["AAA"])
        self.assertEqual(packet["daily_decision"]["regime"], "OFF")   # 빈 weights 를 '미체결'로 읽지 않게 모델에도 알린다
        self.assertFalse(packet["limits"]["new_entries_allowed"])

    def test_regime_on_or_unknown_still_buys(self):
        for risk in ({"regime": "ON", "scale": 0.9}, {}):
            with self.subTest(risk=risk), tempfile.TemporaryDirectory() as d:
                res, packet = self._run(d, risk, [_act("AAA", "BUY", 0.2)])
                self.assertEqual([(r["symbol"], r["action"]) for r in res["executed"]], [("AAA", "BUY")])
                self.assertTrue(packet["limits"]["new_entries_allowed"])


if __name__ == "__main__":
    unittest.main()
