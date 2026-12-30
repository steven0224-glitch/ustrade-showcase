"""One bounded fleet tick: prepare once, execute later, observe independently, notify changes.

Schedule every five minutes on the existing always-on host. No real-order dispatch:
the only Toss import is the order-less TossQuoteClient, used as a valuation spot
fallback (paper_market.toss_spot). --no-notify is intended for local validation.
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def tick(now=None, notify_enabled=True):
    from broker.guardrail import RunLock, LockBusy
    from calendar_util import last_completed_session, is_regular_open, ET
    from experiment import runtime_home
    from live_engine import RunConfig, _STRATEGIES
    from paper_workflow import legacy_home, run, config_for
    from paper_market import RawMarket, toss_spot
    from paper_observation import update_health
    from paths import BASE
    import personas
    now = now or datetime.now(timezone.utc)
    completed = last_completed_session(now)
    if completed is None:
        raise ValueError("No completed session")
    market = RawMarket(spot_fn=toss_spot())
    homes, results = {}, {}
    try:
        with RunLock(BASE / "state" / "paper_service.lock"):
            # Initialize every cash account before any slow signal download. No orders:
            # a new home has no pending decision and execute_only skips signal selection.
            for name in [None] + list(personas.PERSONAS):
                home = runtime_home(legacy_home(name), name)
                try:
                    if not (home / "state" / "experiment.json").exists():
                        cfg, _ = config_for(name)
                        if name is None:
                            cfg = RunConfig(strategy="canslim", universe="sp100", top_n=5, pool=12)
                        run(cfg=cfg, persona=name, home=home, execute_only=True, market=market)
                except Exception as exc:
                    results[name or "paper"] = {"status": "error", "reason": str(exc)}
            for name in [None] + list(personas.PERSONAS):
                home = runtime_home(legacy_home(name), name)
                meta = personas.PERSONAS.get(name, {})
                key = name or "paper"
                daily = name is None or meta.get("strategy") in _STRATEGIES
                try:
                    cfg, _ = config_for(name)
                    if name is None:
                        cfg = RunConfig(strategy="canslim", universe="sp100", top_n=5, pool=12)
                    seed = None
                    manifest_path = home / "state" / "experiment.json"
                    if manifest_path.exists() and name is None:
                        saved_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                        cfg = RunConfig(**saved_manifest["config"])
                        seed = saved_manifest["seed"]
                    pending_path = home / "state" / "pending_decision.json"
                    pending = json.loads(pending_path.read_text(encoding="utf-8")) if pending_path.exists() else {}
                    daily = name is None or meta.get("strategy") in _STRATEGIES
                    prepare = daily and pending.get("signal_session") != str(completed)
                    # Intraday-only books also get corporate actions and independent marks.
                    results[key] = run(cfg=cfg, persona=name, home=home, execute_only=not prepare, market=market, paper_cash=seed)
                except Exception as exc:
                    results[key] = {"status": "error", "reason": str(exc)}
                    from paper_workflow import append_run
                    append_run(home, {"ts": datetime.now(timezone.utc).isoformat(), "broker": "paper",
                                      "persona": name, "session": str(completed), **results[key]})
                market_open = is_regular_open(now)
                homes[key] = {"home": home, "expected_session": str(completed),
                              "require_run": daily, "max_age_seconds": 4 * 86400,
                              "require_intraday": bool(meta.get("intraday")),
                              "intraday_session": str(now.astimezone(ET).date()) if market_open else str(completed),
                              "intraday_max_age_seconds": 300 if market_open else None}
            notify_fn = None
            if notify_enabled:
                from notify import notify
                notify_fn = lambda message: notify(message, "warn")
            health = update_health(homes, BASE / "state" / "paper_health.json", now=datetime.now(timezone.utc),
                                   notify_fn=notify_fn, max_age_seconds=4 * 86400)
            return {"results": results, "health": health}
    except LockBusy:
        return {"status": "locked"}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--no-notify", action="store_true")
    args = ap.parse_args()
    result = tick(notify_enabled=not args.no_notify)
    print(json.dumps(result, ensure_ascii=False, default=str))
    failures = {"error", "crash", "expired", "halted", "tripped"}
    return int(any(r.get("status") in failures for r in result.get("results", {}).values()))


if __name__ == "__main__":
    sys.exit(main())
