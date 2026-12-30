"""장중 깨우기 — 하루 N회(기본 10:30·15:30 ET), Opus 가 보유·후보의 당일 흐름을 보고 EXIT·TRIM·BUY 결정.

진입점 `run_opus_intraday.py --slot 10:30`. 슬롯 시각(ET)까지 대기 후 정규장이면 1회 호출, 아니면 skip.
권한(2026-10-29 사용자 결정): 보유 축소·청산 + 당일 일1런 결정분 추가 + **pool 30 안 신규 진입**. pool 밖 종목·공매도·
레버리지 없음. 종목 수 ≤ top_n, 단일 ≤ MAX_WEIGHT. 모든 주문은 IntradayGuard(회전캡·일중손실·단일비중·min-hold)
→ GuardedBroker(킬스위치) 를 통과한다. 체결은 `logs/intraday.jsonl` 저널(대시보드 피드·일일 리밸런스 보류 규칙 공통).

멱등: 세션·슬롯당 결정 파일 `decisions/<세션>-intraday-<HHMM>.json` 이 있으면 재실행 안 함. 단 모델 호출 실패로 남은
'failed' 표식 아카이브는 MAX_RETRIES 까지 재시도한다(2026-11-16; 월 예산 소진·파싱 실패는 정상 종결로 취급).
비용 장부·월 캡은 일1런과 공유(`state/opus_usage.jsonl`). 실패·거절·파싱 실패 → 주문 0(보유 유지), 사유 기록.
"""
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from llm import client as C
from llm import packet as P
from logsetup import get_logger

_log = get_logger("llm.intraday")
ET = ZoneInfo("America/New_York")
MIN_ORDER_USD = 25.0
MAX_RETRIES = 2            # 모델 호출 실패 시 같은 세션·슬롯 재호출 상한(첫 시도 제외)
CASH_USE = 0.95            # 매수 가용 = 현금 × 이 비율(수수료·슬리피지 헤드룸)

SYSTEM = """당신은 미국 대형주 롱온리 페이퍼 포트폴리오의 매니저다. 지금은 장중이며, 아래 패킷은 당일 장중 상태다. 아침 일1런 결정(daily_decision)을 기준으로, 당일 흐름·뉴스·지수를 보고 조정이 필요한지만 판단한다.

패킷 구성: positions(현재 보유: 수량·평단·현재가·미실현손익·비중), daily_decision(아침 결정 종목·비중·테제·시장관), candidates(pool 종목의 당일 시가·고저·현재가·VWAP·전일종가 대비·시가 대비·장중 위치, 최근 뉴스), indices(S&P500·VIX 당일), limits(남은 거래 횟수·현금·종목수·단일비중 캡).

가능한 action: HOLD(아무것도 안 함) · TRIM(보유 일부 매도, fraction=매도 비율 0~1) · EXIT(보유 전량 매도) · BUY(target_weight=목표 비중; 기존 보유면 그 비중까지 추가, 미보유면 신규 진입).

규칙:
- 기본은 HOLD 다. 아침 결정은 하루 단위 판단이며, 장중 노이즈로 뒤집지 않는다. 조정 근거는 (a) 테제를 깨는 당일 뉴스·급락, (b) 명백한 당일 추세 전환(VWAP·시가 대비·지수 동반), (c) 아침 결정분의 미체결 보충, (d) pool 안에서 당일 강하게 확인된 신규 기회 — 이 네 가지뿐.
- candidates 밖 종목 금지. 숫자·뉴스를 지어내지 않는다. 패킷에 없는 정보는 모른다.
- 종목 수는 max_names 이하, 단일 종목 max_weight 이하, 매수는 현금 안에서. 남은 거래 횟수(trades_left)를 넘기지 않는다. 레버리지·공매도 없음.
- 실적 발표 당일·익일 종목은 신규 진입하지 않는다.
- daily_decision.regime 이 "OFF" 면 시장 레짐 게이트가 전량 현금을 지시한 날이다. 빈 weights 는 미체결이 아니며 BUY 는 집행되지 않는다. 보유 축소·청산만 판단한다.
- 15:30 슬롯이면 마감까지 30분뿐이다 — 꼭 필요한 조정만.
- thesis 는 한국어 한두 문장, 패킷 수치를 인용. market_view 는 당일 지수·VIX 로 본 시장 한두 문장. confidence 0~1.
- 조정이 없으면 actions 를 비운다.

출력은 지정된 JSON 스키마만."""

SCHEMA = {
    "type": "object",
    "properties": {
        "market_view": {"type": "string"},
        "actions": {"type": "array", "items": {
            "type": "object",
            "properties": {"symbol": {"type": "string"},
                           "action": {"type": "string", "enum": ["HOLD", "TRIM", "EXIT", "BUY"]},
                           "fraction": {"type": "number"}, "target_weight": {"type": "number"},
                           "thesis": {"type": "string"}},
            "required": ["symbol", "action", "fraction", "target_weight", "thesis"], "additionalProperties": False}},
        "confidence": {"type": "number"},
    },
    "required": ["market_view", "actions", "confidence"],
    "additionalProperties": False,
}


def slot_dt(day, slot: str) -> datetime:
    h, m = (int(x) for x in slot.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=ET)


def wait_for_slot(slot, now_fn, sleep_fn=time.sleep, max_wait=3 * 3600, poll=30):
    """슬롯 시각(ET)까지 대기. 트리거를 UTC 고정으로 걸어도 DST 가 바뀌면 여기서 맞춘다. max_wait 초과 → False."""
    start = time.time()
    while True:
        now = now_fn().astimezone(ET)
        if now >= slot_dt(now.date(), slot):
            return True
        if time.time() - start > max_wait:
            return False
        sleep_fn(poll)


def _now_iso():
    return datetime.now().isoformat(timespec="seconds")   # run_intraday._now_iso 와 동일(대시보드 정렬 호환)


def _sig(action, **kw):
    base = dict(action=action, amount=None, qty=None, reason="", protective=False, pyramid=False)
    base.update(kw)
    return SimpleNamespace(**base)


def build_packet(session, slot, acct, positions, daily, bars, news_fn, elapsed_frac, top_n, trades_left):
    pool = list((daily or {}).get("selection", {}).get("pool") or [])
    cands_prev = {c["symbol"]: c for c in ((daily or {}).get("selection", {}).get("packet") or {}).get("candidates", [])}
    picks = {p["symbol"]: p for p in ((daily or {}).get("selection", {}).get("decision") or {}).get("picks", [])
             if isinstance(p, dict)}
    held = {p.symbol: p for p in positions if p.qty > 1e-9}
    equity = float(acct.equity) if acct else 0.0
    syms = list(dict.fromkeys(pool + sorted(held)))
    rows, pos_rows, gaps = [], [], []
    for s in syms:
        b = bars.get(s)
        prev_close = (cands_prev.get(s) or {}).get("close")
        st = P.intraday_stats(b, prev_close, elapsed_frac=elapsed_frac) if b is not None else None
        if st is None:
            gaps.append(f"bars:{s}")
        row = {"symbol": s, "prev_close": prev_close, "in_pool": s in pool,
               "daily_pick_weight": P.num((daily or {}).get("weights", {}).get(s)),
               "daily_thesis": (picks.get(s) or {}).get("thesis"), "today": st}
        if s in held or s in picks:
            try:
                row["news"] = news_fn(s, days=1, n=3)
            except Exception as e:
                gaps.append(f"news:{s}:{e}")
        rows.append(row)
        if s in held:
            p = held[s]
            last = (st or {}).get("last")
            pos_rows.append({"symbol": s, "qty": P.num(p.qty), "avg_price": P.num(p.avg_price, 2), "last": last,
                             "unrealized_pct": P.num(last / p.avg_price - 1.0) if last and p.avg_price else None,
                             "weight": P.num(p.qty * last / equity) if last and equity else None})
    regime = ((daily or {}).get("risk") or {}).get("regime")
    idx = {}
    for s, name in (("^GSPC", "sp500"), ("^VIX", "vix")):
        if bars.get(s) is not None:
            d = bars[s]
            idx[name] = {"open": P.num(float(d["Open"].iloc[0]), 2), "last": P.num(float(d["Close"].iloc[-1]), 2),
                         "chg_from_open": P.num(float(d["Close"].iloc[-1]) / float(d["Open"].iloc[0]) - 1.0)}
    return {"session": session, "slot": slot, "elapsed_frac": P.num(elapsed_frac),
            "account": {"equity": P.num(equity, 2), "cash": P.num(acct.cash, 2) if acct else None},
            "positions": pos_rows,
            "daily_decision": {"market_view": ((daily or {}).get("selection", {}).get("decision") or {}).get("market_view"),
                               "weights": {k: P.num(v) for k, v in ((daily or {}).get("weights") or {}).items()},
                               "status": (daily or {}).get("status"), "regime": regime} if daily else None,
            "candidates": rows, "indices": idx,
            "limits": {"max_names": int(top_n), "max_weight": P.MAX_WEIGHT, "trades_left": int(trades_left),
                       "new_entries_allowed": bool(pool) and regime != "OFF", "min_order_usd": MIN_ORDER_USD},
            "data_gaps": gaps[:50]}


def plan_actions(decision, packet, positions, top_n):
    """모델 actions → 집행 계획(검증 통과분)과 탈락 목록. 매도 먼저, 매수 나중."""
    held = {p.symbol: p for p in positions if p.qty > 1e-9}
    regime_off = (packet.get("daily_decision") or {}).get("regime") == "OFF"
    allowed = {c["symbol"] for c in packet["candidates"]}
    last = {c["symbol"]: (c.get("today") or {}).get("last") for c in packet["candidates"]}
    sells, buys, dropped, seen = [], [], [], set()
    for a in decision.get("actions") or []:
        if not isinstance(a, dict):
            continue
        sym, act = str(a.get("symbol", "")).upper().strip(), str(a.get("action", "")).upper()
        why = (a.get("thesis") or "")[:120]
        if act == "HOLD" or sym in seen:
            continue
        seen.add(sym)
        if sym not in allowed:
            dropped.append({"symbol": sym, "action": act, "why": "candidates 밖"})
        elif act in ("TRIM", "EXIT"):
            if sym not in held:
                dropped.append({"symbol": sym, "action": act, "why": "미보유"})
                continue
            frac = 1.0 if act == "EXIT" else P.num(a.get("fraction"))
            if frac is None or frac <= 0 or frac > 1:
                dropped.append({"symbol": sym, "action": act, "why": f"fraction 범위 밖 {a.get('fraction')}"})
                continue
            sells.append({"symbol": sym, "action": "SELL_ALL" if frac >= 0.999 else "SELL", "fraction": frac, "why": why})
        elif act == "BUY":
            if regime_off:   # 일1런과 같은 판정 사용 — 여기서 사면 다음 날 아침 일1런이 전량 되판다(2026-12-28)
                dropped.append({"symbol": sym, "action": act, "why": "레짐 OFF — 매수 차단(일1런 전량 현금)"})
                continue
            tw = P.num(a.get("target_weight"))
            if tw is None or tw <= 0:
                dropped.append({"symbol": sym, "action": act, "why": f"target_weight 비양수 {a.get('target_weight')}"})
                continue
            if not last.get(sym):
                dropped.append({"symbol": sym, "action": act, "why": "당일 시세 없음"})
                continue
            buys.append({"symbol": sym, "action": "BUY", "target_weight": min(tw, P.MAX_WEIGHT), "why": why})
        else:
            dropped.append({"symbol": sym, "action": act, "why": "미지의 action"})
    # 종목 수 캡 — 매도로 빠지는 종목을 뺀 뒤 신규 진입분이 top_n 을 넘으면 뒤쪽(목표비중 작은 순)부터 탈락
    exiting = {s["symbol"] for s in sells if s["action"] == "SELL_ALL"}
    names = set(held) - exiting
    kept = []
    for b in sorted(buys, key=lambda b: -b["target_weight"]):
        if b["symbol"] in names or len(names) < top_n:
            names.add(b["symbol"])
            kept.append(b)
        else:
            dropped.append({**b, "why": f"종목 수 캡 {top_n}"})
    return sells + kept, dropped


def execute(plan, *, gbroker, broker, guard, persona, log_dir, slot, quote_fn, acct_fn):
    """계획 집행 — 주문마다 guard.allow → GuardedBroker.place_order. 실패는 그 주문만 skip(전파 금지)."""
    from broker.base import OrderRequest, Side, OrderType, OrderStatus
    from broker.base import floor_qty
    done, dropped = [], []
    for a in plan:
        sym = a["symbol"]
        pos = broker.get_position(sym)
        acct = acct_fn()
        try:
            last_px = float(quote_fn(sym)["last"])
        except Exception:
            last_px = pos.avg_price if pos else None
        if a["action"] in ("SELL", "SELL_ALL"):
            if pos is None or pos.qty <= 1e-9:
                dropped.append({**a, "why": "미보유"})
                continue
            qty = pos.qty if a["action"] == "SELL_ALL" else max(floor_qty(pos.qty * a["fraction"]), 0.0)
            if last_px and 0 < (pos.qty - qty) * last_px < MIN_ORDER_USD:   # 잔량 dust → 전량
                qty, a["action"] = pos.qty, "SELL_ALL"
            if qty <= 1e-9 or (last_px and qty * last_px < MIN_ORDER_USD and a["action"] == "SELL"):
                dropped.append({**a, "why": "트림 명목 < 최소"})
                continue
            sig = _sig(a["action"], qty=qty, reason=a["why"])
            req = OrderRequest(sym, Side.SELL, qty=qty, order_type=OrderType.MARKET, reason=a["why"])
        else:
            equity = float(acct.equity)
            held_val = pos.qty * last_px if (pos and last_px) else 0.0
            budget = max(0.0, float(acct.cash) * CASH_USE)        # acct 는 체결마다 재조회 — 이미 쓴 현금 반영됨
            cap_room = guard.max_pos_w * equity * 0.995 - held_val   # 가드 단일캡(체결후 비중) 바로 아래로 — 수수료 분 여유
            amt = min(a["target_weight"] * equity - held_val, budget, cap_room)
            amt = float(int(amt * 100) / 100.0)
            if amt < MIN_ORDER_USD:
                dropped.append({**a, "why": f"매수 금액 {amt:.2f} < 최소 {MIN_ORDER_USD} (목표 도달·현금 부족)"})
                continue
            sig = _sig("BUY", amount=amt, reason=a["why"])
            req = OrderRequest(sym, Side.BUY, qty=0.0, order_type=OrderType.MARKET, amount=amt, reason=a["why"])
        if not guard.allow(persona, sym, sig, pos, acct, last_px):
            dropped.append({**a, "why": "IntradayGuard 거부(회전캡·일중손실·단일비중·min-hold)"})
            continue
        try:
            order = gbroker.place_order(req)
        except Exception as e:
            dropped.append({**a, "why": f"주문 실패 {type(e).__name__}: {e}"})
            continue
        if order.status not in (OrderStatus.FILLED, OrderStatus.PARTIAL) or order.filled_qty <= 0:
            dropped.append({**a, "why": f"미체결 {order.status}"})
            continue   # PARTIAL(참여율 1% 유동성 캡)은 체결분만 기록 — 일1런 'partial' 과 같은 뜻
        npos = broker.get_position(sym)
        flat = npos is None or npos.qty <= 1e-9
        guard.note_fill(sym, sig, flattened=flat and sig.action in ("SELL", "SELL_ALL"),
                        notional=order.filled_qty * order.avg_fill_price)
        rec = {"ts": _now_iso(), "persona": persona, "action": sig.action, "symbol": sym,
               "qty": round(order.filled_qty, 6), "price": round(order.avg_fill_price, 4),
               "fee": getattr(order, "fee", None), "order_id": order.order_id, "reason": a["why"], "slot": slot,
               "status": str(order.status.value if hasattr(order.status, "value") else order.status)}
        if log_dir:
            from paths import append_jsonl_rotating
            append_jsonl_rotating(Path(log_dir) / "intraday.jsonl", rec)
        done.append(rec)
    return done, dropped


def run(persona="opus", slot="10:30", *, home=None, now_fn=None, market=None, client_call=None,
        bars_fn=None, news_fn=None, wait=True, dry_run=False, sleep_fn=time.sleep):
    from broker.paper import PaperBroker
    from broker.guardrail import RunLock, LockBusy, KillSwitch, GuardedBroker
    from intraday_guard import IntradayGuard
    from experiment import runtime_home, atomic_json
    from paper_workflow import legacy_home, config_for
    from paper_market import RawMarket
    from calendar_util import is_regular_open, minutes_since_open
    import personas as _personas
    now_fn = now_fn or (lambda: datetime.now(timezone.utc))
    market = market or RawMarket(now_fn=now_fn)
    bars_fn = bars_fn or P.fetch_intraday_bars
    news_fn = news_fn or P.fetch_news
    meta = _personas.get(persona)
    cfg, _ = config_for(persona)
    home = runtime_home(home or legacy_home(persona), persona)
    manifest_path = home / "state" / "experiment.json"
    if not manifest_path.exists():
        return {"status": "skip", "reason": "실험 manifest 없음 — 일1런(paper_service) 먼저"}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if wait and not wait_for_slot(slot, now_fn, sleep_fn):
        return {"status": "skip", "reason": f"슬롯 {slot} ET 대기 초과"}
    now = now_fn()
    if not dry_run and not is_regular_open(now):
        return {"status": "skip", "reason": "정규장 아님"}
    session = str(now.astimezone(ET).date())
    tag = slot.replace(":", "")
    archive = home / "decisions" / f"{session}-intraday-{tag}.json"
    failed_attempts = 0
    if archive.exists():
        try:
            prev = json.loads(archive.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            prev = {}
        failed_attempts = int(prev.get("failed_attempts") or 0) if prev.get("failed") else 0
        if not failed_attempts or failed_attempts > MAX_RETRIES:   # 정상 결정은 불변, 실패는 상한까지만 재시도
            return {"status": "already_ran", "reason": f"{session} {slot} 결정 존재"}
    ledger = C.ledger_path(home / "state")
    result = {"status": "ok", "persona": persona, "session": session, "slot": slot}
    for attempt in range(10):   # 일1런이 책을 쓰는 중이면 1분씩 기다림(최대 10분)
        try:
            with RunLock(home / "state" / "run.lock", steal_dead_after=120):
                book = home / "state" / f"paper_book_{persona}.json"
                broker = PaperBroker(cash=float(meta.get("cash", 100000)), state_file=book, price_fn=market.quote,
                                     commission=manifest["commission"], free_below=manifest["free_below"],
                                     max_quote_age_seconds=180, participation_rate=.01)
                broker.reload()
                ks = KillSwitch(today=session, namespace=f"paper_{persona}", state_dir=home / "state")
                halted, why = ks.is_halted()
                guard = IntradayGuard(meta, state_file=str(home / "state" / f"intraday_guard_{persona}.json"), today=session)
                positions = broker.get_positions()
                acct = broker.get_account()
                pending_path = home / "state" / "pending_decision.json"
                daily = json.loads(pending_path.read_text(encoding="utf-8")) if pending_path.exists() else None
                if daily and daily.get("execution_session") != session:
                    daily = None   # 오늘 집행용 결정이 아니면 pool 없음 → 신규 진입 불가, 보유 조정만
                sel = (daily or {}).get("selection") or {}
                if sel.get("packet_file") and not sel.get("packet"):   # 일1런이 원문을 별도 파일로 뗐다 — 전일 종가 조회용 복원
                    try:
                        sel["packet"] = json.loads((home / sel["packet_file"]).read_text(encoding="utf-8")).get("packet")
                    except (OSError, ValueError) as e:
                        _log.warning("일1런 패킷 파일 읽기 실패: %s", e)
                msince = minutes_since_open(now) if not dry_run else 200
                elapsed = (msince or 1) / 390.0
                syms = list(dict.fromkeys(list((daily or {}).get("selection", {}).get("pool") or [])
                                          + [p.symbol for p in positions if p.qty > 1e-9] + ["^GSPC", "^VIX"]))
                try:
                    bars = bars_fn(syms)
                except Exception as e:
                    bars = {}
                    _log.warning("장중 봉 조회 실패: %s", e)
                packet = build_packet(session, slot, acct, positions, daily, bars, news_fn, elapsed, cfg.top_n,
                                      max(0, guard.max_trades - guard.trades))
                if halted:
                    packet["kill_switch"] = f"정지 중: {why} — 매도만 가능"
                blocks = [{"type": "text", "text": "장중 패킷(JSON). 조정이 필요하면 actions 로, 없으면 빈 배열.\n"
                                                    + json.dumps(packet, ensure_ascii=False, sort_keys=True)}]
                decision, info = C.decide(SYSTEM, blocks, SCHEMA, ledger=ledger, now=now, client_call=client_call,
                                          as_of=session, kind=f"intraday-{tag}")
                done, dropped, plan = [], [], []
                if decision is not None:
                    plan, dropped = plan_actions(decision, packet, positions, cfg.top_n)
                    if dry_run:
                        info["dry_run"] = True
                    elif plan:
                        done, drop2 = execute(plan, gbroker=GuardedBroker(broker, ks), broker=broker, guard=guard,
                                              persona=persona, log_dir=home / "logs", slot=slot,
                                              quote_fn=market.quote, acct_fn=broker.get_account)
                        dropped += drop2
                else:
                    result["status"] = "skip"
                failed = decision is None and str(info.get("reason") or "").startswith(C.CALL_FAILED)
                result.update(reason=info.get("reason"), executed=done, dropped=dropped, plan=plan,
                              cost_usd=info.get("cost_usd"), month_spend_usd=info.get("month_spend_usd"))
                atomic_json(archive, {"session": session, "slot": slot, "created_at": now.isoformat(),
                                      "experiment_id": manifest.get("experiment_id"), "packet": packet,
                                      "info": info, "plan": plan, "executed": done, "dropped": dropped,
                                      **({"failed": True, "failed_attempts": failed_attempts + 1} if failed else {})})
            break
        except LockBusy:
            if attempt == 9:
                return {"status": "locked", "reason": "책 락 10분 대기 초과(일1런 진행 중)"}
            sleep_fn(60)
    return result


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="opus 장중 깨우기 1회")
    ap.add_argument("--persona", default="opus")
    ap.add_argument("--slot", default="10:30", help="ET HH:MM — 이 시각까지 대기 후 1회 판단")
    ap.add_argument("--no-wait", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="패킷·모델 호출만, 주문 0 (장외 검증용)")
    a = ap.parse_args(argv)
    res = run(a.persona, a.slot, wait=not a.no_wait, dry_run=a.dry_run)
    print(json.dumps(res, ensure_ascii=False, default=str))
    return 0 if res.get("status") in ("ok", "skip", "already_ran", "locked") else 1


if __name__ == "__main__":
    sys.exit(main())
