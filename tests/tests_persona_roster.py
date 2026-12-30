"""Run: python tests/tests_persona_roster.py — missing valuations must not hide registration."""
import sys
import tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dashboard.build_data import persona_roster, read_persona
from personas import PERSONAS
from experiment import runtime_home


def main():
    with tempfile.TemporaryDirectory() as directory:
        home = Path(directory)
        runtime_home(home).mkdir(parents=True)
        assert read_persona("buffett", home, closes={}, offline=True) is None
        observed = [{"name": n} for n in list(PERSONAS)[5:10]]
        roster = persona_roster([("buffett", str(home))], observed)
        assert {r["name"] for r in roster} == set(PERSONAS)
        assert len([r for r in roster if r["availability"] == "available"]) == 5
        buffett = next(r for r in roster if r["name"] == "buffett")
        assert buffett["availability"] == "valuation_missing" and "새 실험" in buffett["reason"]
        assert "summary" not in buffett and "ret" not in buffett
        assert all(r["availability"] == "home_missing" for r in persona_roster([], []))
        assert len(persona_roster([("custom", str(home))], [])) == len(PERSONAS) + 1
    print("PASS: all registered personas remain visible with five or zero valuations")
    return 0


if __name__ == "__main__":
    sys.exit(main())
