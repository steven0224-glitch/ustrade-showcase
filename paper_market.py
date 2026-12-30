"""Raw executable observations, separate from adjusted research price panels.

Minute bars are a delayed execution proxy, not exchange quotes. Stale/missing
bars fail closed. See https://ranaroussi.github.io/yfinance/reference/api/yfinance.Ticker.history.html
"""
from datetime import datetime, timedelta, timezone
import math


def utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if hasattr(value, "to_pydatetime"):
        value = value.to_pydatetime()
    if value.tzinfo is None:
        raise ValueError("Quote timestamp must include timezone")
    return value.astimezone(timezone.utc)


def toss_spot():
    """평가 폴백용 토스 스팟 함수 — 첫 호출 때 1회 연결, 연결 실패면 같은 인스턴스에선 재시도 없이 같은 사유로 실패."""
    state = {}

    def spot(symbol):
        if "client" not in state:
            try:
                from broker.toss_quote import TossQuoteClient
                client = TossQuoteClient()
                client.connect()
                state["client"] = client
            except Exception as exc:
                state.update(client=None, error=exc)
        if state["client"] is None:
            raise state["error"]
        return state["client"].last(symbol)
    return spot


class RawMarket:
    def __init__(self, now_fn=None, history_fn=None, spot_fn=None):
        self.now = now_fn or (lambda: datetime.now(timezone.utc))
        self.history = history_fn or self._history
        self.spot = spot_fn
        self.cache = {}

    @staticmethod
    def _history(symbol, **kwargs):
        import yfinance as yf
        return yf.Ticker(symbol).history(auto_adjust=False, actions=True, **kwargs)

    def quote(self, symbol, max_age=180):
        """max_age: 체결용 기본 180초(피드 지연 시 체결 보류). 보유 평가(mark)는 ATO·L 같은 저거래 종목의
        무체결 분봉 공백이 흔해 15분까지 허용 — 180초로 평가하면 장중 내내 invalid↔recovered 왕복(2026-10-08)."""
        now = self.now()
        key = (symbol, int(now.timestamp() // 60))
        if key not in self.cache:
            df = self.history(symbol, period="1d", interval="1m", prepost=False)
            # A minute timestamp is its START. Only completed minutes are eligible.
            df = df[[utc(t) + timedelta(minutes=1) <= now for t in df.index]]
            if df.empty:
                raise ValueError(f"{symbol}: no completed raw minute")
            ts = utc(df.index[-1])
            row = df.iloc[-1]
            price, volume = float(row["Close"]), float(row["Volume"])
            if not math.isfinite(price) or price <= 0 or not math.isfinite(volume) or volume < 0:
                raise ValueError(f"{symbol}: invalid price/volume")
            self.cache[key] = {"last": price, "timestamp": ts.isoformat(), "volume": volume,
                               "source": "yfinance_raw_completed_minute"}
        result = self.cache[key]
        age = (now - utc(result["timestamp"])).total_seconds()
        if not 0 <= age <= max_age:
            raise ValueError(f"{symbol}: stale raw minute ({age:.0f}s)")
        return dict(result)

    def mark(self, symbol, max_age=900):
        """보유 평가(mark) 전용 — 완성 분봉이 없거나 max_age 초과면 실시간 스팟으로 대체. 체결(quote)엔 쓰지 않는다.
        2026-11-18 ET 10:51~마감 yfinance 1분봉이 전 종목 동시 정체(토스 스팟은 정상) → 13장부 평가 5시간 invalid."""
        try:
            return self.quote(symbol, max_age=max_age)
        except Exception as exc:  # 정체(ValueError)뿐 아니라 피드 예외(네트워크·레이트리밋·컬럼 결측)도 폴백
            if self.spot is None:
                raise
            reason = f"{type(exc).__name__}: {exc}" if not isinstance(exc, ValueError) else str(exc)
        now = self.now()
        key = ("spot", symbol, int(now.timestamp() // 60))
        if key not in self.cache:
            try:
                last = float(self.spot(symbol))
                if not math.isfinite(last) or last <= 0:
                    raise ValueError(f"invalid spot ({last})")
                # shortcut: 토스 현재가엔 체결 시각이 없어 조회 시각을 쓴다 — 응답에 시각 필드가 생기면 그것으로 교체.
                self.cache[key] = {"last": last, "timestamp": now.isoformat(), "source": "toss_spot_fallback"}
            except Exception as exc:
                # 실패도 같은 분 동안 캐시 — 13장부가 같은 종목마다 토스 재시도·대기를 반복하지 않게.
                self.cache[key] = f"spot fallback failed: {type(exc).__name__}: {exc}"
        if isinstance(self.cache[key], str):
            raise ValueError(f"{reason}; {self.cache[key]}")
        return {**self.cache[key], "fallback_reason": reason}

    def close(self, symbol, session):
        from calendar_util import _schedule
        import pandas as pd
        d = pd.Timestamp(session).date()
        df = self.history(symbol, start=str(d), end=str(d + timedelta(days=1)), interval="1d")
        rows = df[[t.date() == d for t in df.index]]
        if rows.empty:
            raise ValueError(f"{symbol}: no raw close for {session}")
        schedule = _schedule(d, d)
        close = utc(schedule["market_close"].iloc[0])
        if close > self.now():
            raise ValueError("Session not yet closed")
        return {"last": float(rows["Close"].iloc[-1]), "timestamp": close.isoformat(),
                "source": "yfinance_raw_daily_close"}

    def actions(self, symbol, start, end):
        df = self.history(symbol, start=str(start), end=str(end + timedelta(days=1)), interval="1d")
        if df.empty:
            raise ValueError(f"{symbol}: corporate action data unavailable")
        out = []
        for ts, row in df.iterrows():
            d = ts.date()
            if not start < d <= end:
                continue
            split, dividend = float(row.get("Stock Splits", 0)), float(row.get("Dividends", 0))
            if not all(math.isfinite(x) and x >= 0 for x in (split, dividend)):
                raise ValueError(f"{symbol}: invalid corporate action")
            if split or dividend:
                out.append({"action_id": f"{symbol}:{d}:{split}:{dividend}", "symbol": symbol,
                            "split_ratio": split or 1, "dividend_per_share": dividend})
        return out
