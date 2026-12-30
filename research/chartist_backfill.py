#!/usr/bin/env python3
"""chartist 백필 백테스트 — 진입 0 결함 기간을 *실배선 경로*(IntradayTrader.sample → 가드 → 체결)로 재생.

왜: paper-v3-1 의 chartist·chartist_ctl 은 `_reconcile_ctx_state` 결함으로 09-22~10-05 동안 진입 0 이었다
(2026-10-06 lessons). 그 기간에 룰이 실제로 어떻게 거래했을지를 같은 코드·같은 수수료·같은 가드로 재생해
대시보드 비교차트에 점선 시리즈로 올린다. 실험 장부(experiments/*)는 건드리지 않는다 — 출력은
`dashboard/backfill/chartist_backfill.json` 하나.

사용:  python research/chartist_backfill.py --start 2026-09-22 --end 2026-10-05
⚠️ yfinance 1분봉은 최근 ~30일, 요청당 8일 — 창을 잘라 받는다. 봉당 O/H/L/C 4샘플 주입(장중 샘플링 근사).
⚠️ 관측 전용. 레짐은 ON 고정(해당 기간 livermore 가 매일 체결 = 라이브 레짐 ON 실측).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("USTRADE_HOME", tempfile.mkdtemp(prefix="chartist_backfill_"))

OUT = ROOT / "dashboard" / "backfill" / "chartist_backfill.json"
PERSONAS = ("chartist", "chartist_ctl")


def load_minutes(symbols, start, end):
    """{date: {minute_ts: {sym: (o,h,l,c)}}} — 정규장만, ET 기준 세션일."""
    import pandas as pd
    import yfinance as yf
    frames = []
    s = start
    while s <= end:
        e = min(s + timedelta(days=7), end + timedelta(days=1))
        df = yf.download(list(symbols), start=s.isoformat(), end=e.isoformat(), interval="1m",
                         group_by="ticker", auto_adjust=True, progress=False, threads=True)
        frames.append(df)
        s = e
    data = pd.concat(frames).sort_index()
    data = data[~data.index.duplicated()]
    if data.index.tz is not None:
        data = data.tz_convert("America/New_York")
    days = {}
    for sym in symbols:
        try:
            g = data[sym].dropna().between_time("09:30", "15:59")
        except KeyError:
            print(f"  ! {sym}: 데이터 없음", file=sys.stderr)
            continue
        for ts, row in g.iterrows():
            d = ts.date()
            if d < start or d > end:
                continue
            days.setdefault(d, {}).setdefault(ts.timestamp(), {})[sym] = (
                float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"]))
    return days


def run_persona(name, days):
    from broker.paper import PaperBroker
    from intraday_guard import IntradayGuard
    from run_intraday import IntradayTrader
    import intraday_rules as R
    import personas as P
    meta = P.PERSONAS[name]
    rule = R.RULES[name]
    home = Path(tempfile.mkdtemp(prefix=f"bf_{name}_"))
    (home / "state").mkdir()
    price, clock = {}, {"t": 0.0}
    broker = PaperBroker(cash=float(meta["cash"]), price_fn=lambda s: price[s],
                         commission=float(os.environ.get("USTRADE_PAPER_FEE_RATE") or 0.001),
                         free_below=float(os.environ.get("USTRADE_PAPER_FREE_BELOW") or 10.0),
                         state_file=home / "state" / f"paper_book_{name}.json")
    curve, fills = [], 0
    for d in sorted(days):
        minutes = days[d]
        guard = IntradayGuard(meta, now_fn=lambda: clock["t"], state_file=str(home / "state" / "guard.json"),
                              today=d.isoformat())
        tr = IntradayTrader(name, broker, lambda s: price[s], rule, list(meta["watchlist"]),
                            cfg=meta["intraday_cfg"], guard=guard, log_dir=str(home / "logs"),
                            book_lock=str(home / "state" / "run.lock"),
                            rule_state_file=str(home / "state" / "rule_state.json"))
        for ts in sorted(minutes):
            for k, idx in ((0, 0), (15, 1), (30, 2), (45, 3)):   # O,H,L,C 4샘플/분
                for sym, ohlc in minutes[ts].items():
                    price[sym] = ohlc[idx]
                clock["t"] = ts + k
                tr.sample(ts + k)
        clock["t"] = max(minutes) + 60
        tr.eod_flatten()
        tr._save_rule_state()
        acct = broker.get_account()
        curve.append((d.isoformat(), round(float(acct.equity), 2)))
        print(f"  {name} {d} equity={acct.equity:,.2f} trades_today={getattr(guard, 'trades', '?')}", file=sys.stderr)
    fills = sum(1 for tx in getattr(broker, "_transactions", []) if tx.get("kind") == "fill")
    return {"label": meta["label"], "seed": float(meta["cash"]), "dates": [c[0] for c in curve],
            "equity": [c[1] for c in curve], "fills": fills}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--start", type=date.fromisoformat, default=date(2026, 9, 22))
    ap.add_argument("--end", type=date.fromisoformat, default=date(2026, 10, 5))
    a = ap.parse_args()
    import personas as P
    symbols = sorted({s for n in PERSONAS for s in P.PERSONAS[n]["watchlist"]})
    days = load_minutes(symbols, a.start, a.end)
    print(f"sessions={len(days)} symbols={len(symbols)}", file=sys.stderr)
    out = {"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "start": a.start.isoformat(), "end": a.end.isoformat(),
           "note": "paper-v3-1 기간 chartist 진입 0 결함(_reconcile_ctx_state) 백필 — 실배선 재생, 실험 장부 아님",
           "personas": {n: run_persona(n, days) for n in PERSONAS}}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {OUT}", file=sys.stderr)
    for n, p in out["personas"].items():
        print(f"{n}: {p['dates'][0]}~{p['dates'][-1]} equity {p['equity'][0]:,.0f}→{p['equity'][-1]:,.0f} fills={p['fills']}")


if __name__ == "__main__":
    main()
