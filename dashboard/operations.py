"""Bounded read-only operational evidence. Raw logs and credentials never leave here."""
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path


def git_commit(root, ref):
    try:
        value = subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", ref], capture_output=True,
                               text=True, timeout=3, check=True).stdout.strip()
        return value if re.fullmatch(r"[0-9a-f]{40,64}", value) else None
    except (OSError, subprocess.SubprocessError):
        return None


def _tail(path, size=65536):
    try:
        with path.open("rb") as stream:
            stream.seek(0, 2)
            start = max(0, stream.tell() - size)
            stream.seek(start)
            raw = stream.read(size)
        if start:
            raw = raw.partition(b"\n")[2]
        return raw.decode("utf-8-sig", "replace").splitlines(), "ok"
    except FileNotFoundError:
        return [], "missing"
    except OSError:
        return [], "unreadable"


def _event(ts, source, status, code, message, persona=None):
    if not isinstance(ts, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?", ts):
        return None
    try:
        stamp = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return {"timestamp": ts, "timezone": "offset" if stamp.tzinfo else "host_local_unknown",
            "source": source, "status": status, "code": code, "message": message, "persona": persona}


def valuation_diagnostic(home, persona):
    """Latest persisted valuation fields; no account balances or arbitrary file access."""
    lines, state = _tail(Path(home) / "logs" / "valuations.jsonl", 262144)
    result = {"persona": persona, "source_status": state, "quality": None}
    for line in reversed(lines):
        try:
            row = json.loads(line)
            if not isinstance(row, dict) or row.get("broker") != "paper":
                continue
            quality = row.get("quality") or {}
            original = str(quality.get("reason") or "")
            reason = original[:2000]
            # Exception strings may contain provider credentials; expose diagnostic text only.
            reason = re.sub(r"(?i)\b(Bearer|Basic)\s+[^\s,;]+", r"\1 [redacted]", reason)
            reason = re.sub(r"(?i)(api[_-]?key|token|password|secret|authorization)([\s:=]+)([^\s,;&]+)", r"\1\2[redacted]", reason)
            reason = re.sub(r"https?://\S+", "[provider URL redacted]", reason)
            result.update({k: row.get(k) for k in ("ts", "session", "epoch_start", "experiment_id")})
            result["quality"] = {"valid": quality.get("valid"), "reason": reason}
            result["reason_redacted"] = reason != original[:2000]
            result["reason_truncated"] = len(original) > 2000
            result["reconcile_ok"] = (row.get("reconcile") or {}).get("ok")
            result["equity_present"] = (row.get("account") or {}).get("equity") is not None
            return result
        except (ValueError, TypeError, AttributeError):
            result["source_status"] = "partial"
    try:
        from paper_observation import read_initial_balance
        manifest = json.loads((Path(home) / "state" / "experiment.json").read_text(encoding="utf-8"))
        initial = read_initial_balance(home, None if persona == "paper" else persona, manifest)
        if initial:
            result.update({k: initial.get(k) for k in ("ts", "session", "epoch_start", "experiment_id", "quality")})
            result["source_status"] = "initial_balance"
    except (OSError, ValueError, TypeError):
        pass
    return result


_DEPLOY = (
    ("paper service registered", "ok", "paper_service_registered", "전체 페르소나 모의매매 서비스 등록 완료"),
    ("fetch FAILED", "error", "fetch_failed", "원격 변경 확인 실패"),
    ("pull FAILED", "error", "pull_failed", "코드 업데이트 실패"),
    ("bot running - defer", "deferred", "bot_busy", "실행 중인 작업 때문에 배포 연기"),
    ("커밋 서명 검증 실패", "error", "signature_failed", "커밋 서명 검증 실패"),
    ("SIGNED-COMMITS 강제", "error", "signers_missing", "배포 서명자 설정 누락"),
    ("무결성 검증 OFF", "attention", "signature_disabled", "배포 서명 검증 꺼짐"),
    ("commit-integrity ok", "ok", "signature_ok", "커밋 서명 검증 통과"),
    ("pulled ", "updating", "pulled", "새 코드 다운로드 기록"),
    ("배포 테스트 실패", "error", "tests_failed", "배포 테스트 실패 · 롤백 기록 확인 필요"),
    ("배포 테스트 통과", "updating", "tests_passed", "배포 테스트 통과"),
    ("dashboard restarted", "ok", "restart_reported", "배포 작업이 대시보드 재시작을 기록함"),
    ("dashboard restart error", "error", "restart_failed", "대시보드 재시작 실패"),
    ("exception:", "error", "deploy_error", "배포 작업 오류"),
)


def snapshot(root, base, homes, started_at, startup_commit, now=None):
    """Not scheduler enumeration; presence of a log never implies a task is running."""
    root, base = Path(root), Path(base)
    now = now or datetime.now(timezone.utc)
    disk, origin = git_commit(root, "HEAD"), git_commit(root, "refs/remotes/origin/main")
    events, sources, valuations = [], [], []
    lines, state = _tail(root / "logs" / "autopull.last", 4096)
    check = re.fullmatch(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) as .+ fetch=(ok|FAIL) head=([0-9a-f]{7,64}|\?)", lines[-1]) if lines else None
    stamp = _event(check[1], "deployment", "ok", "check", "") if check else None
    age = None
    if stamp:
        try:
            age = round(now.timestamp() - (root / "logs" / "autopull.last").stat().st_mtime)
        except OSError:
            pass
    sources.append({"source": "autopull_check", "status": state if stamp or state != "ok" else "invalid"})
    deployment = {"status": "unknown", "last_check_at": stamp["timestamp"] if stamp else None,
                  "last_check_timezone": stamp["timezone"] if stamp else None,
                  "last_check_age_seconds": age, "age_basis": "file_modified_time",
                  "stale": None if age is None else age > 1800 or age < -60,
                  "fetch_status": ("ok" if check[2] == "ok" else "error") if stamp else "unknown",
                  "last_event_at": None, "last_event_timezone": None, "last_event_status": None}
    lines, state = _tail(root / "logs" / "autopull.log")
    for line in lines[-300:]:
        for token, status, code, message in _DEPLOY:
            if token in line[19:]:
                event = _event(line[:19], "deployment", status, code, message)
                if event:
                    events.append(event)
                break
    sources.append({"source": "deployment", "status": state if events or state != "ok" else "invalid"})
    if events:
        last = events[-1]
        deployment.update(last_event_at=last["timestamp"], last_event_timezone=last["timezone"], last_event_status=last["status"])
    restart = next((e for e in reversed(events) if e["code"] == "restart_reported"), None)
    deployment["last_restart_reported_at"] = restart["timestamp"] if restart else None
    deployment["last_restart_reported_timezone"] = restart["timezone"] if restart else None
    if stamp:
        deployment["status"] = "stale" if deployment["stale"] else deployment["fetch_status"]
        if not deployment["stale"] and events and events[-1]["timestamp"] >= stamp["timestamp"] and events[-1]["status"] in ("error", "deferred", "updating", "attention"):
            deployment["status"] = events[-1]["status"]

    # ponytail: fixed tails support small fleets; index a journal if longer history is needed.
    for name, home in list(homes)[:40]:
        name = name if isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name) else "unknown"
        valuations.append(valuation_diagnostic(home, name))
        for source, filename in (("run", "runs.jsonl"), ("valuation", "valuations.jsonl")):
            lines, state = _tail(Path(home) / "logs" / filename)
            invalid = 0
            for line in lines[-50:]:
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict):
                        raise ValueError()
                    if row.get("broker") != "paper":
                        continue
                    if source == "run":
                        status = row.get("status")
                        if row.get("halted") or row.get("ks_halted"):
                            status = "halted"
                        messages = {"queued": "다음 거래 가능 시점 대기", "stale": "가격 데이터 지연으로 거래 보류", "hold": "보유 유지 · 재선정 보류", "locked": "다른 실행이 진행 중이어서 진입 보류", "already_ran": "이미 처리된 거래일 · 중복 실행 방지", "skip": "거래 보류 기록", "ok": "실행 완료", "intraday": "장중 실행 관측", "idle": "실행 대기 기록", "halted": "매매 정지", "tripped": "위험 한도 정지", "crash": "실행 오류", "error": "실행 실패", "partial": "일부 실행 실패", "expired": "실행 유효기간 만료"}
                        message = messages.get(status, "알 수 없는 실행 상태")
                        level = "ok" if status in ("ok", "intraday", "idle", "hold", "already_ran") else "attention" if status in messages else "unknown"
                        code = status if status in messages else "unknown"
                    else:
                        valid = row.get("quality", {}).get("valid") is True
                        reconciled = row.get("reconcile", {}).get("ok")
                        level, code, message = (("attention", "reconcile_failed", "장부 대사 불일치") if reconciled is False else
                                                ("unknown", "reconcile_unknown", "장부 대사 기록 미확인") if reconciled is not True else
                                                ("ok", "valuation_ok", "평가·장부 대사 정상 관측") if valid else
                                                ("attention", "valuation_invalid", "평가 데이터 확인 필요"))
                    event = _event(row.get("ts"), source, level, code, message, name)
                    if event:
                        events.append(event)
                    else:
                        invalid += 1
                except (ValueError, TypeError, AttributeError):
                    invalid += 1
            sources.append({"source": source, "persona": name, "status": "partial" if invalid else state})

    lines, state = _tail(base / "state" / "paper_health.json", 262144)
    try:
        health = json.loads("\n".join(lines))
        for row in health["personas"][:40]:
            name = row.get("name")
            if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name):
                continue
            status = row.get("status") if row.get("status") in ("ok", "attention") else "unknown"
            event = _event(health["as_of"], "health", status, "health_snapshot", "최근 감시 스냅샷 · 상태 전환 시각 아님", name)
            if event:
                events.append(event)
    except (ValueError, KeyError, TypeError, AttributeError):
        state = "invalid" if state == "ok" else state
    sources.append({"source": "health", "status": state})
    # Unknown-zone legacy timestamps cannot be absolutely ordered against UTC records.
    known = sorted((e for e in events if e["timezone"] == "offset"),
                   key=lambda e: datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp(), reverse=True)
    unknown = sorted((e for e in events if e["timezone"] != "offset"), key=lambda e: e["timestamp"], reverse=True)
    events = known[:40] + unknown[:10]
    return {"as_of": now.isoformat(), "dashboard": {"status": "responding", "started_at": started_at,
            "startup_commit": startup_commit, "disk_commit": disk, "origin_commit": origin,
            "restart_required": startup_commit != disk if startup_commit and disk else None,
            "update_available": disk != origin if disk and origin else None,
            "origin_note": "마지막 fetch 시점의 로컬 origin/main · GitHub 실시간 조회 아님"},
            "deployment": deployment, "events": events[:50], "sources": sources, "valuations": valuations,
            "timeline_note": "시간대 확인 기록 40건 · 시간대 미기록 10건 별도 정렬 · 최근 기록만 표시"}
