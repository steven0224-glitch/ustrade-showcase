# paper-v3-8 — 2026-10-29 `opus` 페르소나 신설

사용자 승인(2026-10-29): Claude Opus 판단형 페르소나 추가, 일1런 전용, 실험 버전 범프 즉시 집행.

## 무엇이 바뀌나

- 새 선정 엔진 `live_select_opus.py` + 페르소나 `opus`(`personas.py`). 다이얼은 `oneil` 과 맞춤(sp500·top_n 5·
  vol_target 0.20·regime_ma 200·fractional·$100k), pool 만 30(oneil 25). 장중 루프 없음.
- 흐름: 모멘텀(126, skip 21) 상위 30 ∪ 직전 결정 보유 → 패킷(가격파생 8항 + yfinance 펀더 11항 + 시장 breadth +
  prev_weights + limits) → `claude-opus-5-5`, `output_config.effort=high`, JSON 스키마 강제(`SCHEMA`) → 위생
  (pool 밖·중복·비양수 제거, 상위 top_n, 합 1 정규화 **후** 단일 캡 0.40 — 초과분은 현금) → 기존 overlay·GuardedBroker.
- 모델은 **무엇을** 살지만 정한다. 사이징·레짐·킬스위치·체결은 다른 엔진과 같은 코드.
- fail-closed: 호출 예외·`stop_reason` 비정상(refusal·max_tokens)·JSON 파싱 실패·빈 picks·월 예산 소진 전부
  빈 weights → `live_engine` **skip(보유 유지)**. 모멘텀 등 다른 엔진으로 폴백하지 않는다(성과 귀속 보존).
- 비용 가드: `state/opus_usage.jsonl` 에 호출마다 토큰·USD 적재(Opus 5.5 요율 입력 $4/M·출력 $20/M·캐시읽기 $0.20/M).
  당월 합 ≥ 캡(기본 $80, env `USTRADE_OPUS_MONTHLY_USD`)이면 호출 생략. 세션당 1호출(decisions 아카이브가 멱등 보장)이라
  평시 월 $3~7 추정 — 캡은 폭주 방어용.
- 저널: 모델 응답 원문·usage·cost·request_id·prompt_hash·패킷·탈락 사유가 `info` → `decisions/<session>.json` 의
  `selection` 에 남는다. "모델이 무엇을 보고 무엇을 답했나" 가 세션별 재구성 가능.
- `live_engine.select_targets(prices, cfg, context=None)` — `paper_workflow` 가 `{prev_weights, state_dir}` 를 넘기고
  opus 엔진만 소비. 다른 엔진 시그니처·동작 불변.
- `experiment.version()` 기본 `paper-v3-8`. 루트 `*.py` 변경으로 `code_identity()` 해시가 바뀌어 13개 장부(§B + 페르소나
  12종) 전부 새 T0. `paper-v3-7`(10-28 1세션) 폴더 보존, 수익률 이어붙이지 않음.
- 의존성 `anthropic==1.17.0`(`requirements_vm.txt`·`requirements.txt`). 모듈 import 는 `call_claude` 안에서 지연 —
  SDK 없는 환경에서도 레지스트리·테스트 import 가능. VM Python 3.14.3 은 SDK 지원 범위(>=3.10, 3.14 분류자 확인).
- 배포 게이트 22 스위트(`tests_opus` 추가: 패킷·위생·예산캡·실패모드·디스패치 23검사, 네트워크 0).

## 한계(알고 둘 것)

- 모델은 '전량 현금' 을 표현할 수 없다(빈 picks = 보유 유지). 현금화는 레짐 게이트 몫. 명시 청산 권한을 주려면
  cash 마커와 `live_engine.skip` 분기 변경 필요(`live_select_opus` 모듈 docstring `shortcut:`).
- prev_weights 는 **직전 결정 비중**이지 실제 보유가 아니다(체결 expired 면 어긋날 수 있음). 패킷에 그렇게 표기.
- 서버측 refusal 폴백(`fallbacks`)은 의도적으로 끔 — 페르소나 정체성 = 단일 모델. 거절은 skip 으로 기록된다.
- 뉴스·실적 일정 등 패킷 밖 정보는 모델이 모른다(프롬프트에 명시). 후속으로 넣으려면 패킷 확장 = 범프 사유.

## 배포 절차 (VM `<vm-host>`)

1. **API 키(사용자가 직접)** — git 밖, Machine env. VM PowerShell(관리자):
   `[Environment]::SetEnvironmentVariable('ANTHROPIC_API_KEY','<키>','Machine')` → `Restart-Service Schedule`
   (SYSTEM 태스크는 부팅/서비스 시작 시점 env 캐시 — HOUSE §6). 키 미설정이면 opus 만 매 세션 "모델 호출 실패:
   AuthenticationError" 로 skip, 다른 장부 무영향.
2. 서명 커밋 → push → `ustrade-autopull`(10분 주기)이 pull → 22 스위트 게이트 → `requirements_vm.txt` 변경 감지 → pip →
   서비스 다음 틱부터 `paper-v3-8`. 게이트 실패 시 자동 롤백.
3. `tools/setup_paper_service.ps1` 재실행 → `USTRADE_PERSONA_HOMES` 에 `C:\ustrade-paper-opus` 추가(대시보드 발견용).
4. 첫 틱 확인: `C:\ustrade-paper-opus\experiments\paper-v3-8\logs\runs.jsonl` 에 `status=queued` + `selection.decision`,
   `state/opus_usage.jsonl` 1행. 나머지 12장부 `experiments/paper-v3-8` 새 manifest.

## 완료 증거

- 로컬(macOS, `~/.venvs/ustrade`): `tests/tests_opus.py` 23/23 · 전체 게이트 **ALL 22 SUITES PASS**(2026-10-29).
  첫 실행은 20/22 였다 — `tests_canslim`·`tests_audit_repairs` 가 A엔진 `engine.funda` 부재로 실패(변경 전 트리에서도 동일).
  A엔진은 리포 **형제 디렉토리**(`live_select_canslim.py:30`)에서 찾으므로 Mac 은 `~/dev/텔레그램_시그널_알리미` →
  OneDrive `Projects/텔레그램_시그널_알리미` 심링크를 두면 통과한다(2026-10-29 생성). VM 게이트가 배포 권위.
- SDK 1.17.0 `messages.create` 가 `output_config`(effort·format) 를 받는 것을 시그니처로 확인(네트워크 호출 없음 —
  실호출 검증은 VM 첫 틱).
