"""Claude API 호출·비용 장부 (opus 페르소나 공용 — 일1런·장중이 같은 월 예산을 쓴다).

키는 env ANTHROPIC_API_KEY(VM Machine env, git 밖). anthropic SDK 는 call_claude 안에서 지연 import —
SDK 없는 환경에서도 레지스트리·테스트 import 가 가능하도록.
"""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

MODEL = "claude-opus-5-6"
EFFORT = "high"
MAX_TOKENS = 8000
# Opus 5.6 공식 요율 $/MTok (2026-12, 5.5 와 동일). 캐시 생성은 1.25×, 캐시 읽기 0.05×(실제 $0.20).
PRICE_PER_MTOK = {"input_tokens": 4.0, "output_tokens": 20.0,
                  "cache_read_input_tokens": 0.20, "cache_creation_input_tokens": 5.0}


CALL_FAILED = "모델 호출 실패"   # decide() 호출 예외 사유 접두 — 장중이 재시도 대상 판별에 씀(2026-11-16)


def monthly_cap() -> float:
    return float(os.environ.get("USTRADE_OPUS_MONTHLY_USD") or 80.0)


def usage_cost(usage: dict) -> float:
    return round(sum(float((usage or {}).get(k) or 0) * p / 1e6 for k, p in PRICE_PER_MTOK.items()), 6)


def month_spend(ledger: Path, now=None) -> float:
    now = now or datetime.now(timezone.utc)
    key = now.strftime("%Y-%m")
    total = 0.0
    if ledger.exists():
        for line in ledger.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if str(rec.get("ts", "")).startswith(key):
                total += float(rec.get("cost_usd") or 0)
    return round(total, 6)


def append_usage(ledger: Path, rec: dict):
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with open(ledger, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def ledger_path(state_dir) -> Path:
    if state_dir:
        return Path(state_dir) / "opus_usage.jsonl"
    from paths import cache_base
    return cache_base() / "opus_usage.jsonl"


def image_block(png_bytes: bytes) -> dict:
    import base64
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                        "data": base64.standard_b64encode(png_bytes).decode("ascii")}}


def call_claude(system: str, blocks: list, schema: dict, max_tokens: int = MAX_TOKENS) -> dict:
    """1회 호출 → {text, usage, model, request_id, stop_reason}. blocks = user content 블록 리스트
    (text·image). 출력은 JSON 스키마 강제(output_config.format), thinking 은 adaptive 상시(Opus 5.6)."""
    import anthropic
    client = anthropic.Anthropic(timeout=300.0, max_retries=2)
    resp = client.messages.create(
        model=MODEL, max_tokens=max_tokens, system=system,
        output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": schema}},
        messages=[{"role": "user", "content": blocks}],
    )
    text = next((b.text for b in resp.content if b.type == "text"), "")
    usage = resp.usage.to_dict() if hasattr(resp.usage, "to_dict") else dict(resp.usage)
    return {"text": text, "usage": usage, "model": resp.model,
            "request_id": getattr(resp, "_request_id", None), "stop_reason": resp.stop_reason}


def decide(system, blocks, schema, *, ledger: Path, now=None, client_call=None, as_of="", kind="daily"):
    """예산 검사 → 호출 → 장부 적재 → JSON 파싱. 반환 (decision|None, info). 실패는 전부 info["reason"] 에
    남기고 decision None — 호출측이 '보유 유지' 로 처리한다(폴백 없음)."""
    client_call = client_call or call_claude
    now = now or datetime.now(timezone.utc)
    info = {"model": MODEL, "kind": kind, "usage": None, "cost_usd": 0.0, "reason": None,
            "month_spend_usd": month_spend(ledger, now)}
    if info["month_spend_usd"] >= monthly_cap():
        info["reason"] = f"월 예산 소진 ${info['month_spend_usd']:.2f} ≥ 캡 ${monthly_cap():.2f} — 호출 생략, 보유 유지"
        return None, info
    try:
        resp = client_call(system, blocks, schema)
    except Exception as e:   # 네트워크·인증·레이트리밋 — 폴백 없이 보류
        info["reason"] = f"{CALL_FAILED}: {type(e).__name__}: {e}"
        return None, info
    usage = resp.get("usage") or {}
    info.update(usage=usage, cost_usd=usage_cost(usage), request_id=resp.get("request_id"),
                model=resp.get("model") or MODEL, stop_reason=resp.get("stop_reason"),
                response_text=resp.get("text"))
    append_usage(ledger, {"ts": now.isoformat(), "as_of": as_of, "kind": kind, "model": info["model"],
                          "usage": usage, "cost_usd": info["cost_usd"], "request_id": info.get("request_id")})
    info["month_spend_usd"] = round(info["month_spend_usd"] + info["cost_usd"], 6)
    if resp.get("stop_reason") not in (None, "end_turn", "stop_sequence"):
        info["reason"] = f"모델 비정상 종료 stop_reason={resp.get('stop_reason')} — 보유 유지"
        return None, info
    try:
        decision = json.loads(resp.get("text") or "")
        if not isinstance(decision, dict):
            raise ValueError("JSON 객체 아님")
    except ValueError as e:
        info["reason"] = f"모델 출력 파싱 실패: {e}"
        return None, info
    info["decision"] = decision
    return decision, info
