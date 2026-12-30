> English: [README.md](README.md)

# 미국주식 자동매매

전략 개발·검증(백테스트)과 라이브 체결(토스 Open API)을 하나로 묶은 프레임워크다.
신호 로직을 한 번 정의하면 **simple / backtrader / vectorbt 세 엔진**이 백테스트에서 함께 쓴다.
라이브 신호는 `canslim`(텔레그램 시그널 코어 이식)이 만들고, 체결은 `broker/toss.py`(토스증권
Open API, US 종목)가 맡는다. 실거래 전에는 PaperBroker, `toss_check.py`, 소액으로 반드시 검증해야
한다. 자세한 내용은 아래 "토스 실거래" 절에 있다.

지금은 VM에서 모의투자만 돌린다(2026-08-09부터). 토스 어댑터로 실제 주문을 낸 것은 2026-06-22에 1주를
시험으로 샀다가 같은 날 판 것이 전부다. 2026-09-09부터는 매매에 영향을 주는 코드가 바뀔 때마다 새 장부로
다시 시작하는 paper v3 방식으로 운영하고, 기본 전략과 별도로 페르소나 12개를 같은 시작 자금으로 비교한다.
그중 `opus`는 Claude가 종목·비중·총노출을 정한다. 이 문서의 뒷부분은 백테스트와 토스 연동을 만들던
2026년 6~7월 기록이 중심이고, 현재 운영 규칙은 [HOUSE.md](HOUSE.md)와 [README.md](README.md)에 있다.

> ## ⚠️ 성과 수치는 기대치를 낮춰 볼 것 (개인 자동매매용)
>
> - 이 문서의 성과 수치(Sharpe·MDD·수익률)는 **가설적 in-sample 백테스트** 결과다. 실거래
>   트랙레코드가 아니며 미래 수익을 보장하지 않는다.
> - 수치는 상방으로 편향돼 있다. 유니버스가 현재 구성종목의 정적 목록이라 생존편향이 있고,
>   슬리피지/스프레드, 세금(한국 해외주식 양도세 22%·미국 배당원천 15%), 환전스프레드를 반영하지 않았다.
>   **실제 net 수익은 표기값보다 낮으므로** 이 숫자를 기대수익으로 잡으면 안 된다.
> - 실거래 전에는 **모의(paper)·소액 검증이 필수다.** 무인 자동매매에서는 버그가 곧 실손실이고,
>   가드레일은 마지막 방어선이다.
> - 개인 사용 기준이라 데이터/OSS 라이선스와 자본시장법은 해당하지 않는다. 상업적으로 배포할 때만
>   검토가 필요하다.

## 설계 핵심

```
data.py            yfinance 다운로드 + CSV 캐시 (한글경로 SSL 문제 자동 패치)
                   load()=단일종목 OHLCV, load_panel()=다종목 종가패널
universe.py        종목 바스켓 (megacap/tech/diversified/sp100/sp500/growth) + CSV/콤마 지원
strategies/
  [단일종목]  generate_signals(df) → entry/exit          ← 단일 소스
    ma_cross.py        이동평균 교차 (baseline)
    momentum.py        시계열 모멘텀
    vcp.py             VCP/브레이크아웃 (단순화, 튜닝 전제)
  [포트폴리오] generate_weights(panel) → 리밸런스일 목표비중
    cross_momentum.py  상대강도 모멘텀 (top-N, 주기 리밸런스)
  [팩터]      factors.py — 횡단면 팩터 라이브러리 (momentum/reversal/low-vol/52w/composite)
engines/
  simple_runner.py    단일종목 경량 벡터 (numba 불필요)
  bt_runner.py        단일종목 backtrader (이벤트 기반, 라이브 최유사)
  vbt_runner.py       단일종목 vectorbt (초고속, 파라미터 스윕)
  portfolio_runner.py 다종목 — drift·turnover·fee 정확처리 + 벤치마크
  risk_runner.py      리스크 오버레이 — 레짐필터·변동성타겟·종목손절 (일별)
  metrics.py          성과지표 공통
broker/                라이브 골격 (vnpy 게이트웨이 패턴 발췌)
  base.py              BaseBroker ABC + 데이터모델(Order/Position/Quote/enum)
  paper.py             PaperBroker — 모의체결 (라이브 경로 검증용, 지금 동작)
  toss.py              TossBroker — 토스 Open API(openapi.tossinvest.com) 구현 (7메서드, US-only)
  managed.py           ManagedBroker — 관리 슬리브 (자기 매수분만 거래, 기존 보유분 불가침)
toss_check.py          토스 연결 점검 — 읽기전용(주문 X). 실거래 전 키·계좌·시세 확인
toss_setup.py          관리 슬리브 설정 — 현재 보유종목을 protected 로 스냅샷
  executor.py          목표비중 → 주문 변환 (매도→매수, diff 기반)
  guardrail.py         KillSwitch — 무인 안전 가드레일 (영속 상태)
backtest.py            단일종목 CLI
backtest_portfolio.py  포트폴리오 CLI
sweep.py               파라미터 격자탐색 + 과적합 진단
walkforward.py         워크포워드 (롤링 재최적화 OOS)
backtest_risk.py       리스크 레이어 비교 + ablation
eval_factor.py         팩터 IC 검증 (Alphalens 발췌) — 거래 전 알파 게이트
fmp_client.py          FMP 무료티어 클라이언트 (키로더+캐시+백오프)
fmp_factors.py         어닝서프라이즈(premium차단) + 현재 펀더멘털 스냅샷/스크린
live_select.py         라이브 선택 — 모멘텀 랭킹 + 펀더멘털 스크린 (결측=플래그)
live_select_canslim.py 라이브 선택 v2 — 텔레그램 시그널 코어 이식 (12-1 모멘텀+💎CANSLIM/📋애널 교차검증)
live_risk.py           라이브 리스크 오버레이 — 레짐(SPY 200MA)+vol타겟
live_engine.py         run_once() — 선택→리스크→가드→체결 (DRY 단일소스)
live_rebalance.py      CLI 데모 (run_once를 PaperBroker로)
run_live.py            운영 원샷 진입점(데일리 진입) — cron 호출, 저널+알림
live_exit.py           장중 청산 로직 (A 매도룰 코어: 200MA 이탈 + 손절, 결정적)
run_exit.py            장중 청산 원샷 — cron N분(미 정규장), 보유분 청산룰 점검→매도
notify.py              알림 스텁 (텔레그램/슬랙, 미설정시 로그)
(데모·대안 스크립트 live_demo/live_filter_demo/scheduler 는 archive/ 로 이동 — 운영 미사용)
```

엔진별로 결과가 조금 다른 것은 정상이다. simple과 vectorbt는 거의 일치한다(분수 주식·벡터화).
backtrader는 정수 주식수와 익일체결을 써서 약간 보수적이고, 라이브 환경에 가장 가깝다.

## 실행

```powershell
$py = "C:\Users\<you>\.venvs\ustrade\Scripts\python.exe"
cd "C:\Users\<you>\OneDrive\문서\Claude\Projects\미국주식 자동매매"

# 단일 엔진
& $py backtest.py --ticker AAPL --strategy ma_cross --engine simple

# 세 엔진 동시 비교
& $py backtest.py --ticker NVDA --strategy momentum --engine all --start 2018-01-01

# 전략 파라미터 자유 전달
& $py backtest.py --ticker MSFT --strategy ma_cross --engine backtrader --fast 10 --slow 30
& $py backtest.py --ticker TSLA --strategy momentum --lookback 60 --threshold 0.05
& $py backtest.py --ticker AMD  --strategy vcp --vol_mult 2.0
```

옵션으로 `--start --end --cash --fee --force(캐시무시)`를 쓸 수 있다.
결과 차트는 `results/`에, 데이터 캐시는 `data_cache/`에 저장된다.

### 포트폴리오 (다종목 / 상대강도 모멘텀)

```powershell
# 섹터분산 28종목, 모멘텀 상위 5종목 월리밸런스, SPY 벤치마크
& $py backtest_portfolio.py --universe diversified --strategy rs_momentum --top_n 5

# 빅테크 유니버스, 상위 3종목, 6개월 모멘텀
& $py backtest_portfolio.py --universe tech --top_n 3 --lookback 126

# 직접 지정 유니버스
& $py backtest_portfolio.py --universe AAPL,MSFT,NVDA,AMD,GOOGL --top_n 2 --freq M
```

파라미터: `--lookback`(모멘텀 기간) `--skip`(최근 제외일, 12-1 모멘텀) `--top_n`(보유종목수)
`--freq M|W|Q`(리밸런스 주기) `--benchmark SPY|none`
벤치마크로는 유니버스 동일비중과 지정 ETF 매수후보유를 자동으로 비교한다.

유니버스는 `megacap`(15), `tech`(15), `diversified`(28), `sp100`(101), `sp500`, `growth` 중에서 고르거나, CSV 경로나
콤마로 구분한 종목 목록을 넣는다.

---

## 검증툴 4종 (전략 신뢰도가 절대수익보다 중요)

### 1. 파라미터 스윕 + 과적합 진단 (`sweep.py`)

lookback×top_n 격자를 train/test로 나눠 평가하고 3가지를 진단한다.
- In/Out-of-sample 성과 감쇠 (train에서 고른 최적값이 test에서도 통하는지)
- train↔test Spearman 순위상관 (+0.5 이상이면 전이가 양호하고, 0이나 음수면 과적합)
- plateau (고립된 스파이크인지 넓은 고원인지. 고원 중심이 robust하다)

```powershell
& $py sweep.py --universe diversified --split 2021-01-01
& $py sweep.py --universe sp100 --lookbacks 63,126,252 --top_ns 3,5,10
```
히트맵(train/test/전체)과 CSV가 나온다. 돌려 보니 Spearman이 -0.09였고, 파라미터를 다시
최적화하면 과적합이 된다고 판단했다.

### 2. 워크포워드 (`walkforward.py`)

train_years 구간에서 best 파라미터를 골라 다음 test_years에 적용하고, 구간을 앞으로 옮기며
반복해 연속된 OOS 곡선을 만든다. WFO(재최적화)와 고정 robust 파라미터를 비교하려고 쓴다.

```powershell
& $py walkforward.py --universe diversified --train_years 3 --test_years 1 --fixed_lookback 126 --fixed_top_n 3
```
고정(126,3)의 Sharpe는 1.57, WFO는 1.14였다. 재최적화가 노이즈를 따라가면서 크게 뒤졌다.
WFO는 매 구간 train 1등인 (63,2), 즉 과적합 코너를 골랐고 다음 해에 무너지기를 반복했다.
그래서 **파라미터는 고정한다.**

### 3. 리스크 레이어 (`backtest_risk.py`)

고정 전략에 오버레이를 적용해 베이스라인보다 MDD가 얼마나 줄어드는지 비교한다. 자산곡선과
언더워터 차트를 그린다.
- 레짐필터: SPY가 200MA 아래면 전량 현금으로 둔다 (리밸런스 때만 재진입)
- 변동성타겟: 실현변동성에 맞춰 총노출을 조절한다 (max_leverage=1.0, 디레버리지만)
- 종목손절: 진입가 대비 -X%가 되면 그 종목만 현금화한다

```powershell
& $py backtest_risk.py --universe diversified --vol_target 0.20 --stop_loss 0    # 권장
& $py backtest_risk.py --universe diversified --no-regime --stop_loss 0.10       # ablation
```
ablation 결과는 아래와 같다. 효율은 Sharpe를 유지하면서 MDD를 얼마나 줄였는지로 판단했다.

| 오버레이 | Sharpe | MDD | 판정 |
|---|---|---|---|
| 베이스라인 | 1.53 | -41% | — |
| 레짐+vol0.20 | **1.48** | **-21%** | ⭐ 최고효율 |
| 레짐만 | 1.37 | -31% | 무난 |
| 종목손절 0.15 | 1.43 | -38% | ❌ 모멘텀 상극 (효과↓ Sharpe↓) |

변동성타겟이 MDD를 가장 싸게 줄였다. **종목 손절은 모멘텀에 역효과라 쓰지 않는다.**

### 4. 팩터 IC 검증 (`eval_factor.py`, ml-for-trading 발췌)

sweep과 walkforward로는 파라미터 과적합을 잡고, 이 도구로는 팩터 자체에 알파가 있는지 검증한다.
시점별 팩터값과 미래수익의 횡단면 Spearman IC, 분위수 수익, decay를 계산한다.

```powershell
& $py eval_factor.py --universe diversified --factor all                    # 전 팩터 IC 비교
& $py eval_factor.py --universe diversified --factor momentum_6_1            # 단일 상세(decay+분위수)
& $py eval_factor.py --universe diversified --factor composite --combine momentum_6_1,momentum_12_1
```
판정 기준: |mean IC|≥0.02, IC-IR≥0.3, |t|≥2를 모두 만족하면 유의미하다고 본다. 분위수가
단조롭고 스프레드가 양수면 거래할 수 있다고 본다.

diversified 28종목 결과:

| 팩터 | mean IC | IC-IR | t | 판정 |
|---|---|---|---|---|
| **momentum_6_1** | **0.061** | 0.19 | 2.13 | 최강이나 노이즈 |
| momentum_12_1 | 0.040 | 0.13 | 1.40 | 약 |
| low_volatility | **-0.066** | -0.22 | -2.43 | ⚠️ 역부호 (성장株 강세장) |
| reversal_1m / high_52w | ~0 | ~0 | ~0 | 무신호 |
| composite | 0.020 | 0.06 | — | 희석 (가격팩터 상관 높음) |

6개월 모멘텀에는 약한 real alpha가 있다 (top분위 +2.55%/월, IC decay 장기↑). 다만 IC-IR이 0.19로
노이즈 수준이고, 파라미터 재최적화가 위험한 이유도 이 수치로 설명된다. 가격 팩터끼리는 상관이
높아서 여러 개를 섞어도 이득이 없다. 제대로 된 멀티팩터를 만들려면 직교하는 펀더멘털(가치·퀄리티·실적,
FMP 필요)이 있어야 한다.

---

## 확정 구성 (검증 통과)

```
유니버스   : diversified (28종목)
전략       : rs_momentum, lookback=126(6개월), skip=21, top_n=3, freq=M(월)
리스크     : 레짐(SPY 200MA) + vol_target=0.20, 종목손절 OFF
성과        : Sharpe ~1.5, MDD ~-21%, 노출 ~60%
             ※ 가설적 in-sample 백테스트값 (생존편향·비용·세금 미반영, 상방편향). 상단 면책 참조.
             ※ 비용·세금·생존편향 보정 시 현실적 Sharpe 는 이보다 현저히 낮음. 라이브 트랙레코드 없음.
```
```powershell
& $py backtest_risk.py --universe diversified --lookback 126 --top_n 3 --vol_target 0.20 --stop_loss 0
```
파라미터는 다시 최적화하지 않는다(과적합). 이 구성은 초기 백테스트의 결론이고, 현재 모의투자는 canslim과 페르소나로 돌린다.

---

## 신호 전략 `canslim` (텔레그램 시그널 알리미 코어 이식)

별도 프로젝트 `텔레그램_시그널_알리미`(이하 A. 공유방 신호 → 교차검증 → 봇 DM)에서 검증된 코어
매수신호만 이 자동매매의 선택 단계로 옮겼다. `live_select_canslim.py`는 `live_select.select`와 같은
계약 `select(prices) → (weights, info)`를 지키므로 체결경로(오버레이·가드레일·Executor)를 고치지
않고 연결된다. 펀더멘털 함수는 A의 `engine/funda.py`(yfinance)를 직접 import해서 쓴다. A는 비공개라서
이 저장소만 받으면 `canslim` 계열은 실행되지 않는다.

신호 파이프라인은 종가패널을 받아 목표비중을 계산한다.
1. 가격 스크린(하드게이트): `close>200MA`, 52주 고가근접 `prox≥0.85`, 12-1 모멘텀>0을 모두 만족해야
   한다 (A 검증: 12-1이 6-1보다 OOS에서 우월, 1.27). 모멘텀 내림차순으로 상위 `pool`(12)을 펀더멘털
   검증 풀로 넘긴다.
2. 교차검증 스코어: 💎CANSLIM(분기 EPS YoY≥25% & 매출≥10%)과 📋애널 strong_buy로 `score 0~2`를
   매긴다. 모멘텀이 게이트이고 펀더멘털은 순위를 조정하는 데만 쓴다 (A와 같고, 필수 조건은 아니다).
   Piotroski F 점수는 `info`에 기록한다.
3. 선정: `(score↓, 모멘텀↓)`로 정렬해 상위 `top_n`을 동일비중으로 담는다. 그다음 `apply_overlay`(레짐
   SPY200MA + vol타겟 0.20)가 노출을 조절한다 (레짐 OFF면 현금, 고변동이면 디레버리지).

더 보수적으로 돌리려면 다음 옵션을 켠다 (opt-in, 기본값은 A를 따른다).
- `min_score`(기본 0): `score<N`을 제외한다. 1로 두면 💎/📋 확인이 없는 순수 모멘텀을 차단한다.
- `value_trap_gate`(기본 off): Piotroski reliable이면서 F<5인 종목을 제외한다 (A는 GARP에만 적용).

실행:
```powershell
& $py run_live.py --strategy canslim --universe sp100 --broker paper   # 권장(후보풀 넓음)
& $py run_live.py --strategy momentum                                          # 기존 모멘텀+FMP 경로
```
`python run_live.py`를 인자 없이 실행하면 `canslim` + `paper`로 돈다. `RunConfig.strategy` dataclass의
기본값은 `momentum`이다. 기존 회귀 테스트의 `live_engine.select` monkeypatch 훅을 보존하려고 그대로
두었고, **운영 진입점(run_live)만 canslim이 기본이다.** megacap, paper로 돌렸을 때는 모멘텀풀 8개를
💎/📋로 교차검증해 score2인 GOOGL·NVDA·AMZN을 선정했다. vol타겟이 1/3 비중을 0.238로
디레버리지했고, 3건이 체결됐으며 reconcile도 ok였다.

자동체결하는 것은 **코어 매수신호뿐이다.** A의 스윙·GARP·PEAD·방언급은 엣지가 약해서(본인 백테스트:
스윙 OOS 0.57, GARP 0.49) 이식하지 않았고, A에서 텔레그램 알림용으로 유지한다.

---

## 편향 경고 (반드시 인지)

1. 생존편향: 모든 유니버스가 *현재* 구성종목의 정적 목록이다. 상장폐지 종목이 빠져 있어 절대성과가
   낙관적으로 나온다.
2. 셀렉션 편향 (sp100에서 특히 심함): S&P100은 오늘의 승자를 모은 집합이라 과거 모멘텀 백테스트에
   미래정보가 들어간다. 집중(top3)할수록 증폭돼서 sp100 top3 +8769% 같은 **비현실적인 수익**이
   나온다. 라이브에서는 재현할 수 없다.
3. 유니버스 확대: sp100(101종목)의 최고 Sharpe는 1.38로 diversified(28)의 1.53보다 낮다. 종목을
   늘려도 위험조정수익은 오르지 않았다. sp100은 메커니즘 검증용이고, **성과를 주장하는 근거로는
   쓸 수 없다.**
4. 해결 방법: **point-in-time 구성종목** 데이터(Norgate/CRSP 등, 유료)가 있어야 한다. 정적 리스트로는
   고칠 수 없다.

그래서 이 프레임워크에서는 절대수익 대신 방법론적 결론(과적합·손절상극·vol타겟효율)만 가져간다.

## 전략 추가

- 단일종목: `strategies/`에서 `Strategy`를 상속해(`name`+`generate_signals`) `REGISTRY`에 추가하면 3엔진에서 자동으로 쓸 수 있다.
- 포트폴리오: `PortfolioStrategy`를 상속해(`name`+`generate_weights`) `PORTFOLIO_REGISTRY`에 추가한다.

## 환경

- venv: `C:\Users\<you>\.venvs\ustrade` (동기화를 피하려고 OneDrive 밖에 둔다)
- 의존성: `requirements.txt`
- 재설치: `& $py -m pip install -r requirements.txt`

## FMP 펀더멘털 (무료티어, 라이브 필터 전용)

2026-10-12에 현재 펀더멘털 스냅샷을 FMP에서 yfinance로 바꿨다. FMP 무료 플랜이 지원하는 종목이 적었기
때문이다. 아래는 FMP를 쓰던 때의 확인 기록이다.

키는 환경변수 `FMP_API_KEY` 또는 `~/.config/fmp_api.key`에 둔다 (OneDrive 밖, 하드코딩 금지).

무료티어에서 직접 확인한 범위는 다음과 같다.
| 데이터 | 무료 | 비고 |
|---|---|---|
| quote, profile, ratios-ttm, key-metrics-ttm | ✓ | **현재 스냅샷만** |
| ratios/key-metrics/income (period=quarter) | 💰 402 | 과거 시점 펀더멘털 = premium |
| earnings | ✓ but **limit 4 캡** | 5개 이상 = 402, 사실상 현재만 |

**무료로는 펀더멘털 historical 백테스트를 할 수 없다.** 현재 스냅샷은 라이브 품질/가치 필터로만 쓴다.
과거 펀더멘털로 IC를 검증하려면 FMP 유료 플랜이나 SimFin·SEC EDGAR의 무료 historical 데이터가 따로
필요하다.

통합 라이브 경로(선택→리스크→체결):
```powershell
& $py live_rebalance.py --universe diversified --top_n 3 --pool 8 --vol_target 0.20
```
데이터 → `live_select`(모멘텀 top8 → 펀더멘털 스크린 → top3) → `live_risk`(레짐+vol) → `Executor` → 브로커 순서로 처리한다.
실행해 보니 모멘텀 top3인 TSLA·WMT·HD 중 TSLA(P/E 364)가 제거됐고, 레짐 ON·vol 100%로 체결됐다.
리스크 오버레이는 SPY가 200MA 아래면 전량 현금으로 바꾸고, 실현변동성이 목표를 넘으면 노출을 줄인다 (vt=0.10에서 70% 투자 확인).
주의: 스냅샷은 1일 1회만 받고 캐시를 쓴다 (무료 250req/day, 버스트 429). 과거 데이터가 없어서 백테스트에는 펀더멘털 필터를 적용하지 않는다.

## 라이브 골격 (broker/, 토스 연동 전에 구축)

vnpy 게이트웨이 패턴을 발췌해 전략과 체결을 분리했다. 그래서 토스 없이 PaperBroker로 라이브 경로
전체를 검증할 수 있었다.

```powershell
& $py archive\live_demo.py --universe diversified --lookback 126 --top_n 3
```
rs_momentum 목표비중 → Executor diff 계산 → PaperBroker 체결 → 포지션/계좌 갱신 순서로 돈다.
연속 리밸런스로 turnover(부분매도·매수 diff)가 동작하는 것도 확인했다.

토스 구현은 끝났다. `broker/toss.py`의 7메서드를 토스 Open API(v1.1.1)에 매핑했고, 나머지(Executor·
전략·리스크·가드레일)는 고치지 않았다. 상세 내용과 실거래 체크리스트는 아래 "토스 실거래" 절에 있다.

### 킬스위치 (broker/guardrail.py, 무인 안전 가드레일)

주문을 제출하기 **전**에 검사한다. 상태는 `state/killswitch.json`에 저장해 스케줄 실행 사이에도 유지한다.
- 수동 HALT: `state/HALT` 파일을 만들면 즉시 전면 정지한다 (operator kill)
- 일일손실 한도: 당일 시작자산 대비 -5%를 넘으면 정지한다 (다음날 자동 리셋)
- 포지션 바운드: 단일종목 >40% 또는 총노출 >105%면 차단한다
- 연속 API 에러가 3회 나면 정지한다. 주문 명목 상한도 있다 (fat-finger)

트립되면 **수동으로 reset할 때까지 거래를 거부한다** (`--reset-halt`). 무인 실행에서는 버그가 곧
손실이라 킬스위치를 마지막 방어선으로 둔다. top1(100%>40%)로 트립시켜 보니 재실행해도 정지가
유지됐고, reset 후에는 거래가 재개됐다.

## 배포 스캐폴드

원샷 실행을 권장한다. cron이나 Task Scheduler가 호출하므로 크래시해도 OS가 다시 실행한다.
```powershell
& $py run_live.py                # paper + canslim 1회 (저널 logs/runs.jsonl + 알림)
& $py run_live.py --broker toss  # 토스 실거래 (TOSS_API_KEY/SECRET 필요 — 아래 절 먼저)
& $py run_live.py --force        # 당일 중복실행 락 무시 (토스 전용. paper v3에서는 오류로 거부)
```
거래 대상 세션은 ET 기준으로 직전에 끝난 NYSE 세션을 자동으로 고른다(DST·공휴일 처리). 거래는 당일
1회만 하고(중복매매 방지 락), 데이터가 stale하면 보류한다. 일부 체결이 실패하면 다음 실행이 재조정한다.

스케줄(미장 마감 후 = 한국 새벽, 평일):
- Linux VM (권장): `crontab -e` →
  `10 6 * * 1-5 cd /path/proj && /path/.venvs/ustrade/bin/python run_live.py >> logs/cron.log 2>&1`
- Windows: 작업 스케줄러 → 매일 06:10 트리거 → `python run_live.py`
- 상시 루프 대안: `python archive/scheduler.py` (pip install schedule 필요. 운영에는 Task Scheduler를 쓴다)
- **머신 env를 바꾼 뒤에는 반드시 재부팅하거나 Schedule 서비스를 재시작해야 한다.** Task Scheduler
  서비스가 부팅 시점의 env를 캐시하므로, TELEGRAM_*/FMP_API_KEY 등을 새로 설정해도 태스크에는
  보이지 않는다. 2026-07-01~03에 실제로 FMP 키가 태스크에 보이지 않아 펀더멘털 스크린이 무력화됐고,
  그 경보도 "채널 미설정 — 로그만"으로 처리돼 3일간 알림이 오지 않았다. 7/3에 재부팅한 뒤 정상으로
  돌아왔다.

토스 실거래에서는 진입을 하루 한 번, 청산을 장중에 돌린다. MARKET 주문은 미 정규장(EDT 22:30~05:00 /
EST 23:30~06:00 KST)에만 체결되므로 둘 다 그 시간대에 실행한다. 개장 전·마감 후 틱은 토스 `market_open`
게이트가 걸러 낸다(닫혀 있으면 자동 skip). 다만 **cron 윈도 자체는 DST 양 체제를 다 덮어야 한다.**
```
# 진입: 평일 1회 (개장 직후 예시 KST 23:35 — 둘 다 개장 후)
35 23 * * 1-5  cd /path/proj && /path/.venvs/ustrade/bin/python run_live.py --broker toss --universe sp100 --cash-cap 500 >> logs/cron.log 2>&1
# 청산: 정규장 중 15분마다 (DST 양 체제 커버 22~06시 KST; 기존 23,0-4 는 겨울 EST 마지막 1h 미커버)
*/15 22-23,0-6 * * 1-5  cd /path/proj && /path/.venvs/ustrade/bin/python run_exit.py >> logs/exit.log 2>&1
```
구름 VM의 cron이 UTC면 시각을 환산해야 한다. 청산은 `--use-50ma`/`--ob-rsi 80`/`--stop-pct`로 조절한다.
- DST·공휴일은 NYSE 캘린더(`calendar_util`)가 처리하므로 RUN_TIME은 "미장 마감 이후" 아무 시각이나
  된다. 실제 거래 세션은 ET 기준으로 자동 판정하고 휴장일은 자동으로 건너뛴다. 계절별로 직접 바꿀
  필요는 없다.

알림 설정(환경변수, 미설정 시 logs/alerts.log에만 기록):
```
TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID   또는   SLACK_WEBHOOK_URL
```
체결/정지/트립/에러가 생기면 알림을 보낸다. 알림이 실패해도 예외를 삼키므로 거래는 막히지 않는다.

실행 결과는 `logs/runs.jsonl`(매 실행 저널), `logs/alerts.log`, `state/killswitch.json`(가드 상태)에 남는다.

## 토스 실거래 (`broker/toss.py`)

토스증권 Open API(`openapi.tossinvest.com`, v1.1.1) 어댑터다. `BaseBroker`의 7메서드를 매핑해서
canslim 신호 → 오버레이 → 가드레일 → Executor → 실체결까지 다른 코드를 고치지 않고 연결된다.

| 메서드 | 토스 엔드포인트 |
|---|---|
| connect | `POST /oauth2/token`(client_credentials) → 토큰 + `GET /api/v1/accounts` → accountSeq |
| get_account | `GET /api/v1/buying-power`(USD) + `/api/v1/holdings` → cash·equity |
| get_positions | `GET /api/v1/holdings` → **marketCountry=="US" 만** |
| get_quote | `GET /api/v1/prices` → lastPrice |
| place_order | `POST /api/v1/orders` (수량기반, clientOrderId 멱등키) |
| cancel_order / get_order | `POST /api/v1/orders/{id}/cancel` / `GET /api/v1/orders/{id}` |

### 관리 슬리브 (`broker/managed.py`, 단일 계좌 공유 안전장치)

토스는 계좌를 1개만 개설할 수 있어서 기존 포트폴리오와 자동매매가 **한 계좌를 공유**한다.
리밸런서는 목표에 없는 보유종목을 청산 대상으로 보므로, 그대로 두면 기존 종목을 전량 매도한다.
`ManagedBroker`가 이를 막는다. **자동매매는 자기가 체결로 보유한 수량(basis)만 거래하고, 설정 시점
보유분(protected)은 매도도 매수도 하지 않는다.** 방어는 다음과 같이 한다.
1. `get_positions`는 managed 종목을 min(실수량, basis)로 노출한다. 보호분은 숨긴다. 사용자가 같은
   종목을 추가 매수(co-mingle)해도 자동매매는 자기 basis만큼만 보므로 사용자분을 건드리지 않는다.
2. `place_order`는 SELL=managed&¬protected, BUY=¬protected만 허용한다 (위반 시 REJECTED).
3. 후보 유니버스에서 protected를 제외하므로 전략이 기존 종목을 타겟으로 잡지 않는다.
4. basis는 **체결 후에만** 갱신한다. 거부되거나 미체결된 매수는 슬리브에 반영되지 않는다.
- 심볼은 모든 경계에서 정규화한다(`BRK.B`↔`BRK-B`·대소문자·공백). 표기가 달라도 보호가 유지된다.

사이징도 슬리브 기준(equity = 현금 + managed(cap) 평가액)이라 기존 종목을 팔아 자금을 마련할 수 없다.

```powershell
& $py toss_setup.py                    # 현재 보유종목 → protected 스냅샷 (state/toss_sleeve.json)
```
자동매매에 줄 현금을 만들려고 기존 종목 일부를 **먼저 판 뒤** 실행하면, 남은 보유분 전부가
protected로 고정된다. 슬리브를 설정하지 않으면 `run_live --broker toss`는 거부된다.
현금 한도는 `--cash-cap 500` 또는 env `TOSS_MANAGED_CASH=500`으로 정한다 (미지정 시 계좌 가용현금 전부).

설정과 읽기전용 점검(실거래 전 필수):
```powershell
setx TOSS_API_KEY "c_..." ;  setx TOSS_API_SECRET "s_..."   # 새 셸에서 적용
& $py toss_check.py                # 연결·계좌·보유·시세만 확인 (주문 X)
```

**⚠️ 실거래 전 반드시 알아야 할 것 (안전 설계와 운영 결정)**
1. 샌드박스가 없다. 토스 Open API에는 paper 엔드포인트가 없어서 `TossBroker`는 항상 실거래다.
   모의는 `--broker paper`(PaperBroker)로만 한다.
2. 기존 보유분은 거래하지 않는다. `ManagedBroker`(관리 슬리브, 위)가 자동매매를 *자기 매수분*으로
   제한한다. 설정 시점 보유종목은 매도·매수 모두 차단된다.
   `toss_setup.py`로 스냅샷을 만들지 않으면 실거래가 거부된다.
3. 계좌뷰는 USD 기준이다. cash는 USD 매수가능금액, equity는 cash+USD평가액이다. 계좌가 **KRW 자동환전**
   방식이면 USD 매수가능금액이 0이거나 불안정해서 가드레일(일손실·드로다운)이 오작동할 수 있다.
   `toss_check.py`로 cash/equity가 합리적인지 먼저 확인한다.
4. 주문 타이밍은 정했지만 아직 실거래에 쓰지 않았다. Executor 기본은 MARKET 주문인데, MARKET은 미국 정규장
   (KST 22:30~05:00)에만 체결된다. 미장 마감 후에 MARKET을 내면
   `order-hours-closed`로 거부될 수 있어, 진입은 평일 KST 23:35에 한 번, 청산은 장중 15분마다 하기로
   했다(`HOUSE.md`). 지금은 paper로만 돌린다.
5. 에러 처리: 4xx(잔고부족 등)는 주문 REJECTED를 반환하고 다음 실행이 재조정한다. 5xx/네트워크 에러는
   raise하며, 연속에러가 한도에 이르면 가드레일이 자동으로 정지한다. 알림 채널(TELEGRAM_*/SLACK)을
   설정하지 않으면 실거래는 거부된다.

go-live 체크리스트:
1. `toss_check.py` 정상 (연결·cash/equity 합리성)
2. 자동매매에 줄 현금을 만들려면 기존 종목 일부 매도 → `toss_setup.py` (남은 보유분 protected 스냅샷)
3. 알림 채널(TELEGRAM_*/SLACK) 설정
4. 주문 타이밍 확인 (위 4번)
5. `--cash-cap` 설정 → **소액 1주 수동 검증** → 가드레일 한도 점검 → 무인 스케줄 가동

### 장중 청산 오버레이 (`run_exit.py`)

진입은 데일리 실행(`run_live`)이, 빠른 청산은 장중 루프가 맡는다. 모멘텀은 저빈도로 거래하는 편이
맞아서 진입 횟수는 늘리지 않고, 리스크만 장중에 바로 끊는다. `live_exit.py`에 A의 매도룰 코어를 이식했다.
- 현재가 < **200일선**이면 추세 붕괴로 보고 전량 청산한다 📉
- 현재가 < 평균매입가 × (1−stop_pct, 기본 8%)이면 손절한다 🛑
- opt-in: `--use-50ma`(50MA 이탈 🟡), `--ob-rsi 80`(RSI 과열 청산 🔺)

MA 레벨은 일봉 기준이지만 현재가는 실시간이라, 장중에 MA를 깨면 즉시 트리거된다. ManagedBroker를
거치므로 **봇 매수분만** 청산하고 기존 보유분은 거래하지 않는다. 미 정규장이 닫혀 있으면 자동으로
skip한다. 저널은 `logs/exits.jsonl`에 남긴다.
```powershell
& $py run_exit.py                  # 1회 점검(장중이면 청산)
& $py run_exit.py --stop-pct 0.10 --use-50ma
```

## 다음 단계

1. 코드를 고정한 채 12주 모의투자 창을 끝까지 채우기. 지금까지는 수정할 때마다 새로 시작해서 채운 적이 없다.
2. 매매일지 로깅 (trading-skills `trader-memory-core` 연동 가능).

⚠️ 모든 전략은 백테스트 baseline이다. 실거래 전에 충분한 검증과 모의투자를 반드시 거쳐야 한다.
과거 성과는 미래 수익을 보장하지 않는다.
