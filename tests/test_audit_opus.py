"""2026-11-16 감사: opus 일1런 selection 비대화(원문 분리) · 장중 호출 실패 재시도 · 노출 문구."""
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
import llm.daily as D
import llm.intraday as I


class DailySpill(unittest.TestCase):
    def test_packet_and_response_moved_to_decisions_file(self):
        T._patch_fetchers()
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "state").mkdir()
            call = T._fake_daily([])
            _, info = D.select(T.PRICES, top_n=3, pool=5, state_dir=Path(d) / "state", client_call=call, with_charts=False)
            self.assertNotIn("packet", info)
            self.assertNotIn("response_text", info)
            self.assertLess(len(json.dumps(info, default=str)), 10_000)
            saved = json.loads((Path(d) / info["packet_file"]).read_text(encoding="utf-8"))
            self.assertEqual(saved["packet"]["as_of"], str(T.PRICES.index[-1].date()))
            self.assertIn("market_view", saved["response_text"])
            self.assertEqual(info["packet_summary"]["candidates"], len(saved["packet"]["candidates"]))
            self.assertEqual(D.previous_decision(Path(d) / "state"), None)   # 분리 파일이 직전 결정 glob 에 섞이지 않는다


class IntradayRetry(unittest.TestCase):
    def _run(self, d, call, calls):
        def counted(*a):
            calls.append(1)
            return call(*a)
        px = {s: 100.0 for s in ["AAA", "^GSPC", "^VIX"]}
        return I.run("opus", "10:30", home=Path(d), now_fn=lambda: datetime(2026, 10, 28, 15, 0, tzinfo=timezone.utc),
                     market=SimpleNamespace(quote=T._quote_fn(px)), client_call=counted,
                     bars_fn=lambda syms: T._bars(syms, px), news_fn=lambda s, days=1, n=3: [], wait=False)

    def test_failed_call_is_retried_then_capped(self):
        def boom(*a):
            raise RuntimeError("down")
        ok = T._fake_intraday([])
        with tempfile.TemporaryDirectory() as d:
            home = T._seed_home(d, "2026-10-28", ["AAA"], {}, [])
            calls = []
            self.assertEqual(self._run(d, boom, calls)["status"], "skip")
            self.assertEqual(self._run(d, boom, calls)["status"], "skip")   # 재시도 1
            self.assertEqual(self._run(d, boom, calls)["status"], "skip")   # 재시도 2
            self.assertEqual(self._run(d, boom, calls)["status"], "already_ran")   # 상한 도달
            self.assertEqual(len(calls), 3)
            arch = home / "decisions" / "2026-10-28-intraday-1030.json"
            self.assertEqual(json.loads(arch.read_text())["failed_attempts"], 3)

    def test_success_after_failure_is_final(self):
        def boom(*a):
            raise RuntimeError("down")
        with tempfile.TemporaryDirectory() as d:
            home = T._seed_home(d, "2026-10-28", ["AAA"], {}, [])
            calls = []
            self._run(d, boom, calls)
            self.assertEqual(self._run(d, T._fake_intraday([]), calls)["status"], "ok")
            self.assertNotIn("failed", json.loads((home / "decisions" / "2026-10-28-intraday-1030.json").read_text()))
            self.assertEqual(self._run(d, boom, calls)["status"], "already_ran")
            self.assertEqual(len(calls), 2)


class ExposureWording(unittest.TestCase):
    def test_prompt_states_realized_exposure(self):
        self.assertIn("exposure_intent × 0.945", D.SYSTEM)


if __name__ == "__main__":
    unittest.main()
