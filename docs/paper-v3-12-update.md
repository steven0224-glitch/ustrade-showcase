# paper-v3-12 — 장중 평가 시세 폴백 (전 장부 범프)

사용자 승인(2026-11-19): 텔레그램 경보 "invalid_valuation … stale raw minute (14019s)" 원인 수정 후 범프.
v3-11 장부(T0 2026-11-15, 11-17·11-18 두 세션)는 `experiments/paper-v3-11` 에 그대로 보존한다. NAV 를 이어 붙이지 않는다.

## 사건

- 2026-11-18 ET 10:51(15:51Z)부터 마감까지 VM 이 받은 yfinance 1분봉(`period=1d, interval=1m`)이 **전 종목 동시에**
  10:51 봉에서 멈췄다. AAPL·NVDA 같은 대형주도 같았다. 11-19 에 다시 받으면 그날 390봉이 모두 있다 → 장중 피드 정체.
- 같은 시각 장중 루프(chartist)는 토스 실시간 시세로 COIN·AMAT 을 정상 매매했다 → 토스 피드는 살아 있었다.
- 결과: 13장부 중 11장부의 장중 평가가 16:10Z~20:55Z 약 58회 invalid. 21:00Z 이후 종가 평가는 정상 → 일일 NAV 손상 없음.
- 별개로 매 거래일 개장 40초 뒤 첫 틱(14:30:40Z)이 `no completed raw minute` 로 `run_error` + invalid 평가를 남기고
  5분 뒤 회복 경보를 냈다(v3-6~v3-11 매일 1건).

## 수정 (해시 집합 변경)

| 결함 | 수정 | 파일 |
|---|---|---|
| 평가용 분봉이 멈추면 대체 수단 없이 장중 내내 invalid | `RawMarket.mark()` — 완성 분봉이 없거나 900초 초과면 토스 스팟으로 평가, `source="toss_spot_fallback"`·`fallback_reason` 기록. 체결용 `quote()`(180초)는 불변 | `paper_market.py`, `paper_workflow.py`, `tools/paper_service.py` |
| 개장 첫 1분에 집행을 시도해 `run_error` | `minutes_since_open < 1` 이면 queued 유지 | `paper_workflow.py` |

- 토스 연결은 첫 폴백 때 1회만 시도, 실패하면 그 틱 동안 재시도 없이 원래 사유 + 폴백 실패 사유로 invalid(fail-closed 유지).
- 토스 현재가엔 체결 시각이 없어 조회 시각을 timestamp 로 쓴다(코드 `shortcut:` 주석).
- 저거래 보유종목(L·FRT·ATO 등)이 15분 넘게 무체결이면 이제 invalid 대신 토스 스팟으로 평가된다.

## 검증

- `tools/run_tests.py` 전 스위트 PASS(VM 사본). `tests/tests_paper_workflow.py` 에 mark 폴백·체결 불사용·폴백 실패·개장 첫 1분 queued 단언 추가.
- 새 T0 = VM 이 `experiments/paper-v3-12` manifest 를 처음 만든 시각.
