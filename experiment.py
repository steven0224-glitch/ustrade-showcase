"""Immutable paper experiment identity. Existing runtime books are never migrated in place."""
import hashlib
import json
import os
import re
import subprocess
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path

EXECUTION_MODEL = "post_signal_raw_minute_v1"
ROOT = Path(__file__).resolve().parent


def version(persona=None):
    """실험 버전. "llm": True 페르소나(opus)는 기본 버전 뒤에 llm/ 소스 해시 8자를 붙인다 — llm/ 가 바뀌면 그 페르소나만
    새 폴더(=새 장부)로 넘어가고, 다른 장부는 기본 버전에 머문다(2026-10-29: 해시 불일치로 manifest 가 거부돼 opus 가
    매 틱 error 로 멈추던 1차 설계를 대체)."""
    value = os.environ.get("USTRADE_EXPERIMENT_VERSION", "paper-v3-12")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", value):
        raise ValueError("Invalid USTRADE_EXPERIMENT_VERSION")
    if persona and is_llm_persona(persona):
        value = f"{value}-llm{llm_identity()[:8]}"
    return value


def is_llm_persona(persona) -> bool:
    try:
        import personas
        return bool(personas.PERSONAS.get(persona, {}).get("llm"))
    except Exception:
        return False


def persona_of_home(home) -> str | None:
    """home 폴더명 `ustrade-paper-<name>` → name (대시보드·paper_nav 처럼 이름 없이 경로만 가진 호출측용)."""
    name = Path(home).name
    return name[len("ustrade-paper-"):] if name.startswith("ustrade-paper-") else None


def runtime_home(home, persona=None):
    home = Path(home)
    if home.parent.name == "experiments":
        return home
    return home / "experiments" / version(persona if persona is not None else persona_of_home(home))


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def atomic_json(path, value):
    from paths import atomic_replace
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        with temp.open("w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, allow_nan=False, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        if not atomic_replace(temp, path):
            raise OSError(f"Durable write failed: {path}")
    finally:
        temp.unlink(missing_ok=True)


def code_identity():
    try:
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT,
                                           text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        revision = "unavailable"
    files = list(ROOT.glob("*.py"))
    for directory in ("broker", "strategies", "engines"):
        files.extend((ROOT / directory).rglob("*.py"))
    files.extend(p for p in (ROOT / "tools" / "paper_service.py",) if p.exists())
    digest = hashlib.sha256()
    for path in sorted(files):
        if path.name == "test_suites.py":
            continue
        digest.update(str(path.relative_to(ROOT)).encode())
        digest.update(path.read_bytes())
    return {"code_revision": revision, "source_hash": digest.hexdigest()}


def llm_identity():
    """llm/ 패키지(opus 전용) 소스 해시 — code_identity 집합 밖. "llm": True 페르소나 manifest 에만 기록해
    여기 변경이 opus 장부만 새 실험으로 만들고 나머지 장부는 건드리지 않게 한다(2026-10-29)."""
    digest = hashlib.sha256()
    for path in sorted((ROOT / "llm").rglob("*.py")):
        digest.update(str(path.relative_to(ROOT)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def ensure_manifest(home, persona, cfg, universe, seed, meta=None, now=None):
    """Call under the book/run lock. Any parameter/source drift stops this experiment."""
    home = Path(home)
    meta = meta or {}
    config = asdict(cfg) if is_dataclass(cfg) else dict(cfg)
    identity = code_identity()
    if meta.get("llm"):
        identity["llm_source_hash"] = llm_identity()
    settings = {"config": config, "universe": sorted(universe), "seed": seed,
                "intraday": bool(meta.get("intraday")), "intraday_cfg": meta.get("intraday_cfg", {}),
                "daily_run": bool(meta.get("daily_run", not meta.get("intraday"))),
                "watchlist": list(meta.get("watchlist", [])),
                "commission": float(os.environ.get("USTRADE_PAPER_FEE_RATE") or .001),
                "free_below": float(os.environ.get("USTRADE_PAPER_FREE_BELOW") or 10),
                "execution_model": EXECUTION_MODEL + ("+toss_received_intraday" if meta.get("intraday") else ""), "participation_rate": .01,
                "quote_max_age_seconds": 180,
                "execution_paths": {
                    "daily": {"timestamp_kind": "exchange_bar", "participation_rate": .01},
                    "intraday": {"timestamp_kind": "received", "participation_rate": None,
                                 "exchange_freshness_verified": False} if meta.get("intraday") else None}}
    fingerprint = canonical_hash(settings)
    path = home / "state" / "experiment.json"
    if path.exists():
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if manifest.get("config_hash") != fingerprint or manifest.get("source_hash") != identity["source_hash"] \
                or manifest.get("llm_source_hash") != identity.get("llm_source_hash"):
            raise ValueError("Experiment settings/code changed; choose a new USTRADE_EXPERIMENT_VERSION (old book preserved)")
        return manifest
    manifest = {"schema_version": 1, "experiment_id": f"{version(persona)}:{persona or 'paper'}:{fingerprint[:12]}",
                "version": version(persona), "persona": persona, "config_hash": fingerprint,
                "created_at": (now or datetime.now(timezone.utc)).isoformat(),
                "comparison_group": meta.get("comparison_group"), "seed": seed,
                **identity, **settings}
    atomic_json(path, manifest)
    return manifest


def record_identity(manifest, data_asof=None):
    return {**{k: manifest.get(k) for k in ("experiment_id", "config_hash", "code_revision",
                                          "source_hash", "llm_source_hash", "execution_model", "comparison_group")},
            "data_asof": data_asof}
