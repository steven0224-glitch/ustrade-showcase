"""PaperBroker — 모의체결. 라이브 경로 전체를 토스 없이 dry-run 검증.

시장가 체결 시 스프레드+슬리피지 반영(낙관적 mid 체결 방지), 지정가는 교차 시 체결.
현금/포지션 인메모리 추적. price_fn(symbol)->float 주입 (결정론적 테스트). 미주입 시
yfinance 최근 종가. ※현금은 float — 장기 다수 리밸런스 시 미세 드리프트 가능(실거래
전환 시 Decimal 권장).
"""
import copy
from datetime import datetime, timezone
import uuid
import math
from typing import Callable, Optional

from .base import (BaseBroker, AccountInfo, Position, Quote, Order, OrderRequest,
                   OrderStatus, OrderType, Side, floor_qty)


class PaperBroker(BaseBroker):
    name = "paper"

    def __init__(self, cash: float = 100000.0, price_fn: Optional[Callable[[str], float]] = None,
                 commission: float = 0.0005, spread: float = 0.0005, slippage: float = 0.0005,
                 state_file=None, free_below: float = 10.0, *,
                 max_quote_age_seconds=None, participation_rate=None):
        self._state_file = state_file   # 설정 시 현금·포지션 디스크 영속 → 다일 진화(스케줄 재실행 간 책 유지)
        self._cash = cash
        self._positions: dict = {}   # symbol -> Position
        self._orders: dict = {}      # order_id -> Order
        self._last_px: dict = {}     # symbol -> 마지막 성공 시세 (호가공백 시 equity 폴백 — 원가 avg 보다 시장 현실 반영)
        self._price_fn = price_fn or self._yf_price
        self._commission = commission
        self._free_below = free_below  # 명목 이 값 이하 거래는 수수료 무료(소액 면제, 토스 정책)
        self._spread = spread        # 호가 스프레드 (bid/ask = mid ∓ spread/2)
        self._slippage = slippage    # 시장가 추가 슬리피지 (체결 불리 방향)
        self._load_error = None
        self._revision = 0
        self._transactions = []
        self._journal_base = None
        self._quote_meta = {}
        self._last_px_ts = {}
        self._liquidity_used = {}
        self._corporate_action_ids = []
        self._max_quote_age_seconds = max_quote_age_seconds
        self._participation_rate = participation_rate
        if max_quote_age_seconds is not None and (not math.isfinite(max_quote_age_seconds) or max_quote_age_seconds <= 0):
            raise ValueError("max_quote_age_seconds must be positive")
        if participation_rate is not None and not 0 < participation_rate <= 1:
            raise ValueError("participation_rate must be in (0, 1]")
        if state_file:
            self._load(raise_on_error=False)  # legacy constructor compatibility; callers reload under lock

    # --- 연결 (모의: no-op) ---
    def connect(self) -> None:
        pass

    def disconnect(self) -> None:
        pass

    # --- 시세 ---
    @staticmethod
    def _yf_price(symbol: str) -> float:
        import data
        from datetime import date
        df = data.load(symbol, "2024-01-01", str(date.today()))
        return float(df["Close"].iloc[-1])

    def _fee(self, notional: float) -> float:
        """거래 수수료 — 명목 $free_below 이하는 무료(소액 면제), 초과는 명목×commission."""
        return 0.0 if notional <= self._free_below else notional * self._commission

    def get_quote(self, symbol: str) -> Quote:
        """Accept scalar, Quote, or {last, bid?, ask?, timestamp?, volume?}.

        timestamp is UTC Unix seconds or an ISO 8601 timestamp with timezone.
        volume is shares available for that timestamp, not daily cumulative volume.
        """
        raw = self._price_fn(symbol)
        meta = raw if isinstance(raw, dict) else vars(raw) if isinstance(raw, Quote) else {"last": raw}
        p = float(meta["last"])
        half = self._spread / 2.0
        bid, ask = float(meta.get("bid", p * (1 - half))), float(meta.get("ask", p * (1 + half)))
        if not all(math.isfinite(v) and v > 0 for v in (p, bid, ask)) or bid > ask:
            raise ValueError(f"{symbol} invalid quote: last={p}, bid={bid}, ask={ask}")
        timestamp = meta.get("timestamp")
        if isinstance(timestamp, str):
            parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError("quote timestamp must include timezone")
            timestamp = parsed.timestamp()
        if timestamp is not None:
            timestamp = float(timestamp)
            if not math.isfinite(timestamp):
                raise ValueError("invalid quote timestamp")
        if self._max_quote_age_seconds is not None:
            age = datetime.now(timezone.utc).timestamp() - timestamp if timestamp is not None else float("inf")
            if age < -5 or age > self._max_quote_age_seconds:
                raise ValueError(f"{symbol} stale/missing/future quote timestamp")
        self._quote_meta[symbol] = {"timestamp": timestamp, "volume": meta.get("volume")}
        self._last_px[symbol] = p
        self._last_px_ts[symbol] = timestamp
        return Quote(symbol=symbol, last=p, bid=bid, ask=ask)

    # --- 계좌/포지션 ---
    def get_positions(self) -> list:
        return list(self._positions.values())

    def get_account(self) -> AccountInfo:
        mkt = 0.0
        for sym, pos in self._positions.items():
            try:
                px = self.get_quote(sym).last
            except Exception:
                # 시세 조회 불가(영속 보유가 당일 패널서 빠짐·장중 호가공백 등) → *마지막 성공 시세* 폴백.
                # 원가(avg) 직행은 폭락+호가공백(같은 부하로 상관발생) 시 equity 를 원가로 과대평가해
                # 일중손실 halt(eq<=day_start*(1-loss))를 정확히 필요한 순간 억제 → 마지막 실거래가로
                # 시장 현실 반영(halt 정상 발화). 한 번도 못 받은 종목만 최후로 평단(crash·책동결 방지).
                lp = self._last_px.get(sym)
                px = lp if (lp and lp > 0) else pos.avg_price
            mkt += pos.qty * px
        equity = self._cash + mkt
        return AccountInfo(cash=self._cash, equity=equity, buying_power=self._cash)

    # --- 주문 ---
    def place_order(self, req: OrderRequest) -> Order:
        order = Order(order_id=f"paper-{uuid.uuid4().hex}", request=req)

        def reject(message):
            order.status, order.message = OrderStatus.REJECTED, message
            self._orders[order.order_id] = order
            return order

        amount = getattr(req, "amount", None)
        if req.side not in (Side.BUY, Side.SELL) or req.order_type not in (OrderType.MARKET, OrderType.LIMIT):
            return reject("invalid side/order type")
        value = amount if amount is not None else req.qty
        if not math.isfinite(float(value)) or float(value) <= 0 or (amount is not None and req.side != Side.BUY):
            return reject("invalid order quantity/amount")
        # Missing quotes never authorize execution, including liquidation.
        quote = self.get_quote(req.symbol)
        if req.order_type == OrderType.MARKET:
            fill = quote.ask * (1 + self._slippage) if req.side == Side.BUY else quote.bid * (1 - self._slippage)
        else:
            if req.limit_price is None or not math.isfinite(req.limit_price) or req.limit_price <= 0:
                return reject("invalid limit price")
            crosses = quote.ask <= req.limit_price if req.side == Side.BUY else quote.bid >= req.limit_price
            if not crosses:
                order.status, order.message = OrderStatus.SUBMITTED, "지정가 미교차 — 대기"
                self._orders[order.order_id] = order
                return order
            fill = min(quote.ask, req.limit_price) if req.side == Side.BUY else max(quote.bid, req.limit_price)
        if not math.isfinite(fill) or fill <= 0:
            return reject("invalid fill price")
        requested_qty = floor_qty(float(amount) / fill if amount is not None else float(req.qty))
        qty = requested_qty
        if qty <= 0:
            return reject("소수주 최소단위 미달")
        liquidity = None
        if self._participation_rate is not None:
            meta = self._quote_meta[req.symbol]
            volume, stamp = meta["volume"], meta["timestamp"]
            if volume is None or stamp is None or not math.isfinite(float(volume)) or float(volume) < 0:
                raise ValueError(f"{req.symbol} participation requires timestamp and nonnegative volume")
            prior = self._liquidity_used.get(req.symbol, {})
            used = prior.get("qty", 0) if prior.get("timestamp") == stamp else 0
            qty = min(qty, floor_qty(max(0, float(volume) * self._participation_rate - used)))
            if qty <= 0:
                order.paper_liquidity_limited = True
                order.execution_complete = True
                return reject("quote liquidity exhausted")
            liquidity = {"timestamp": stamp, "qty": used + qty}
        cost, fee = qty * fill, self._fee(qty * fill)
        if req.side == Side.BUY and self._cash < cost + fee:
            return reject("현금부족")
        pos = self._positions.get(req.symbol)
        if req.side == Side.SELL and (pos is None or pos.qty + 1e-9 < qty):
            return reject("보유수량 부족")
        signed_qty = qty if req.side == Side.BUY else -qty
        cash_delta = -(cost + fee) if req.side == Side.BUY else cost - fee
        self._commit({"kind": "fill", "order_id": order.order_id, "symbol": req.symbol,
                      "side": Side(req.side).value, "qty": qty, "price": fill, "fee": fee,
                      "cash_delta": cash_delta, "reason": req.reason}, signed_qty, liquidity)
        order.status = OrderStatus.PARTIAL if qty < requested_qty else OrderStatus.FILLED
        order.filled_qty, order.avg_fill_price = qty, fill
        order.fee = fee
        order.execution_complete = True
        if order.status == OrderStatus.PARTIAL:
            order.paper_liquidity_limited = True
            order.message = "liquidity cap; remainder requires a new order"
        self._orders[order.order_id] = order
        return order

    def _book_snapshot(self):
        return {"revision": self._revision, "cash": self._cash,
                "positions": [{"symbol": s, "qty": pos.qty, "avg_price": pos.avg_price}
                              for s, pos in sorted(self._positions.items())]}

    def _commit(self, record, signed_qty=0, liquidity=None, corporate_position=None):
        # Caller holds the existing account lock for multi-process read/modify/write.
        if self._load_error is not None:
            raise ValueError("corrupt persisted book; restore and reload before trading")
        before = copy.deepcopy((self._cash, self._positions, self._revision,
                                self._transactions, self._journal_base, self._liquidity_used, self._corporate_action_ids, self._last_px))
        try:
            if self._journal_base is None:
                self._journal_base = self._book_snapshot()
            self._cash += record["cash_delta"]
            if record["kind"] == "corporate_action":
                if corporate_position is not None:
                    self._positions[record["symbol"]] = corporate_position
                self._corporate_action_ids.append(record["action_id"])
                if record["symbol"] in self._last_px:
                    self._last_px[record["symbol"]] /= record["split_ratio"]
            if signed_qty:
                self._apply_fill(record["symbol"], signed_qty, record["price"])
            if liquidity is not None:
                self._liquidity_used[record["symbol"]] = liquidity
            self._revision += 1
            record = dict(record, revision=self._revision, ts=datetime.now(timezone.utc).isoformat(),
                          after=self._book_snapshot())
            self._transactions.append(record)
            # ponytail: last 1000 atomic checkpoints; external run journal retains older reporting history.
            if len(self._transactions) > 1000:
                self._journal_base = self._transactions.pop(0)["after"]
            self._save()
        except Exception:
            (self._cash, self._positions, self._revision, self._transactions,
             self._journal_base, self._liquidity_used, self._corporate_action_ids, self._last_px) = before
            raise

    def _apply_fill(self, symbol: str, signed_qty: float, price: float):
        pos = self._positions.get(symbol)
        if pos is None:
            if signed_qty > 0:
                self._positions[symbol] = Position(symbol, floor_qty(signed_qty), price)   # 신규 보유수량 2자리 절사(정책)
        else:
            new_qty = pos.qty + signed_qty
            if new_qty <= 1e-9:
                del self._positions[symbol]
            elif signed_qty > 0:  # 추가매수 → 평단 갱신 (평단은 절사前 실수량 가중, 보유수량만 절사)
                pos.avg_price = (pos.avg_price * pos.qty + price * signed_qty) / new_qty
                pos.qty = floor_qty(new_qty)   # 책 보유수량 2자리 절사 — float 누적꼬리(예 83.20+41.32=124.51999999) 제거 → 매도·표시가 2dp 정책 준수
            else:  # 일부매도 → 평단 유지
                pos.qty = floor_qty(new_qty)   # 부분매도 잔량도 2자리 절사(다음 전량청산·표시가 정책 준수)

    def _save(self):
        """현금·포지션을 state_file 에 원자적·내구적 저장 (다일 진화). state_file 없으면 no-op.
        실패는 호출자까지 전파해 미영속 체결을 성공으로 반환하지 않는다."""
        if not self._state_file:
            return
        import json
        import os
        import sys
        from pathlib import Path
        p = Path(self._state_file)
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            data = dict(self._book_snapshot(), schema_version=2,
                        transactions=self._transactions, journal_base=self._journal_base,
                        last_prices=self._last_px, last_price_timestamps=self._last_px_ts,
                        liquidity_used=self._liquidity_used, corporate_action_ids=self._corporate_action_ids)
            tmp = f"{p}.{os.getpid()}.tmp"   # per-pid tmp — 동시저장 충돌 방지
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, allow_nan=False)   # NaN/Inf 직렬화 차단(fail-fast) — 손상값 디스크 기록 방지
                f.flush()
                os.fsync(f.fileno())          # 디스크 반영 보장 — 전원차단 시 빈/잘린 파일 방지(guardrail 패턴)
            from paths import atomic_replace
            if not atomic_replace(tmp, str(p)):   # 교체 실패 시 tmp 정리됨
                raise OSError(f"paper book atomic replacement failed: {p}")
        except Exception as e:
            try:
                os.remove(tmp)               # 쓰기 도중 실패 → orphan tmp 정리
            except (OSError, NameError):
                pass
            raise OSError(f"paper book save failed: {p}") from e

    def reload(self):
        """디스크 책으로 인메모리 재동기화 — 공유책(일1런↔장중루프) 임계구역서 read-modify-write 용.
        다른 프로세스(run_live)가 책을 바꿨으면 흡수. state_file 없으면 no-op.
        파일 존재+로드실패(파싱/검증 오류)는 raise — 호출자가 stale 인메모리인지 *알 수 없는* 상태를
        삼키지 않고 fail-closed 판단하게 한다(run_intraday._on_bar/eod_flatten 의 기존 분기가 받음).
        파일 부재(fresh 시작)는 raise 안 함 — _load 가 존재검사 후 조기 return 이라 자동 보장."""
        if self._state_file:
            self._load(raise_on_error=True)

    def credit_cash(self, amount: float):
        """외부 현금 입금(배당 등) — 체결 경로와 분리, 즉시 영속. 양수·유한값만(손상값 차단)."""
        import math
        a = float(amount)
        if not math.isfinite(a) or a <= 0:
            raise ValueError(f"비정상 입금액 {amount!r}")
        self._commit({"kind": "credit", "cash_delta": a})

    def apply_corporate_action(self, action_id: str, symbol: str, split_ratio=1.0, dividend_per_share=0.0):
        """Exactly once under the account lock; dividend uses post-split shares.

        Non-centish split quantities require explicit cash-in-lieu processing,
        so reject them instead of silently deleting fractional entitlement.
        """
        if not action_id or not symbol:
            raise ValueError("action_id and symbol required")
        ratio, dividend = float(split_ratio), float(dividend_per_share)
        if not math.isfinite(ratio) or ratio <= 0 or not math.isfinite(dividend) or dividend < 0:
            raise ValueError("invalid corporate action")
        if action_id in self._corporate_action_ids:
            return False
        pos = self._positions.get(symbol)
        adjusted = None
        qty = 0.0
        if pos is not None:
            qty = pos.qty * ratio
            if abs(qty - floor_qty(qty)) > 1e-7:
                raise ValueError("split requires cash-in-lieu reconciliation")
            adjusted = Position(symbol, floor_qty(qty), pos.avg_price / ratio)
        self._commit({"kind": "corporate_action", "action_id": action_id, "symbol": symbol,
                      "split_ratio": ratio, "dividend_per_share": dividend,
                      "cash_delta": qty * dividend}, corporate_position=adjusted)
        return True

    def _load(self, raise_on_error: bool = True):
        """All-or-nothing load; strict reload rejects corruption before trading."""
        import json
        import sys
        from pathlib import Path
        p = Path(self._state_file)
        if not p.exists():
            return
        try:
            import math
            data = json.loads(p.read_text(encoding="utf-8"))
            new_cash = float(data["cash"])
            if not math.isfinite(new_cash):
                raise ValueError(f"non-finite cash {new_cash}")     # NaN/Inf 손상 책 거부(시드 유지)
            new_pos = {}
            for d in data.get("positions", []):
                q, ap = float(d["qty"]), float(d["avg_price"])
                if not (math.isfinite(q) and math.isfinite(ap)) or q <= 0 or ap <= 0:
                    raise ValueError(f"비정상 포지션 {d.get('symbol')}: qty={q} avg={ap}")
                fq = floor_qty(q)                       # 기존 >2dp 책 로드 시 즉시 2자리 정규화(정책)
                if fq <= 0:
                    continue                            # 0.01주 미만 legacy dust → 개별 드롭(책 거부 아님)
                new_pos[d["symbol"]] = Position(d["symbol"], fq, ap)
            # 전부 검증·파싱 성공 후에야 원자적 대입(all-or-nothing) — 중간 실패 시 cash 만 바뀌고 보유
            # 증발하는 정합붕괴 방지. 비유한/음수는 손상으로 보고 시드 유지(intraday_guard._load 패턴).
            revision = data.get("revision", 0)
            if type(revision) is not int or revision < 0:
                raise ValueError("invalid book revision")
            transactions = data.get("transactions", [])
            base = data.get("journal_base")
            if not isinstance(transactions, list) or len(transactions) > 1000:
                raise ValueError("invalid transaction checkpoints")
            if transactions:
                previous = base["revision"]
                for transaction in transactions:
                    if transaction["revision"] != previous + 1:
                        raise ValueError("transaction revision gap")
                    previous += 1
                expected = {"revision": revision, "cash": new_cash,
                            "positions": [{"symbol": s, "qty": p.qty, "avg_price": p.avg_price}
                                          for s, p in sorted(new_pos.items())]}
                if transactions[-1]["after"] != expected:
                    raise ValueError("book and transaction checkpoint disagree")
            elif revision:
                raise ValueError("missing transaction checkpoints")
            last_prices = {s: float(v) for s, v in data.get("last_prices", {}).items()}
            if any(not math.isfinite(v) or v <= 0 for v in last_prices.values()):
                raise ValueError("invalid persisted mark")
            self._cash, self._positions = new_cash, new_pos
            self._revision, self._transactions, self._journal_base = revision, transactions, base
            self._last_px = last_prices
            self._last_px_ts = data.get("last_price_timestamps", {})
            self._liquidity_used = data.get("liquidity_used", {})
            self._corporate_action_ids = data.get("corporate_action_ids", [])
            self._load_error = None
        except Exception as e:
            self._load_error = str(e)
            if raise_on_error:
                raise ValueError(f"paper book is corrupt; restore/reconcile before trading: {p}") from e
            print(f"[paper] 책 로드 실패(시드 유지) {p}: {e!r}", file=sys.stderr)

    def cancel_order(self, order_id: str) -> bool:
        o = self._orders.get(order_id)
        if o and o.status == OrderStatus.SUBMITTED:
            o.status = OrderStatus.CANCELLED
            return True
        return False

    def get_order(self, order_id: str) -> Order:
        return self._orders[order_id]
