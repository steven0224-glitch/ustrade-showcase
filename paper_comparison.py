"""Read-only paper experiment metrics. No network, trading, or inferred fills."""
import json
import math
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def iter_jsonl(log_dir, name):
    """Read numbered rotations oldest first; malformed lines never become observations."""
    path = Path(log_dir) / name
    backups = sorted((p for p in path.parent.glob(name + ".*") if p.suffix[1:].isdigit()),
                     key=lambda p: int(p.suffix[1:]), reverse=True)
    for file in backups + [path]:
        if not file.exists():
            continue
        with file.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    record = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if isinstance(record, dict):
                    yield record


def load_jsonl(log_dir, name):
    return list(iter_jsonl(log_dir, name))


def load_execution(log_dir, experiment_id):
    """Compact execution evidence; valuations cannot stand in for completed decisions."""
    daily, intraday, degraded, decisions = set(), set(), set(), {}
    last_daily = None
    for row in iter_jsonl(log_dir, "runs.jsonl"):
        if row.get("experiment_id") != experiment_id:
            continue
        session = row.get("session")
        if not session:
            continue
        if row.get("intraday"):
            intraday.add(session)
            continue
        last_daily = row
        if row.get("status") in ("ok", "hold", "skip", "already_ran"):
            daily.add(session)
        sel = row.get("selection") or {}
        if (row.get("daily_superseded") or sel.get("screen_degraded") or sel.get("final_missing") or sel.get("sector_missing")
                or sel.get("val_degraded", 0)):
            degraded.add(session)
        if row.get("signal_session") and row.get("decision_weights") is not None:
            decisions[row["signal_session"]] = row["decision_weights"]
    return {"daily_sessions": sorted(daily), "intraday_sessions": sorted(intraday),
            "degraded_sessions": sorted(degraded), "decisions": decisions,
            "latest_status": (last_daily or {}).get("status"),
            "latest_error": (last_daily or {}).get("status") in ("error", "crash", "expired")}


def load_marks(log_dir, experiment_id=None):
    """Last observation per session, within one experiment. Invalid final marks leave gaps.

    Once independent observations exist, run snapshots cannot fill their missing days.
    Legacy run equity remains descriptive, never eligible for paired experiment comparison.
    """
    log_dir = Path(log_dir)
    independent = (log_dir / "valuations.jsonl").exists() or any(log_dir.glob("valuations.jsonl.*"))
    source = "valuations.jsonl" if independent else "runs.jsonl"
    chosen = experiment_id
    if chosen is None:
        chosen = "legacy"
        for r in iter_jsonl(log_dir, source):
            if r.get("broker") == "paper":
                chosen = r.get("experiment_id") or "legacy"
    records = (r for r in iter_jsonl(log_dir, source) if r.get("broker") == "paper")
    marks, invalid = {}, set()
    for record in records:
        if (record.get("experiment_id") or "legacy") != chosen:
            continue
        try:
            session = date.fromisoformat(record.get("session") or "").isoformat()
        except (ValueError, TypeError):
            continue
        account = record.get("account") or {}
        equity = account.get("equity") if isinstance(account, dict) else None
        # Operational records without an account aren't a new valuation.
        if not independent and equity is None:
            continue
        quality, reconcile = record.get("quality") or {}, record.get("reconcile") or {}
        valid = finite(equity) and equity >= 0
        if independent:
            valid = valid and quality.get("valid") is True and reconcile.get("ok") is True
        elif quality.get("valid") is False or reconcile.get("ok") is False:
            valid = False
        if not valid:
            marks.pop(session, None)
            invalid.add(session)
            continue
        item = dict(record)
        exposure = item.get("exposure")
        if not finite(exposure):
            cash = account.get("cash")
            exposure = (equity - cash) / equity if finite(cash) and equity > 0 else None
        item["exposure"] = exposure
        marks[session] = item
        invalid.discard(session)
    return dict(sorted(marks.items())), {"source": source, "experiment_id": chosen,
                                         "invalid_sessions": sorted(invalid),
                                         "independent": independent}


def load_fills(log_dir, experiment_id=None, include_actions=False):
    """Canonical persisted fill export. None means legacy run-order fallback is needed."""
    path = Path(log_dir) / "fill_events.jsonl"
    if not path.exists() and not any(path.parent.glob(path.name + ".*")):
        return None
    records = load_jsonl(log_dir, path.name)
    chosen = experiment_id or next((r.get("experiment_id") or "legacy" for r in reversed(records)), "legacy")
    seen, trades = set(), []
    for row in records:
        if row.get("broker") != "paper" or (row.get("experiment_id") or "legacy") != chosen:
            continue
        tx = row.get("transaction") or {}
        revision = tx.get("revision")
        if not isinstance(revision, int) or revision in seen:
            continue
        seen.add(revision)
        if tx.get("kind") != "fill" and not (include_actions and tx.get("kind") == "corporate_action"):
            continue
        try:
            timestamp = datetime.fromisoformat(tx["ts"].replace("Z", "+00:00"))
            timestamp = timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=timezone.utc)
        except (ValueError, TypeError, KeyError):
            continue
        trades.append({"ts": tx["ts"], "session": timestamp.astimezone(ZoneInfo("America/New_York")).date().isoformat(),
                       "side": tx.get("side") if tx["kind"] == "fill" else "SPLIT",
                       "tk": tx.get("symbol"), "qty": tx.get("qty"), "fill": tx.get("price"),
                       "split_ratio": tx.get("split_ratio", 1), "fee": tx.get("fee"),
                       "experiment_id": chosen, "broker": "paper"})
    return sorted(trades, key=lambda t: t["ts"], reverse=True)


def drawdown(values, seed=None):
    values = ([seed] if finite(seed) and seed > 0 else []) + list(values or [])
    peak, worst = None, 0.0
    for value in values:
        if not finite(value) or value < 0:
            continue
        peak = value if peak is None else max(peak, value)
        if peak > 0:
            worst = min(worst, value / peak - 1.0)
    return worst * 100


def comparison_settings(manifest, group):
    """Compare the full effective manifest, removing only identity and the registered treatment."""
    required = {"config", "source_hash", "seed", "universe", "watchlist", "intraday", "intraday_cfg",
                "execution_model", "commission", "free_below", "participation_rate", "quote_max_age_seconds"}
    if (not required.issubset(manifest) or not isinstance(manifest["config"], dict)
            or not manifest["config"] or not manifest["source_hash"]
            or not finite(manifest["seed"]) or manifest["seed"] <= 0):
        return None
    settings = {k: v for k, v in manifest.items()
                if k not in ("experiment_id", "persona", "config_hash", "created_at")}
    settings["config"] = dict(manifest["config"])
    if group == "rdcf_daily_v3":
        settings["config"].pop("strategy", None)
    elif group == "buffett_selection_v3":
        for key in ("strategy", "max_pe", "min_margin"):
            settings["config"].pop(key, None)
    elif group.endswith("_universe_v3"):
        for key in ("universe", "watchlist"):
            settings.pop(key, None)
        settings["config"].pop("universe", None)
    return json.dumps(settings, sort_keys=True, allow_nan=False)


def comparison_readiness(personas, comparison):
    """Explain existing eligibility without changing the comparison or its thresholds."""
    rows = {r["name"]: r for r in comparison.get("rows", [])}
    result = []
    for p in personas:
        row = rows.get(p["name"], {})
        manifest = p.get("experiment") or {}
        group = manifest.get("comparison_group")
        missing = row.get("missing_sessions", [])
        marks = [m for session, m in (p.get("_marks") or {}).items()
                 if (comparison.get("first") or "") <= session <= (comparison.get("last") or "")]
        checks = [
            {"label": "공통 기간 평가 2회 이상", "ok": row.get("n_sessions", 0) >= 2,
             "detail": f'{row.get("n_sessions", 0)}회' if row else comparison.get("reason", "평가 이력 없음")},
            {"label": "거래일 결측 없음", "ok": not missing if row else None,
             "detail": ", ".join(missing) if missing else "결측 없음" if row else "공통 기간 미확정"},
            {"label": "독립 자산 평가", "ok": bool(p.get("valuation_quality", {}).get("independent")),
             "detail": "실행 시점 잔고만으로는 비교하지 않습니다."},
            {"label": "거래 기록 대사", "ok": all(m.get("journal_coverage", {}).get("ok") is True for m in marks) if marks else None,
             "detail": "공통 기간 평가액과 거래 기록 연결 확인"},
            {"label": "실험 메타데이터", "ok": bool(group and manifest.get("code_revision")
                and manifest.get("config_hash") and manifest.get("execution_model")
                and p.get("experiment_id") == manifest.get("experiment_id")),
             "detail": "실험 ID·비교 그룹·코드·설정·집행 모델"},
            {"label": "짝 구성·집행 조건 일치", "ok": bool(row.get("eligible")),
             "detail": row.get("reason") or comparison.get("reason", "비교 자료 없음")},
            {"label": "실행 완료·선정 데이터", "ok": row.get("execution_ok"),
             "detail": "실행 결번: " + (", ".join(row.get("missing_execution_sessions", [])) or "없음")
                       + " · 데이터 결측: " + (", ".join(row.get("degraded_sessions", [])) or "없음")},
        ]
        result.append({"name": p["name"], "eligible": bool(row.get("eligible")), "checks": checks,
                       "fees_complete": (p.get("stats") or {}).get("fees_complete"),
                       "reason": row.get("reason") or comparison.get("reason", "비교 자료 없음")})
    return result


def compare(personas):
    """Common-window descriptive statistics, with strict paired-group eligibility.

    Missing sessions prevent eligibility instead of compressing multi-session returns.
    Turnover = gross executed notional / mean NAV over the common window (not annualized).
    """
    from calendar_util import _schedule
    result = {"first": None, "last": None, "rows": [], "groups": []}
    participants = [p for p in personas if p.get("_marks")]
    if len(participants) < 2:
        result["reason"] = "공통 평가 이력이 있는 페르소나가 2개 미만"
        return result
    first = max(min(p["_marks"]) for p in participants)
    last = min(max(p["_marks"]) for p in participants)
    if first >= last:
        result["reason"] = "공통 기간에 평가액이 2개 이상 필요"
        return result
    result.update(first=first, last=last)
    expected = {s.date().isoformat() for s in _schedule(first, last).index}
    for p in participants:
        marks = {s: r for s, r in p["_marks"].items() if first <= s <= last and s in expected}
        manifest = p.get("experiment") or {}
        missing = sorted(expected - marks.keys())
        execution = p.get("execution_quality") or {}
        required = expected - {first}  # Initial cash mark is a baseline, not an execution day.
        observed = execution.get("daily_sessions" if manifest.get("daily_run", not manifest.get("intraday"))
                                 else "intraday_sessions", [])
        missing_execution = sorted(required - set(observed))
        degraded = sorted(expected & set(execution.get("degraded_sessions", [])))
        execution_ok = bool(execution) and not missing_execution and not degraded and not execution.get("latest_error")
        values = [r["account"]["equity"] for r in marks.values()]
        exposures = [r["exposure"] for r in marks.values() if finite(r.get("exposure"))]
        trades = [t for t in p.get("_all_trades", []) if first < str(t.get("session") or "") <= last]
        notional = sum(abs(t["qty"] * t["fill"]) for t in trades
                       if finite(t.get("qty")) and finite(t.get("fill")))
        eligible = (not missing and len(values) >= 2 and values[0] > 0 and bool(manifest.get("comparison_group"))
                    and bool(manifest.get("code_revision")) and bool(manifest.get("config_hash"))
                    and bool(manifest.get("execution_model")) and p.get("valuation_quality", {}).get("independent")
                    and all(r.get("journal_coverage", {}).get("ok") is True for r in marks.values())
                    and p.get("experiment_id") == manifest.get("experiment_id") and execution_ok)
        result["rows"].append({"name": p["name"], "experiment_id": p.get("experiment_id", "legacy"),
                               "return_pct": (marks[last]["account"]["equity"] / marks[first]["account"]["equity"] - 1) * 100
                               if first in marks and last in marks and marks[first]["account"]["equity"] > 0 else None,
                               "mdd": drawdown(values), "n_sessions": len(values), "missing_sessions": missing,
                               "turnover": notional / (sum(values) / len(values)) if values and sum(values) > 0 else None,
                               "average_exposure": sum(exposures) / len(exposures) if len(exposures) == len(values) and values else None,
                               "comparison_group": manifest.get("comparison_group"), "eligible": bool(eligible),
                               "missing_execution_sessions": missing_execution, "degraded_sessions": degraded,
                               "execution_ok": execution_ok,
                               "reason": "공통 기간·실험 조건 확인" if eligible else
                               "실행 결번·최근 오류·선정 데이터 결측" if not execution_ok else "결번 또는 비교용 실험 메타데이터 미충족"})
    by_name = {p["name"]: p for p in participants}
    groups = sorted({r["comparison_group"] for r in result["rows"] if r["comparison_group"]})
    for group in groups:
        rows = [r for r in result["rows"] if r["comparison_group"] == group]
        configs = {comparison_settings(by_name[r["name"]]["experiment"], group) for r in rows}
        eligible = len(rows) >= 2 and all(r["eligible"] for r in rows) and len(configs) == 1 and None not in configs
        decision_maps = [(by_name[r["name"]].get("execution_quality") or {}).get("decisions", {}) for r in rows]
        common_decisions = set.intersection(*(set(d) for d in decision_maps)) if decision_maps else set()
        changed = sum(any(d[s] != decision_maps[0][s] for d in decision_maps[1:]) for s in common_decisions)
        result["groups"].append({"name": group, "personas": [r["name"] for r in rows], "eligible": eligible,
                                 "common_decisions": len(common_decisions), "different_targets": changed,
                                 "treatment_observed": bool(changed),
                                 "reason": "동일 집행·코드 버전" if eligible else "짝 미완성·결번·집행/코드 버전 불일치"})
        for row in rows:
            row["eligible"] = eligible
            if not eligible and row["execution_ok"]:
                row["reason"] = "짝 미완성·결번·집행/코드 버전 불일치"
    return result
