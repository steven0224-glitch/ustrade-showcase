"""python tests/tests_valuation_diagnostic.py"""
import json
import sys
import tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dashboard.operations import valuation_diagnostic


def main():
    with tempfile.TemporaryDirectory() as temp:
        home = Path(temp)
        assert valuation_diagnostic(home, "test")["source_status"] == "missing"
        (home / "logs").mkdir()
        path = home / "logs" / "valuations.jsonl"
        row = {"broker": "paper", "ts": "2026-09-09T06:00:00Z", "session": "2026-09-08",
               "epoch_start": "2026-09-09T05:00:00Z", "quality": {"valid": False, "reason": "ValueError:before_experiment_epoch"},
               "account": {"equity": None, "cash": 12345}, "reconcile": {"ok": True}}
        path.write_text(json.dumps(row) + '\n{broken\n', encoding="utf-8")
        result = valuation_diagnostic(home, "test")
        assert result["quality"] == row["quality"] and not result["equity_present"]
        assert "cash" not in result and result["source_status"] == "partial"
        row["quality"]["reason"] = "API_KEY=private token:secret Authorization: Bearer private https://provider.test/private"
        path.write_text(json.dumps(row), encoding="utf-8")
        result = valuation_diagnostic(home, "test")
        assert "private" not in result["quality"]["reason"] and "token:secret" not in result["quality"]["reason"]
        assert result["reason_redacted"] and not result["reason_truncated"]
        row["quality"]["reason"] = "x" * 2100
        path.write_text(json.dumps(row), encoding="utf-8")
        assert valuation_diagnostic(home, "test")["reason_truncated"]
    print("PASS valuation diagnostic: exact stored reason, missing/corrupt records, credentials redacted")
    return 0


if __name__ == "__main__":
    sys.exit(main())
