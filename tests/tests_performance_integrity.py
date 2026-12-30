"""Offline regression checks: python tests/tests_performance_integrity.py."""
import json
import sys
import tempfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dashboard.build_data import persona_stats, read_fees, read_trades, read_persona
from paper_comparison import compare, load_marks, drawdown
from tools.paper_nav import load_paper_navs, metrics, excess_series


def write(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def mark(session, equity, experiment_id="v3:a", valid=True):
    return {"ts": session + "T21:00:00+00:00", "session": session, "broker": "paper",
            "experiment_id": experiment_id, "account": {"cash": equity / 2, "equity": equity},
            "positions": [], "quality": {"valid": valid}, "reconcile": {"ok": True}, "exposure": .5,
            "journal_coverage": {"ok": True}}


def main():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        records = [dict(mark("2026-09-01", 100), status="ok"),
                   dict(mark("2026-09-02", 75), status="tripped"),
                   dict(mark("2026-09-03", 100), status="ok")]
        write(root / "runs.jsonl", records)
        navs, _ = load_paper_navs(root)
        assert list(navs.values()) == [100, 75, 100]
        assert metrics(navs, 100, 100, 100)[3] == -.25
        assert persona_stats([], 100, [80])["mdd"] == -20
        assert drawdown([0], 100) == -100
        assert metrics({date(2026, 9, 1): 0}, 100, 100, 100)[3] == -1

        # Once independent valuation exists, run marks never fill missing/invalid valuations.
        independent = [mark("2026-09-01", 100), mark("2026-09-02", 80),
                       mark("2026-09-02", float("nan")), mark("2026-09-03", 90)]
        write(root / "valuations.jsonl", independent)
        marks, quality = load_marks(root)
        assert list(marks) == ["2026-09-01", "2026-09-03"]
        assert quality["invalid_sessions"] == ["2026-09-02"]
        write(root / "valuations.jsonl", independent + [mark("2026-09-04", 1000, "v4:a")])
        assert list(load_marks(root)[0]) == ["2026-09-04"]
        assert list(load_marks(root, "v3:a")[0]) == ["2026-09-01", "2026-09-03"]

        # Labor Day closed: Friday -> Tuesday is one session, Wednesday -> Friday with Thursday absent isn't.
        navs = {date(2026, 9, 4): 100, date(2026, 9, 8): 110, date(2026, 9, 10): 121}
        spy = {date(2026, 9, 4): 100, date(2026, 9, 8): 100, date(2026, 9, 10): 100}
        returns = excess_series(navs, 100, 100, spy)
        assert len(returns) == 2 and abs(returns[1] - .1) < 1e-10

        trades = [{"tk": "X", "side": "BUY", "qty": 2, "fill": 100, "fee": 2, "ts": "1"},
                  {"tk": "X", "side": "SELL", "qty": 1, "fill": 110, "fee": 1, "ts": "2"}]
        stats = persona_stats(trades, 100, [95])
        assert stats["expectancy"] == 8 and stats["fees_complete"] and stats["mdd"] == -5
        trades[0].pop("fee")
        assert not persona_stats(trades, 100, []) ["fees_complete"]
        orders = [{"symbol": "X", "side": "BUY", "qty": 3, "filled_qty": 1, "fill": 100, "status": "PARTIAL", "fee": 0},
                  {"symbol": "Y", "side": "BUY", "qty": 1, "fill": 100, "status": "FILLED"}]
        write(root / "runs.jsonl", [dict(records[0], orders=orders)])
        fees = read_fees(broker="paper", log_dir=root)
        assert fees["total"] is None and fees["known_total"] == 0 and fees["missing"]["total"] == 1
        assert read_trades(broker="paper", log_dir=root)[0]["qty"] == 1
        # Crash-safe canonical export takes precedence over incomplete run-order history.
        events = [{"broker": "paper", "experiment_id": "v3:a", "transaction": {
            "kind": "fill", "revision": 1, "ts": "2026-09-02T01:00:00+00:00", "side": "BUY",
            "symbol": "X", "qty": 1, "price": 20, "fee": .25}}]
        write(root / "fill_events.jsonl", events + events)
        trades_from_events = read_trades(n=None, broker="paper", log_dir=root)
        assert len(trades_from_events) == 1 and trades_from_events[0]["session"] == "2026-09-01"
        assert read_fees(broker="paper", log_dir=root)["total"] == .25
        split_trades = [{"tk":"X", "side":"BUY", "qty":1, "fill":100, "fee":0, "ts":"1"},
                        {"tk":"X", "side":"SPLIT", "split_ratio":2, "ts":"2"},
                        {"tk":"X", "side":"SELL", "qty":2, "fill":55, "fee":0, "ts":"3"}]
        assert persona_stats(split_trades, 100, [110])["expectancy"] == 10

        def persona(name):
            exp = "v3:" + name
            ms = {s: mark(s, e, exp) for s, e in [("2026-09-01", 100), ("2026-09-02", 80), ("2026-09-03", 90)]}
            return {"name": name, "experiment_id": exp, "_marks": ms, "_all_trades": [],
                    "valuation_quality": {"independent": True},
                    "execution_quality": {"daily_sessions": list(ms), "intraday_sessions": list(ms),
                                          "degraded_sessions": [], "latest_error": False},
                    "experiment": {"experiment_id": exp, "execution_model": "next_bar", "config_hash": "x",
                                   "code_revision": "git", "source_hash": "source", "comparison_group": "ab",
                                   "seed": 100, "universe": ["X"], "watchlist": [], "intraday": False,
                                   "intraday_cfg": {}, "commission": .001, "free_below": 10,
                                   "participation_rate": .01, "quote_max_age_seconds": 180,
                                   "config": {"strategy": "canslim", "universe": "tech", "top_n": 5,
                                              "vol_target": .2, "reselect_days": 0, "max_pe": 80, "min_margin": 0}}}
        a, b = persona("a"), persona("b")
        comparison = compare([a, b])
        assert comparison["first"] == "2026-09-01" and comparison["groups"][0]["eligible"]
        assert abs(comparison["rows"][0]["mdd"] + 20) < 1e-9
        assert comparison["rows"][0]["n_sessions"] == 3
        b["_marks"].pop("2026-09-02")
        assert not compare([a, b])["groups"][0]["eligible"]
        b = persona("b")
        b["_marks"]["2026-09-02"]["journal_coverage"]["ok"] = False
        assert not compare([a, b])["groups"][0]["eligible"]
        b = persona("b")
        b["experiment"]["execution_model"] = "intraday"
        assert not compare([a, b])["groups"][0]["eligible"]
        # Only each preregistered treatment axis may differ; risk/execution settings stay matched.
        for group in ("rdcf_daily_v3", "buffett_selection_v3", "livermore_universe_v3", "chartist_universe_v3"):
            a, b = persona("a"), persona("b")
            a["experiment"]["comparison_group"] = b["experiment"]["comparison_group"] = group
            b["experiment"]["config_hash"] = "different-treatment-hash"
            if group.endswith("_universe_v3"):
                b["experiment"].update(universe=["Y"], watchlist=["Y"])
                b["experiment"]["config"]["universe"] = "sp500"
            else:
                b["experiment"]["config"]["strategy"] = "alternative"
                if group == "buffett_selection_v3":
                    b["experiment"]["config"].update(max_pe=40, min_margin=.1)
            assert compare([a, b])["groups"][0]["eligible"], group
            b["experiment"]["config"]["vol_target"] = .4
            assert not compare([a, b])["groups"][0]["eligible"], group
            b["experiment"]["config"]["vol_target"] = .2
            b["experiment"]["intraday_cfg"] = {"stop_loss": .1}
            assert not compare([a, b])["groups"][0]["eligible"], group
        a, b = persona("a"), persona("b")
        for p in (a, b):
            p["experiment"].pop("config")
        assert not compare([a, b])["groups"][0]["eligible"]

        # Valuation-only active book remains visible even before its first successful trade run.
        from experiment import runtime_home
        active = runtime_home(root / "ustrade-paper-a")
        write(active / "logs" / "valuations.jsonl", [mark("2026-09-01", 80)])
        (active / "state").mkdir()
        (active / "state" / "experiment.json").write_text(json.dumps({"seed": 100, "experiment_id": "v3:a"}))
        result = read_persona("a", root / "ustrade-paper-a", closes={}, offline=True)
        assert result["stats"]["mdd"] == -20 and result["experiment_id"] == "v3:a"
        assert result["curve"] == [80]
    print("PERFORMANCE INTEGRITY: all offline checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
