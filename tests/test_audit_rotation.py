"""2026-11-16 감사: 장중 엔진의 runs.jsonl 회전이 append_run 의 .1 이력을 덮어쓰지 않는다."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_intraday import _append_jsonl


class RunsRotation(unittest.TestCase):
    def _fill(self, path, n=5_000_001):
        path.write_text("x" * n)

    def test_runs_jsonl_rotation_keeps_older_backup(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "runs.jsonl"
            self._fill(p)
            (Path(td) / "runs.jsonl.1").write_text("old")
            _append_jsonl(str(p), {"a": 1})
            self.assertEqual((Path(td) / "runs.jsonl.2").read_text(), "old")

    def test_other_journal_still_single_backup(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "intraday.jsonl"
            self._fill(p)
            (Path(td) / "intraday.jsonl.1").write_text("old")
            _append_jsonl(str(p), {"a": 1})
            self.assertFalse((Path(td) / "intraday.jsonl.2").exists())


if __name__ == "__main__":
    unittest.main()
