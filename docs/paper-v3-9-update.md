# paper-v3-9 — 2026-10-29 `opus` 확장: 뉴스·실적·거시·차트 + 장중 깨우기 2회 + `llm/` 분리

사용자 승인(2026-10-29, v3-8 당일): 패킷 확장 + 장중 2회를 한 번에 범프, opus 코드 `llm/` 분리, 차트는 수치+이미지,
장중 권한은 pool 내 신규 진입까지.

## 구조

```
live_select_opus.py  ──→ llm/daily.py     일1런 선정(패킷·PNG → Opus → 위생)
run_opus_intraday.py ──→ llm/intraday.py  장중 깨우기(슬롯 대기 → 패킷 → Opus → 계획 검증 → 집행)
                         llm/packet.py    가격파생·차트 수치·펀더·뉴스·실적·거시·장중 통계 (fetch_* 몽키패치 가능)
                         llm/charts.py    120세션 일봉 PNG(matplotlib Agg, 640×360)
                         llm/client.py    Opus 5.5 호출(JSON 스키마·이미지 블록)·비용 장부·월 캡
```

- `experiment.llm_identity()` = `llm/**/*.py` 해시. `"llm": True` 페르소나(opus) manifest 에만 `llm_source_hash` 로 기록,
  드리프트 시 opus 만 거부. `code_identity()`(루트·broker·strategies·engines) 는 불변 — 루트 진입점 2개는 얇아서 안 바뀐다.
  → 이후 프롬프트·데이터 소스 개선은 opus 장부만 새 실험, 나머지 12장부는 계속.

## 일1런 패킷(후보 30종)

| 블록 | 내용 | 출처 |
|---|---|---|
| 가격파생 | close, r_1m/3m/6m/12m, hi52_prox, ma200_ratio, vol63 | 가격 패널 |
| chart | MA20/50/200 정렬, 가격 vs MA, ATR14%, 20일 지지/저항·거리, 5일 상대거래량, 마지막 갭, 52주 고점 이후 세션 | `data.load` OHLCV(캐시 공유) |
| 이미지 | 종목당 120세션 캔들+MA+거래량 PNG(≈300토큰/장) | `llm/charts.py` |
| 펀더 | pe ps pb net_margin roe roic debt_equity fcf_yield earnings_yield div_yield market_cap | `fmp_factors.snapshot`(yfinance) |
| earnings | 다음 실적일·D-day·EPS/매출 컨센서스 | yfinance `calendar`(lxml 불요) |
| news | 최근 3일 헤드라인 5건(제목·출처·시각) | Google News RSS(키 없음) |
| macro | S&P500·나스닥·VIX·10Y·달러·유가·금·HYG/IEF·섹터 ETF 11종의 1d/1m/3m·200MA 여부 | yfinance 배치 1호출 |
| 기타 | breadth_above_200ma, prev_weights(**실보유**, `paper_workflow.book_weights`), limits, data_gaps | |

조회 실패는 `data_gaps` 에 적고 진행(결측=null, 프롬프트가 "모름" 으로 다루라 지시). 예산 캡은 조회 **전**에 검사.
프롬프트 추가 규칙: 실적 D-3 이내 신규 진입 금지(보유 유지·축소 가능).

## 장중 깨우기 (`llm/intraday.py`)

- 슬롯 10:30·15:30 ET(`personas.opus.llm_intraday`). VM 태스크 `ustrade-opus-{1030,1530}` 가 14:00·19:00 UTC 에 띄우고
  파이썬이 ET 슬롯까지 대기(EST 전환 시 1.5h 대기, 최대 3h) → 정규장 아니면 skip.
- 패킷: positions(수량·평단·현재가·미실현·비중), daily_decision(아침 결정·테제·시장관), candidates(pool∪보유의 당일 시가·고저·
  현재가·VWAP·전일종가/시가 대비·장중 위치 + 보유·픽 종목 당일 뉴스 3건), indices(S&P500·VIX), limits(남은 거래수·현금·캡).
- 결정 스키마: actions[{symbol, action: HOLD|TRIM|EXIT|BUY, fraction, target_weight, thesis}]. 기본 HOLD — 조정 근거 4가지만.
- 검증(`plan_actions`): candidates 밖 탈락, TRIM/EXIT 는 보유만, BUY 목표비중 ≤ 0.40, 종목 수 ≤ top_n(목표비중 작은 신규부터 탈락).
  매도 먼저, 매수 나중.
- 집행(`execute`): 주문마다 `IntradayGuard.allow`(회전 6건/일·일중손실 5%·단일 40% 체결후비중·min-hold 15분) →
  `GuardedBroker`(킬스위치) → `PaperBroker`(참여율 1%, 시세 180초). BUY 금액 = min(목표−보유, 현금×0.95, 캡 여유). PARTIAL 은
  체결분 기록. 저널 `logs/intraday.jsonl`(대시보드 피드 필드 + slot·status) → 같은 세션 일일 리밸런스 재시도는
  `intraday_owns_session` 으로 보류(기존 규칙).
- 멱등: `decisions/<세션>-intraday-<HHMM>.json` 존재 시 already_ran. 책 락은 일1런과 같은 `run.lock`(LockBusy 면 1분×10 재시도).
- `meta.intraday` 는 **설정하지 않는다** — 1분봉 루프(`run_intraday`)·`require_intraday` 5분 신선도 감시 대상이 아니다.
- `--dry-run --no-wait`: 패킷·모델 호출만, 주문 0 (장외 검증용).

## 비용

일1런 ≈ 20k 입력(텍스트) + 9k(이미지 30장) + 1.5k 출력 ≈ $0.15. 장중 ≈ 8k+0.6k ≈ $0.05 × 2. 하루 ≈ $0.25, 월 ≈ $5~6.
월 캡 $80(`USTRADE_OPUS_MONTHLY_USD`) 은 일1런·장중 공유(`state/opus_usage.jsonl`, kind 로 구분).

## 한계

- 전량 현금 지시 불가(빈 picks = 보유 유지) — 변함없음. 장중 EXIT 로 개별 청산은 가능.
- 뉴스는 헤드라인만(본문 없음). yfinance `Ticker.news` 는 이 환경에서 0건이라 Google RSS 채택.
- 장중 슬롯 사이(예: 11:00~15:30)의 급변은 모델이 못 본다. 보호청산은 없다(일1런 공통 가드·킬스위치만). 더 촘촘한 대응은 슬롯 추가
  = `llm_intraday` 리스트 + 태스크 등록(llm/ 밖 personas.py 변경 → 전 장부 범프 주의).
- 모델 비결정성: 재현은 패킷·응답 원문 보존으로.

## 배포 절차

1. 서명 커밋 → push → `ustrade-autopull`: 게이트 22 스위트 → `requirements_vm.txt` 변경(matplotlib) → pip → 서비스 다음 틱부터 `paper-v3-9`.
2. VM: `powershell -ExecutionPolicy Bypass -File C:\ustrade\tools\setup_opus_intraday.ps1` → 태스크 2종.
3. 검증: `python run_opus_intraday.py --dry-run --no-wait`(장외, 주문 0) → 아카이브·usage 확인. 첫 서비스 틱 → opus 결정에
   `packet.macro`·`news`·`images` 30. 10:30 ET 슬롯 → `decisions/<세션>-intraday-1030.json`.

## 완료 증거

- 로컬: `tests/tests_opus.py` 45/45(패킷·PNG·위생·예산·실패모드·book_weights·llm 해시·장중 슬롯/계획/집행/가드/저널/멱등),
  전체 게이트 ALL 22 SUITES PASS.
- VM 배포(2026-10-29 02:38~02:46 UTC): 커밋 `59b9560` 서명 검증 → **첫 autopull 은 게이트가 pip 전에 돌아 `matplotlib` 부재로
  실패·롤백**(`lessons/2026-10-29-ustrade-autopull-gate-runs-before-pip.md`) → VM 에 `pip install matplotlib==3.10.9` 선행 후
  재트리거 → ALL 22 SUITES PASS → 12장부 `experiments/paper-v3-9` manifest(opus 에만 `llm_source_hash`).
  `ustrade-opus-{1030,1530}` 등록(트리거 14:00·19:00 UTC).
- 첫 v3-9 일1런(세션 10-28): 입력 36,236 토큰(이미지 30장 포함)·출력 1,928(thinking 711)·**$0.18**, `data_gaps` 0,
  macro·news·earnings·chart 전부 채워짐. 결정 IQV 0.24·A 0.22·VEEV 0.20·NTAP 0.17·MU 0.17 — 테제가 뉴스(Truist 목표가, SK Hynix,
  ServiceNow/Fortinet 실적 여파)·차트(정배열·저항 284.5)·실적 D-day 를 인용. 체결은 10-29 개장 후.
- 장중 dry-run(`--dry-run --no-wait`, 장외): status ok, 주문 0, $0.009. 장외라 pool·보유가 비어 패킷이 얇았다 — 배선(락·manifest·
  호출·아카이브·장부)만 검증. **실패킷 검증은 10-29 14:00 UTC 슬롯 첫 실행**이 권위.
- 미검증: 10-29 개장 체결, 10:30/15:30 ET 슬롯의 실제 조정, 이미지 품질이 결정에 주는 영향(정성).
