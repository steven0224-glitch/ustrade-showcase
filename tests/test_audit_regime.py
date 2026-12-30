"""2026-11-16 감사: 선정이 비어도 레짐을 판정 — OFF 면 청산, ON 이면 보유 유지(STRAT-3)."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import live_engine
from live_engine import RunConfig, select_targets, _run_once_locked
from broker.base import OrderRequest, Side, OrderType
from broker.paper import PaperBroker


def _empty_select(prices, **kw):
    return {}, {"final": []}


class EmptySelectionRegime(unittest.TestCase):
    def _run(self, regime):
        prices = pd.DataFrame({"AAA": [100.] * 5}, index=pd.bdate_range(end="2026-11-13", periods=5))
        cfg = RunConfig(vol_target=0.2, max_staleness_sessions=0)
        info = {"regime": regime, "scale": 0.0 if regime == "OFF" else 1.0}
        with tempfile.TemporaryDirectory() as td, \
                patch.object(live_engine, "select", _empty_select), \
                patch.object(live_engine, "apply_overlay", return_value=({}, info)):
            weights, sel, risk = select_targets(prices, cfg)
            broker = PaperBroker(cash=1000.0, price_fn=lambda s: 100.0, state_file=Path(td) / "book.json",
                                 spread=0.0, slippage=0.0)
            broker.place_order(OrderRequest("AAA", Side.BUY, 3, OrderType.MARKET))
            res = _run_once_locked(prices, broker, cfg, "2026-11-16", False, False, "paper_t",
                                   prepared={"weights": weights, "selection": sel, "risk": risk},
                                   state_dir=Path(td))
            return risk, res, broker.get_positions()

    def test_regime_off_liquidates_on_empty_selection(self):
        risk, res, positions = self._run("OFF")
        self.assertEqual(risk.get("regime"), "OFF")
        self.assertNotEqual(res["status"], "skip", res)
        self.assertEqual([p for p in positions if p.qty > 0], [])

    def test_regime_on_empty_selection_still_holds(self):
        risk, res, positions = self._run("ON")
        self.assertEqual(res["status"], "skip", res)
        self.assertEqual(sum(p.qty for p in positions), 3)


if __name__ == "__main__":
    unittest.main()
