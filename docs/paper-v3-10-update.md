# paper-v3-10 — 2026-10-29 opus 격리 결함 수정 · market_stage · 조사 반영

사용자 결정(2026-10-29): opus 는 자율 판단 유지(방법론 렌즈 고정 안 함), 환경 인식 데이터만 추가. GitHub·논문·스킬·X/Reddit 조사
결과 중 근거 있는 것만 반영.

## 1. 격리 결함 수정 (범프 사유)

v3-9 설계: `llm/` 해시를 opus manifest 에만 기록 → 해시 불일치면 `ensure_manifest` 가 **거부**. 결과는 "opus 만 리셋" 이 아니라
"opus 만 정지"(매 틱 `error`, 수동 버전 범프 전까지). 수정:

- `experiment.version(persona)` — `"llm": True` 페르소나는 `<기본버전>-llm<llm_identity()[:8]>`. `runtime_home(home, persona)` 는
  persona 미지정 시 폴더명 `ustrade-paper-<name>` 에서 유추(`persona_of_home`) → 대시보드·`paper_nav`·`server.py` 무수정 호환.
- 호출측 갱신: `paper_workflow.run`·`tools/paper_service.py`·`llm/intraday.py`·`dashboard/build_data.py`(3곳)·`dashboard/server.py`(1곳).
- 효과: 이후 `llm/` 변경 → opus 만 `experiments/paper-v3-10-llm<새해시>` 에서 $100k 새 장부, 다른 12장부는 `experiments/paper-v3-10`
  유지. 루트·broker·strategies·engines·`tools/paper_service.py` 변경만 전 장부 범프.
- 테스트: `version("opus")` 접미·`version("buffett")` 불변·폴더명 유추·manifest.version 일치(`tests_opus`).

## 2. market_stage 블록 (`llm/packet.py`)

프로젝트 스킬 계산식 이식(FMP → yfinance, `fetch_index_ohlcv("SPY","QQQ")` 6개월):

| 항목 | 규칙 | 출처 스킬 |
|---|---|---|
| 분산일 | 종가 −0.2% 이상 & 거래량 전일 초과. 25세션 만료, 이후 고가가 +5% 면 무효. d5/d15/d25 → NORMAL(≤2)·CAUTION(d25≥3)·HIGH(d25≥5∨d15≥3∨d5≥2)·SEVERE(d25≥6∨d15≥4∨(21EMA/50MA 아래∧d25≥5)) | ibd-distribution-day-monitor |
| FTD | 60세션 고점 대비 −3% 조정 → 스윙로우 → 랠리일 수 → 4~10일차 +1.25%·거래량↑ = FTD_CONFIRMED, FTD 저가 이탈 = INVALIDATED, 스윙로우 이탈 = RALLY_FAILED/새 조정 | follow-through-day-bottom-signal |
| 브레드스 | 유니버스 20/50/200MA 위 비율, 52주 고점 2% 이내·저점 2% 이내 비율 | market-top-detector(선도주 악화) |
| 로테이션 | (필수소비재+유틸+헬스 1m) − (기술+임의소비 1m) | market-top-detector(방어 로테이션) |

실측 2026-10-28 종가: SPY d25=7(SEVERE, 10/14·10/16·10/22 최근), QQQ d25=7(SEVERE) + 랠리 3일차(스윙로우 10/23 704.4). 프롬프트는
"환경 인식용, 방법론 강제 아님. 총노출 의도를 market_view 에 한 문장 + `exposure_intent`" 로만 지시.

## 3. 조사 반영 (근거 있는 것만)

| 반영 | 근거 | 구현 |
|---|---|---|
| 애널리스트 등급·목표가 헤드라인 제거 | Fin-Bias(arXiv 2605.09106): 등급 있으면 ~95% 동조, 없으면 87%. 10-28 결정이 Truist·Barclays 목표가 인용 | `packet.ANALYST_RE`, 제거 건수 `analyst_headlines_dropped` |
| 포털 잡음 제목 제거 | 실측: "Stock Forecasts"·"Options Chain" 류가 IQV·VEEV 뉴스 5건 중 3건 | `packet.JUNK_RE` |
| pool 전원 점수(`scores`)·픽 `tag`·`exposure_intent` | 선정 5종만으로는 선별력(rank IC) 측정 불가; 태그 정확도·노출 의도 vs 결과 평가(문헌조사 평가 지침, ai-hedge-fund scorecard) | 스키마 필수 필드, `info.scores/tags` 저널. 거래 미사용 |
| 외삽 금지·기억 속 애널리스트 의견 금지 규칙 | Chen et al.(과거수익 외삽·낙관), KTD-Fin(고변동·급등주 쏠림) | `SYSTEM` 1줄 |
| 직전 결정 carry-over + 픽별 `invalidation`(무효화 조건) 필수 | 실무자(ai-trader 시즌1→2 상시 의도·일지, Flat Circle "지속되는 플랜"), Anthropic thesis-tracker(반증 가능한 테제), StockBench 프롬프트 history, AlphaForgeBench 비결정성 — 날마다 번복하는 것을 "직전 대비 무엇이 달라졌나" 로 묶음 | `daily.previous_decision(state_dir)` → 패킷 `previous_decision`, 스키마 `invalidation`, 프롬프트 2줄. llm/ 만 변경(opus 만 리셋) |

**반영하지 않은 것과 이유**
- 멀티에이전트 토론·자기비판·반성 메모리: out-of-sample 근거 없음(TradingAgents 무소거, FinMem in-sample). 넣으려면 A/B 로.
- 차트 이미지: 알파 근거 없음(VLM 캔들 벤치 53.5% vs XGBoost 50.9%, 유의성 미검정). 사용자 선택이라 유지, 비용 +$0.04/호출.
  오프라인 "이미지 제거" 섀도 호출로 A/B 가능.
- 소셜 감성(Reddit/X): **미반영.** Reddit 비인증 JSON 403·API 신규 접근 2026-10-31 중단 예정(2차 출처), X API 무료 티어 없음(읽기 건당 $0.005),
  StockTwits 개발자 API 폐쇄. 무료 ApeWisdom(언급량만, 대형주·ETF 쏠림)은 가능하나 대형주 일 단위 결정에 가치를 더한다는 증거 없음(StockTwits 극성은
  익일 수익률 무의미, 메시지량 급증 조건에서만 예측력). 넣는다면 보유·후보의 언급량 z-score 이상치 한 줄(관찰용) — 후속 후보.
- X/Reddit 실무자 증거 요지: 강제 매매 쿼터가 과매매를 만든다(ai-trader 시즌1 13,224건 → 시즌2 113건), 호출마다 답이 달라 전량 매도가 나올 수 있다
  (Flat Circle), 아레나 승자는 시즌마다 바뀌고 표본이 작다(TradeRank·Alpha Arena), 국면을 실력으로 착각(HN). 우리는 쿼터 없음·JSON 스키마 강제·
  코드측 캡으로 이미 대응, carry-over 로 번복 억제 추가.
- 인사이더·공매도 비율·옵션 P/C·FOMC/CPI 캘린더: 무료 소스 존재(yfinance `insider_transactions`·`info`, Fed 일정). 토큰 소량. **후속 후보** —
  이번엔 미반영(근거보다 패킷 비대화 우려).
- 코드측 서킷브레이커(2연패 24h 매수 금지 등): 기존 킬스위치·IntradayGuard 와 중복. 미반영.

## 4. 12주 평가 설계 (지금 로깅해야 나중에 가능한 것)

이미 저장됨: 패킷 전체(pool 30 의 특성·시총·수익률), 모델 점수·태그·비중·테제·시장관, 가격 패널, 체결. **추가 로깅 불필요** —
아래는 `decisions/*.json` 만으로 오프라인 계산 가능(performance 데스크 후속 스크립트):
- 반사실 NAV: 같은 pool 동일가중 30 · 모멘텀 상위 5(같은 사이징) · 무작위 5(1,000회 널분포).
- 선별력: `scores` vs 1/5/20일 선행수익 rank IC(신뢰구간), 픽 hit rate·초과수익.
- 편향 진단: 픽의 1/3/12m 수익률 순위(외삽 vs 역추세), 시총·섹터·기술주 비중 vs pool, 회전율, 애널리스트 제거 전후 차이.
- 노이즈: 같은 패킷 3~5회 오프라인 재호출 겹침률(비거래).
- 60거래일은 알파 검정력이 없다(일간 TE 1% 기준 평균의 SE ≈ 0.13%/일). 12주 판정은 "유의하게 나쁘거나 편향이 지속되면 중단"
  으로 사전 등록한다.

## 5. 완료 증거

- 로컬 `tests/tests_opus.py` 61/61 · `tests_persona_roster` PASS · 전체 게이트 ALL 22 SUITES PASS(3회).
- VM(2026-10-29 03:16~03:31 UTC): `73d834f` → autopull 게이트 PASS → 첫 틱에 **`experiments/paper-v3-10` manifest 11개(opus 제외) +
  opus 는 `experiments/paper-v3-10-llm38cc5aab`** — 격리 확인. 이어 `8e5a9f8`(carry-over, llm/ 만) pull·게이트 PASS → 다음 틱부터
  opus 만 `paper-v3-10-llm7b2a506f` 로 이동(다른 11장부 불변 — manifest 11개 그대로). 접미 해시는 **VM 에서 계산**된 값이라 Mac 로컬(`5ecedcb1`)과 다르다(Windows checkout 의 CRLF 바이트 차이로 추정) — 격리 동작엔 무관, 폴더명을 로컬에서 예측하지 말 것.
- 첫 v3-10 opus 결정(세션 10-28): 입력 37,799 토큰·$0.196, `data_gaps` 0, 애널리스트 헤드라인 **34건 제거**, pool 30 전원 `scores`,
  `exposure_intent` 0.55. market_stage 가 결정을 바꿨다 — v3-9 결정(5종·합 1.0: IQV·A·VEEV·NTAP·MU) → v3-10(4종·합 1.0 → 노출 의도 55%:
  A 0.25·IQV 0.25·VEEV 0.22·BBY 0.20, 태그 momentum/earnings/quality/value). 시장관: "SPY·QQQ d25 분산일 7회 SEVERE, QQQ 랠리 3일차
  FTD 미확인, 52주 신고가 근접 9.5%, 방어가 경기를 1개월 +4.2%p 앞섬, FTNT·NOW 실적 급락·MSFT capex 하향 → 총노출 55%·4종목".
  ⚠️ exposure_intent 0.55 인데 비중 합은 1.0 — 프롬프트의 "비중 합과 일치" 규칙을 모델이 안 지켰다. 코드는 비중을 정규화하므로 실제
  노출은 vol-target 만 반영. → **사용자 결정(2026-10-29): 현금 권한 부여.** `sanitize` 가 정규화·단일캡 뒤 `exposure_intent`(0.30~1.00
  절단, 결측 1.0)를 곱한다. 단일 캡 0.40 은 상대비중 기준이라 실제 상한은 0.40×exposure. 프롬프트는 "weight 는 상대비중, 합 1.0"
  으로 바꿨다. `info.exposure_intent/exposure_applied` 저널. llm/ 만 변경 → opus 폴더만 이동.
- 미검증: 10-29 개장 체결, 10:30/15:30 ET 슬롯 첫 실행, carry-over 가 실제로 번복을 줄이는지(수 주 관찰).
