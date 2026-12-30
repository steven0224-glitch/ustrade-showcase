"""rdcf val_degraded 는 조회 실패만 센다 — 적자 FCF 같은 구조적 평가 불가는 val_unvaluable 로 분리."""
import os
import unittest

import pandas as pd

import tests_canslim as tc


@unittest.skipIf(os.environ.get("USTRADE_CI"), "A engine absent on CI runner")
class RdcfUnvaluableSplit(unittest.TestCase):
    def test_loss_fcf_not_counted_as_degraded(self):
        import live_select_canslim_rdcf as lsr

        class _TK:
            def __init__(self, mc, fcf_q):
                cols = pd.to_datetime(["2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30"])
                self.fast_info = {"marketCap": mc}
                self.quarterly_cashflow = pd.DataFrame([fcf_q], index=["Free Cash Flow"], columns=cols)

        class _Broken:   # 조회 실패 — fast_info 접근에서 예외
            @property
            def fast_info(self):
                raise RuntimeError("yfinance 결측")

        tks = {"PASS_A": _TK(1e10, [-1e8] * 4), "PASS_B": _Broken()}
        orig = (lsr._ticker, lsr.canslim_tag, lsr.is_analyst_buy, lsr.piotroski)
        try:
            lsr._ticker = lambda t: tks[t]
            lsr.canslim_tag = lambda t: (True, {"eps_g": 0.3, "rev_g": 0.05})
            lsr.is_analyst_buy = lambda t: False
            lsr.piotroski = lambda t: {"score": 7, "tested": 8, "reliable": True, "neg_equity": False}
            _, info = lsr.select(tc._panel({"PASS_A": tc.PASS_A, "PASS_B": tc.PASS_B}), top_n=2, pool=5)
        finally:
            lsr._ticker, lsr.canslim_tag, lsr.is_analyst_buy, lsr.piotroski = orig
        self.assertEqual(info["val_unvaluable"], 1, info)
        self.assertEqual(info["val_degraded"], 1, info)


if __name__ == "__main__":
    unittest.main()
