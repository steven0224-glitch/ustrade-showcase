"""Run: python tests/tests_comparison_readiness.py"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from paper_comparison import comparison_readiness


def main():
    personas = [{"name": "old", "experiment_id": "legacy"}, {"name": "new", "stats": {"fees_complete": False}}]
    comparison = {"reason": "공통 기간 없음", "rows": []}
    result = comparison_readiness(personas, comparison)
    assert len(result) == 2 and all(not r["eligible"] for r in result)
    assert result[0]["checks"][1]["ok"] is None
    assert result[0]["fees_complete"] is None and result[1]["fees_complete"] is False
    comparison["rows"] = [{"name": "new", "n_sessions": 3, "missing_sessions": ["2026-09-02"],
                           "eligible": False, "reason": "집행 조건 불일치"}]
    row = comparison_readiness(personas, comparison)[1]
    assert row["checks"][0]["ok"] and not row["checks"][1]["ok"]
    assert "2026-09-02" in row["checks"][1]["detail"]
    assert row["reason"] == "집행 조건 불일치" and not row["eligible"]
    assert "readiness" not in comparison  # helper leaves authoritative result intact
    print("PASS comparison readiness: missing history, gaps, metadata, fee uncertainty")
    return 0


if __name__ == "__main__":
    sys.exit(main())
