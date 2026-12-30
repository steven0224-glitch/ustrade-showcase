"""Offline initial cash boundary checks; no orders, quotes or runtime data."""
import copy
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from paper_observation import observe, read_initial_balance


class InitialBalanceTests(unittest.TestCase):
    def test_initial_cash_and_later_session_preserve_history(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            state = home / "state"
            state.mkdir()
            book = {"schema_version": 2, "journal_base": None, "revision": 0,
                    "cash": 1000, "positions": [], "transactions": []}
            book_path = state / "paper_book_test.json"
            book_path.write_text(json.dumps(book), encoding="utf-8")
            before = book_path.read_bytes()
            logs = home / "logs"
            logs.mkdir()
            history = logs / "valuations.jsonl"
            old = '{"session":"2026-09-08","quality":{"valid":false}}\n'
            history.write_text(old, encoding="utf-8")
            events = logs / "fill_events.jsonl"
            events.write_text("", encoding="utf-8")
            manifest = {"experiment_id": "new:test", "seed": 1000,
                        "created_at": "2026-09-09T10:00:00+00:00"}
            now = datetime(2026, 9, 9, 11, tzinfo=timezone.utc)
            def observe_at(session="2026-09-08", manifest=manifest, now=now):
                return observe(home, "test", session, lambda _: self.fail("no quotes for cash"),
                               manifest=manifest, now=now)
            initial = observe_at()
            self.assertEqual(initial["kind"], "initial_balance")
            self.assertEqual(initial["status"], "awaiting_first_session")
            self.assertFalse(initial["quality"]["valid"])
            self.assertIsNone(initial["session"])
            self.assertIsNone(initial["account"]["equity"])
            self.assertEqual(initial["account"]["cash"], 1000)
            self.assertEqual(history.read_text(encoding="utf-8"), old)
            self.assertEqual(events.read_bytes(), b"")
            self.assertEqual(book_path.read_bytes(), before)
            # Reader uses the actual current clock; freeze it independently of observe.
            with patch("paper_observation.datetime") as clock:
                clock.now.return_value = now
                clock.fromisoformat.side_effect = datetime.fromisoformat
                self.assertEqual(read_initial_balance(home, "test", manifest), initial)
                self.assertIsNone(read_initial_balance(home, "test", dict(manifest, experiment_id="other")))
                saved_path = state / "initial_balance.json"
                saved = saved_path.read_bytes()
                for field, value in (("kind", "valuation"), ("ts", "2026-09-10T11:00:00+00:00"),
                                     ("ts", None), ("epoch_start", "2026-09-08T10:00:00+00:00")):
                    bad = dict(initial, **{field: value})
                    saved_path.write_text(json.dumps(bad), encoding="utf-8")
                    self.assertIsNone(read_initial_balance(home, "test", manifest), field)
                saved_path.write_bytes(saved)
                for mutation in ({"revision": 1}, {"cash": 999},
                                 {"positions": [{"symbol": "AAA", "qty": 1, "avg_price": 1}]},
                                 {"transactions": [{"kind": "credit"}]}):
                    book_path.write_text(json.dumps(dict(book, **mutation)), encoding="utf-8")
                    self.assertIsNone(read_initial_balance(home, "test", manifest), mutation)
                book_path.write_bytes(before)
            regular = observe_at("2026-09-09", now=datetime(2026, 9, 9, 21, tzinfo=timezone.utc))
            self.assertTrue(regular["quality"]["valid"])
            self.assertEqual(regular["account"]["equity"], 1000)
            self.assertEqual(book_path.read_bytes(), before)
            self.assertTrue(history.read_text(encoding="utf-8").startswith(old))
            self.assertEqual(len(history.read_text(encoding="utf-8").splitlines()), 2)

    def test_ineligible_books_and_future_epoch_still_rejected(self):
        pristine = {"schema_version": 2, "journal_base": None, "revision": 0,
                    "cash": 1000, "positions": [], "transactions": []}
        for mutation, epoch in (({}, "2026-09-10T10:00:00+00:00"),
                                ({"revision": 1}, "2026-09-09T10:00:00+00:00"),
                                ({"positions": [{"symbol": "AAA", "qty": 1, "avg_price": 1}]},
                                 "2026-09-09T10:00:00+00:00"),
                                ({"cash": 999}, "2026-09-09T10:00:00+00:00")):
            with self.subTest(mutation=mutation, epoch=epoch), tempfile.TemporaryDirectory() as temp:
                home = Path(temp)
                (home / "state").mkdir()
                book_path = home / "state" / "paper_book.json"
                book_path.write_text(json.dumps(dict(copy.deepcopy(pristine), **mutation)), encoding="utf-8")
                before = book_path.read_bytes()
                result = observe(home, None, "2026-09-08", lambda _: None,
                                 manifest={"experiment_id": "new", "seed": 1000, "epoch_start": epoch},
                                 now="2026-09-09T11:00:00+00:00")
                self.assertEqual(result["quality"]["reason"], "ValueError:before_experiment_epoch")
                self.assertFalse(result["quality"]["valid"])
                self.assertFalse((home / "state" / "initial_balance.json").exists())
                self.assertEqual(book_path.read_bytes(), before)


def main():
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__]))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
