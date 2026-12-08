"""Run profiles, result fingerprints, de-duplication and one-time migration of legacy folders.

The dashboard has THREE run types ("profiles"); every profile keeps its own results, never mixed with another:

    profile          CLI                                single-company runs               batch (cohort) results
    offline          --mode offline                     data/runs/offline/<CODE>_<ts>     processed-data/batch_offline
    dynamic_llm      --mode dynamic [--llm]             data/runs/dynamic_llm/...         processed-data/batch_dynamic_llm
    dynamic_no_llm   --mode dynamic --no-llm            data/runs/dynamic_no_llm/...      processed-data/batch_dynamic_no_llm

De-duplication: a run gets a FINGERPRINT of its results (scores, metric values, claim verdicts; never timestamps or
timings). If a new run of the same company and profile has the same fingerprint as an older one, the new run is kept and
the older one is deleted (its timing is kept in the survivor's telemetry as `repeat_runs`). Runs whose underlying numbers
differ are never overwritten.

    python -m telemetry.runstore migrate [--dry-run]     move legacy dynamic / offline-with-LLM folders into place

No esg_agents import here: run_agents.py uses this before it sets up the agents.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .common import ROOT, jsonable, outputs_root, read_json, write_json

PROFILES = ("offline", "dynamic_llm", "dynamic_no_llm")
PROFILE_LABEL = {"offline": "Offline", "dynamic_llm": "Dynamic with LLM", "dynamic_no_llm": "Dynamic without LLM"}


def profile_of(base_mode: str, llm_requested: bool) -> str:
    """('offline'|'dynamic', llm?) -> profile. Offline never uses the LLM."""
    if base_mode == "offline":
        return "offline"
    return "dynamic_llm" if llm_requested else "dynamic_no_llm"


def base_mode(profile: str) -> str:
    return "offline" if profile == "offline" else "dynamic"


def telemetry_pair(profile: str) -> Tuple[str, str]:
    """profile -> (mode folder, variant folder) of the telemetry layout outputs/runs/<mode>/<variant>/<run_id>."""
    return {"offline": ("offline", "no_llm"), "dynamic_llm": ("dynamic", "llm"),
            "dynamic_no_llm": ("dynamic", "no_llm")}[profile]


def profile_from_telemetry(mode: str, variant: str) -> str:
    return "offline" if mode == "offline" else ("dynamic_llm" if variant == "llm" else "dynamic_no_llm")


def runs_root(profile: str, root: Optional[Path] = None) -> Path:
    return (Path(root) if root else ROOT) / "data" / "runs" / profile


def batch_root(profile: str, root: Optional[Path] = None) -> Path:
    return (Path(root) if root else ROOT) / "processed-data" / f"batch_{profile}"


# =====================================================================================================
# fingerprint
# =====================================================================================================
def _frame(folder: Path, name: str):
    try:
        import pandas as pd
        p = Path(folder) / name
        return pd.read_csv(p) if p.is_file() else None
    except Exception:
        return None


def _cell(v: Any) -> str:
    try:
        if v is None or v != v:
            return ""
        if isinstance(v, float):
            return f"{round(v, 4):.4f}"
    except Exception:
        pass
    return str(v).strip()


def fingerprint(folder: Path, company: Optional[str] = None) -> Optional[str]:
    """SHA-256 over the run's RESULTS: final scores, every metric value/score, every claim verdict.

    Timestamps, run ids, timings and file paths are excluded, so two runs with the same underlying numbers match
    and any change in a score, a metric value or a verdict makes them differ. None if the run has no scores."""
    folder = Path(folder)
    scores = _frame(folder, "esg_master_scores.csv")
    if scores is None or scores.empty or "Company_Code" not in scores:
        return None
    parts: List[str] = []
    code = company.upper() if company else None

    def rows(frame, keys: List[str], values: List[str], tag: str):
        if frame is None or frame.empty or not all(k in frame for k in keys):
            return
        use = [v for v in values if v in frame]
        sub = frame[frame["Company_Code"].astype(str).str.upper() == code] if code and "Company_Code" in frame else frame
        for _, r in sub.sort_values(keys).iterrows():
            parts.append(tag + "|" + "|".join(_cell(r[k]) for k in keys) + "|" + "|".join(_cell(r[v]) for v in use))

    rows(scores, ["Company_Code"], [c for c in scores.columns if c.endswith("Score") or c in (
        "Master_ESG_Score", "Rank", "Quality_Gate_Status", "Risk_Level", "Score_Basis", "Live_Weight_Used",
        "Live_Signals_Used", "Trust_Score_10", "Evidence_Confidence")], "S")
    rows(_frame(folder, "esg_metric_scores.csv"), ["Company_Code", "Metric_Name"],
         ["Value", "Metric_Value", "Score_0_10", "Status", "Unit"], "M")
    rows(_frame(folder, "brsr_extracted_metrics.csv"), ["Company_Code", "Metric_Name"],
         ["Metric_Value", "Validation_Status", "Final_Source"], "B")
    rows(_frame(folder, "greenwashing_claims.csv"), ["Company_Code", "Claim_ID"],
         ["Verdict", "LLM_Verdict", "Judgement_Source", "Confidence"], "C")
    rows(_frame(folder, "greenwashing_detection.csv"), ["Company_Code"], ["Inconsistency_Risk_Score", "Trust_Score"], "G")
    rows(_frame(folder, "esg_year_scores.csv"), ["Company_Code", "Financial_Year"],           # per-year scores are results too
         ["Status", "BRSR_Score", "Environmental_Score", "Social_Score", "Governance_Score", "Usable_Metrics"], "Y")
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest() if parts else None


# =====================================================================================================
# de-duplication
# =====================================================================================================
def _meta(folder: Path) -> Dict[str, Any]:
    return read_json(Path(folder) / "run_mode.json") or {}


def dedupe_single(new_dir: Path, fp: Optional[str], keep_log: bool = True) -> List[Dict[str, Any]]:
    """Delete OLDER single-company run folders (same profile folder, same company) whose fingerprint equals `fp`.

    Returns one entry per deleted run: {run, started, seconds, telemetry_source}."""
    new_dir = Path(new_dir)
    removed: List[Dict[str, Any]] = []
    if not fp or not new_dir.parent.is_dir():
        return removed
    query = (_meta(new_dir).get("query") or "")
    code = None
    scores = _frame(new_dir, "esg_master_scores.csv")
    if scores is not None and len(scores) == 1:
        code = str(scores["Company_Code"].iloc[0]).upper()
    if not code:
        return removed
    for d in sorted(new_dir.parent.iterdir()):
        if d == new_dir or not d.is_dir():
            continue
        other = _frame(d, "esg_master_scores.csv")
        if other is None or len(other) != 1 or str(other["Company_Code"].iloc[0]).upper() != code:
            continue
        if fingerprint(d) == fp:
            rep = read_json(d / "agent_run_report.json") or {}
            removed.append({"run": d.name, "started": _meta(d).get("started"),
                            "seconds": (rep.get("timing") or {}).get("total_seconds"), "source_dir": str(d)})
            shutil.rmtree(d, ignore_errors=True)
    return removed


def dedupe_telemetry(root: Path, profile: str, company_key: str, scope: str, fp: Optional[str],
                     exclude_run_id: str) -> List[Dict[str, Any]]:
    """Delete OLDER telemetry runs of the same profile/company/scope with the same fingerprint; return their timings
    (plus any repeat_runs they had already collected) so the survivor can keep them as `repeat_runs`."""
    mode, variant = telemetry_pair(profile)
    base = Path(root) / "runs" / mode / variant
    out: List[Dict[str, Any]] = []
    if not fp or not base.is_dir():
        return out
    for d in base.iterdir():
        m = read_json(d / "run_metrics.json") if d.is_dir() and d.name != exclude_run_id else None
        if not isinstance(m, dict) or m.get("kind") != "pipeline":
            continue
        if m.get("company_key") != company_key or (m.get("scope") or "") != scope or m.get("fingerprint") != fp:
            continue
        t = m.get("timing") or {}
        out.append({"run_id": m.get("run_id"), "timestamp": m.get("timestamp"), "run_seconds": t.get("run_seconds") or t.get("total_seconds"),
                    "peak_rss_mb": (m.get("resources") or {}).get("peak_rss_mb"),
                    "llm_calls": ((m.get("calls") or {}).get("llm") or {}).get("calls"),
                    "agent_seconds": {k: a.get("seconds") for k, a in (m.get("agents") or {}).items()}})
        out.extend(m.get("repeat_runs") or [])
        shutil.rmtree(d, ignore_errors=True)
    return out


def repeat_stats(metrics: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Mean / spread of run time over this run and its de-duplicated repeats (identical results)."""
    secs = [(metrics.get("timing") or {}).get("run_seconds") or (metrics.get("timing") or {}).get("total_seconds")]
    secs += [r.get("run_seconds") for r in (metrics.get("repeat_runs") or [])]
    secs = [float(x) for x in secs if x]
    if len(secs) < 2:
        return None
    mean = sum(secs) / len(secs)
    sd = (sum((x - mean) ** 2 for x in secs) / (len(secs) - 1)) ** 0.5
    return {"runs": len(secs), "mean_seconds": round(mean, 3), "std_seconds": round(sd, 3), "min_seconds": round(min(secs), 3),
            "max_seconds": round(max(secs), 3), "cv_percent": round(100 * sd / mean, 1) if mean else None}


def compute_regression(root: Path, profile: str, metrics: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Compare with the previous run of the same run type / company / scope that had DIFFERENT results."""
    mode, variant = telemetry_pair(profile)
    base = Path(root) / "runs" / mode / variant
    best = None
    if base.is_dir():
        for d in base.iterdir():
            m = read_json(d / "run_metrics.json") if d.is_dir() else None
            if (isinstance(m, dict) and m.get("kind") == "pipeline" and m.get("run_id") != metrics.get("run_id")
                    and m.get("company_key") == metrics.get("company_key") and m.get("scope") == metrics.get("scope")
                    and m.get("status") == "completed" and str(m.get("timestamp")) < str(metrics.get("timestamp"))):
                if best is None or str(m.get("timestamp")) > str(best.get("timestamp")):
                    best = m
    if best is None:
        return None

    def g(m, *path):
        for k in path:
            m = m.get(k) if isinstance(m, dict) else None
        return m
    mn, mp = g(metrics, "results", "scores", "master"), g(best, "results", "scores", "master")
    d_master = None if mn is None or mp is None else round(mn - mp, 3)
    cov_n, cov_p = g(metrics, "results", "metric_coverage", "coverage"), g(best, "results", "metric_coverage", "coverage")
    d_cov = None if cov_n is None or cov_p is None else round(100 * (cov_n - cov_p), 2)
    t_n = g(metrics, "timing", "run_seconds") or g(metrics, "timing", "total_seconds")
    t_p = g(best, "timing", "run_seconds") or g(best, "timing", "total_seconds")
    ratio = round(t_n / t_p, 2) if t_n and t_p else None
    flags = []
    if d_master is not None and abs(d_master) >= 1.0:
        flags.append(f"final score moved {d_master:+.2f} points")
    if d_cov is not None and d_cov <= -2.0:
        flags.append(f"metric coverage dropped {abs(d_cov):.1f} pp")
    if ratio is not None and ratio >= 1.5:
        flags.append(f"run was {ratio}x slower")
    return {"previous_run": best.get("run_id"), "previous_timestamp": best.get("timestamp"), "master_delta": d_master,
            "coverage_delta_pp": d_cov, "time_ratio": ratio, "flags": flags, "status": "attention" if flags else "ok"}


# =====================================================================================================
# one-time migration of legacy layouts
# =====================================================================================================
def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def migrate_legacy(root: Optional[Path] = None, dry_run: bool = False) -> Dict[str, List[str]]:
    """Idempotent. Nothing is deleted: offline-with-LLM results (an option that no longer exists) go to a quarantine
    folder, legacy dynamic results are moved into dynamic_llm / dynamic_no_llm according to their run_mode.json."""
    repo = Path(root) if root else ROOT
    moves: List[Tuple[Path, Path]] = []
    quarantine = repo / "data" / "_quarantine"
    q = _stamp()

    def llm_flag(folder: Path) -> bool:
        m = _meta(folder)
        return bool(m.get("llm_requested") or m.get("llm_used"))

    # single runs
    legacy_dyn = repo / "data" / "runs" / "dynamic"
    if legacy_dyn.is_dir():
        for d in legacy_dyn.iterdir():
            if d.is_dir():
                moves.append((d, runs_root("dynamic_llm" if llm_flag(d) else "dynamic_no_llm", repo) / d.name))
    off = repo / "data" / "runs" / "offline"
    if off.is_dir():
        for d in off.iterdir():
            if d.is_dir() and llm_flag(d):
                moves.append((d, quarantine / f"offline_with_llm_{q}" / "runs" / d.name))
    # batches
    b_dyn = repo / "processed-data" / "batch_dynamic"
    if b_dyn.is_dir():
        target = batch_root("dynamic_llm" if llm_flag(b_dyn) else "dynamic_no_llm", repo)
        moves.append((b_dyn, target))
    b_off = repo / "processed-data" / "batch_offline"
    if b_off.is_dir() and llm_flag(b_off):
        moves.append((b_off, quarantine / f"offline_with_llm_{q}" / "batch_offline"))
    # telemetry written while offline-with-LLM existed
    tele = outputs_root(repo / "outputs") if root else outputs_root()
    t_off_llm = tele / "runs" / "offline" / "llm"
    if t_off_llm.is_dir():
        moves.append((t_off_llm, quarantine / f"offline_with_llm_{q}" / "telemetry_llm"))
    t_cmp = tele / "runs" / "offline" / "compare"
    if t_cmp.is_dir():
        moves.append((t_cmp, quarantine / f"offline_with_llm_{q}" / "telemetry_compare"))

    done: Dict[str, List[str]] = {"moved": [], "skipped": []}
    for src, dst in moves:
        if dst.exists():
            done["skipped"].append(f"{src} (target exists: {dst})")
            continue
        done["moved"].append(f"{src}  ->  {dst}")
        if not dry_run:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
    for legacy in (legacy_dyn,):                           # drop now-empty legacy folders
        if not dry_run and legacy.is_dir() and not any(legacy.iterdir()):
            legacy.rmdir()
    if done["moved"] and not dry_run:
        log = repo / "data" / "migration_log.json"
        prev = read_json(log) or []
        prev.append({"when": datetime.now().isoformat(timespec="seconds"), **done})
        write_json(log, prev)
    return done


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] != "migrate":
        print(__doc__)
        return 2
    res = migrate_legacy(dry_run="--dry-run" in argv)
    for line in res["moved"]:
        print(("would move: " if "--dry-run" in argv else "moved: ") + line)
    for line in res["skipped"]:
        print("skipped: " + line)
    if not res["moved"] and not res["skipped"]:
        print("nothing to migrate")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
