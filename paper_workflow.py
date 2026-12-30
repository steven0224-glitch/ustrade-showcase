"""Paper v3: immutable decisions first, execution on a later observable minute.

Called by run_live and the polling service. Legacy books/logs stay at the parent
home; v3 starts with a fresh seed in an explicit experiment directory.
"""
import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from experiment import atomic_json, ensure_manifest, record_identity, runtime_home
from paper_market import RawMarket, utc


def config_for(persona=None, cfg=None):
    from live_engine import RunConfig
    import personas
    meta = personas.get(persona) if persona else {}
    if cfg is None:
        cfg = RunConfig(strategy=meta.get("strategy", "canslim"), universe=meta.get("universe", "sp100"))
        for k, v in meta.get("overrides", {}).items():
            setattr(cfg, k, v)
    if cfg.strategy in ("canslim", "canslim_rdcf") and cfg.pool < 12:
        cfg.pool = 12
    return cfg, meta


def legacy_home(persona=None):
    if persona:
        from run_intraday import persona_home
        return Path(persona_home(persona))
    from paths import BASE
    return BASE


def append_run(home, record):
    from paths import append_jsonl_rotating
    append_jsonl_rotating(Path(home) / "logs" / "runs.jsonl", record, backups=24)


def next_session(session):
    from calendar_util import _schedule
    d = date.fromisoformat(str(session))
    s = _schedule(d + timedelta(days=1), d + timedelta(days=14))
    if s.empty:
        raise ValueError("No next trading session")
    return str(s.index[0].date())


def intraday_owns_session(home, session):
    """Once an intraday fill occurs, daily retries cannot undo it that session."""
    from paper_comparison import iter_jsonl
    from calendar_util import ET
    for path in (Path(home) / "state").glob("intraday_guard_*.json"):
        state = json.loads(path.read_text(encoding="utf-8"))
        if state.get("halted") and state.get("halt_kind") in ("total_drawdown", "state_error", "bad_equity"):
            return True
        if state.get("date") == session and (state.get("trades") or state.get("prot_exits") or state.get("halted")):
            return True
    if list((Path(home) / "state").glob("intraday_guard_*.halt")):
        return True
    for row in iter_jsonl(Path(home) / "logs", "intraday.jsonl"):
        if row.get("action") not in ("BUY", "SELL", "SELL_ALL") or not row.get("qty"):
            continue
        stamp = datetime.fromisoformat(row["ts"].replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        if str(stamp.astimezone(ET).date()) == session:
            return True
    return False


def book_weights(broker, prices):
    """현재 책의 실제 보유 비중(패널 마지막 종가 기준) — opus 가 '직전 결정' 이 아니라 장중 조정까지 반영된
    실보유를 보게. 패널에 없는 보유종목은 평단으로 평가. 책이 비면 {}."""
    try:
        positions = [p for p in broker.get_positions() if p.qty > 1e-9]
        cash = float(broker.get_account().cash)
    except Exception:
        return {}
    vals = {}
    for p in positions:
        s = prices[p.symbol].dropna() if p.symbol in prices else None
        px = float(s.iloc[-1]) if s is not None and len(s) else float(p.avg_price or 0)
        vals[p.symbol] = p.qty * px
    equity = cash + sum(vals.values())
    return {s: v / equity for s, v in vals.items() if equity > 0}


def apply_actions(home, broker, market, session, manifest):
    """Apply actions before any session trade; cursor is advanced only after durable actions."""
    path = Path(home) / "state" / "corporate_actions.json"
    current = date.fromisoformat(str(session))
    if path.exists():
        start = date.fromisoformat(json.loads(path.read_text(encoding="utf-8"))["through"])
    else:
        from calendar_util import ET
        start = utc(manifest["created_at"]).astimezone(ET).date()
    if start >= current:
        return
    # Fetch ALL required symbols before writing any action: partial feed failure cannot advance cursor.
    events = []
    for position in broker.get_positions():
        events.extend(market.actions(position.symbol, start, current))
    for event in events:
        broker.apply_corporate_action(**event)
    atomic_json(path, {"through": str(current)})


def run(cfg=None, persona=None, paper_cash=None, home=None, execute_only=False,
        force=False, reset_halt=False, now_fn=None, market=None, prices_fn=None):
    from broker.paper import PaperBroker
    from broker.guardrail import RunLock, LockBusy
    import live_engine
    import universe
    import data
    import pandas as pd
    from calendar_util import last_completed_session, is_regular_open, minutes_since_open, ET
    now_fn = now_fn or (lambda: datetime.now(timezone.utc))
    market = market or RawMarket(now_fn=now_fn)
    home = runtime_home(home or legacy_home(persona), persona)
    cfg, meta = config_for(persona, cfg)
    seed = float(paper_cash if paper_cash is not None else meta.get("cash", os.environ.get("PAPER_CASH", 100000)))
    symbols = universe.get_universe(cfg.universe)
    manifest = None
    result = {"status": "idle", "reason": "No pending decision"}
    clock = now_fn()
    if force:
        return {"status": "error", "reason": "Paper v3 decisions are immutable; --force is disabled. Start a new experiment to rerun."}
    completed = last_completed_session(clock)
    if completed is None:
        return {"status": "error", "reason": "No completed NYSE session"}
    journal_session = str(completed)
    try:
        with RunLock(home / "state" / "run.lock"):
            manifest = ensure_manifest(home, persona, cfg, symbols, seed, meta, now_fn())
            if reset_halt:
                from broker.guardrail import KillSwitch
                KillSwitch(today=str(completed), namespace=f"paper_{persona}" if persona else "paper",
                           state_dir=home / "state").reset()
            book_path = home / "state" / (f"paper_book_{persona}.json" if persona else "paper_book.json")
            broker = PaperBroker(cash=seed, state_file=book_path, price_fn=market.quote,
                                 commission=manifest["commission"], free_below=manifest["free_below"],
                                 max_quote_age_seconds=180, participation_rate=.01)
            broker.reload()  # a corrupt legacy/partial constructor load can never start a fresh book
            if not book_path.exists():
                broker._save()
            pending_path = home / "state" / "pending_decision.json"
            pending = json.loads(pending_path.read_text(encoding="utf-8")) if pending_path.exists() else None
            if not execute_only and (not pending or pending["signal_session"] != str(completed)):
                archive = home / "decisions" / (str(completed) + ".json")
                if archive.exists():
                    pending = json.loads(archive.read_text(encoding="utf-8"))
                else:
                    load = prices_fn or data.load_panel
                    prices = load(symbols, "2022-01-01", str(completed + timedelta(days=1)))
                    from calendar_util import session_gap
                    if prices.empty or session_gap(prices.index[-1], completed) > cfg.max_staleness_sessions:
                        raise ValueError("Signal panel stale/empty")
                    fresh = [s for s in prices if not prices[s].dropna().empty
                             and session_gap(prices[s].dropna().index[-1], completed) <= cfg.max_staleness_sessions]
                    prices = prices[fresh]
                    if prices.empty:
                        raise ValueError("All signal symbols stale")
                    weights, selection, risk = live_engine.select_targets(
                        prices, cfg, context={"prev_weights": book_weights(broker, prices), "state_dir": home / "state"})
                    previous_reselect = pending.get("last_reselect") if pending else None
                    due = not previous_reselect or not cfg.reselect_days or (completed - date.fromisoformat(previous_reselect)).days >= cfg.reselect_days
                    pending = {"signal_session": str(completed), "execution_session": next_session(completed),
                               "created_at": now_fn().isoformat(), "data_asof": str(prices.index[-1].date()),
                               "experiment_id": manifest["experiment_id"], "config_hash": manifest["config_hash"],
                               "weights": weights, "selection": selection, "risk": risk, "reselect_due": due,
                               "last_reselect": previous_reselect, "status": "pending",
                               "prices": json.loads(prices.to_json(orient="split", date_format="iso"))}
                    from experiment import canonical_hash
                    pending["data_hash"] = canonical_hash(pending["prices"])
                    atomic_json(archive, pending)
                atomic_json(pending_path, pending)
            clock = now_fn()
            if pending and pending["status"] == "pending":
                result = {"status": "queued", "reason": "Signal saved; awaiting a later tradable minute",
                          "selection": pending["selection"], "signal_at": pending["created_at"]}
                # 개장 첫 1분엔 완성 분봉이 없다 — 집행을 시도해 run_error 를 남기지 말고 다음 틱까지 대기.
                if is_regular_open(clock) and (minutes_since_open(clock) or 0) >= 1:
                    session = str(clock.astimezone(ET).date())
                    journal_session = session
                    if session != pending["execution_session"]:
                        pending["status"] = "expired"
                        atomic_json(pending_path, pending)
                        result = {"status": "expired", "reason": "Missed execution session; decision not backfilled"}
                    else:
                        if pending["experiment_id"] != manifest["experiment_id"] or pending["config_hash"] != manifest["config_hash"]:
                            raise ValueError("Decision/experiment mismatch")
                        parent = home.parent.parent if home.parent.name == "experiments" else home
                        if (parent / "state" / "HALT").exists():
                            raise ValueError("Legacy home manual HALT remains active")
                        apply_actions(home, broker, market, session, manifest)
                        if meta.get("intraday") and intraday_owns_session(home, session):
                            result = {"status": "hold", "daily_superseded": True, "orders": [],
                                      "reason": "장중 체결 이후 일일 리밸런스 보류 — 다음 세션 재선정",
                                      "selection": pending["selection"]}
                        else:
                            def after_signal(symbol):
                                quote = market.quote(symbol)
                                if utc(quote["timestamp"]) <= utc(pending["created_at"]):
                                    raise ValueError(f"{symbol}: quote does not follow signal creation")
                                return quote
                            broker._price_fn = after_signal
                            # Warm every required price before allowing even the first order.
                            for symbol in set(pending["weights"]) | {p.symbol for p in broker.get_positions()}:
                                broker.get_quote(symbol)
                            saved = pending["prices"]
                            prices = pd.DataFrame(saved["data"], columns=saved["columns"], index=pd.to_datetime(saved["index"]))
                            result = live_engine._run_once_locked(prices, broker, cfg, session, reset_halt, False,
                                         f"paper_{persona}" if persona else "paper",
                                         reselect_due=pending["reselect_due"], prepared=pending, state_dir=home / "state")
                        if result["status"] in ("ok", "hold", "skip", "already_ran"):
                            pending["status"] = "completed"
                            if result["status"] in ("ok", "already_ran") and pending["reselect_due"] and pending["selection"].get("final"):
                                pending["last_reselect"] = pending["signal_session"]
                            atomic_json(pending_path, pending)
                        result["signal_at"] = pending["created_at"]
            # Even a no-decision day needs actions and a usable book for independent valuation.
            action_session = str(clock.astimezone(ET).date()) if is_regular_open(clock) else str(last_completed_session(clock))
            apply_actions(home, broker, market, action_session, manifest)
    except LockBusy as exc:
        return {"status": "locked", "reason": str(exc)}
    except Exception as exc:
        result = {"status": "error", "reason": str(exc)}
    record = {"ts": now_fn().isoformat(), "session": journal_session, "broker": "paper",
              "persona": persona, **(record_identity(manifest, str(completed)) if manifest else {}), **result}
    if 'pending' in locals() and pending:
        record.update(signal_session=pending["signal_session"], decision_weights=pending["weights"])
    append_run(home, record)
    try:
        from paper_observation import observe
        clock = now_fn()
        session = str(clock.astimezone(ET).date()) if is_regular_open(clock) else str(last_completed_session(clock))
        # 평가용 시세는 15분까지 허용(체결용 180초와 분리) — 저거래 보유종목의 무체결 분봉 공백은 결함이 아니다.
        # 장중 평가는 mark(분봉 실패 시 토스 스팟 폴백, 2026-11-19) — mark 없는 시장 객체는 기존 quote.
        mark_fn = getattr(market, "mark", market.quote)
        quote_fn = (lambda s: mark_fn(s, max_age=900)) if is_regular_open(clock) else lambda s: market.close(s, session)
        mark = observe(home, persona, session, quote_fn, manifest=manifest, now=clock,
                       max_age_seconds=900 if is_regular_open(clock) else 4 * 86400)
        # 2026-11-16 마감 후 종가 valuation 을 킬스위치 다음날 baseline 으로 — 진입창 자산 기준 허위 트립 차단
        if not is_regular_open(clock) and (mark.get("account") or {}).get("equity"):
            from broker.guardrail import KillSwitch, RunLock
            with RunLock(home / "state" / "run.lock"):
                KillSwitch(today=session, namespace=f"paper_{persona}" if persona else "paper",
                           state_dir=home / "state").mark_close(mark["account"]["equity"])
    except Exception as exc:
        result["observation_error"] = str(exc)
    return result
