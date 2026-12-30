"""Offline end-to-end decisions, timestamps, experiments, and corporate-action boundaries."""
import json
import os
import sys
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    import pandas as pd
    import paper_workflow as wf
    import live_engine
    from experiment import runtime_home, ensure_manifest
    from broker.paper import PaperBroker
    from paper_market import RawMarket
    from paper_observation import reconcile_book
    from live_engine import RunConfig
    clock = [datetime(2026, 9, 9, 10, 0, tzinfo=timezone.utc)]
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]
    class Market:
        def __init__(self):
            self.stamp = datetime(2026, 9, 9, 13, 31, tzinfo=timezone.utc)
        def quote(self, symbol, max_age=180):
            if (clock[0] - self.stamp).total_seconds() > max_age:
                raise ValueError(f"{symbol}: stale raw minute")
            return {"last": 110., "timestamp": self.stamp.isoformat(), "volume": 1000000., "source": "test_raw"}
        def close(self, symbol, session):
            return {"last": 110., "timestamp": session + "T20:00:00+00:00", "source": "test_raw_close"}
        def actions(self, *args):
            return []
    prices = pd.DataFrame({"AAA": [100.] * 260}, index=pd.bdate_range(end="2026-09-08", periods=260))
    cfg = RunConfig(strategy="momentum", universe="AAA", top_n=3, vol_target=0)
    market = Market()
    with tempfile.TemporaryDirectory(prefix="paper-workflow-test-") as tmp, \
         patch.dict(os.environ, {"USTRADE_NOTIFY_OFF": "1", "USTRADE_EXPERIMENT_VERSION": "paper-test"}), \
         patch("broker.paper.datetime", Frozen), \
         patch("live_engine.select_targets", return_value=({"AAA": .3}, {"final": ["AAA"]}, {})):
        base = Path(tmp)
        legacy = base / "state" / "paper_book.json"
        legacy.parent.mkdir()
        legacy.write_text('{"cash": 77, "positions": []}')
        kw = dict(cfg=cfg, home=base, now_fn=lambda: clock[0], market=market,
                  prices_fn=lambda *a: prices, paper_cash=1000)
        queued = wf.run(**kw)
        assert queued["status"] == "queued", queued
        home = runtime_home(base)
        book_path = home / "state" / "paper_book.json"
        assert json.loads(book_path.read_text())["positions"] == []
        assert json.loads(legacy.read_text())["cash"] == 77  # historical book unchanged
        clock[0] = datetime(2026, 9, 9, 13, 32, tzinfo=timezone.utc)
        # Even when fresh, an observation earlier than signal creation cannot fill.
        saved_path = home / "state" / "pending_decision.json"
        saved = json.loads(saved_path.read_text())
        saved["created_at"] = "2026-09-09T13:31:30+00:00"
        saved_path.write_text(json.dumps(saved))
        refused = wf.run(execute_only=True, **kw)
        assert refused["status"] == "error" and "follow signal" in refused["reason"], refused
        assert json.loads(book_path.read_text())["positions"] == []
        market.stamp = datetime(2026, 9, 9, 13, 32, tzinfo=timezone.utc)
        clock[0] += timedelta(minutes=1)
        filled = wf.run(execute_only=True, **kw)
        assert filled["status"] == "ok", filled
        book = json.loads(book_path.read_text())
        assert book["positions"][0]["avg_price"] > 110  # future observable raw price, not 100 signal close
        assert reconcile_book(book)["ok"], reconcile_book(book)
        revision = book["revision"]
        wf.run(execute_only=True, **kw)
        assert json.loads(book_path.read_text())["revision"] == revision  # exactly once
        # A held name with no trade for ~7 minutes is still marked; only execution needs a 180s quote.
        market.stamp = clock[0] - timedelta(seconds=400)
        wf.run(execute_only=True, **kw)
        mark = json.loads((home / "logs" / "valuations.jsonl").read_text().splitlines()[-1])
        assert mark["quality"]["valid"], mark["quality"]
        drift_cfg = RunConfig(strategy="momentum", universe="AAA", top_n=4, vol_target=0)
        mismatch = wf.run(**{**kw, "cfg": drift_cfg})
        assert mismatch["status"] == "error" and "changed" in mismatch["reason"]
        # Corporate events on a missed closed session apply before marking raw close.
        action_market = Market()
        action_market.actions = lambda symbol, start, end: [{"action_id": "split", "symbol": symbol, "split_ratio": 2}]
        broker = PaperBroker(state_file=book_path, price_fn=lambda s: 55)
        manifest = json.loads((home / "state" / "experiment.json").read_text())
        wf.apply_actions(home, broker, action_market, "2026-09-10", manifest)
        before = json.loads(book_path.read_text())
        wf.apply_actions(home, broker, action_market, "2026-09-10", manifest)
        assert json.loads(book_path.read_text()) == before
        assert before["positions"][0]["qty"] == 2 * book["positions"][0]["qty"]
        assert reconcile_book(before)["ok"]
        assert wf.run(force=True, **kw)["status"] == "error"
        # Opening minute has no completed bar: a pending decision stays queued, never run_error.
        with tempfile.TemporaryDirectory(prefix="paper-open-minute-") as tmp2:
            clock[0] = datetime(2026, 9, 9, 10, 0, tzinfo=timezone.utc)
            kw2 = {**kw, "home": Path(tmp2)}
            assert wf.run(**kw2)["status"] == "queued"
            clock[0] = datetime(2026, 9, 9, 13, 30, 40, tzinfo=timezone.utc)
            opening = wf.run(**kw2)
            assert opening["status"] == "queued", opening
    # Provider bars are raw and must be completed, recent, with liquidity.
    clock[0] = datetime(2026, 9, 9, 13, 32, 30, tzinfo=timezone.utc)
    frame = pd.DataFrame({"Close": [101., 999.], "Volume": [1000., 1.]},
                         index=pd.to_datetime(["2026-09-09T13:31:00Z", "2026-09-09T13:32:00Z"]))
    provider = RawMarket(now_fn=lambda: clock[0], history_fn=lambda *a, **k: frame)
    assert provider.quote("AAA")["last"] == 101  # ignore unfinished minute
    clock[0] += timedelta(minutes=10)
    try:
        provider.quote("AAA")
        raise AssertionError("stale quote accepted")
    except ValueError:
        pass
    # mark(): stale minute falls back to spot for valuation only; quote() stays fail-closed.
    clock[0] = datetime(2026, 9, 9, 14, 0, tzinfo=timezone.utc)  # last bar 13:32 -> 1680s > mark's 900s
    try:
        provider.mark("AAA")
        raise AssertionError("mark without spot must stay fail-closed")
    except ValueError:
        pass
    provider.spot = lambda s: 123.
    marked = provider.mark("AAA")
    assert marked["last"] == 123 and marked["source"] == "toss_spot_fallback", marked
    assert marked["timestamp"] == clock[0].isoformat() and "stale raw minute" in marked["fallback_reason"]
    try:
        provider.quote("AAA")
        raise AssertionError("execution quote must not use spot")
    except ValueError:
        pass
    def broken(symbol):
        raise RuntimeError("toss down")
    clock[0] += timedelta(minutes=1)
    provider.spot = broken
    try:
        provider.mark("AAA")
        raise AssertionError("failed spot accepted")
    except ValueError as exc:
        assert "stale raw minute" in str(exc) and "toss down" in str(exc), exc
    calls = []
    def counted(symbol):
        calls.append(symbol)
        raise RuntimeError("toss down")
    provider.spot = counted
    for _ in range(3):  # a failed spot is cached for the minute: 13 books must not retry Toss per symbol
        try:
            provider.mark("BBB")
        except ValueError:
            pass
    assert calls == ["BBB"], calls
    clock[0] += timedelta(minutes=1)
    for bad in (float("nan"), 0., -1.):
        provider.spot = lambda s, bad=bad: bad
        try:
            provider.mark("CCC")
            raise AssertionError(f"bad spot {bad} accepted")
        except ValueError as exc:
            assert "invalid spot" in str(exc), exc
        clock[0] += timedelta(minutes=1)
    feed_down = RawMarket(now_fn=lambda: clock[0], history_fn=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("rate limited")),
                          spot_fn=lambda s: 50.)
    assert feed_down.mark("AAA")["source"] == "toss_spot_fallback"  # non-ValueError feed failure also falls back
    try:
        feed_down.quote("AAA")
        raise AssertionError("execution quote must not swallow feed failure")
    except RuntimeError:
        pass
    clock[0] = datetime(2026, 9, 9, 13, 40, tzinfo=timezone.utc)  # 13:32 bar is 480s old
    assert provider.mark("AAA")["source"] == "yfinance_raw_completed_minute"  # fresh minute wins over spot
    import personas
    assert not personas.PERSONAS["oneil_daily"].get("intraday")
    assert personas.PERSONAS["oneil_daily"]["overrides"] == personas.PERSONAS["canslim_rdcf"]["overrides"]
    assert personas.PERSONAS["oneil"]["intraday"]  # historical arm retained
    # Changing a nested strategy must change experiment identity, not just root modules.
    import experiment
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "strategies").mkdir()
        strategy = root / "strategies" / "selector.py"
        strategy.write_text("threshold = 1\n")
        with patch.object(experiment, "ROOT", root):
            old_hash = experiment.code_identity()["source_hash"]
            strategy.write_text("threshold = 2\n")
            assert experiment.code_identity()["source_hash"] != old_hash
    print("paper_workflow: all offline checks PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
