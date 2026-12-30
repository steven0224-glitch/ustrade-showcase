"""일1런 선정 — Opus 가 패킷(가격·차트·펀더·뉴스·실적·거시 + 차트 PNG)을 읽고 종목·비중 결정.

계약: `select(prices, ...) → (weights, info)` — 다른 `live_select_*` 와 동일. 모델은 **무엇을** 살지만 정한다;
사이징(vol-target)·레짐·킬스위치·GuardedBroker 는 코드. 실패·예산 소진은 폴백 없이 빈 weights → skip(보유 유지).

shortcut: 모델이 '전량 현금' 을 표현할 수 없다(빈 picks = 보유 유지). 현금화는 레짐 게이트 몫.
"""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from llm import client as C
from llm import packet as P
from logsetup import get_logger

_log = get_logger("llm.daily")

SYSTEM = """당신은 미국 대형주 롱온리 페이퍼 포트폴리오의 매니저다. 거래일마다 1회, 아래 사용자 메시지의 데이터 패킷과 차트 이미지만 근거로 다음 세션의 목표 포트폴리오를 정한다.

패킷 구성: 후보별 가격파생(수익률·52주근접·200MA비·변동성), chart(MA 정렬·20일 지지/저항·ATR·상대거래량·갭·고점 이후 경과), 펀더(yfinance), earnings(다음 실적일·D-day·컨센서스), news(최근 3일 헤드라인), previous_decision(직전 결정의 시장관·픽 테제·태그·무효화 조건), macro(지수·VIX·금리·달러·유가·신용·섹터 ETF 수익률), market_stage(SPY·QQQ 분산일 d5/d15/d25·위험등급, O'Neil 랠리/FTD 상태, 유니버스 20/50/200MA 위 비율·52주 신고가/신저가 비율, 방어 vs 경기 섹터 1개월 상대수익), breadth, prev_weights(현재 실제 보유 비중), data_gaps(조회 실패 목록). 차트 이미지는 후보별 120세션 일봉+MA20/50/200+거래량.

규칙:
- 후보(pool)에 있는 종목만 고른다. 패킷·이미지에 없는 종목·숫자·뉴스를 지어내지 않는다. 사전지식은 보조 근거일 뿐이며 패킷과 충돌하면 패킷이 옳다. data_gaps 에 있는 항목은 '모름' 으로 다룬다.
- 종목 수는 max_names 이하, 비중 합은 1.0 이하, 단일 종목 max_weight 이하. 레버리지·공매도 없음.
- 사이징·변동성 조절·시장 레짐·손실 한도는 별도 코드가 적용한다. 당신은 종목과 상대 비중만 정한다.
- 실적 발표 D-3 이내 종목은 신규 진입하지 않는다(보유 중이면 유지·축소는 가능). 실적 직후 갭은 뉴스·차트로 판단.
- 회전은 비용이다. prev_weight 가 있는 종목은 테제가 깨졌거나 명백히 우월한 대안이 있을 때만 뺀다. 종목을 picks 에서 빼면 매도다.
- previous_decision 에 직전 결정의 테제·무효화 조건이 있다. 보유 종목을 빼거나 비중을 크게 바꾸면 thesis 첫 문장에 "직전 대비 무엇이 달라졌는지"(무효화 조건 충족 여부)를 적는다. 달라진 게 없으면 유지한다.
- invalidation: 픽마다 이 테제가 틀렸다고 판단할 관측 가능한 조건 한 줄(가격 레벨·지표·이벤트). 다음날 당신에게 되돌아간다.
- picks 를 비우면 '현 보유 유지' 로 처리된다(청산이 아니다).
- market_stage 는 환경 인식용 체크리스트다 — 특정 방법론을 강제하지 않는다. 다만 분산일 누적·FTD 상태·브레드스·로테이션을 읽고 전체 노출을 어느 정도 가져갈지(비중 합·종목 수) market_view 에 한 문장으로 밝혀라.
- thesis 는 한국어 두세 문장, 패킷의 수치·차트·뉴스 근거를 인용한다. tag 는 그 테제의 주된 근거 하나. market_view 는 macro·market_stage·breadth 로 본 시장 판단 두세 문장.
- scores: pool 전 종목에 0~100 매력도 점수(선정 안 한 종목 포함). 거래엔 쓰이지 않고 사후 평가용이다.
- exposure_intent: 시장 단계로 본 총노출(주식 비중) 0.30~1.00. picks 의 weight 는 종목 간 상대비중으로 쓰고(합 1.0), 코드가 exposure_intent 를 곱해 나머지를 현금으로 둔다. 체결 단계에서 전 페르소나 공통 현금 버퍼(alloc 0.95 × (1−fee_reserve 0.005))가 한 번 더 곱해지므로 실현 노출 ≈ exposure_intent × 0.945 이다(1.00 → 약 0.945). 0.30 미만·1.00 초과는 그 경계로 잘린다.
- 과거 수익률이 높다는 사실만으로 계속 오른다고 보지 않는다(외삽 금지). 패킷에 없는 애널리스트 의견·목표가를 기억에서 끌어오지 않는다.
- confidence 는 0~1.

출력은 지정된 JSON 스키마만."""

THESIS_TAGS = ("momentum", "earnings", "value", "news_catalyst", "macro_sector", "mean_reversion", "quality", "other")
# 총노출 권한(2026-10-29 사용자 결정): picks 비중은 상대비중(합 1 로 정규화), exposure_intent 를 곱해 현금 비중을 모델이 정한다.
# 하한 0.30 — 롱온리 주식 페르소나 정체성 유지, 전량 현금은 레짐 게이트(SPY 200MA) 몫. FINSABER(arXiv 2505.07078)의
# "LLM 은 강세장에서 과도하게 보수적" 관찰 방어. 상한 1.00 — 레버리지 없음. 결측·비정상이면 1.0(스케일 없음).
# 실현 노출 ≈ exposure_intent × 0.945(executor 의 alloc 0.95 × (1−fee_reserve 0.005), 전 페르소나 공통 의도된 현금 버퍼 — 2026-11-16 프롬프트에 명시).
EXPOSURE_MIN, EXPOSURE_MAX = 0.30, 1.00

SCHEMA = {
    "type": "object",
    "properties": {
        "market_view": {"type": "string"},
        "picks": {"type": "array", "items": {
            "type": "object",
            "properties": {"symbol": {"type": "string"}, "weight": {"type": "number"}, "thesis": {"type": "string"},
                           "tag": {"type": "string", "enum": list(THESIS_TAGS)},
                           "invalidation": {"type": "string"}},   # 이 테제가 틀렸다고 볼 관측 조건 — 다음날 패킷으로 되돌아간다
            "required": ["symbol", "weight", "thesis", "tag", "invalidation"], "additionalProperties": False}},
        # pool 전원 0~100 점수 — 선정 5종만으로는 선별력(rank IC)을 잴 수 없다(문헌조사 2026-10-29 평가 지침). 거래엔 미사용.
        "scores": {"type": "array", "items": {
            "type": "object", "properties": {"symbol": {"type": "string"}, "score": {"type": "number"}},
            "required": ["symbol", "score"], "additionalProperties": False}},
        "exposure_intent": {"type": "number"},
        "confidence": {"type": "number"},
    },
    "required": ["market_view", "picks", "scores", "exposure_intent", "confidence"],
    "additionalProperties": False,
}


def exposure_of(decision: dict) -> float:
    e = P.num(decision.get("exposure_intent"))
    return 1.0 if e is None else min(max(e, EXPOSURE_MIN), EXPOSURE_MAX)


def sanitize(decision: dict, pool, top_n: int):
    """모델 출력 → weights. pool 밖·비양수·중복 제거, 상위 top_n, 합 1 정규화 후 단일 캡(초과분은 현금),
    마지막에 exposure_intent(0.30~1.00) 를 곱한다 — 모델의 현금 비중 권한. 캡은 exposure 곱 *전* 상대비중 기준(0.40×exposure 가
    실제 상한). 정규화 뒤에 캡을 거는 이유: 앞에 걸면 재정규화가 캡을 되돌린다(2종목 0.9/0.5 → 0.5/0.5)."""
    picks, dropped, seen = {}, [], set()
    for p in decision.get("picks") or []:
        if not isinstance(p, dict):
            continue
        sym = str(p.get("symbol", "")).upper().strip()
        w = P.num(p.get("weight"))
        if sym not in pool or sym in seen or w is None or w <= 0:
            dropped.append({"symbol": sym, "weight": p.get("weight"), "why": "pool 밖·중복·비양수"})
            continue
        seen.add(sym)
        picks[sym] = w
    ranked = sorted(picks.items(), key=lambda kv: -kv[1])
    for sym, w in ranked[top_n:]:
        dropped.append({"symbol": sym, "weight": w, "why": f"top_n {top_n} 초과"})
    kept = dict(ranked[:top_n])
    total = sum(kept.values())
    exposure = exposure_of(decision)
    weights = {s: min(w / total, P.MAX_WEIGHT) * exposure for s, w in kept.items()} if total > 0 else {}
    return weights, dropped


def previous_decision(state_dir):
    """직전 일1런 결정(decisions/<세션>.json 중 최신)의 시장관·픽 테제·태그·무효화 조건 — 번복 억제용(실무자·문헌 공통 지적).
    state_dir 는 <home>/state; 아카이브는 <home>/decisions. 없으면 None."""
    if not state_dir:
        return None
    try:
        import json as _json
        from pathlib import Path
        files = sorted(p for p in (Path(state_dir).parent / "decisions").glob("????-??-??.json"))
        if not files:
            return None
        d = _json.loads(files[-1].read_text(encoding="utf-8"))
        dec = (d.get("selection") or {}).get("decision") or {}
        return {"session": d.get("signal_session"), "market_view": dec.get("market_view"),
                "exposure_intent": dec.get("exposure_intent"), "confidence": dec.get("confidence"),
                "picks": [{k: p.get(k) for k in ("symbol", "weight", "tag", "thesis", "invalidation")}
                          for p in dec.get("picks") or [] if isinstance(p, dict)]}
    except Exception as e:
        _log.warning("직전 결정 읽기 실패: %s", e)
        return None


def _spill(info, packet, state_dir):
    """패킷·응답 원문(~65KB)을 selection 에 두면 runs.jsonl queued 행마다 반복 기록돼 25×5MB 회전이 ~8일치뿐이다(2026-11-16).
    원문은 decisions/<as_of>-packet.json 으로 떼고 selection 엔 경로·요약만 남긴다(일1런 아카이브 `<세션>.json` glob 과 이름이 겹치지 않음).
    shortcut: 운영 배치(<home>/state) 밖(임시·테스트 state_dir)이거나 쓰기 실패면 원문을 인라인으로 유지, 원문 유실 방지."""
    if not state_dir or Path(state_dir).name != "state":
        info["packet"] = packet
        return
    resp = info.get("response_text")
    raw = json.dumps(packet, ensure_ascii=False, sort_keys=True)
    name = f"{packet['as_of']}-packet.json"
    try:
        from experiment import atomic_json
        atomic_json(Path(state_dir).parent / "decisions" / name,
                    {"as_of": packet["as_of"], "prompt_hash": info.get("prompt_hash"), "packet": packet, "response_text": resp})
    except Exception as e:
        _log.warning("패킷 원문 분리 저장 실패, 인라인 유지: %s", e)
        info["packet"] = packet
        return
    info.pop("response_text", None)
    info["packet_file"] = f"decisions/{name}"
    info["packet_summary"] = {"candidates": len(packet.get("candidates") or []), "packet_bytes": len(raw.encode("utf-8")),
                              "packet_sha": hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16],
                              "response_chars": len(resp or "")}


def user_blocks(packet: dict, images: dict) -> list:
    blocks = [{"type": "text", "text": "데이터 패킷(JSON). 다음 세션 목표 포트폴리오를 스키마대로 출력하라.\n"
                                       + json.dumps(packet, ensure_ascii=False, sort_keys=True)}]
    for sym, png in images.items():
        blocks.append({"type": "text", "text": f"차트: {sym}"})
        blocks.append(C.image_block(png))
    return blocks


def select(prices, lookback=126, top_n=5, pool=30, prev_weights=None, state_dir=None,
           client_call=None, now=None, with_charts=True, **_):
    """Opus 판단형 선택 → (weights, info). min_margin/max_pe 등 공통 kwargs 는 받되 미사용(스크린은 모델 몫)."""
    now = now or datetime.now(timezone.utc)
    ledger = C.ledger_path(state_dir)
    prev_weights = {k: float(v) for k, v in (prev_weights or {}).items() if k in prices.columns}
    cand = P.candidate_pool(prices, lookback, pool, prev_weights)
    info = {"model": C.MODEL, "pool": cand, "prev_weights": prev_weights, "weights_raw": {}, "dropped": [],
            "reason": None, "usage": None, "cost_usd": 0.0, "month_spend_usd": C.month_spend(ledger, now)}
    if not cand:
        info["reason"] = "후보 공집합(모멘텀 계산 불가)"
        return {}, info
    if info["month_spend_usd"] >= C.monthly_cap():   # 패킷(네트워크 조회) 전에 예산부터 — 헛조회 방지
        info["reason"] = f"월 예산 소진 ${info['month_spend_usd']:.2f} ≥ 캡 ${C.monthly_cap():.2f} — 호출 생략, 보유 유지"
        _log.warning(info["reason"])
        return {}, info

    images = {} if with_charts else None
    packet = P.build_daily_packet(prices, cand, prev_weights, top_n, with_charts=with_charts, images=images)
    packet["previous_decision"] = previous_decision(state_dir)
    images = images or {}
    blocks = user_blocks(packet, images)
    info["images"] = sorted(images)
    info["prompt_hash"] = hashlib.sha256((SYSTEM + blocks[0]["text"]).encode()).hexdigest()[:16]

    decision, dinfo = C.decide(SYSTEM, blocks, SCHEMA, ledger=ledger, now=now, client_call=client_call,
                               as_of=packet["as_of"], kind="daily")
    info.update({k: v for k, v in dinfo.items() if k != "kind"})
    _spill(info, packet, state_dir)
    if decision is None:
        _log.error(info["reason"])
        return {}, info
    weights, dropped = sanitize(decision, set(cand), top_n)
    info["weights_raw"] = {p.get("symbol"): p.get("weight") for p in decision.get("picks") or [] if isinstance(p, dict)}
    info["exposure_intent"] = decision.get("exposure_intent")
    info["exposure_applied"] = exposure_of(decision)
    info["tags"] = {p.get("symbol"): p.get("tag") for p in decision.get("picks") or [] if isinstance(p, dict)}
    info["scores"] = {x.get("symbol"): x.get("score") for x in decision.get("scores") or [] if isinstance(x, dict)}
    info["dropped"] = dropped
    if not weights:
        info["reason"] = "모델 picks 비어있음 — 보유 유지"
    return weights, info
