"""Offline checks for independent valuation, reconciliation and quiet health alerts."""
import copy
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from broker.base import OrderRequest, OrderType, Side
from broker.guardrail import LockBusy, RunLock
from broker.paper import PaperBroker
from paper_observation import observe, reconcile_book, update_health


class ObservationTests(unittest.TestCase):
    def test_observer_cannot_mask_stopped_intraday_loop(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            now = datetime(2026, 9, 9, 15, tzinfo=timezone.utc)
            broker = PaperBroker(cash=1000, price_fn=lambda _: 100,
                                 state_file=home / "state" / "paper_book.json")
            broker._save()
            mark = observe(home, None, "2026-09-09", lambda _: None, now=now)
            config = {"home": home, "require_run": False, "require_intraday": True,
                      "intraday_session": "2026-09-09", "intraday_max_age_seconds": 300}
            def health():
                return update_health({"test": config}, home / "health.json", now=now)["personas"][0]
            runs = home / "logs" / "runs.jsonl"
            idle = {"ts": now.isoformat(), "session": "2026-09-09", "status": "idle"}
            runs.write_text(json.dumps(idle) + "\n")
            self.assertIn("missing_intraday_run", health()["reason"])
            # Intraday snapshots carry naive host-local ts (run_intraday._now_iso), not UTC.
            def local_ts(t):
                return t.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
            snapshot = {**idle, "intraday": True, "experiment_id": mark["experiment_id"],
                        "ts": local_ts(now - timedelta(minutes=6)), "halted": True}
            runs.write_text(json.dumps(snapshot) + "\n" + json.dumps(idle) + "\n")
            self.assertIn("stale_intraday_run", health()["reason"])
            self.assertNotIn("invalid_intraday_timestamp", health()["reason"])
            self.assertIn("halted", health()["reason"])
            snapshot.update(ts=local_ts(now), halted=False)
            runs.write_text(json.dumps(snapshot) + "\n" + json.dumps(idle) + "\n")
            self.assertEqual(health()["status"], "ok")

    def test_observation_reconciliation_and_health(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp) / "account"
            state = home / "state" / "paper_book_test.json"
            broker = PaperBroker(cash=1000, price_fn=lambda _: 100,
                                 commission=0, spread=0, slippage=0, state_file=state)
            broker.place_order(OrderRequest("AAA", Side.BUY, 2, OrderType.MARKET))
            broker.credit_cash(1)
            broker.apply_corporate_action("split1", "AAA", split_ratio=2, dividend_per_share=1)
            before = state.read_bytes()
            book = json.loads(before)
            self.assertTrue(reconcile_book(book)["ok"])
            self.assertEqual(book["cash"], 805)
            for mutation in ("cash", "revision", "after", "fill"):
                bad = copy.deepcopy(book)
                if mutation == "cash":
                    bad["cash"] += 1
                elif mutation == "revision":
                    bad["transactions"][0]["revision"] += 1
                elif mutation == "after":
                    bad["transactions"][0]["after"]["positions"][0]["qty"] += 1
                else:
                    bad["transactions"][0]["cash_delta"] += 1
                self.assertFalse(reconcile_book(bad)["ok"], mutation)

            now = datetime(2026, 9, 9, 20, 5, tzinfo=timezone.utc)
            manifest = {"experiment_id": "experiment-two", "epoch_start": "2026-09-09T13:30:00+00:00"}
            quote = {"last": 25, "timestamp": "2026-09-09T20:00:00+00:00", "source": "offline"}
            def snapshot(value=quote, **kwargs):
                return observe(home, "test", "2026-09-09", lambda _: value,
                               manifest=manifest, now=now, **kwargs)
            record = snapshot()
            self.assertEqual(record["account"]["equity"], 905)
            self.assertTrue(record["quality"]["valid"])
            self.assertTrue(record["reconcile"]["ok"])
            self.assertTrue(record["journal_coverage"]["ok"])
            self.assertEqual(state.read_bytes(), before, "observation must not alter the book")
            for invalid in (
                {}, dict(quote, last=float("nan")), dict(quote, last=-1),
                dict(quote, timestamp=None),
                dict(quote, timestamp="2026-09-08T20:00:00+00:00"),
                dict(quote, timestamp="2026-09-09T21:00:00+00:00"),
                dict(quote, timestamp="2026-09-09T12:00:00+00:00"),
                dict(quote, timestamp="2026-09-09T20:00:00"),
            ):
                result = snapshot(invalid)
                self.assertFalse(result["quality"]["valid"])
                self.assertIsNone(result["account"]["equity"])
            self.assertFalse(snapshot(max_age_seconds=30)["quality"]["valid"])
            with RunLock(home / "state" / "run.lock"):
                with self.assertRaises(LockBusy):
                    snapshot()
            snapshot()
            self.assertEqual(len((home / "logs" / "valuations.jsonl").read_text().splitlines()), 11)
            self.assertEqual(len((home / "logs" / "fill_events.jsonl").read_text().splitlines()), 3)

            (home / "logs" / "runs.jsonl").write_text(json.dumps({"session": "2026-09-09", "status": "ok"}) + "\n")
            health = Path(temp) / "fleet" / "paper_health.json"
            homes = {"test": home}
            calls = []
            def notify(message):
                calls.append(message)
                return True
            def update(callback=notify, **kwargs):
                return update_health(homes, health, now=now, notify_fn=callback,
                                     expected_session="2026-09-09", **kwargs)
            self.assertEqual(update()["personas"][0]["status"], "ok")
            update()
            self.assertEqual(len(calls), 0)
            (home / "state" / "HALT").touch()
            update(lambda _: False)
            self.assertEqual(len(calls), 0)
            self.assertIn("halted", update()["personas"][0]["reason"])
            self.assertEqual(len(calls), 1)
            update()
            self.assertEqual(len(calls), 1)
            (home / "state" / "HALT").unlink()
            update()
            self.assertEqual(len(calls), 2, "recovery must alert once")
            stale = update_health(homes, health, now=now + timedelta(days=2), expected_session="2026-09-11")
            self.assertIn("stale_valuation", stale["personas"][0]["reason"])
            self.assertIn("missing_scheduled_run", stale["personas"][0]["reason"])
            self.assertEqual(len(calls), 2, "no callback means no network")

    def test_missing_book_and_legacy_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            now = datetime(2026, 9, 9, 20, 5, tzinfo=timezone.utc)
            result = observe(temp, None, "2026-09-09", lambda _: None, now=now)
            self.assertIsNone(result["account"]["equity"])
            self.assertFalse(result["quality"]["valid"])
            (Path(temp) / "state" / "paper_book.json").write_text(json.dumps({"cash": 100, "positions": []}))
            result = observe(temp, None, "2026-09-09", lambda _: None, now=now)
            self.assertEqual(result["account"]["equity"], 100)
            self.assertTrue(result["quality"]["valid"])
            self.assertFalse(result["reconcile"]["ok"])
            future = {"experiment_id": "future", "epoch_start": "2026-09-10T13:30:00+00:00"}
            result = observe(temp, None, "2026-09-09", lambda _: None, now=now, manifest=future)
            self.assertFalse(result["quality"]["valid"])


    def test_crash_recovery_export_and_evicted_gap(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            path = home / "state" / "paper_book.json"
            broker = PaperBroker(cash=1000, price_fn=lambda _: 100, commission=0,
                                 spread=0, slippage=0, state_file=path)
            broker._save()
            now = datetime(2026, 9, 9, 20, 5, tzinfo=timezone.utc)
            quote = {"last": 90, "timestamp": "2026-09-09T20:00:00+00:00", "source": "offline"}
            def snapshot():
                return observe(home, None, "2026-09-09", lambda _: quote, now=now)
            self.assertTrue(snapshot()["journal_coverage"]["ok"], "initial all-cash book has no missing events")
            broker.place_order(OrderRequest("AAA", Side.BUY, 2))
            broker.credit_cash(1)
            self.assertFalse((home / "logs" / "runs.jsonl").exists(), "simulate crash before run journal")
            self.assertTrue(snapshot()["journal_coverage"]["ok"])
            ledger = home / "logs" / "fill_events.jsonl"
            events = [json.loads(line) for line in ledger.read_text().splitlines()]
            persisted = json.loads(path.read_text())
            self.assertEqual([event["transaction"] for event in events], persisted["transactions"])
            exported = ledger.read_bytes()
            snapshot()
            self.assertEqual(ledger.read_bytes(), exported, "repeat observation must not duplicate fills")

            # A bounded checkpoint evicted revision 1 before an observer exported it.
            ledger.unlink()
            persisted["journal_base"] = persisted["transactions"].pop(0)["after"]
            path.write_text(json.dumps(persisted))
            result = snapshot()
            self.assertTrue(result["reconcile"]["ok"])
            self.assertFalse(result["journal_coverage"]["ok"])
            self.assertEqual(result["journal_coverage"]["last_revision"], 2)
            events = [json.loads(line) for line in ledger.read_text().splitlines()]
            self.assertEqual([event["transaction"]["revision"] for event in events], [2])
            self.assertFalse(snapshot()["journal_coverage"]["ok"], "gaps must remain visible, never inferred")
            events[0]["transaction"]["cash_delta"] += 1
            ledger.write_text(json.dumps(events[0]) + "\n")
            result = snapshot()
            self.assertFalse(result["reconcile"]["ok"])
            self.assertIn("conflict", result["journal_coverage"]["reason"])


def main():
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(ObservationTests))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
