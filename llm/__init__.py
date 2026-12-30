"""LLM 판단형 페르소나(opus) 전용 패키지 — paper 전용.

이 디렉토리는 `experiment.code_identity()`(루트 *.py·broker·strategies·engines) 해시 집합 **밖**이다.
대신 `experiment.llm_identity()` 가 llm/**/*.py 를 따로 해시해 `"llm": True` 페르소나(opus) manifest 에만
넣는다 → 여기를 고치면 opus 장부만 새 실험이 되고 다른 12장부는 그대로 돈다(2026-10-29 사용자 결정).

루트의 `live_select_opus.py`·`run_opus_intraday.py` 는 얇은 진입점이며 바뀌지 않는다.
모듈: client(API 호출·비용 장부) · packet(데이터 패킷) · charts(PNG) · daily(일1런 선정) · intraday(장중 깨우기).
"""
