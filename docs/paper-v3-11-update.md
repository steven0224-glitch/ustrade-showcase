# paper-v3-11 — 2026-11-16 페르소나 점검 결함 수정 (전 장부 범프)

사용자 지시(2026-11-16): 12개 페르소나 점검에서 확인된 결함을 고치고 자체 검토 후 push.
v3-10 장부(T0 2026-10-29, 약 2.4주)는 `experiments/paper-v3-10` 에 그대로 보존한다. NAV 를 이어 붙이지 않는다.

## 범프 사유 (해시 집합 변경)

| 결함 | 수정 | 파일 |
|---|---|---|
| 장중 루프가 `runs.jsonl` 을 backups=1 로 회전해 일1런이 쌓은 `.1` 을 덮어씀 — wood 10-29~11-04 저널 소실 | `runs.jsonl` 은 append_run 과 같은 backups=24 | `run_intraday.py` |
| 일일손실 킬스위치 다음날 baseline 이 전일 종가가 아니라 전일 진입창 자산 — 11-06 rdcf·oneil 하루 늦은 트립 | 마감 후 종가 valuation 에서 `KillSwitch.mark_close` 로 baseline 갱신(toss 경로 불변) | `broker/guardrail.py`, `paper_workflow.py` |
| 빈 선정이면 레짐을 판정하지 않아 레짐 OFF 여도 보유 유지 | 빈 선정에도 레짐 판정. OFF=청산, ON=보유(STRAT-3), 판정 실패=보유 | `live_engine.py` |
| rdcf `val_degraded` 가 구조적 평가 불가(적자 FCF)까지 셈 | `val_unvaluable` 로 분리 집계. degraded 판정 규칙은 불변 | `live_select_canslim_rdcf.py` |

## opus 만 영향 (llm/)

- 패킷·응답 원문을 `decisions/<as_of>-packet.json` 으로 분리 — runs 행 ~65KB → 수 KB.
- 장중 슬롯 모델 호출 실패 시 같은 세션·슬롯 재호출에서 최대 2회 재시도(실제 재기동 스케줄은 없음 — 후속).
- 프롬프트에 실현 노출 ≈ exposure_intent × 0.945 명시(alloc 값 불변).

## 남은 것 (이번 범위 밖)

- 일일손실 check 가 진입창 실행에서만 돈다(11-05 rdcf 일중 -7.34% 미트립 같은 맹점).
- 일1런(`paper_workflow.py`) 모델 호출 실패 재시도.
- 12주 판정창·A/B 종료일(HOUSE.md "종료일 불변" 규칙과의 관계), oneil 계열 20% 정지 정책, wood 대조군, chartist 비용 기하.

## 검증

- `tools/run_tests.py` ALL 22 SUITES PASS, 신규 `tests/test_audit_*.py` 12 passed(수정 전 코드에서 실패 확인).
- 새 T0 = VM 이 `experiments/paper-v3-11` manifest 를 처음 만든 시각. 12주 종료일은 그 시각 기준으로 등록한다.
