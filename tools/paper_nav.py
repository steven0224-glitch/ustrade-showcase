"""paper NAV vs SPY 총수익 산출 — DoD A6 의 "주 1회 명령 1개".

독립 valuations.jsonl(없으면 runs.jsonl)의 유효 NAV와 운영 성공 횟수를 별도 집계한다:
  1. 누적 NAV 수익률 − 동기간 SPY 총수익 (초과수익 %p)
  2. MDD (paper NAV, seed 포함 기준)
  "성공" = 일1런 status ok 세션. 장중 페르소나는 별도로 "장중 완주" = 그 세션 마지막 장중 스냅샷이
  실제 마감(조기폐장 포함) 5분 이내인 세션 — 중간에 죽은 루프는 세지 않는다.

  python tools/paper_nav.py                     # 전 기간 (pre-T0 shakedown 포함)
  python tools/paper_nav.py --since 2026-07-23  # T0 이후만 (§B 집계 창)
  python tools/paper_nav.py --selftest          # 네트워크·파일 없이 산식 자가검증

규약:
  - NAV 기준선 = fresh seed $100k (--base). SPY 기준선 = 첫 집계 세션 직전 종가
    (같은 시점에 SPY 를 샀다면). SPY 총수익 = auto_adjust 종가 비율(배당 반영).
  - ⚠ Claude 세션(MSIX 컨테이너)에서 실행 금지 — 캐시/저널 경로가 오버레이로 갈라진다.
    사용자 셸 또는 스케줄 태스크에서 실행할 것 (lessons/2026-07-11-claude-msix-overlay.md).
"""
import argparse
import json
import math
import os
import statistics
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # 루트 모듈(paths·data) import


def load_paper_navs(log_dir, experiment_id=None):
    """유효 평가액만 사용하며, 실행 실패 여부와 분리한다. 실험 이력은 섞지 않는다."""
    from paper_comparison import load_marks
    marks, _ = load_marks(log_dir, experiment_id)
    navs = {date.fromisoformat(s): r["account"]["equity"] for s, r in marks.items()}
    cash = {date.fromisoformat(s): r.get("exposure") == 0 for s, r in marks.items()}
    return navs, cash


def metrics(navs, base, spy_base, spy_last):
    """(nav_ret, spy_tr, excess_pp, mdd) — navs 는 session→equity 정렬 dict."""
    eqs = [base] + [v for _, v in sorted(navs.items())]
    if not all(isinstance(v, (float, int)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0
               for v in eqs + [spy_base, spy_last]) or base <= 0 or spy_base <= 0:
        raise ValueError("NAV must be finite and nonnegative; baselines must be positive")
    nav_ret = eqs[-1] / base - 1.0
    spy_tr = spy_last / spy_base - 1.0
    peak, mdd = eqs[0], 0.0
    for e in eqs:
        peak = max(peak, e)
        mdd = min(mdd, e / peak - 1.0)
    return nav_ret, spy_tr, (nav_ret - spy_tr) * 100.0, mdd


def excess_series(navs, base, spy_base, spy_by_date):
    """§B-5 표본 — 연속 세션쌍마다 d = NAV 등락률 − SPY 등락률. 첫 쌍은 (base, spy_base) 사용
    (metrics() 기준선 규약과 동일). SPY 종가는 세션 일자 키로 spy_by_date 에서 조회 — 결측 세션은
    그 쌍을 스킵(양쪽 동시, §B 부록 1)."""
    if not navs:
        return []
    from calendar_util import _schedule
    sessions = [s.date() for s in _schedule(min(navs) - timedelta(days=14), max(navs)).index]
    previous = dict(zip(sessions[1:], sessions[:-1]))
    first = min(navs)
    d = []
    for session, equity in sorted(navs.items()):
        prev = previous.get(session)
        if prev is None:
            continue
        e0 = base if session == first else navs.get(prev)
        s0 = spy_base if session == first else spy_by_date.get(prev)
        s1 = spy_by_date.get(session)
        values = (e0, equity, s0, s1)
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0
                   for v in values) or e0 <= 0 or s0 <= 0:
            continue
        d.append((equity / e0 - 1.0) - (s1 / s0 - 1.0))
    return d


def tstat(d):
    """(t, ir_ann) — §B-5: t = mean/(stdev/√n), ir_ann = mean/stdev×√252. n<40 또는 stdev==0 이면
    None(표본 부족·무변동 — 판정 불가). stdlib statistics 만 사용(신규 의존 0)."""
    n = len(d)
    if n < 40:
        return None
    sd = statistics.stdev(d)
    if sd == 0:
        return None
    m = statistics.mean(d)
    return m / (sd / n ** 0.5), m / sd * 252 ** 0.5


def _rho1(d):
    """lag-1 자기상관 — 보고용(§B-5 HAC 미적용 사전등록, 판정선 없음). 계산 불가(n<2·무변동)면 None."""
    try:
        return statistics.correlation(d[:-1], d[1:])
    except statistics.StatisticsError:
        return None


def intraday_complete_sessions(records, experiment_id, since=None, grace_minutes=5):
    """장중 완주 세션 집합 — 세션별 마지막 status intraday 스냅샷이 그날 실제 마감 grace 분 이내.
    스냅샷 ts 는 naive 호스트 로컬(run_intraday._now_iso)이라 astimezone 이 로컬로 해석한다 —
    기록한 호스트(VM)에서 실행할 것. 일중손실 halt 도 루프가 마감까지 돌았으면 완주(정지는 리스크 기능)."""
    last = {}
    for r in records:
        session = r.get("session")
        if (r.get("broker") != "paper" or r.get("status") != "intraday" or not session
                or (r.get("experiment_id") or "legacy") != experiment_id
                or (since and session < str(since))):
            continue
        try:
            ts = datetime.fromisoformat(r["ts"]).astimezone(timezone.utc)
        except (KeyError, TypeError, ValueError):
            continue
        last[session] = max(ts, last.get(session, ts))
    if not last:
        return set()
    from calendar_util import _schedule
    closes = {i.date().isoformat(): c.to_pydatetime()
              for i, c in _schedule(min(last), max(last))["market_close"].items()}
    return {s for s, ts in last.items()
            if s in closes and ts >= closes[s] - timedelta(minutes=grace_minutes)}


def selftest():
    navs = {date(2026, 1, 5): 101_000.0, date(2026, 1, 6): 97_000.0, date(2026, 1, 7): 103_000.0}
    nav_ret, spy_tr, excess, mdd = metrics(navs, 100_000.0, 500.0, 510.0)
    assert abs(nav_ret - 0.03) < 1e-9, nav_ret
    assert abs(spy_tr - 0.02) < 1e-9, spy_tr
    assert abs(excess - 1.0) < 1e-9, excess
    assert abs(mdd - (97_000.0 / 101_000.0 - 1.0)) < 1e-9, mdd          # 101k 고점 → 97k
    assert metrics({date(2026, 1, 5): 99_000.0}, 100_000.0, 500.0, 500.0)[3] == 99_000.0 / 100_000.0 - 1.0

    # tstat — 알려진 d 시계열 손계산 대조(mean 0.01025, SE 0.00025 → t=41.0 정확히 나눠떨어짐)
    assert abs(tstat([0.01] * 39 + [0.02])[0] - 41.0) < 1e-9, tstat([0.01] * 39 + [0.02])
    assert tstat([1.0] * 50) is None                    # 상수 시계열 → stdev=0 → None
    assert tstat([0.01] * 39) is None                    # n=39<40 → None

    # 장중 완주 — 11-19 정상 마감 21:00Z, 11-27 추수감사절 다음날 조기폐장 18:00Z(13:00 ET)
    def snap(session, ts, status="intraday", eid="E"):
        return {"broker": "paper", "status": status, "session": session, "ts": ts, "experiment_id": eid}
    recs = [snap("2026-11-19", "2026-11-19T14:31:00+00:00"), snap("2026-11-19", "2026-11-19T20:58:30+00:00"),
            snap("2026-11-18", "2026-11-18T15:00:00+00:00"),                       # 10시에 죽은 루프 → 미완주
            snap("2026-11-27", "2026-11-27T17:57:00+00:00"),                       # 조기폐장 마감 직전 → 완주
            snap("2026-11-20", "2026-11-20T20:59:00+00:00", eid="OTHER"),          # 다른 실험 → 제외
            snap("2026-11-24", "2026-11-24T21:00:00+00:00", status="idle"),        # 장중 스냅샷 아님 → 제외
            snap("2026-11-25", "garbage")]                                         # 깨진 ts → 무시
    assert intraday_complete_sessions(recs, "E") == {"2026-11-19", "2026-11-27"}, intraday_complete_sessions(recs, "E")
    assert intraday_complete_sessions(recs, "E", since=date(2026, 11, 20)) == {"2026-11-27"}
    assert intraday_complete_sessions([], "E") == set()
    print("selftest OK")


def main():
    ap = argparse.ArgumentParser(description="paper NAV vs SPY total return (DoD A6)")
    ap.add_argument("--since", type=date.fromisoformat, default=None, help="T0 등 집계 시작 세션(포함)")
    ap.add_argument("--base", type=float, default=None, help="NAV 기준선 (기본: 실험 manifest 시드)")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--experiment-id", help="집계할 실험 ID (기본: 최신 실험, legacy 포함 병합 금지)")
    ap.add_argument("--home", help="조회할 paper home (기본 USTRADE_HOME)")
    ap.add_argument("--legacy", action="store_true", help="보존된 이전 home 기록 조회")
    args = ap.parse_args()
    if args.selftest:
        selftest()
        return 0

    from paths import LOG_DIR                           # 지연 import — selftest 는 환경 무접촉
    from pathlib import Path
    from experiment import runtime_home, persona_of_home
    import personas
    home = Path(args.home) if args.home else LOG_DIR.parent
    persona = persona_of_home(home.parent.parent if home.parent.name == "experiments" else home)
    is_intraday = bool(personas.PERSONAS.get(persona, {}).get("intraday"))
    active = runtime_home(home)
    if not args.legacy and active.exists():
        home = active
    LOG_DIR = home / "logs"
    if args.base is None:
        manifest_path = home / "state" / "experiment.json"
        args.base = float(json.loads(manifest_path.read_text(encoding="utf-8"))["seed"]) if manifest_path.exists() else 100000.

    import data as D

    from paper_comparison import load_marks, load_jsonl
    _, quality = load_marks(LOG_DIR, args.experiment_id)
    navs, cash = load_paper_navs(LOG_DIR, args.experiment_id)
    run_records = load_jsonl(LOG_DIR, "runs.jsonl")
    ok_sessions = {r.get("session") for r in run_records
                   if r.get("broker") == "paper" and r.get("status") == "ok"
                   and (r.get("experiment_id") or "legacy") == quality["experiment_id"]
                   and r.get("session") and (not args.since or r["session"] >= str(args.since))}
    intraday_done = (intraday_complete_sessions(run_records, quality["experiment_id"], args.since)
                     if is_intraday else None)
    if args.since:
        navs = {s: e for s, e in navs.items() if s >= args.since}
        cash = {s: c for s, c in cash.items() if s >= args.since}
    if not navs:
        print("유효 paper 평가액 없음 — 판정 불가")
        return 1

    first, last = min(navs), max(navs)
    closes = D.load("SPY", start=str(first - timedelta(days=10)), end=str(last + timedelta(days=1)))["Close"]
    before = closes[[d.date() < first for d in closes.index]]
    if not len(before):
        print("직전 SPY 기준종가 없음 — 판정 불가")
        return 1
    spy_base = float(before.iloc[-1])
    spy_last = float(closes[[d.date() <= last for d in closes.index]].iloc[-1])
    spy_by_date = {ts.date(): float(px) for ts, px in closes.items()}

    nav_ret, spy_tr, excess, mdd = metrics(navs, args.base, spy_base, spy_last)
    d_series = excess_series(navs, args.base, spy_base, spy_by_date)
    t_ir = tstat(d_series)
    t_val, ir_val = t_ir if t_ir else (None, None)
    rho1 = _rho1(d_series)
    cash_n = sum(cash.values())

    done_str = f" · 장중 완주 {len(intraday_done)}세션" if intraday_done is not None else ""
    print(f"창 {first}~{last} · 유효 평가 {len(navs)}세션 · 성공 {len(ok_sessions)}세션{done_str} · NAV {list(navs.values())[-1]:,.2f}")
    print(f"NAV 수익률 {nav_ret * 100:+.2f}% | SPY 총수익 {spy_tr * 100:+.2f}% | 초과 {excess:+.2f}%p | MDD {mdd * 100:.2f}%")
    t_str = f"{t_val:+.3f}" if t_val is not None else "n/a(n<40 또는 stdev=0)"
    ir_str = f"{ir_val:+.3f}" if ir_val is not None else "n/a"
    rho1_str = f"{rho1:+.3f}" if rho1 is not None else "n/a"
    print(f"t {t_str} | IR_ann {ir_str} | n_pairs {len(d_series)} | ρ1 {rho1_str} | cash세션 {cash_n}")
    print(json.dumps({"first": str(first), "last": str(last), "runs": len(ok_sessions),
                      "intraday_complete": len(intraday_done) if intraday_done is not None else None,
                      "valuation_sessions": len(navs), "quality": quality,
                      "nav_ret": round(nav_ret, 6), "spy_tr": round(spy_tr, 6),
                      "excess_pp": round(excess, 4), "mdd": round(mdd, 6),
                      "n_pairs": len(d_series),
                      "t": round(t_val, 4) if t_val is not None else None,
                      "ir_ann": round(ir_val, 4) if ir_val is not None else None,
                      "rho1": round(rho1, 4) if rho1 is not None else None,
                      "cash_sessions": cash_n}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
