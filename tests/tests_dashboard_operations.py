"""Run: python tests/tests_dashboard_operations.py (offline, no operational writes)."""
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dashboard import operations


def main():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        now = datetime(2026, 9, 9, 12, tzinfo=timezone.utc)
        def read():
            with patch.object(operations, "git_commit", side_effect=["b" * 40, "c" * 40]):
                return operations.snapshot(root, root, [("test", root)], now.isoformat(), "a" * 40, now)
        empty = read()
        assert empty["deployment"]["status"] == "unknown"
        assert empty["dashboard"]["restart_required"] is True
        assert empty["dashboard"]["update_available"] is True
        assert all(s["status"] == "missing" for s in empty["sources"])
        (root / "logs").mkdir()
        (root / "state").mkdir()
        marker = root / "logs" / "autopull.last"
        marker.write_text("2026-09-09 11:59:00 as SECRET_USER fetch=FAIL head=abcdef0", encoding="utf-8")
        os.utime(marker, (now.timestamp(), now.timestamp()))
        (root / "logs" / "autopull.log").write_text("2026-09-09 11:59:00  fetch FAILED secret=PRIVATE_TOKEN", encoding="utf-8")
        (root / "logs" / "runs.jsonl").write_text(json.dumps({"broker": "paper", "ts": "2026-09-09T11:58:00+00:00", "status": "crash", "reason": "PRIVATE_TOKEN"}) + '\n{broken\n', encoding="utf-8")
        (root / "state" / "paper_health.json").write_text('{broken', encoding="utf-8")
        failed = read()
        assert failed["deployment"]["status"] == "error"
        assert failed["deployment"]["last_check_timezone"] == "host_local_unknown"
        assert any(e["code"] == "crash" for e in failed["events"])
        assert any(s["status"] == "partial" for s in failed["sources"])
        assert any(s["source"] == "health" and s["status"] == "invalid" for s in failed["sources"])
        assert "PRIVATE_TOKEN" not in json.dumps(failed) and "SECRET_USER" not in json.dumps(failed)
        os.utime(marker, (now.timestamp() - 3600, now.timestamp() - 3600))
        assert read()["deployment"]["status"] == "stale"
        marker.write_text("corrupt", encoding="utf-8")
        assert read()["deployment"]["status"] == "unknown"
        marker.write_text("2026-09-09 12:00:00 as user fetch=ok head=abcdef0", encoding="utf-8")
        os.utime(marker, (now.timestamp(), now.timestamp()))
        assert read()["deployment"]["status"] == "ok"  # older failure is historical
        (root / "logs" / "valuations.jsonl").write_text(json.dumps({"broker":"paper", "ts":"2026-09-09T13:00:00+09:00", "quality":{"valid":True}}), encoding="utf-8")
        result = read()
        (root / "logs" / "runs.jsonl").write_text(json.dumps({"broker":"paper", "ts":"2026-09-09T12:00:00Z", "status":"stale"}), encoding="utf-8")
        assert any(e["code"] == "stale" and e["status"] == "attention" for e in read()["events"])
        known = [e for e in result["events"] if e["timezone"] == "offset"]
        assert known[0]["code"] == "crash"  # 11:58Z follows 13:00+09:00
        assert any(e["code"] == "reconcile_unknown" for e in known)
    print("dashboard operations checks passed")
    return 0


def check_http():
    """Optional integration: python tests/tests_dashboard_operations.py --http (FastAPI/httpx)."""
    from fastapi.testclient import TestClient
    from dashboard import server
    with tempfile.TemporaryDirectory() as folder, patch.object(server, "DASH_SITE_PASS", "test-only"), \
            patch.object(server, "ROOT", folder), patch.object(server.build_data, "_persona_homes", return_value=[]):
        with TestClient(server.app) as client:
            assert client.get("/api/operations").status_code == 401
            response = client.get("/api/operations", cookies={"dashpass": "test-only"})
            assert response.status_code == 200
            result = response.json()
            assert result["dashboard"]["status"] == "responding"
            assert result["dashboard"]["startup_commit"] == server._STARTUP_COMMIT
            assert result["dashboard"]["disk_commit"] is None
            assert result["deployment"]["status"] == "unknown"
    print("PASS operations HTTP: auth gate and actual response")


if __name__ == "__main__":
    if "--http" in sys.argv:
        check_http()
    else:
        sys.exit(main())
