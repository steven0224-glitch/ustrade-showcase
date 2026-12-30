"""x_watch.py — X(트위터) 계정 신규 포스트에서 티커를 뽑아 텔레그램으로 보내는 **자문 전용** 감시기.

⚠️ 이 스크립트는 매매루프와 완전히 분리돼 있다. 주문을 내지 않고, 저널(runs.jsonl)에 쓰지 않고,
   선정 로직·킬스위치·§B 실험 어디에도 손대지 않는다. 출력은 사람이 읽는 텔레그램 메시지 하나뿐이다.
   외부 텍스트가 매매 결정을 직접 조종하는 경로를 만들지 않기 위한 의도적 설계다 —
   LLM/외부 시그널은 advisory, 주문은 결정론 루프만(글로벌 아키텍처 규약).

설정 (환경변수):
  X_BEARER_TOKEN      필수. 없으면 아무것도 안 하고 rc 0 로 종료(휴면 배포).
  X_WATCH_USER_ID     감시 대상 X 유저 수치 id. 기본 = @aleabitoreddit (아래 상수).
  X_WATCH_LABEL       메시지에 붙는 표시명. 기본 = 계정 핸들.
  TELEGRAM_*          notify.py 와 공유.

상태: STATE_DIR/x_watch.json 의 since_id — 같은 포스트를 두 번 보내지 않는다.

  python tools/x_watch.py             # 정상 실행(신규분만 발송)
  python tools/x_watch.py --dry-run   # 발송 없이 stdout 으로 미리보기, since_id 미전진
  python tools/x_watch.py --selftest  # 네트워크·키 없이 파싱 로직 검증

exit code: 0 = 정상(신규 0건 포함) · 1 = 조회 실패(알림 발송함)
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # 프로젝트 루트

from paths import STATE_DIR
from notify import notify
from universe import UNIVERSES

# @aleabitoreddit — 2026-08-14 확인(공개·인증, 팔로워 ~1.0M). 계정이 바뀌면 env 로 덮는다.
_DEFAULT_USER_ID = "1940360837547565056"
_DEFAULT_LABEL = "@aleabitoreddit"

_STATE = STATE_DIR / "x_watch.json"
_API = "https://api.x.com/2/users/{uid}/tweets"
_FIRST_RUN_LIMIT = 10       # since_id 없는 첫 런은 소량만 — 읽기 크레딧·메시지 폭주 차단
_MAX_RESULTS = 100
_TG_LIMIT = 3500            # 텔레그램 4096자 하드리밋 아래로 여유

# 대문자 2~5글자면 뭐든 티커처럼 보인다. cashtag($NVDA)가 아닌 맨몸 토큰은 유니버스에
# 실재하는 심볼일 때만 채택하고, 그중에서도 일반 단어로 더 자주 쓰이는 것은 여기서 뺀다.
# (예: AI = C3.ai 티커이자 이 계정 bio 에 박혀 있는 단어. $AI 로 쓰면 cashtag 경로로 잡힌다.)
_BARE_BLOCKLIST = {
    "AI", "IT", "US", "EV", "CEO", "CFO", "ETF", "EPS", "IPO", "GPU", "CPU", "API",
    "NFA", "DYOR", "TAM", "YOY", "QOQ", "FY", "PC", "OK", "USD", "SEC", "FED", "CPI",
    "HBM", "ASIC", "LLM", "RAM", "SSD", "OEM", "ODM", "R&D", "CES", "GTC", "AWS",
}

_CASHTAG = re.compile(r"\$([A-Z]{1,5})\b")
_BARE = re.compile(r"\b([A-Z]{2,5})\b")


def _known_symbols() -> set:
    """유니버스 전 바스켓 합집합 — 맨몸 대문자 토큰의 티커 판정 사전."""
    out = set()
    for syms in UNIVERSES.values():
        out.update(syms)
    return out


def extract_tickers(text: str, known: set) -> list:
    """cashtag 우선 + 유니버스에 실재하는 맨몸 심볼. 등장 순서 유지, 중복 제거."""
    found = []
    for m in _CASHTAG.finditer(text or ""):
        sym = m.group(1)
        if sym not in found:
            found.append(sym)
    for m in _BARE.finditer(text or ""):
        sym = m.group(1)
        if sym in known and sym not in _BARE_BLOCKLIST and sym not in found:
            found.append(sym)
    return found


def _load_since() -> str:
    try:
        return str(json.loads(_STATE.read_text(encoding="utf-8")).get("since_id") or "")
    except Exception:
        return ""


def _save_since(since_id: str):
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        _STATE.write_text(json.dumps({"since_id": str(since_id)}), encoding="utf-8")
    except Exception:
        pass    # 상태 저장 실패 = 다음 런에 중복 발송. 시끄럽지만 무해 — 자문 채널이라 fail-open.


def fetch(uid: str, token: str, since_id: str) -> list:
    """신규 포스트를 오래된 것부터 반환. 실패 시 예외를 올린다(호출부가 알림으로 표면화)."""
    import requests
    params = {"tweet.fields": "created_at", "exclude": "replies,retweets",
              "max_results": _MAX_RESULTS if since_id else _FIRST_RUN_LIMIT}
    if since_id:
        params["since_id"] = since_id
    r = requests.get(_API.format(uid=uid), params=params,
                     headers={"Authorization": f"Bearer {token}"}, timeout=20)
    if not r.ok:
        raise RuntimeError(f"HTTP {r.status_code} {r.text[:200]}")
    return list(reversed(r.json().get("data") or []))


def compose(posts: list, label: str, known: set) -> tuple:
    """(메시지, 전체티커목록). 포스트가 없으면 (None, [])."""
    if not posts:
        return None, []
    lines, all_tk = [], []
    for p in posts:
        tk = extract_tickers(p.get("text", ""), known)
        for s in tk:
            if s not in all_tk:
                all_tk.append(s)
        body = " ".join((p.get("text") or "").split())[:140]
        when = (p.get("created_at") or "")[11:16]
        lines.append(f"• {('/'.join(tk) + ' — ') if tk else ''}{body} ({when}Z)")
    head = f"🐦 [X 자문] {label} 신규 {len(posts)}건"
    if all_tk:
        head += f" · 티커 {', '.join(all_tk)}"
    msg = head + "\n" + "\n".join(lines) + "\n— 자문 전용. 자동주문 없음."
    return msg[:_TG_LIMIT], all_tk


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="발송 없이 stdout 미리보기, since_id 미전진")
    ap.add_argument("--selftest", action="store_true", help="네트워크·키 없이 파싱 검증")
    args = ap.parse_args()

    if args.selftest:
        return selftest()

    token = os.environ.get("X_BEARER_TOKEN")
    if not token:
        print("X_BEARER_TOKEN 미설정 — 휴면 상태로 종료(정상).")
        return 0

    uid = os.environ.get("X_WATCH_USER_ID") or _DEFAULT_USER_ID
    label = os.environ.get("X_WATCH_LABEL") or _DEFAULT_LABEL
    since = _load_since()
    try:
        posts = fetch(uid, token, since)
    except Exception as e:
        notify(f"⚠️ [X 자문] {label} 조회 실패 — {e!r}", "warn")
        return 1

    msg, _ = compose(posts, label, _known_symbols())
    if msg is None:
        print(f"신규 0건 (since_id={since or 'none'}).")
        return 0
    if args.dry_run:
        print(msg)
        return 0
    notify(msg, "info")
    _save_since(posts[-1]["id"])
    return 0


def selftest() -> int:
    known = _known_symbols()
    assert "NVDA" in known and "AVGO" in known

    # cashtag 는 유니버스 밖이어도 채택 (TSM 은 어느 바스켓에도 없다)
    assert extract_tickers("$TSM capacity tight", known) == ["TSM"], "cashtag 미채택"
    # 맨몸 심볼은 유니버스에 있을 때만
    assert extract_tickers("NVDA and AVGO ramp", known) == ["NVDA", "AVGO"], "맨몸 심볼 미채택"
    assert extract_tickers("ZZZZ is not real", known) == [], "미지 토큰 오채택"
    # 블록리스트 — 맨몸 AI 는 버리고 cashtag $AI 는 살린다
    assert extract_tickers("AI capex up", known) == [], "블록리스트 누수"
    assert extract_tickers("$AI capex up", known) == ["AI"], "cashtag 가 블록리스트에 먹힘"
    # 중복 제거 + 등장 순서
    assert extract_tickers("$NVDA then NVDA then AMD", known) == ["NVDA", "AMD"], "중복/순서 깨짐"

    msg, tk = compose([{"id": "2", "text": "$NVDA up", "created_at": "2026-08-14T13:05:00.000Z"}],
                      "@x", known)
    assert tk == ["NVDA"] and "NVDA" in msg and "자동주문 없음" in msg, "메시지 조립 실패"
    assert compose([], "@x", known) == (None, []), "빈 입력이 메시지를 만듦"

    print("x_watch selftest PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
