"""Claude Opus 판단형 페르소나 검증 — 네트워크 0 (합성 prices + llm.packet.fetch_* 몽키패치 + 가짜 client_call).

검증: 일1런 패킷(가격파생·차트 수치·PNG·펀더·뉴스·실적·거시) · 출력 위생 · 예산 캡 · 실패 모드(폴백 없음) ·
실보유 prev_weights(book_weights) · llm/ 해시가 opus manifest 에만 · 장중 깨우기(슬롯 대기·계획 검증·집행·
가드·저널·멱등) · 디스패치·레지스트리.

실행:  python tests/tests_opus.py
"""
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
import pandas as pd

import live_engine
import personas
import llm.client as C
import llm.packet as P
import llm.daily as D
import llm.intraday as I

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(f"  {'✓' if cond else '✗'} {name}" + (f"  — {detail}" if detail and not cond else ""))


_RNG = np.random.default_rng(0)
_IDX = pd.bdate_range("2024-01-01", periods=320)


def _prices(n_syms=40):
    return pd.DataFrame({f"S{i:02d}": 100 * np.cumprod(1 + _RNG.normal(0.0005 * (i % 7), 0.02, len(_IDX)))
                         for i in range(n_syms)}, index=_IDX)


PRICES = _prices()


def _ohlc(sym, start=None, end=None):
    c = PRICES[sym]
    o = c.shift(1).fillna(c)
    return pd.DataFrame({"Open": o, "High": np.maximum(o, c) * 1.01, "Low": np.minimum(o, c) * 0.99,
                         "Close": c, "Volume": 1e6 + _RNG.integers(0, 5e5, len(c))}, index=_IDX)


def _patch_fetchers():
    P.fetch_ohlc = _ohlc
    P.fetch_fundamentals = lambda syms: pd.DataFrame({t: {"pe": 20.0, "ps": 5.0, "market_cap": 1e11, "roic": 0.2} for t in syms}).T
    P.fetch_news = lambda s, days=3, n=5: [{"title": f"{s} rallies", "source": "Barron's", "published": "Wed, 28 Oct 2026"}]
    P.fetch_earnings = lambda s: {"next_earnings": "2026-11-05", "eps_consensus": 1.2, "revenue_consensus": 5e9}
    P.fetch_macro_closes = lambda syms, period="1y": pd.DataFrame(
        {s: np.linspace(100, 110, 260) for s in syms}, index=pd.bdate_range("2025-10-01", periods=260))
    P.fetch_index_ohlcv = lambda symbols=("SPY", "QQQ"), period="6mo": {s: _ohlc("S00") for s in symbols}


def _fake_daily(picks, stop_reason="end_turn", text=None, usage=None):
    def call(system, blocks, schema):
        call.blocks = blocks
        body = text if text is not None else json.dumps({"market_view": "v", "confidence": 0.5, "exposure_intent": 0.9,
                                                        "picks": [{"tag": "momentum", "invalidation": "20일선 종가 이탈", **p} for p in picks],
                                                        "scores": [{"symbol": p["symbol"], "score": 70} for p in picks]})
        return {"text": body, "usage": usage or {"input_tokens": 10000, "output_tokens": 500},
                "model": "claude-opus-5-5", "request_id": "req_test", "stop_reason": stop_reason}
    return call


def test_daily_packet_and_sanitize():
    print("[DAILY] 패킷(차트·PNG·펀더·뉴스·실적·거시) · 후보 = 모멘텀 pool ∪ 실보유 · 출력 위생")
    mom_top = list(P.F.momentum(PRICES, lookback=126, skip=21).iloc[-1].dropna().sort_values(ascending=False).head(10).index)
    outsider = next(s for s in PRICES.columns if s not in mom_top)
    picks = [{"symbol": mom_top[0], "weight": 0.9, "thesis": "a"}, {"symbol": mom_top[1], "weight": 0.5, "thesis": "b"},
             {"symbol": mom_top[1], "weight": 0.5, "thesis": "dup"}, {"symbol": "ZZZ", "weight": 0.3, "thesis": "x"},
             {"symbol": mom_top[2], "weight": -0.1, "thesis": "neg"}, {"symbol": mom_top[3], "weight": 0.1, "thesis": "c"},
             {"symbol": mom_top[4], "weight": 0.1, "thesis": "d"}]
    call = _fake_daily(picks)
    with tempfile.TemporaryDirectory() as d:
        w, info = D.select(PRICES, top_n=3, pool=10, prev_weights={outsider: 0.2}, state_dir=d, client_call=call)
        check("실보유가 모멘텀 밖이어도 후보 포함", outsider in info["pool"] and len(info["pool"]) == 11)
        pkt = json.loads(call.blocks[0]["text"].split("\n", 1)[1])
        row = next(c for c in pkt["candidates"] if c["symbol"] == outsider)
        check("가격파생·펀더·prev_weight", row["prev_weight"] == 0.2 and "r_6m" in row and row["pe"] == 20.0)
        check("차트 수치(MA 정렬·지지/저항·ATR)", row["chart"]["ma_stack"] and row["chart"]["support_20d"] < row["close"] < row["chart"]["resist_20d"] + 1e-9
              and row["chart"]["atr14_pct"] > 0)
        check("뉴스·실적일(D-day)·거시 블록", row["news"][0]["source"] == "Barron's" and row["earnings"]["next_earnings"] == "2026-11-05"
              and isinstance(row["earnings"]["days_to_earnings"], int) and pkt["macro"]["vix"]["chg_1d"] is not None)
        imgs = [b for b in call.blocks if b["type"] == "image"]
        check("차트 PNG 후보 수만큼 첨부(base64)", len(imgs) == 11 and imgs[0]["source"]["media_type"] == "image/png"
              and info["images"] == sorted(info["pool"]))
        check("data_gaps 비어있음(전 조회 성공)", pkt["data_gaps"] == [])
        check("pool 밖·음수·중복 제거 + top_n", "ZZZ" not in w and mom_top[2] not in w and len(w) == 3)
        check("단일 캡 ≤ 0.40 (정규화 뒤) · 합 ≤ 1", max(w.values()) <= P.MAX_WEIGHT + 1e-9 and sum(w.values()) <= 1 + 1e-9)
        check("exposure_intent 0.9 → 비중 합 ≈ 0.9×(캡 후 합), info 에 적용값", abs(info["exposure_applied"] - 0.9) < 1e-9
              and abs(sum(w.values()) - 0.9 * sum(min(x / sum(dict(sorted({mom_top[0]: 0.9, mom_top[1]: 0.5, mom_top[3]: 0.1}.items(), key=lambda kv: -kv[1])).values()), P.MAX_WEIGHT) for x in (0.9, 0.5, 0.1))) < 1e-9)
        for e, want in ((0.1, 0.30), (1.5, 1.00), (None, 1.0), ("x", 1.0), (0.55, 0.55)):
            check(f"exposure 경계 {e!r} → {want}", abs(D.exposure_of({"exposure_intent": e}) - want) < 1e-9)
        w55, _ = D.sanitize({"picks": [{"symbol": mom_top[0], "weight": 1.0}, {"symbol": mom_top[1], "weight": 1.0}], "exposure_intent": 0.55}, set(mom_top), 5)
        check("2종목 동일비중 → 상대 0.5 → 캡 0.40 → × 0.55 = 각 0.22 (합 0.44)", all(abs(v - 0.22) < 1e-9 for v in w55.values()))
        check("decision·response_text·prompt_hash 저널", info["decision"]["confidence"] == 0.5 and info["response_text"] and len(info["prompt_hash"]) == 16)
        pkt_prev = json.loads(call.blocks[0]["text"].split("\n", 1)[1])
        check("첫 결정은 previous_decision=None", pkt_prev["previous_decision"] is None)
        (Path(d) / "decisions").mkdir()   # 운영 배치: <home>/state 와 <home>/decisions 형제
        (Path(d) / "state").mkdir()
        (Path(d) / "decisions" / "2026-10-27.json").write_text(json.dumps({"signal_session": "2026-10-27", "selection": {"decision": info["decision"]}}), encoding="utf-8")
        call2 = _fake_daily(picks)
        D.select(PRICES, top_n=3, pool=10, prev_weights={outsider: 0.2}, state_dir=Path(d) / "state", client_call=call2, with_charts=False)
        pv = json.loads(call2.blocks[0]["text"].split("\n", 1)[1])["previous_decision"]
        check("직전 결정(테제·태그·무효화 조건) 다음 패킷에 전달", pv["session"] == "2026-10-27" and pv["picks"][0]["invalidation"] == "20일선 종가 이탈"
              and pv["picks"][0]["tag"] == "momentum" and "invalidation" in D.SCHEMA["properties"]["picks"]["items"]["required"])
        check("tags·scores 저널(사후 rank IC·태그 평가용)", info["tags"][mom_top[0]] == "momentum" and info["scores"][mom_top[0]] == 70
              and "scores" in D.SCHEMA["required"] and D.SCHEMA["properties"]["picks"]["items"]["properties"]["tag"]["enum"][0] == "momentum")
        rec = json.loads((Path(d) / "opus_usage.jsonl").read_text().splitlines()[0])
        check("사용 장부(kind=daily, $4/M·$20/M)", rec["kind"] == "daily" and abs(rec["cost_usd"] - 0.05) < 1e-9)


def test_daily_gaps_and_failures():
    print("[DAILY FAIL-CLOSED] 조회 실패는 결측·data_gaps, 모델 실패는 빈 weights(폴백 없음), 예산 캡")
    saved = (P.fetch_news, P.fetch_macro_closes)
    def boom_news(s, days=3, n=5):
        raise RuntimeError("rss down")
    def boom_macro(syms, period="1y"):
        raise RuntimeError("yf down")
    P.fetch_news, P.fetch_macro_closes = boom_news, boom_macro
    try:
        with tempfile.TemporaryDirectory() as d:
            call = _fake_daily([])
            w, info = D.select(PRICES, top_n=3, pool=5, state_dir=d, client_call=call, with_charts=False)
            pkt = info["packet"]
            check("뉴스·거시 실패 → data_gaps 기록, 호출은 진행", any(g.startswith("news:") for g in pkt["data_gaps"])
                  and pkt["macro"] is None and info["usage"] is not None)
            check("with_charts=False → 이미지 0", not any(b["type"] == "image" for b in call.blocks))
            check("빈 picks → 빈 weights + '보유 유지'", w == {} and "보유 유지" in info["reason"])
    finally:
        P.fetch_news, P.fetch_macro_closes = saved
    with tempfile.TemporaryDirectory() as d:
        def boom(*a):
            raise RuntimeError("APIConnectionError")
        w, info = D.select(PRICES, top_n=3, pool=5, state_dir=d, client_call=boom, with_charts=False)
        check("호출 예외 → 빈 weights, 장부 미적재", w == {} and "호출 실패" in info["reason"] and not (Path(d) / "opus_usage.jsonl").exists())
        w, info = D.select(PRICES, top_n=3, pool=5, state_dir=d, client_call=_fake_daily([], stop_reason="refusal"), with_charts=False)
        check("refusal → 빈 weights, 비용은 적재", w == {} and "refusal" in info["reason"] and (Path(d) / "opus_usage.jsonl").exists())
        w, info = D.select(PRICES, top_n=3, pool=5, state_dir=d, client_call=_fake_daily([], text="{bad"), with_charts=False)
        check("파싱 실패 → 빈 weights", w == {} and "파싱" in info["reason"])
        now = datetime(2026, 11, 15, tzinfo=timezone.utc)
        (Path(d) / "opus_usage.jsonl").write_text(json.dumps({"ts": "2026-11-01T00:00:00+00:00", "cost_usd": 79.0}) + "\n"
                                                 + json.dumps({"ts": "2026-10-30T00:00:00+00:00", "cost_usd": 50.0}) + "\n")
        check("month_spend 당월만", C.month_spend(Path(d) / "opus_usage.jsonl", now) == 79.0)
        os.environ["USTRADE_OPUS_MONTHLY_USD"] = "79"
        try:
            w, info = D.select(PRICES, top_n=3, pool=5, state_dir=d, client_call=boom, now=now, with_charts=False)
        finally:
            os.environ.pop("USTRADE_OPUS_MONTHLY_USD")
        check("캡 도달 → 호출·패킷 조회 생략, 보유 유지", w == {} and "예산" in info["reason"] and "packet" not in info)


class _Pos:
    def __init__(self, symbol, qty, avg_price):
        self.symbol, self.qty, self.avg_price = symbol, qty, avg_price


def test_book_weights_and_identity():
    print("[WIRING] paper_workflow.book_weights 실보유 비중 · experiment.llm_identity 는 opus manifest 에만")
    from paper_workflow import book_weights
    from types import SimpleNamespace
    broker = SimpleNamespace(get_positions=lambda: [_Pos("S01", 10, 90.0), _Pos("ZZZ", 2, 50.0)],
                             get_account=lambda: SimpleNamespace(cash=500.0))
    w = book_weights(broker, PRICES)
    c = float(PRICES["S01"].dropna().iloc[-1])
    eq = 500 + 10 * c + 100
    check("패널 종가 기준 비중, 패널 밖 보유는 평단", abs(w["S01"] - 10 * c / eq) < 1e-9 and abs(w["ZZZ"] - 100 / eq) < 1e-9)
    broker_bad = SimpleNamespace(get_positions=lambda: (_ for _ in ()).throw(RuntimeError("x")), get_account=lambda: None)
    check("책 조회 실패 → {}", book_weights(broker_bad, PRICES) == {})
    import experiment
    from live_engine import RunConfig
    h1 = experiment.llm_identity()
    check("llm_identity 는 64자 sha256, 결정적", len(h1) == 64 and h1 == experiment.llm_identity())
    with tempfile.TemporaryDirectory() as d:
        home = Path(d) / "experiments" / experiment.version()
        cfg = RunConfig(strategy="opus", universe="sp500", top_n=5, pool=30)
        m = experiment.ensure_manifest(home, "opus", cfg, ["A"], 1e5, meta=personas.PERSONAS["opus"])
        check("opus manifest 에 llm_source_hash", m.get("llm_source_hash") == h1)
        m2 = experiment.ensure_manifest(home, "opus", cfg, ["A"], 1e5, meta=personas.PERSONAS["opus"])
        check("동일 해시면 재진입 OK", m2["experiment_id"] == m["experiment_id"])
        (home / "state" / "experiment.json").write_text(json.dumps({**m, "llm_source_hash": "drift"}), encoding="utf-8")
        try:
            experiment.ensure_manifest(home, "opus", cfg, ["A"], 1e5, meta=personas.PERSONAS["opus"])
            check("llm/ 드리프트 → 거부", False)
        except ValueError:
            check("llm/ 드리프트 → 거부", True)
        home2 = Path(d) / "b" / "experiments" / experiment.version()
        mb = experiment.ensure_manifest(home2, "buffett", RunConfig(strategy="buffett"), ["A"], 1e5, meta=personas.PERSONAS["buffett"])
        check("비-llm 페르소나 manifest 엔 llm 해시 없음", mb.get("llm_source_hash") is None)
        check("record_identity 가 llm_source_hash 전달", experiment.record_identity(m)["llm_source_hash"] == h1)
        base = experiment.version()
        check("version('opus') = 기본버전-llm<해시8>, 비-llm 은 기본버전", experiment.version("opus") == f"{base}-llm{h1[:8]}"
              and experiment.version("buffett") == base and experiment.version(None) == base)
        check("runtime_home: 이름 인자 또는 폴더명(ustrade-paper-opus)에서 llm 폴더 유추",
              experiment.runtime_home(Path(d) / "ustrade-paper-opus").name == f"{base}-llm{h1[:8]}"
              and experiment.runtime_home(Path(d) / "ustrade-paper-buffett").name == base
              and experiment.runtime_home(Path(d) / "x", "opus").name == f"{base}-llm{h1[:8]}")
        check("manifest.version/experiment_id 도 페르소나 버전", m["version"] == experiment.version("opus") and m["experiment_id"].startswith(experiment.version("opus")))


# ── 장중 ─────────────────────────────────────────────────────────────────────
def _bars(syms, px=None):
    px = px or {}
    out = {}
    for s in syms:
        p = px.get(s, 100.0)
        idx = pd.date_range("2026-10-28 09:30", periods=60, freq="min", tz="America/New_York")
        out[s] = pd.DataFrame({"Open": p * 0.99, "High": p * 1.02, "Low": p * 0.98, "Close": p, "Volume": 1e6}, index=idx)
    return out


def _quote_fn(px):
    def q(sym, max_age=180):
        if sym not in px:
            raise ValueError("no quote")
        return {"last": px[sym], "timestamp": datetime.now(timezone.utc).isoformat(), "volume": 1e6, "source": "test"}
    return q


def _seed_home(d, session, pool, weights, picks):
    import experiment
    home = Path(d) / "experiments" / experiment.version("opus")   # llm 페르소나 = 버전-llm<해시> 폴더
    (home / "state").mkdir(parents=True)
    (home / "logs").mkdir(parents=True)
    manifest = {"experiment_id": "t:opus:x", "commission": 0.001, "free_below": 10, "version": experiment.version("opus")}
    (home / "state" / "experiment.json").write_text(json.dumps(manifest), encoding="utf-8")
    pending = {"signal_session": "2026-10-27", "execution_session": session, "status": "completed", "weights": weights,
               "selection": {"pool": pool, "decision": {"market_view": "mv", "picks": picks},
                             "packet": {"candidates": [{"symbol": s, "close": 100.0} for s in pool]}}}
    (home / "state" / "pending_decision.json").write_text(json.dumps(pending), encoding="utf-8")
    return home


def _fake_intraday(actions, stop_reason="end_turn"):
    def call(system, blocks, schema):
        call.packet = json.loads(blocks[0]["text"].split("\n", 1)[1])
        return {"text": json.dumps({"market_view": "iv", "confidence": 0.7, "actions": actions}),
                "usage": {"input_tokens": 8000, "output_tokens": 600}, "model": "claude-opus-5-5",
                "request_id": "req_i", "stop_reason": stop_reason}
    return call


def test_intraday():
    print("[INTRADAY] 슬롯 대기 · 계획 검증 · 집행(BUY 신규·TRIM·EXIT·가드) · 저널 · 멱등 · fail-closed")
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
    clock = {"t": datetime(2026, 10, 28, 10, 0, tzinfo=ET)}
    slept = []
    def sleep(s):
        slept.append(s)
        clock["t"] = clock["t"].replace(minute=clock["t"].minute + 15) if clock["t"].minute < 45 else clock["t"].replace(hour=clock["t"].hour + 1, minute=0)
    ok = I.wait_for_slot("10:30", lambda: clock["t"], sleep_fn=sleep, poll=1)
    check("슬롯 전 기동 → 대기 후 True", ok and len(slept) == 2 and clock["t"].minute == 30)
    pool = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF"]
    session = "2026-10-28"
    now_fn = lambda: datetime(2026, 10, 28, 15, 0, tzinfo=timezone.utc)   # 11:00 ET, 수요일
    px = {s: 100.0 for s in pool}
    px["^GSPC"] = px["^VIX"] = 1.0
    bars_fn = lambda syms: _bars(syms, px)
    news_fn = lambda s, days=1, n=3: [{"title": f"{s} news", "source": "x", "published": "now"}]
    from types import SimpleNamespace
    from paper_market import RawMarket
    with tempfile.TemporaryDirectory() as d:
        home = _seed_home(d, session, pool, {"AAA": 0.2, "BBB": 0.2}, [{"symbol": "AAA", "weight": 0.5, "thesis": "ta"}])
        market = SimpleNamespace(quote=_quote_fn(px))
        actions = [{"symbol": "AAA", "action": "BUY", "fraction": 0, "target_weight": 0.2, "thesis": "add"},
                   {"symbol": "CCC", "action": "BUY", "fraction": 0, "target_weight": 0.9, "thesis": "new, capped"},
                   {"symbol": "ZZZ", "action": "BUY", "fraction": 0, "target_weight": 0.1, "thesis": "pool 밖"},
                   {"symbol": "DDD", "action": "EXIT", "fraction": 0, "target_weight": 0, "thesis": "미보유"},
                   {"symbol": "BBB", "action": "HOLD", "fraction": 0, "target_weight": 0, "thesis": ""}]
        call = _fake_intraday(actions)
        res = I.run("opus", "10:30", home=Path(d), now_fn=now_fn, market=market, client_call=call,
                    bars_fn=bars_fn, news_fn=news_fn, wait=False)
        pk = call.packet
        check("패킷: 일1런 결정·후보 당일 통계·지수·limits", pk["daily_decision"]["weights"]["AAA"] == 0.2
              and pk["candidates"][0]["today"]["last"] == 100.0 and pk["indices"]["sp500"]["last"] == 1.0
              and pk["limits"]["trades_left"] == 6 and pk["limits"]["new_entries_allowed"])
        done = {r["symbol"]: r for r in res["executed"]}
        check("BUY 신규(AAA 20%)·BUY 신규(CCC, 0.9→캡 0.4) 체결", res["status"] == "ok" and set(done) == {"AAA", "CCC"}
              and abs(done["AAA"]["qty"] * done["AAA"]["price"] - 20000) < 300 and abs(done["CCC"]["qty"] * done["CCC"]["price"] - 40000) < 500)
        whys = {x["symbol"]: x["why"] for x in res["dropped"]}
        check("pool 밖·미보유 EXIT 탈락 사유", "candidates 밖" in whys["ZZZ"] and "미보유" in whys["DDD"])
        rows = [json.loads(l) for l in (home / "logs" / "intraday.jsonl").read_text().splitlines()]
        check("intraday.jsonl 저널(대시보드 필드·slot)", len(rows) == 2 and rows[0]["action"] == "BUY" and rows[0]["slot"] == "10:30"
              and {"ts", "persona", "symbol", "qty", "price", "reason"} <= set(rows[0]))
        arch = home / "decisions" / f"{session}-intraday-1030.json"
        check("결정 아카이브(패킷·info·plan·executed)", arch.exists() and {r["symbol"] for r in json.loads(arch.read_text())["executed"]} == {"AAA", "CCC"})
        check("usage 장부 kind=intraday-1030", json.loads((home / "state" / "opus_usage.jsonl").read_text().splitlines()[-1])["kind"] == "intraday-1030")
        res2 = I.run("opus", "10:30", home=Path(d), now_fn=now_fn, market=market, client_call=call, bars_fn=bars_fn, news_fn=news_fn, wait=False)
        check("같은 세션·슬롯 재실행 → already_ran(호출 0)", res2["status"] == "already_ran")
        from paper_workflow import intraday_owns_session
        check("장중 체결 후 일일 재시도 보류 규칙 발동", intraday_owns_session(home, session))
        # 15:30 — TRIM 50% AAA, EXIT CCC, BUY 7종목째는 종목수 캡
        actions2 = [{"symbol": "AAA", "action": "TRIM", "fraction": 0.5, "target_weight": 0, "thesis": "trim"},
                    {"symbol": "CCC", "action": "EXIT", "fraction": 0, "target_weight": 0, "thesis": "exit"},
                    {"symbol": "BBB", "action": "BUY", "fraction": 0, "target_weight": 0.1, "thesis": "b"},
                    {"symbol": "DDD", "action": "BUY", "fraction": 0, "target_weight": 0.1, "thesis": "d"},
                    {"symbol": "EEE", "action": "BUY", "fraction": 0, "target_weight": 0.1, "thesis": "e"},
                    {"symbol": "FFF", "action": "BUY", "fraction": 0, "target_weight": 0.1, "thesis": "f"}]
        personas.PERSONAS["opus"]["intraday_cfg"]["min_hold_seconds"] = 0   # 테스트: 같은 프로세스 내 재매매 허용
        try:
            res3 = I.run("opus", "15:30", home=Path(d), now_fn=now_fn, market=market, client_call=_fake_intraday(actions2),
                         bars_fn=bars_fn, news_fn=news_fn, wait=False)
        finally:
            personas.PERSONAS["opus"]["intraday_cfg"]["min_hold_seconds"] = 900
        acts = [(r["symbol"], r["action"]) for r in res3["executed"]]
        check("TRIM→SELL 절반·EXIT→SELL_ALL 체결", ("AAA", "SELL") in acts and ("CCC", "SELL_ALL") in acts)
        bought = [s for s, a in acts if a == "BUY"]
        guarded = [x for x in res3["dropped"] if "IntradayGuard" in x["why"]]
        check("회전캡 6건/일: 앞 2매수+2매도 후 신규 2건만, 나머지 가드 거부", len(bought) == 2 and len(guarded) == 2, f"{bought} {guarded}")
        # 종목 수 캡은 plan_actions 단위로 — 보유 5종 + 신규 1종(목표비중 작은 순 탈락)
        held5 = [_Pos(s, 1.0, 100.0) for s in pool[:5]]
        pk5 = {"candidates": [{"symbol": s, "today": {"last": 100.0}} for s in pool]}
        plan5, drop5 = I.plan_actions({"actions": [{"symbol": "FFF", "action": "BUY", "target_weight": 0.1, "thesis": "6th"},
                                                   {"symbol": "AAA", "action": "BUY", "target_weight": 0.3, "thesis": "add"}]}, pk5, held5, 5)
        check("종목 수 캡 5: 6번째 신규 탈락, 기존 보유 추가는 통과", [b["symbol"] for b in plan5] == ["AAA"] and drop5 and "종목 수 캡" in drop5[0]["why"])
        # 회전캡(6건/일): 누적 거래 2+2+N ≤ 6 → 가드가 나머지 거부
        from intraday_guard import IntradayGuard
        g = IntradayGuard(personas.PERSONAS["opus"], state_file=str(home / "state" / "intraday_guard_opus.json"), today=session)
        check("IntradayGuard 거래수 ≤ 6 (하루 회전캡)", g.trades <= 6, str(g.trades))
        # fail-closed: 모델 실패 → 주문 0
        home2 = _seed_home(Path(d) / "h2", session, pool, {}, [])
        def boom(*a):
            raise RuntimeError("down")
        res4 = I.run("opus", "10:30", home=Path(d) / "h2", now_fn=now_fn, market=market, client_call=boom, bars_fn=bars_fn, news_fn=news_fn, wait=False)
        check("모델 호출 실패 → skip, 주문 0, 아카이브에 사유", res4["status"] == "skip" and res4["executed"] == [] and "호출 실패" in res4["reason"]
              and (home2 / "decisions" / f"{session}-intraday-1030.json").exists())
        check("정규장 아니면 skip", I.run("opus", "10:30", home=Path(d) / "h2", now_fn=lambda: datetime(2026, 10, 28, 2, 0, tzinfo=timezone.utc),
                                        market=market, client_call=boom, wait=False)["status"] == "skip")


def _index(closes, vols, highs=None, lows=None):
    idx = pd.bdate_range("2026-01-01", periods=len(closes))
    c = pd.Series(closes, index=idx, dtype=float)
    return pd.DataFrame({"Open": c, "High": pd.Series(highs, index=idx) if highs else c * 1.001,
                         "Low": pd.Series(lows, index=idx) if lows else c * 0.999, "Close": c,
                         "Volume": pd.Series(vols, index=idx, dtype=float)})


def test_market_stage():
    print("[MARKET STAGE] 분산일(0.2%·거래량↑·25세션·+5% 무효)·FTD 상태기계·브레드스·로테이션")
    base = [100.0] * 70
    vols = [1e6] * 70
    # 분산일 3개(최근 10세션 안에 2개 → HIGH), 그 중 1개는 이후 +5% 로 무효
    closes = list(base)
    closes[40] = 99.5; vols[40] = 1.5e6          # DD, 이후 +5%? 아래 45 에서 105 → 무효
    closes[45] = 105.0
    closes[62] = 104.6; vols[62] = 1.6e6         # DD (age 7)
    closes[66] = 104.0; vols[66] = 1.7e6         # DD (age 3)
    closes[67] = 103.0; vols[67] = 1.0e6         # 하락이지만 거래량 감소 → DD 아님
    for i in range(46, 70):
        if closes[i] == 100.0:
            closes[i] = 105.0 if i < 62 else 104.5
    closes[63:66] = [104.5, 104.5, 104.5]; closes[68:70] = [104.2, 104.3]
    d = P.distribution_days(_index(closes, vols))
    check("무효화된 DD 제외·거래량 감소일 제외 → d25=2", d["d25"] == 2 and d["recent"][-1] == str(_index(closes, vols).index[66].date()), str(d))
    check("d5=1·d15=2 → 등급 NORMAL (d5<2, d15<3, d25<3)", d["d5"] == 1 and d["d15"] == 2 and d["risk"] == "NORMAL", str(d))
    # 조정 → 랠리 → 5일차 +1.5% 거래량↑ = FTD, 이후 FTD 저가 유지 → CONFIRMED
    c2 = [100.0] * 50 + [97.0, 95.0, 93.0, 94.0, 94.5, 94.8, 95.0, 96.5, 96.8, 97.0]
    v2 = [1e6] * 57 + [1.4e6, 1e6, 1e6]
    f = P.follow_through(_index(c2, v2))
    check("3%+ 조정 후 5일차 +1.5%·거래량↑ → FTD_CONFIRMED", f["state"] == "FTD_CONFIRMED" and f["ftd_day"] == 5 and f["sessions_since_ftd"] == 2, str(f))
    c3 = c2 + [96.0]   # FTD 저가(96.5×0.999≈96.4) 이탈, 스윙로우(93) 위
    f3 = P.follow_through(_index(c3, v2 + [1e6]))
    check("FTD 저가 이탈(스윙로우 위) → FTD_INVALIDATED", f3["state"] == "FTD_INVALIDATED", str(f3))
    f5 = P.follow_through(_index(c2 + [92.0], v2 + [1e6]))
    check("스윙로우 이탈 → 랠리 실패(새 바닥 탐색, CORRECTION)", f5["state"] in ("CORRECTION", "RALLY_FAILED"), str(f5))
    news = P.filter_news([{"title": "Truist raises Micron price target to $346"}, {"title": "Micron rallies on SK Hynix results"},
                          {"title": "BofA upgrades MU to Buy"}, {"title": "Micron Technology (MU) Stock Forecasts"},
                          {"title": "Micron to report earnings Dec 24"}], 5)
    check("애널리스트 등급·목표가 헤드라인 제거 + 제거 건수 표기", [x.get("title") for x in news[:2]] == ["Micron rallies on SK Hynix results", "Micron to report earnings Dec 24"]
          and news[-1] == {"analyst_headlines_dropped": 2})
    f4 = P.follow_through(_index([100.0] * 55 + [99.5, 99.8, 99.9, 100.0, 100.2], [1e6] * 60))
    check("3% 미만 조정 → NO_SIGNAL", f4["state"] == "NO_SIGNAL")
    b = P.universe_breadth(PRICES)
    check("유니버스 브레드스(20/50/200MA·52주 고저 비율)", 0 <= b["pct_above_50ma"] <= 1 and b["n"] == 40)
    macro = {k: {"chg_1m": v} for k, v in (("sector_cons_staples", 0.02), ("sector_utilities", 0.03), ("sector_health", 0.01),
                                            ("sector_tech", -0.02), ("sector_cons_disc", 0.0))}
    ms = P.market_stage(PRICES, {"SPY": _index(closes, vols)}, macro)
    check("market_stage 조립: 지수별 DD/FTD·전체 위험·방어 vs 경기 1m", ms["indices"]["SPY"]["distribution"]["d25"] == 2
          and ms["distribution_risk"] == "NORMAL" and abs(ms["defensive_vs_cyclical_1m"] - 0.03) < 1e-9)
    call = _fake_daily([])
    with tempfile.TemporaryDirectory() as d_:
        D.select(PRICES, top_n=3, pool=5, state_dir=d_, client_call=call, with_charts=False)
    pkt = json.loads(call.blocks[0]["text"].split("\n", 1)[1])
    check("일1런 패킷에 market_stage 포함", pkt["market_stage"]["indices"]["SPY"]["distribution"]["risk"] in ("NORMAL", "CAUTION", "HIGH", "SEVERE")
          and "pct_above_50ma" in pkt["market_stage"]["breadth"])


def test_dispatch_and_persona():
    print("[DISPATCH] 레지스트리·run_live choices·장중 태스크 슬롯·charts PNG")
    check("_STRATEGIES['opus'] = llm.daily.select", live_engine._STRATEGIES.get("opus") is D.select)
    p = personas.PERSONAS["opus"]
    check("페르소나 opus: llm·llm_intraday 2슬롯·intraday 키 없음(1분봉 루프 비대상)", p["llm"] and p["llm_intraday"] == ["10:30", "15:30"] and not p.get("intraday"))
    daily = {n for n, pp in personas.PERSONAS.items() if pp["strategy"] in live_engine._STRATEGIES}
    check("run_live --persona choices 에 포함", "opus" in daily)
    from llm.charts import render_chart_png
    png = render_chart_png(_ohlc("S00"), "S00")
    check("차트 PNG 렌더(헤더·크기)", png[:8] == b"\x89PNG\r\n\x1a\n" and 5_000 < len(png) < 400_000, str(len(png)))


def main():
    _patch_fetchers()
    for t in (test_daily_packet_and_sanitize, test_daily_gaps_and_failures, test_book_weights_and_identity,
              test_market_stage, test_intraday, test_dispatch_and_persona):
        t()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed" + (f": {FAIL}" if FAIL else ""))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
