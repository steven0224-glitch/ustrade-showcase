"""클로드 Opus 판단형 페르소나 — 일1런 선정 엔진 진입점 (paper 전용).

구현은 `llm/daily.py`(해시 집합 밖, `experiment.llm_identity()` 가 opus manifest 에만 따로 기록). 이 파일은
`live_engine._STRATEGIES["opus"]` 가 가리키는 얇은 재수출이며 바뀌지 않는다 — opus 로직 변경이 다른 장부의
`code_identity()` 해시를 건드리지 않게 하는 경계(2026-10-29).
"""
from llm.daily import select  # noqa: F401
