"""Shared paths, labels, palette and run-folder readers for the telemetry layer."""
from __future__ import annotations

import json
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_VERSION = "1.0"
MODES = ("offline", "dynamic")
VARIANTS = ("llm", "no_llm")                     # folder names; UI labels: With LLM / Without LLM
VARIANT_LABEL = {"llm": "With LLM", "no_llm": "Without LLM"}
CHART_FILES = [
    "01_test_coverage", "02_execution_latency", "03_agent_contributions",
    "04_model_explainability", "05_system_overview_dashboard", "06_llm_ablation_delta", "07_metric_coverage",
]
RUN_NAME = re.compile(r"^[A-Za-z0-9_\-]+$")

# One fixed, colour-blind-safe colour per agent (Okabe-Ito + neutrals), identical in every chart.
AGENT_META: Dict[str, Dict[str, str]] = {
    "agent0": {"label": "Discovery (A0)", "short": "A0 Discovery", "color": "#999999"},
    "agent1": {"label": "BRSR extraction (A1)", "short": "A1 BRSR", "color": "#0072B2"},
    "agent2": {"label": "CPCB / air quality (A2)", "short": "A2 CPCB", "color": "#009E73"},
    "agent3": {"label": "News sentiment (A3)", "short": "A3 News", "color": "#E69F00"},
    "agent4": {"label": "Financial / market (A4)", "short": "A4 Financial", "color": "#CC79A7"},
    "agent5": {"label": "Greenwashing consistency (A5)", "short": "A5 Greenwashing", "color": "#D55E00"},
    "agent6": {"label": "Aggregation / scoring (A6)", "short": "A6 Aggregation", "color": "#56B4E9"},
    "agent7": {"label": "Explainability (A7)", "short": "A7 Explainability", "color": "#F0E442"},
    "agent8": {"label": "Validation (A8)", "short": "A8 Validation", "color": "#444444"},
}
LLM_META = {"label": "LLM reasoning", "short": "LLM reasoning", "color": "#6A3D9A"}
AGENT_ORDER = list(AGENT_META)
PROFILE_COLOR = {"offline": "#DDAA33", "dynamic_llm": "#332288", "dynamic_no_llm": "#88CCEE"}   # colour-blind safe (Tol)
PROFILE_LABEL = {"offline": "Offline", "dynamic_llm": "Dynamic with LLM", "dynamic_no_llm": "Dynamic without LLM"}
VARIANT_COLOR = {"llm": "#332288", "no_llm": "#DDAA33"}          # With / Without LLM (Tol bright, colour-blind safe)
STATUS_COLOR = {"passed": "#009E73", "failed": "#D55E00", "errors": "#CC79A7", "skipped": "#999999"}
VERDICT_COLOR = {"consistent": "#009E73", "potential_inconsistency": "#D55E00", "insufficient_evidence": "#999999"}
COVERAGE_COLOR = {"found": "#009E73", "quarantined": "#CC79A7", "not_found": "#999999"}
SIGN_COLOR = {"positive": "#0072B2", "negative": "#D55E00"}


def telemetry_enabled() -> bool:
    return os.getenv("ESG_TELEMETRY", "1").strip().lower() not in ("0", "false", "off", "no")


def outputs_root(root: Optional[Path] = None) -> Path:
    """Default: <project>/outputs. Override with ESG_TELEMETRY_DIR or by passing `root`."""
    if root is not None:
        return Path(root)
    return Path(os.getenv("ESG_TELEMETRY_DIR")) if os.getenv("ESG_TELEMETRY_DIR") else ROOT / "outputs"


def variant_name(llm_enabled: bool) -> str:
    return "llm" if llm_enabled else "no_llm"


def run_path(root: Path, mode: str, variant: str, run_id: str) -> Path:
    return Path(root) / "runs" / mode / variant / run_id


def compare_path(root: Path, mode: str, company_key: str) -> Path:
    return Path(root) / "runs" / mode / "compare" / company_key


def slug(text: str, limit: int = 24) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "", str(text or "")).upper()[:limit]
    return s or "ALL"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def jsonable(obj: Any) -> Any:
    """Make a structure JSON-safe: NaN/inf -> None, numpy -> python, Path -> str."""
    try:
        import numpy as np
    except Exception:                                    # pragma: no cover
        np = None
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [jsonable(v) for v in obj]
    if np is not None and isinstance(obj, np.generic):
        obj = obj.item()
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, Path):
        return str(obj)
    return obj


def write_json(path: Path, payload: Any) -> None:
    """Atomic write (temp file + replace) so a reader never sees a half-written file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(jsonable(payload), indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ----------------------------------------------------------- readers used by the dashboard API --
def run_summary(metrics: Dict[str, Any], run_dir: Path) -> Dict[str, Any]:
    res = metrics.get("results") or {}
    return {
        "run_id": metrics.get("run_id"), "kind": metrics.get("kind"), "trigger": metrics.get("trigger"),
        "run_mode": metrics.get("run_mode"), "llm_enabled": metrics.get("llm_enabled"),
        "scope": metrics.get("scope") or ("batch" if metrics.get("company_key") == "ALL" else "single"),
        "profile": metrics.get("profile"), "repeats": len(metrics.get("repeat_runs") or []),
        "llm_effective": metrics.get("llm_effective"), "company": metrics.get("company"),
        "company_key": metrics.get("company_key"), "timestamp": metrics.get("timestamp"),
        "status": metrics.get("status"),
        "total_seconds": (metrics.get("timing") or {}).get("total_seconds"),
        "master_score": (res.get("scores") or {}).get("master"),
        "tests": {k: (metrics.get("tests") or {}).get(k) for k in ("total", "passed", "failed", "errors", "skipped")}
        if metrics.get("kind") == "tests" else None,
        "charts": [c for c in (metrics.get("artifacts") or {}).get("charts", []) if c.endswith(".png")],
        "has_ablation": bool((metrics.get("ablation") or {}).get("status") == "ok"),
    }


def list_runs(root: Path, mode: str, variant: str, limit: int = 200, scope: Optional[str] = None) -> List[Dict[str, Any]]:
    base = Path(root) / "runs" / mode / variant
    rows: List[Dict[str, Any]] = []
    if not base.is_dir():
        return rows
    for d in base.iterdir():
        m = read_json(d / "run_metrics.json") if d.is_dir() else None
        if isinstance(m, dict):
            rows.append(run_summary(m, d))
    if scope:                                              # "single" | "batch"; test runs belong to neither
        rows = [r for r in rows if r.get("kind") == "tests" or r.get("scope") == scope] if scope == "tests" else \
               [r for r in rows if r.get("kind") != "tests" and r.get("scope") == scope]
    rows.sort(key=lambda r: str(r.get("timestamp") or ""), reverse=True)
    return rows[:limit]


def load_run(root: Path, mode: str, variant: str, run_id: str) -> Optional[Dict[str, Any]]:
    if not RUN_NAME.match(run_id or ""):
        return None
    return read_json(run_path(root, mode, variant, run_id) / "run_metrics.json")
