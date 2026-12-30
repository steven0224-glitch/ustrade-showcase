"""Read-only paper valuation and fleet health; no broker or order execution.

Quotes must be unadjusted prices with an aware timestamp and source. Callers choose
the expected completed market session; observation errors remain visible records.
"""
import hashlib
import json
import math
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from broker.guardrail import RunLock
from experiment import atomic_json
from paths import atomic_replace
from paper_comparison import finite

_ET = ZoneInfo("America/New_York")


def _time(value=None):
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, (float, int)):
        value = datetime.fromtimestamp(value, timezone.utc)
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    return value.astimezone(timezone.utc)


def _number(value):
    if isinstance(value, bool):
        raise ValueError("boolean is not a number")
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("non-finite number")
    return value


def _positions(rows):
    result = {}
    for row in rows:
        symbol = row["symbol"]
        qty, avg = _number(row["qty"]), _number(row["avg_price"])
        if not isinstance(symbol, str) or not symbol or symbol in result or min(qty, avg) <= 0:
            raise ValueError("invalid or duplicate position")
        result[symbol] = (qty, avg)
    return result


def _same_positions(a, b):
    return a.keys() == b.keys() and all(
        math.isclose(x, y, rel_tol=1e-9, abs_tol=1e-6)
        for symbol in a for x, y in zip(a[symbol], b[symbol]))


def reconcile_book(book):
    """Replay the persisted bounded transaction chain, including checkpoint scope.

    A legacy book can be valued but has no independent transaction proof. Once the
    broker checkpoints it, evidence covers only revisions after that checkpoint.
    """
    try:
        if book.get("schema_version") != 2:
            return {"ok": False, "reason": "legacy_book_without_transaction_checkpoint"}
        base = book["journal_base"]
        if base is None and book.get("revision") == 0 and not book.get("transactions"):
            if _positions(book["positions"]) or _number(book["cash"]) < 0:
                raise ValueError("invalid_initial_cash_checkpoint")
            return {"ok": True, "reason": "initial_cash_checkpoint", "checkpoint_revision": 0,
                    "checked_transactions": 0}
        revision = int(base["revision"])
        cash, positions = _number(base["cash"]), _positions(base["positions"])
        for tx in book["transactions"]:
            if tx["revision"] != revision + 1:
                raise ValueError("transaction_revision_gap")
            delta = _number(tx["cash_delta"])
            kind = tx["kind"]
            if kind == "fill":
                symbol, side = tx["symbol"], tx["side"]
                qty, price, fee = (_number(tx[k]) for k in ("qty", "price", "fee"))
                if min(qty, price) <= 0 or fee < 0 or side not in ("BUY", "SELL"):
                    raise ValueError("invalid_fill")
                old_qty, old_avg = positions.get(symbol, (0.0, 0.0))
                signed = qty if side == "BUY" else -qty
                expected_delta = -signed * price - fee
                new_qty = round(old_qty + signed, 2)
                if new_qty < -1e-8:
                    raise ValueError("oversold_position")
                if new_qty <= 1e-9:
                    positions.pop(symbol, None)
                else:
                    avg = (old_qty * old_avg + qty * price) / (old_qty + qty) if side == "BUY" else old_avg
                    positions[symbol] = (new_qty, avg)
                if not math.isclose(delta, expected_delta, abs_tol=1e-6):
                    raise ValueError("fill_cash_delta_mismatch")
            elif kind == "credit":
                if delta <= 0:
                    raise ValueError("invalid_credit")
            elif kind == "corporate_action":
                symbol = tx["symbol"]
                qty, avg = positions.get(symbol, (0.0, 0.0))
                ratio, dividend = _number(tx["split_ratio"]), _number(tx["dividend_per_share"])
                if ratio <= 0 or dividend < 0:
                    raise ValueError("invalid_corporate_action")
                if qty:
                    positions[symbol] = (round(qty * ratio, 2), avg / ratio)
                if not math.isclose(delta, qty * ratio * dividend, abs_tol=1e-6):
                    raise ValueError("dividend_cash_delta_mismatch")
            else:
                raise ValueError("unknown_transaction_kind")
            cash += delta
            revision += 1
            after = tx["after"]
            if (after["revision"] != revision or
                    not math.isclose(cash, _number(after["cash"]), abs_tol=1e-6) or
                    not _same_positions(positions, _positions(after["positions"]))):
                raise ValueError("transaction_after_mismatch")
        if (revision != book["revision"] or
                not math.isclose(cash, _number(book["cash"]), abs_tol=1e-6) or
                not _same_positions(positions, _positions(book["positions"]))):
            raise ValueError("book_checkpoint_mismatch")
        return {"ok": True, "reason": "", "checkpoint_revision": base["revision"],
                "checked_transactions": len(book["transactions"])}
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        return {"ok": False, "reason": str(exc)}


def _export_journal(home, book, persona, experiment_id):
    """Copy exact atomic book transactions; callers hold run.lock.

    The book keeps only 1000 transactions. Export retains every available event,
    but a revision evicted before export remains an explicit permanent coverage gap.
    """
    path = home / "logs" / "fill_events.jsonl"
    existing, problems = {}, []
    try:
        if path.exists():
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    event = json.loads(line)
                    tx = event["transaction"]
                    revision = tx["revision"]
                    if type(revision) is not int or revision < 1:
                        raise ValueError("invalid_event_revision")
                    if event.get("experiment_id") != experiment_id or event.get("persona") != persona:
                        raise ValueError("event_experiment_mismatch")
                    if revision in existing:
                        problems.append("duplicate_revision" if existing[revision] == tx else "conflicting_revision")
                    existing[revision] = tx
        pending = []
        for tx in book["transactions"]:
            revision = tx["revision"]
            if revision in existing:
                if existing[revision] != tx:
                    problems.append("book_event_conflict")
            else:
                pending.append(tx)
                existing[revision] = tx
        base = book.get("journal_base") or {"revision": 0}
        if base["revision"] in existing and existing[base["revision"]]["after"] != base:
            problems.append("checkpoint_event_conflict")
        if any("conflict" in problem for problem in problems):
            return {"ok": False, "reason": ";".join(sorted(set(problems))),
                    "last_revision": max(existing, default=0)}
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            for tx in pending:
                event = {"broker": "paper", "persona": persona, "experiment_id": experiment_id,
                         "transaction": tx}
                stream.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        revisions = sorted(existing)
        last = revisions[-1] if revisions else 0
        if (len(revisions) != book["revision"] or last != book["revision"] or
                any(revision != i for i, revision in enumerate(revisions, 1))):
            problems.append("missing_or_unexpected_revisions")
        return {"ok": not problems, "reason": ";".join(sorted(set(problems))), "last_revision": last}
    except (OSError, KeyError, TypeError, ValueError) as exc:
        return {"ok": False, "reason": f"event_journal_error:{exc}",
                "last_revision": max(existing, default=0)}


def _pristine_cash(book, manifest):
    return (type(book.get("revision")) is int and book["revision"] == 0
            and book.get("positions") == [] and book.get("transactions") == []
            and reconcile_book(book)["ok"]
            and _number(book["cash"]) == _number(manifest["seed"]))


def read_initial_balance(home, persona, manifest):
    """Read current untouched seed cash, never a session valuation or performance."""
    try:
        home = Path(home)
        record = json.loads((home / "state" / "initial_balance.json").read_text(encoding="utf-8"))
        filename = f"paper_book_{persona}.json" if persona else "paper_book.json"
        book = json.loads((home / "state" / filename).read_text(encoding="utf-8"))
        epoch = manifest.get("epoch_start") or manifest.get("started_at") or manifest.get("created_at")
        if (record.get("kind") != "initial_balance"
                or record.get("status") != "awaiting_first_session"
                or not manifest.get("experiment_id")
                or record.get("experiment_id") != manifest["experiment_id"]
                or record.get("persona") != persona or record.get("epoch_start") != epoch
                or record.get("quality", {}).get("valid") is not False
                or not epoch or not record.get("ts")
                or not (_time(epoch) <= _time(record["ts"]) <= _time())
                or not _pristine_cash(book, manifest)
                or _number(record["account"]["cash"]) != _number(book["cash"])):
            return None
        return record
    except (OSError, KeyError, TypeError, ValueError, OverflowError, AttributeError):
        return None


def observe(home, persona, session, quote_fn, manifest=None, now=None, *, max_age_seconds=129600):
    """Append an independent valuation while holding the same lock as paper writers.

    Missing/invalid quotes set equity=None, never zero or average cost. Quotes are
    constrained to the requested ET session and cannot predate an experiment epoch.
    This deliberately retains every observation rather than rotating history away.
    """
    home, now = Path(home), _time(now)
    session = str(session)
    date.fromisoformat(session)
    max_age_seconds = _number(max_age_seconds)
    if max_age_seconds <= 0:
        raise ValueError("max_age_seconds must be positive")
    manifest = manifest or {}
    epoch = manifest.get("epoch_start") or manifest.get("started_at") or manifest.get("created_at")
    record = {"ts": now.isoformat(), "session": session, "broker": "paper", "persona": persona,
              "experiment_id": manifest.get("experiment_id"), "epoch_start": epoch,
              "account": {"cash": None, "equity": None}, "positions": [],
              "quality": {"valid": False, "stale_symbols": [], "reason": ""},
              "reconcile": {"ok": False, "reason": "book_unavailable"},
              "journal_coverage": {"ok": False, "reason": "book_unavailable", "last_revision": None},
              "exposure": None, "book_revision": None, "quote_age_seconds": None}
    home.joinpath("state").mkdir(parents=True, exist_ok=True)
    with RunLock(home / "state" / "run.lock"):
        try:
            filename = f"paper_book_{persona}.json" if persona else "paper_book.json"
            book = json.loads((home / "state" / filename).read_text(encoding="utf-8"))
            record["reconcile"] = reconcile_book(book)
            record["book_revision"] = book.get("revision")
            cash, positions = _number(book["cash"]), _positions(book["positions"])
            record["account"]["cash"] = cash
            epoch_time = _time(epoch) if epoch else None
            if (epoch_time and now >= epoch_time
                    and session < epoch_time.astimezone(_ET).date().isoformat()
                    and manifest.get("experiment_id") and "seed" in manifest
                    and _pristine_cash(book, manifest)):
                record.update(kind="initial_balance", status="awaiting_first_session",
                              session=None, requested_session=session)
                record["quality"]["reason"] = "awaiting_first_session"
                record["journal_coverage"] = {"ok": True, "reason": "initial_cash_checkpoint",
                                               "last_revision": 0}
                atomic_json(home / "state" / "initial_balance.json", record)
                return record
            if record["reconcile"]["ok"]:
                record["journal_coverage"] = _export_journal(home, book, persona, record["experiment_id"])
                if "conflict" in record["journal_coverage"]["reason"]:
                    record["reconcile"] = {"ok": False, "reason": record["journal_coverage"]["reason"]}
            else:
                record["journal_coverage"]["reason"] = "book_reconciliation_failed"
            if epoch_time and (now < epoch_time or session < epoch_time.astimezone(_ET).date().isoformat()):
                raise ValueError("before_experiment_epoch")
            gross, ages, failures = 0.0, [], []
            for symbol, (qty, avg) in positions.items():
                row = {"symbol": symbol, "qty": qty, "avg": avg, "price": None}
                try:
                    quote = quote_fn(symbol)
                    if quote.get("timestamp") is None:
                        raise ValueError("missing_quote_timestamp")
                    price, stamp = _number(quote["last"]), _time(quote["timestamp"])
                    age = (now - stamp).total_seconds()
                    if (price <= 0 or not isinstance(quote.get("source"), str) or not quote["source"] or
                            age < -60 or age > max_age_seconds or
                            stamp.astimezone(_ET).date().isoformat() != session or
                            (epoch_time and stamp < epoch_time)):
                        raise ValueError("stale_or_invalid_quote")
                    row.update(price=price, timestamp=stamp.isoformat(), source=quote["source"])
                    ages.append(max(0, age))
                    gross = _number(gross + qty * price)
                except Exception as exc:
                    record["quality"]["stale_symbols"].append(symbol)
                    failures.append(f"{symbol}:{type(exc).__name__}:{exc}")
                record["positions"].append(row)
            valid = not failures
            record["quality"].update(valid=valid, reason=";".join(failures))
            if valid:
                equity = _number(cash + gross)
                record["account"]["equity"] = equity
                record["exposure"] = gross / equity if equity > 0 else None
            record["quote_age_seconds"] = max(ages) if ages else None
        except (OSError, KeyError, TypeError, ValueError, OverflowError) as exc:
            record["quality"].update(valid=False, reason=f"{type(exc).__name__}:{exc}")
            record["account"]["equity"] = None
        log = home / "logs" / "valuations.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
    return record


def _records(path):
    if path.exists():
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                    if isinstance(row, dict):
                        yield row
                except (ValueError, TypeError):
                    continue


def _write_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf-8") as stream:
        json.dump(state, stream, ensure_ascii=False, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    if not atomic_replace(tmp, path):
        raise OSError(f"cannot persist paper health: {path}")


def update_health(homes, state_path, now=None, notify_fn=None, *, expected_session=None,
                  max_age_seconds=129600):
    """homes: {name: path | {home, expected_session, require_run, max_age_seconds}}.

    notify_fn(message) must return True for confirmed delivery; False/None retains
    the previous fingerprint so a failed notification is retried on the next run.
    No notifications occur unless a caller explicitly supplies the callback.
    """
    now, state_path = _time(now), Path(state_path)
    with RunLock(state_path.with_suffix(".lock")):
        try:
            previous = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = {}
        entries = []
        for name, config in sorted(homes.items()):
            cfg = config if isinstance(config, dict) else {"home": config}
            home = Path(cfg["home"])
            expected = cfg.get("expected_session", expected_session)
            expected = str(expected) if expected is not None else None
            latest, valid = {}, {}
            observed_hwm = 0.0
            for row in _records(home / "logs" / "valuations.jsonl"):
                if row.get("experiment_id") != latest.get("experiment_id"):
                    valid = {}
                    observed_hwm = 0.0
                latest = row
                if row.get("quality", {}).get("valid"):
                    valid = row
                    eq = (row.get("account") or {}).get("equity")
                    if finite(eq):
                        observed_hwm = max(observed_hwm, eq)
            reasons = []
            if not latest:
                reasons.append("missing_valuation")
            elif not latest.get("quality", {}).get("valid"):
                reasons.append("invalid_valuation:" + latest.get("quality", {}).get("reason", ""))
            try:
                age = (now - _time(valid["ts"])).total_seconds()
                if age < -60 or age > cfg.get("max_age_seconds", max_age_seconds):
                    reasons.append("stale_valuation")
            except (KeyError, TypeError, ValueError):
                age = None
            if expected and str(valid.get("session", "")) < expected:
                reasons.append("missing_session_valuation")
            if latest and not latest.get("reconcile", {}).get("ok"):
                reasons.append("persistence_discrepancy:" + latest.get("reconcile", {}).get("reason", ""))
            if latest and not latest.get("journal_coverage", {}).get("ok"):
                reasons.append("incomplete_event_journal:" + latest.get("journal_coverage", {}).get("reason", ""))
            runs = list(_records(home / "logs" / "runs.jsonl.1")) + list(_records(home / "logs" / "runs.jsonl"))
            relevant = [r for r in runs if not expected or str(r.get("session", "")) >= expected]
            if cfg.get("require_run", True) and expected and not relevant:
                reasons.append("missing_scheduled_run")
            if relevant:
                run = relevant[-1]
                if run.get("status") in ("error", "crash", "partial", "halted", "tripped", "expired"):
                    reasons.append("run_" + run["status"])
                if run.get("halted") or run.get("ks_halted"):
                    reasons.append("halted")
            if cfg.get("require_intraday"):
                intraday = [r for r in runs if r.get("intraday")
                            and str(r.get("session", "")) >= cfg.get("intraday_session", expected or "")
                            and r.get("experiment_id") == latest.get("experiment_id")]
                if not intraday:
                    reasons.append("missing_intraday_run")
                else:
                    snapshot = intraday[-1]
                    try:
                        # run_intraday._now_iso writes naive host-local ts; read it as local time.
                        snap_ts = datetime.fromisoformat(snapshot["ts"])
                        snap_age = (now - _time(snap_ts if snap_ts.tzinfo else snap_ts.astimezone())).total_seconds()
                        limit = cfg.get("intraday_max_age_seconds")
                        if snap_age < -60 or (limit is not None and snap_age > limit):
                            reasons.append("stale_intraday_run")
                    except (KeyError, TypeError, ValueError):
                        reasons.append("invalid_intraday_timestamp")
                    if (snapshot.get("halted") or snapshot.get("ks_halted")) and "halted" not in reasons:
                        reasons.append("halted")
            if (home / "state" / "HALT").exists() or list((home / "state").glob("*.halt")):
                if "halted" not in reasons:
                    reasons.append("halted")
            guard_paths = list((home / "state").glob("killswitch.*.json")) + list((home / "state").glob("intraday_guard_*.json"))
            for path in guard_paths:
                try:
                    guard = json.loads(path.read_text(encoding="utf-8"))
                    if finite(guard.get("hwm")):
                        observed_hwm = max(observed_hwm, guard["hwm"])
                    if guard.get("halted") and "halted" not in reasons:
                        reasons.append("halted")
                except (OSError, ValueError, AttributeError):
                    reasons.append("unreadable_guard_state")
            eq = (valid.get("account") or {}).get("equity")
            if finite(eq) and observed_hwm > 0 and eq <= observed_hwm * .86:
                reasons.append("drawdown_warning_14pct")
            if (home / "state" / "notify_fail.flag").exists():
                reasons.append("notification_delivery_failed")
            entries.append({"name": name, "status": "attention" if reasons else "ok",
                            "reason": ";".join(reasons), "last_session": valid.get("session"),
                            "quote_age_seconds": latest.get("quote_age_seconds"),
                            "valuation_age_seconds": age, "experiment_id": latest.get("experiment_id"),
                            "reconcile_ok": latest.get("reconcile", {}).get("ok", False)})
        # Exclude the moving clock, session and numbers inside reasons ("stale raw minute (232s)")
        # so unchanged faults stay quiet.
        fingerprint = hashlib.sha256(json.dumps([
            {**{k: e[k] for k in ("name", "status", "experiment_id", "reconcile_ok")},
             "reason": re.sub(r"\d+", "#", e["reason"])}
            for e in entries], sort_keys=True).encode()).hexdigest()
        alerted = previous.get("alerted_fingerprint")
        if not previous and all(e["status"] == "ok" for e in entries):
            alerted = fingerprint  # Establish a quiet healthy baseline on first observation.
        state = {"as_of": now.isoformat(), "personas": entries, "fingerprint": fingerprint,
                 "alerted_fingerprint": alerted, "fault_alerted_at": previous.get("fault_alerted_at")}
        _write_state(state_path, state)
        # A fault must persist for two consecutive ticks before alerting; one-tick quote flaps stay
        # quiet. Full recovery alerts immediately.
        settled = previous.get("fingerprint") == fingerprint or all(e["status"] == "ok" for e in entries)
        # A fault alert within an hour of the previous fault alert is a flap, not news (ATO/L quote gaps
        # recur all session). Recovery is never throttled, but it only fires if a fault was alerted.
        healthy = all(e["status"] == "ok" for e in entries)
        stamp = previous.get("fault_alerted_at")      # _time(None) would mean "now"; treat missing as never
        try:
            since_fault = (now - _time(stamp)).total_seconds() if isinstance(stamp, str) else None
        except (TypeError, ValueError):
            since_fault = None
        cooled = healthy or since_fault is None or since_fault >= 3600
        if notify_fn is not None and alerted != fingerprint and settled and cooled:
            message = "Paper fleet: " + " | ".join(
                f"{e['name']}: {e['reason'] or 'recovered/ok'}" for e in entries)
            try:
                delivered = notify_fn(message) is True
            except Exception:
                delivered = False
            if delivered:
                state["alerted_fingerprint"] = fingerprint
                if not healthy:
                    state["fault_alerted_at"] = now.isoformat()
                _write_state(state_path, state)
        return state
