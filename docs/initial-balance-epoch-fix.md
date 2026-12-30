# 2026-09-09 초기 잔고와 평가 거래일 경계

VM 진단에서 buffett, buffett_v2, wood, oneil, canslim_rdcf의 valuations.jsonl 최신 quality.reason이 모두 `ValueError:before_experiment_epoch`였다. 요청 세션은 2026-09-08, 실제 실험 시작은 2026-09-09 UTC/ET였다. 호가 오류로 추정하지 않고 저장된 reason과 epoch/session을 대조해 확정했다.

미거래·revision 0·대사 일치·시드 현금 일치 계좌만 `state/initial_balance.json`에 실제 시각의 현금을 저장한다. session과 equity는 null이고 quality.valid는 false다. 과거 거래일에 소급한 평가를 valuations.jsonl에 추가하지 않는다. 첫 유효 거래일에는 기존 평가 경로를 사용한다. 미래 epoch나 보유 포지션이 있는 계좌의 기존 거부는 유지한다.

실험 소스 해시가 고정돼 있으므로 기본 실험을 `paper-v3-1`로 분리한다. 기존 paper-v3 장부와 로그는 보존하며 성과를 합치지 않는다. 버전 이름 allowlist를 유지하기 위해 점 대신 하이픈을 쓴다.

모의매매 서비스는 신호 다운로드 전에 기본 계좌와 전체 11개 페르소나의 새 장부를 초기화한다. VM 자동 업데이트는 서명 검증과 전체 테스트 뒤 기존 paper-only 등록 스크립트를 실행한다. 등록 마커와 예약 작업 존재 여부를 확인하며 실거래 작업은 켜지 않는다.

검증: tools/run_tests.py ALL 20 SUITES PASS. 독립 검수의 오프라인 전체 tick에서 초기 잔고 12개·장부 12개·평가 로그 0개를 확인했다. 실제 VM 배포 확인은 별도 운영 증거로 판단한다.

재사용 원칙: 신규 계좌의 초기 잔고와 거래일 성과 평가를 분리한다. 거래·포지션이 이미 있는 장부에 초기 현금 예외를 적용하지 않는다.
