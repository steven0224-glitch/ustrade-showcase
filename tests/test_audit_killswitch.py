"""2026-11-16 감사: 일일손실 baseline 은 직전 진입창 실행 자산이 아니라 직전일 종가 자산."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from broker.guardrail import KillSwitch


class CloseBaseline(unittest.TestCase):
    def test_next_day_baseline_is_prior_close(self):
        # 11-05/06 재현: 진입창 89,114 → 종가 84,205 → 다음날 84,653 은 +0.5% (구코드 -5.0% 트립)
        with tempfile.TemporaryDirectory() as td:
            ks = KillSwitch(today="2026-11-05", namespace="paper_t", state_dir=td)
            ks.roll_day(89114.0)
            ks.check_daily_loss(89114.0)
            ks.mark_close(84205.0)
            ks2 = KillSwitch(today="2026-11-06", namespace="paper_t", state_dir=td)
            ks2.roll_day(84653.0)
            dd = ks2.check_daily_loss(84653.0)
            self.assertAlmostEqual(dd, 84653.0 / 84205.0 - 1.0)
            self.assertFalse(ks2.is_halted()[0])

    def test_bad_close_equity_ignored(self):
        with tempfile.TemporaryDirectory() as td:
            ks = KillSwitch(today="2026-11-05", namespace="paper_t", state_dir=td)
            ks.roll_day(1000.0)
            for bad in (None, float("nan"), 0.0):
                ks.mark_close(bad)
            self.assertEqual(ks.state["last_equity"], 1000.0)
            self.assertFalse(ks.is_halted()[0])

    def test_paper_workflow_closed_market_marks_close(self):
        import pandas as pd
        import paper_workflow as wf
        from experiment import runtime_home
        from live_engine import RunConfig
        clock = datetime(2026, 9, 9, 10, 0, tzinfo=timezone.utc)   # 개장 전 → 마감 valuation 경로

        class Market:
            def quote(self, symbol, max_age=180):
                raise ValueError("closed")
            def close(self, symbol, session):
                return {"last": 110., "timestamp": session + "T20:00:00+00:00", "source": "t"}
            def actions(self, *a):
                return []
        prices = pd.DataFrame({"AAA": [100.] * 260}, index=pd.bdate_range(end="2026-09-08", periods=260))
        with tempfile.TemporaryDirectory() as td, \
                patch.dict("os.environ", {"USTRADE_NOTIFY_OFF": "1", "USTRADE_EXPERIMENT_VERSION": "paper-test"}), \
                patch("live_engine.select_targets", return_value=({"AAA": .3}, {"final": ["AAA"]}, {})), \
                patch("paper_observation.observe", return_value={"account": {"equity": 1234.5}}):
            res = wf.run(cfg=RunConfig(strategy="momentum", universe="AAA", top_n=3, vol_target=0),
                         home=Path(td), now_fn=lambda: clock, market=Market(),
                         prices_fn=lambda *a: prices, paper_cash=1000)
            self.assertNotIn("observation_error", res, res)
            state = json.loads((runtime_home(Path(td)) / "state" / "killswitch.paper.json").read_text())
            self.assertEqual(state["last_equity"], 1234.5)


if __name__ == "__main__":
    unittest.main()
