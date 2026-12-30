"""opus 페르소나 장중 깨우기 진입점 — `python run_opus_intraday.py --slot 10:30` (paper 전용).

구현은 `llm/intraday.py`(해시 집합 밖). VM 태스크 `ustrade-opus-{1030,1530}` 가 UTC 고정 시각(14:00·19:00)에
띄우고, 모듈이 ET 슬롯까지 대기하므로 DST 전환에도 09:30/14:30 로 밀리지 않는다. 장외·휴장이면 skip.
"""
import sys

from llm.intraday import main

if __name__ == "__main__":
    sys.exit(main())
