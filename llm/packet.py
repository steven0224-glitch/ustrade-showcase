"""데이터 패킷 — 모델이 보는 전부. 가격파생·차트특징·펀더(yfinance)·뉴스(Google News RSS)·실적일·거시.

fetch_* 함수는 모듈 속성으로 두어 테스트가 몽키패치한다. 전부 실패 허용(결측 → null) — 데이터 갭으로
호출 자체를 막지 않는다(갭은 패킷에 그대로 보여 모델이 '모름' 을 알게).
"""
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta

import numpy as np
import pandas as pd

from strategies import factors as F
import fmp_factors as ff
from logsetup import get_logger

_log = get_logger("llm.packet")

MAX_WEIGHT = 0.40          # 단일종목 캡 — 장중 max_position_weight 와 동일값
FUNDA_COLS = ("pe", "ps", "pb", "net_margin", "roe", "roic", "debt_equity",
              "fcf_yield", "earnings_yield", "div_yield", "market_cap")
MACRO = {"^GSPC": "sp500", "^IXIC": "nasdaq", "^VIX": "vix", "^TNX": "us10y_yield", "DX-Y.NYB": "dollar_index",
         "CL=F": "crude_oil", "GC=F": "gold", "HYG": "high_yield_bond", "IEF": "treasury_7_10y",
         "XLK": "sector_tech", "XLV": "sector_health", "XLF": "sector_financial", "XLY": "sector_cons_disc",
         "XLP": "sector_cons_staples", "XLE": "sector_energy", "XLI": "sector_industrial",
         "XLB": "sector_materials", "XLU": "sector_utilities", "XLRE": "sector_realestate", "XLC": "sector_comm"}


def num(v, nd=4):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, nd) if np.isfinite(f) else None


def _ret(s, n):
    return num(s.iloc[-1] / s.iloc[-1 - n] - 1.0) if len(s) > n else None


# ── 가격 파생 ───────────────────────────────────────────────────────────────
def price_features(s: pd.Series) -> dict:
    s = s.dropna()
    hi52 = s.iloc[-252:].max()
    return {"close": num(s.iloc[-1], 2),
            "r_1m": _ret(s, 21), "r_3m": _ret(s, 63), "r_6m": _ret(s, 126), "r_12m": _ret(s, 252),
            "hi52_prox": num(s.iloc[-1] / hi52) if hi52 else None,
            "ma200_ratio": num(s.iloc[-1] / s.iloc[-200:].mean()) if len(s) >= 200 else None,
            "vol63": num(s.pct_change().iloc[-63:].std() * np.sqrt(252)) if len(s) > 63 else None}


def chart_features(ohlc: pd.DataFrame) -> dict:
    """일봉 OHLCV → 차트 읽기용 수치. MA 정렬·지지/저항(20일 저/고)·ATR·상대거래량·갭·베이스 길이."""
    df = ohlc.dropna()
    if len(df) < 60:
        return {}
    c, h, l, v = df["Close"], df["High"], df["Low"], df["Volume"]
    ma = {n: float(c.rolling(n).mean().iloc[-1]) if len(c) >= n else None for n in (20, 50, 200)}
    last = float(c.iloc[-1])
    order = sorted([(k, x) for k, x in ma.items() if x is not None], key=lambda kv: -kv[1])
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr14 = float(tr.rolling(14).mean().iloc[-1])
    hi20, lo20 = float(h.iloc[-20:].max()), float(l.iloc[-20:].min())
    v20 = float(v.iloc[-20:].mean()) if len(v) >= 20 else None
    hi52_idx = c.iloc[-252:].idxmax()
    return {"ma_stack": ">".join(f"MA{k}" for k, _ in order) if order else None,
            "price_vs_ma": {f"ma{k}": num(last / x - 1.0) for k, x in ma.items() if x},
            "atr14_pct": num(atr14 / last), "resist_20d": num(hi20, 2), "support_20d": num(lo20, 2),
            "dist_to_resist": num(hi20 / last - 1.0), "dist_to_support": num(last / lo20 - 1.0),
            "rel_volume_5d": num(float(v.iloc[-5:].mean()) / v20) if v20 else None,
            "gap_last_pct": num(float(df["Open"].iloc[-1]) / float(c.iloc[-2]) - 1.0),
            "sessions_since_52w_high": int((df.index[-1] - hi52_idx).days * 252 / 365)}


# ── 외부 데이터(몽키패치 가능) ───────────────────────────────────────────────
def fetch_ohlc(symbol: str, start: str, end: str) -> pd.DataFrame:
    import data
    return data.load(symbol, start, end)


def fetch_fundamentals(symbols) -> pd.DataFrame:
    return ff.snapshot(list(symbols))


# 애널리스트 등급·목표가 헤드라인은 패킷에서 뺀다 — Fin-Bias(arXiv 2605.09106): 컨텍스트에 등급이 있으면 모델이 ~95% 동조,
# 없으면 87%. 2026-10-28 첫 결정도 Truist·Barclays 목표가를 근거로 인용했다. 제거 건수는 analyst_headlines_dropped 로 남긴다.
ANALYST_RE = re.compile(r"\b(upgrade[sd]?|downgrade[sd]?|price target|target price|PT\b|initiat(es|ed) coverage|"
                        r"(re)?iterat(es|ed)|overweight|underweight|outperform|underperform|buy rating|sell rating|"
                        r"hold rating|neutral rating|analyst[s]? (say|see|expect)|raises? (its )?target|cuts? (its )?target|"
                        r"maintains?|sees? \d+% (upside|downside))", re.I)


def fetch_news(symbol: str, days: int = 3, n: int = 5) -> list:
    """Google News RSS — 키 없음. 제목·출처·시각만(본문 없음 → 토큰 절약). 애널리스트 등급·목표가 헤드라인 제외. 실패 시 []."""
    import requests
    url = f"https://news.google.com/rss/search?q={symbol}+stock+when:{days}d&hl=en-US&gl=US&ceid=US:en"
    r = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    return filter_news([{"title": (it.findtext("title") or "").rsplit(" - ", 1)[0][:140],
                         "source": (it.findtext("source") or ((it.findtext("title") or "").rsplit(" - ", 1)[1]
                                    if " - " in (it.findtext("title") or "") else ""))[:40],
                         "published": (it.findtext("pubDate") or "")[:25]}
                        for it in ET.fromstring(r.content).findall(".//item")[:n * 3]], n)


JUNK_RE = re.compile(r"(stock forecasts?|stock price, news, quote|options chain|quotes & news|stock quote|\bchart\b.*\bquote\b)", re.I)


def filter_news(items: list, n: int) -> list:
    """애널리스트 등급·목표가 헤드라인 + 정보 없는 포털 페이지 제목(Stock Forecasts·Options Chain 류) 제거."""
    items = [x for x in items if not JUNK_RE.search(x.get("title") or "")]
    kept = [x for x in items if not ANALYST_RE.search(x.get("title") or "")]
    out = kept[:n]
    dropped = len(items) - len(kept)
    if dropped:
        out.append({"analyst_headlines_dropped": dropped})
    return out


def fetch_earnings(symbol: str) -> dict:
    """yfinance calendar(JSON API, lxml 불요) → 다음 실적일·컨센서스. 실패 시 {}."""
    import yfinance as yf
    cal = yf.Ticker(symbol).calendar or {}
    dates = cal.get("Earnings Date") or []
    nxt = dates[0] if dates else None
    return {"next_earnings": str(nxt) if nxt else None,
            "eps_consensus": num(cal.get("Earnings Average")), "revenue_consensus": num(cal.get("Revenue Average"), 0)}


def fetch_macro_closes(symbols, period="1y") -> pd.DataFrame:
    import yfinance as yf
    df = yf.download(list(symbols), period=period, progress=False, auto_adjust=True, threads=True)
    return df["Close"] if "Close" in df else df


def macro_features(closes: pd.DataFrame) -> dict:
    out = {}
    for sym, name in MACRO.items():
        if sym not in closes:
            continue
        s = closes[sym].dropna()
        if len(s) < 2:
            continue
        out[name] = {"last": num(s.iloc[-1], 2), "chg_1d": _ret(s, 1), "chg_1m": _ret(s, 21), "chg_3m": _ret(s, 63),
                     "above_200ma": bool(s.iloc[-1] > s.iloc[-200:].mean()) if len(s) >= 200 else None}
    return out


# ── 시장 단계(환경 인식 체크리스트 — 방법론 강제가 아니라 데이터) ───────────────────
# 계산식 출처: 프로젝트 스킬 ibd-distribution-day-monitor(분산일 0.2%·거래량↑, 25세션 만료, +5% 무효화,
# NORMAL/CAUTION/HIGH/SEVERE) · follow-through-day-bottom-signal(조정 3%+ → 랠리 시도 → 4~10일차 +1.25%·거래량↑ FTD,
# FTD 저가 이탈 무효) · market-top-detector(선도주 악화=브레드스, 방어 로테이션). 2026-10-29 이식.
DD_DECLINE, DD_EXPIRE, DD_INVALIDATE_GAIN = -0.002, 25, 0.05
FTD_MIN_GAIN, FTD_WINDOW = 0.0125, (4, 10)
CORRECTION_PCT = 0.03


def fetch_index_ohlcv(symbols=("SPY", "QQQ"), period="6mo") -> dict:
    import yfinance as yf
    df = yf.download(list(symbols), period=period, progress=False, auto_adjust=True, group_by="ticker", threads=True)
    out = {}
    for s in symbols:
        try:
            d = df[s] if isinstance(df.columns, pd.MultiIndex) else df
            out[s] = d.dropna(subset=["Close", "Volume"])
        except (KeyError, TypeError):
            continue
    return out


def distribution_days(ohlc: pd.DataFrame) -> dict:
    """활성 분산일 집계. 반환 d5/d15/d25·위험등급·최근 분산일 날짜."""
    c, v, h = ohlc["Close"], ohlc["Volume"], ohlc["High"]
    n = len(c)
    active = []
    for i in range(1, n):
        age = n - 1 - i
        if age > DD_EXPIRE:
            continue
        if c.iloc[i] / c.iloc[i - 1] - 1.0 <= DD_DECLINE and v.iloc[i] > v.iloc[i - 1]:
            post_high = float(h.iloc[i + 1:].max()) if i + 1 < n else None
            if post_high is not None and post_high >= float(c.iloc[i]) * (1 + DD_INVALIDATE_GAIN):
                continue   # 지수가 분산일 종가 대비 +5% → 무효화
            active.append({"date": str(c.index[i].date()), "age": age, "chg": num(c.iloc[i] / c.iloc[i - 1] - 1.0)})
    d5 = sum(1 for a in active if a["age"] <= 5)
    d15 = sum(1 for a in active if a["age"] <= 15)
    d25 = len(active)
    ema21 = float(c.ewm(span=21, adjust=False).mean().iloc[-1])
    ma50 = float(c.rolling(50).mean().iloc[-1]) if n >= 50 else None
    below = bool(float(c.iloc[-1]) < ema21 or (ma50 is not None and float(c.iloc[-1]) < ma50))
    if d25 >= 6 or d15 >= 4 or (below and d25 >= 5):
        risk = "SEVERE"
    elif d25 >= 5 or d15 >= 3 or d5 >= 2:
        risk = "HIGH"
    elif d25 >= 3:
        risk = "CAUTION"
    else:
        risk = "NORMAL"
    return {"d5": d5, "d15": d15, "d25": d25, "risk": risk, "below_21ema_or_50ma": below,
            "recent": [a["date"] for a in active[-3:]]}


def follow_through(ohlc: pd.DataFrame) -> dict:
    """O'Neil FTD 상태기계(단순판): 최근 60세션 고점 대비 3%+ 조정 → 스윙로우 이후 랠리일 수 → 4~10일차 +1.25%·거래량↑ = FTD."""
    c, v, lo = ohlc["Close"], ohlc["Volume"], ohlc["Low"]
    w = c.iloc[-60:]
    peak_i = int(np.argmax(w.values))
    peak = float(w.iloc[peak_i])
    after = w.iloc[peak_i:]
    trough_i = int(np.argmin(after.values))
    trough = float(after.iloc[trough_i])
    drawdown = trough / peak - 1.0
    state = {"state": "NO_SIGNAL", "peak_date": str(w.index[peak_i].date()), "drawdown_from_peak": num(drawdown),
             "current_vs_peak": num(float(c.iloc[-1]) / peak - 1.0)}
    if drawdown > -CORRECTION_PCT:
        return state
    low_pos = len(c) - len(after) + trough_i          # 스윙로우의 전체 인덱스
    rally = c.iloc[low_pos + 1:]
    state.update(state="CORRECTION", swing_low=num(trough, 2), swing_low_date=str(c.index[low_pos].date()))
    if rally.empty:
        return state
    if float(rally.min()) < trough:                    # 스윙로우 이탈 → 랠리 실패(새 바닥 탐색)
        state["state"] = "RALLY_FAILED"
        return state
    day = len(rally)
    state.update(state="RALLY_ATTEMPT" if day < FTD_WINDOW[0] else "FTD_WINDOW", rally_day=day)
    for k in range(low_pos + 1, len(c)):
        d = k - low_pos
        if d < FTD_WINDOW[0] or d > FTD_WINDOW[1]:
            continue
        gain = float(c.iloc[k] / c.iloc[k - 1] - 1.0)
        if gain >= FTD_MIN_GAIN and float(v.iloc[k]) > float(v.iloc[k - 1]):
            ftd_low = float(lo.iloc[k])
            invalid = bool((c.iloc[k + 1:] < ftd_low).any())
            state.update(state="FTD_INVALIDATED" if invalid else "FTD_CONFIRMED", ftd_date=str(c.index[k].date()),
                         ftd_day=d, ftd_gain=num(gain), ftd_low=num(ftd_low, 2), sessions_since_ftd=len(c) - 1 - k)
            break
    return state


def universe_breadth(prices: pd.DataFrame) -> dict:
    """선도주 악화 체크(Minervini 류): 유니버스 내 20/50/200MA 위 비율, 52주 신고가·신저가 비율, 20일 상대강도 분포."""
    above = {20: [], 50: [], 200: []}
    nh, nl, n = 0, 0, 0
    for t in prices.columns:
        s = prices[t].dropna()
        if len(s) < 200:
            continue
        n += 1
        last = float(s.iloc[-1])
        for k in above:
            above[k].append(float(last > s.iloc[-k:].mean()))
        w = s.iloc[-252:]
        nh += int(last >= float(w.max()) * 0.98)
        nl += int(last <= float(w.min()) * 1.02)
    if not n:
        return {}
    return {"pct_above_20ma": num(np.mean(above[20])), "pct_above_50ma": num(np.mean(above[50])),
            "pct_above_200ma": num(np.mean(above[200])), "pct_near_52w_high": num(nh / n), "pct_near_52w_low": num(nl / n),
            "n": n}


def market_stage(prices: pd.DataFrame, index_ohlcv: dict, macro: dict) -> dict:
    out = {"indices": {}, "breadth": universe_breadth(prices)}
    for sym, d in (index_ohlcv or {}).items():
        try:
            out["indices"][sym] = {"distribution": distribution_days(d), "ftd": follow_through(d)}
        except Exception as e:
            out["indices"][sym] = {"error": str(e)}
    risks = [x["distribution"]["risk"] for x in out["indices"].values() if "distribution" in x]
    order = ["NORMAL", "CAUTION", "HIGH", "SEVERE"]
    out["distribution_risk"] = max(risks, key=order.index) if risks else None
    m = macro or {}
    try:   # 방어(필수소비재·유틸·헬스) vs 경기(기술·임의소비) 1개월 상대수익 — 양수면 방어 로테이션
        dfn = np.mean([m[k]["chg_1m"] for k in ("sector_cons_staples", "sector_utilities", "sector_health")])
        cyc = np.mean([m[k]["chg_1m"] for k in ("sector_tech", "sector_cons_disc")])
        out["defensive_vs_cyclical_1m"] = num(dfn - cyc)
    except (KeyError, TypeError):
        out["defensive_vs_cyclical_1m"] = None
    return out


# ── 조립 ─────────────────────────────────────────────────────────────────────
def candidate_pool(prices, lookback, pool, prev_weights):
    mom = F.momentum(prices, lookback=lookback, skip=21).iloc[-1].dropna().sort_values(ascending=False)
    return list(dict.fromkeys(list(mom.head(pool).index) + [s for s in prev_weights if s in prices.columns]))


def days_to(date_str, as_of):
    try:
        return (datetime.fromisoformat(str(date_str)).date() - as_of).days
    except (TypeError, ValueError):
        return None


def build_daily_packet(prices, pool, prev_weights, top_n, *, with_news=True, with_earnings=True,
                       with_macro=True, with_charts=True, images=None):
    """images: dict(symbol→png bytes) 를 채워 돌려준다(with_charts). 외부 조회 실패는 로그 후 결측."""
    prev_weights = prev_weights or {}
    as_of = prices.index[-1].date()
    end = str(as_of + timedelta(days=1))
    above = [float(prices[t].dropna().iloc[-1] > prices[t].dropna().iloc[-200:].mean())
             for t in prices.columns if len(prices[t].dropna()) >= 200]
    try:
        snap = fetch_fundamentals(pool)
    except Exception as e:
        _log.warning("펀더 스냅샷 실패: %s", e)
        snap = None
    rows, gaps = [], []
    for t in pool:
        s = prices[t].dropna()
        if s.empty:
            continue
        row = {"symbol": t, **price_features(s), "prev_weight": num(prev_weights.get(t, 0.0))}
        if snap is not None and t in snap.index:
            row.update({c: num(snap.loc[t, c]) if c in snap.columns else None for c in FUNDA_COLS})
        if with_charts:
            try:
                ohlc = fetch_ohlc(t, "2022-01-01", end)
                row["chart"] = chart_features(ohlc)
                if images is not None:
                    from llm.charts import render_chart_png
                    images[t] = render_chart_png(ohlc, t)
            except Exception as e:
                gaps.append(f"chart:{t}:{e}")
        if with_earnings:
            try:
                e = fetch_earnings(t)
                row["earnings"] = {**e, "days_to_earnings": days_to(e.get("next_earnings"), as_of)}
            except Exception as e:
                gaps.append(f"earnings:{t}:{e}")
        if with_news:
            try:
                row["news"] = fetch_news(t)
            except Exception as e:
                gaps.append(f"news:{t}:{e}")
        rows.append(row)
    packet = {"as_of": str(as_of), "limits": {"max_names": int(top_n), "max_weight": MAX_WEIGHT},
              "breadth_above_200ma": num(np.mean(above)) if above else None,
              "prev_weights": {k: num(v) for k, v in prev_weights.items()},
              "candidates": rows, "data_gaps": gaps[:50]}
    if with_macro:
        try:
            packet["macro"] = macro_features(fetch_macro_closes(MACRO.keys()))
        except Exception as e:
            packet["macro"] = None
            packet["data_gaps"].append(f"macro:{e}")
        try:
            packet["market_stage"] = market_stage(prices, fetch_index_ohlcv(), packet.get("macro"))
        except Exception as e:
            packet["market_stage"] = None
            packet["data_gaps"].append(f"market_stage:{e}")
    return packet


# ── 장중 패킷 ────────────────────────────────────────────────────────────────
def fetch_intraday_bars(symbols) -> dict:
    """당일 1분봉(yfinance, 정규장) → {sym: DataFrame[Open High Low Close Volume]}. 배치 1호출."""
    import yfinance as yf
    df = yf.download(list(symbols), period="1d", interval="1m", progress=False, auto_adjust=True,
                     prepost=False, group_by="ticker", threads=True)
    out = {}
    for s in symbols:
        try:
            d = df[s] if isinstance(df.columns, pd.MultiIndex) else df
            d = d.dropna(subset=["Close"])
            if len(d):
                out[s] = d
        except (KeyError, TypeError):
            continue
    return out


def intraday_stats(bars: pd.DataFrame, prev_close, adv20=None, elapsed_frac=None) -> dict:
    o, h, l, c, v = (float(bars["Open"].iloc[0]), float(bars["High"].max()), float(bars["Low"].min()),
                     float(bars["Close"].iloc[-1]), float(bars["Volume"].sum()))
    vwap = float((bars["Close"] * bars["Volume"]).sum() / v) if v > 0 else None
    rel = num(v / (adv20 * elapsed_frac)) if adv20 and elapsed_frac else None
    return {"open": num(o, 2), "high": num(h, 2), "low": num(l, 2), "last": num(c, 2), "vwap": num(vwap, 2),
            "chg_from_prev_close": num(c / prev_close - 1.0) if prev_close else None,
            "chg_from_open": num(c / o - 1.0), "range_pos": num((c - l) / (h - l)) if h > l else None,
            "rel_volume": rel, "bars": int(len(bars)), "last_bar": str(bars.index[-1])}
