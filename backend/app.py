"""ESG Intelligence backend (v5.4).

    python -m uvicorn backend.app:app --reload        then open http://127.0.0.1:8000

On-demand analysis spawns `run_agents.py --company ...` in its own process and
output folder (data/runs/<symbol>_<time>), so a single-company run never
overwrites the batch (50-company) results in processed-data/.
"""
from __future__ import annotations

import json
from contextlib import asynccontextmanager
import os
import re
import shutil
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from fastapi.responses import FileResponse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
BASE = ROOT / "processed-data"
RUNS_ROOT = ROOT / "data" / "runs"
JOBS_ROOT = ROOT / "data" / "jobs"
PROFILES = ("offline", "dynamic_llm", "dynamic_no_llm")      # the three run types; each keeps its own results
MODES = PROFILES + ("dynamic",)                              # "dynamic" = legacy alias, migrated at start-up
RUN_NAME = re.compile(r"^[A-Za-z0-9_\-]+$")
FRONTEND = ROOT / "frontend"
from telemetry import common as tele_common          # run telemetry (outputs/runs/<mode>/<llm|no_llm>/<run_id>/)
from telemetry import runstore                       # run profiles, fingerprints, legacy migration
TELE_VARIANTS = tele_common.VARIANTS

@asynccontextmanager
async def lifespan(_app):
    try:
        moved = runstore.migrate_legacy()["moved"]       # legacy dynamic / offline-with-LLM folders -> their own profile
        if moved:
            print(f"[migration] {len(moved)} legacy folder(s) moved; see data/migration_log.json", flush=True)
    except Exception as exc:                             # never block start-up
        print(f"[migration] skipped: {exc}", flush=True)
    reap_incomplete()          # kill leftover run processes and delete unfinished run folders
    yield


app = FastAPI(title="ESG Intelligence System", version="5.5", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
JOBS: Dict[str, Dict[str, Any]] = {}


# ----------------------------------------------------------------- helpers --
def norm_mode(mode: Optional[str]) -> str:
    m = (mode or "offline").lower()
    return m if m in MODES else "offline"


def cli_mode_args(profile: str) -> list:
    """run_agents.py arguments for a profile."""
    if profile == "offline":
        return ["--mode", "offline"]
    return ["--mode", "dynamic"] + (["--no-llm"] if profile == "dynamic_no_llm" else [])


def request_profile(mode: Optional[str], use_llm: bool = True) -> str:
    """Accept a profile, or the legacy pair (mode='dynamic', use_llm)."""
    m = norm_mode(mode)
    if m == "dynamic":
        return "dynamic_llm" if use_llm else "dynamic_no_llm"
    return m


def batch_dir(mode: str) -> Path:
    return BASE / f"batch_{norm_mode(mode)}"


def runs_dir(mode: str) -> Path:
    return RUNS_ROOT / norm_mode(mode)


def csv_rows(folder: Path, name: str, code: Optional[str] = None) -> list:
    p = folder / name
    if not p.exists():
        return []
    try:
        df = pd.read_csv(p)
    except Exception:
        return []
    if code and "Company_Code" in df:
        df = df[df["Company_Code"].astype(str).str.upper() == code.upper()]
    return json.loads(df.to_json(orient="records"))      # NaN -> null


def mode_capabilities(folder: Path, code: Optional[str] = None) -> Dict[str, bool]:
    scores = csv_rows(folder, "esg_master_scores.csv", code)
    metrics = csv_rows(folder, "esg_metric_scores.csv", code)
    brsr = csv_rows(folder, "brsr_extracted_metrics.csv", code)
    market = csv_rows(folder, "stock_esg_correlation.csv", code)
    news = csv_rows(folder, "esg_news_company_summary.csv", code)
    air = csv_rows(folder, "company_location_environmental_risk.csv", code)
    claims = csv_rows(folder, "greenwashing_claims.csv", code)
    consistency = csv_rows(folder, "greenwashing_detection.csv", code)
    report = json_file(folder, "agent_run_report.json") or {}
    agents = report.get("agents") or []
    evidence = json_file(folder, "esg_evidence_packages.json") or {}
    return {
        "dashboard": bool(scores),
        "performance": bool(metrics or brsr),
        "market": any(row.get("Coverage") == "price_data" for row in market),
        "news": bool(news),
        "environment": bool(air),
        "greenwashing": bool(claims or consistency or any(
            a.get("agent_id") == "agent5" and a.get("status") == "completed" for a in agents)),
        "agents": bool(agents),
        "timing": (folder / "run_metrics.json").is_file(),
        "sources": bool(brsr or (evidence and (code is None or code in evidence))),
        "validation": (folder / "validation_summary.json").is_file(),
        "cohort": bool(scores),
    }


def json_file(folder: Path, name: str) -> Any:
    p = folder / name
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except Exception:
        return None


def resolve_folder(mode: str, run: Optional[str]) -> Path:
    if run in (None, "", "batch"):
        return batch_dir(mode)
    if not RUN_NAME.match(run):
        raise HTTPException(400, "bad run name")
    p = runs_dir(mode) / run
    if not p.is_dir():
        raise HTTPException(404, f"run '{run}' not found in {mode} mode")
    return p


def run_info(d: Path, mode: str) -> Dict[str, Any]:
    """Summary of a run folder. `ok` is True only for runs where EVERY agent completed and scores exist."""
    rep = json_file(d, "agent_run_report.json") or {}
    meta = json_file(d, "run_mode.json") or {}
    agents = rep.get("agents") or []
    ok = bool(rep) and bool(agents) and all(a.get("status") in ("completed", "skipped") for a in agents) \
        and (d / "esg_master_scores.csv").exists()
    state = "completed" if ok else ("running_or_crashed" if not rep else "failed")
    return {"run": d.name, "mode": mode, "companies": rep.get("companies") or [],
            "finished": rep.get("finished") or meta.get("finished"), "started": meta.get("started"),
            "total_seconds": (rep.get("timing") or {}).get("total_seconds"),
            "llm": rep.get("llm"), "llm_used": rep.get("llm_mode"), "live_data": meta.get("live_data"),
            "ok": ok, "state": state, "source": run_source(d, False)}


def list_runs(mode: str, include_invalid: bool = False) -> Dict[str, Any]:
    out, hidden = [], 0
    d0 = runs_dir(mode)
    if d0.exists():
        for d in d0.iterdir():
            if not d.is_dir():
                continue
            info = run_info(d, mode)
            if info["ok"] or include_invalid:
                out.append(info)
            else:
                hidden += 1
    out.sort(key=lambda r: r["run"], reverse=True)          # folder names end with a timestamp
    return {"runs": out, "hidden_unfinished_or_failed": hidden}


def latest_run_for(mode: str, code: str) -> Optional[Path]:
    for r in list_runs(mode)["runs"]:
        if code.upper() in [c.upper() for c in r["companies"]]:
            return runs_dir(mode) / r["run"]
    return None


def _batch_is_complete(folder: Path, returncode: int) -> bool:
    if returncode != 0:
        return False
    report = json_file(folder, "agent_run_report.json") or {}
    metadata = json_file(folder, "run_mode.json") or {}
    agents = report.get("agents") or []
    return (metadata.get("status") == "completed" and bool(agents)
            and all(agent.get("status") in ("completed", "skipped") for agent in agents)
            and (folder / "esg_master_scores.csv").is_file())


def _publish_batch(mode: str, staging: Path) -> Optional[str]:
    """Replace a mode's published batch only after a complete run has been staged."""
    from esg_agents.publishing import publish_directory
    return publish_directory(staging, batch_dir(mode))


def _job_progress(job: Dict[str, Any]) -> Dict[str, Any]:
    expected = job.get("expected_agents") or []
    states = {agent_id: "waiting" for agent_id in expected}
    for line in job.get("log", []):
        match = re.search(r"\[(agent\d+)\]\s+(start|completed|stalled|failed|max_steps)", line)
        if match and match.group(1) in states:
            states[match.group(1)] = "running" if match.group(2) == "start" else match.group(2)
        skipped = re.search(r"\[supervisor\]\s+(agent\d+)\s+skipped:", line)
        if skipped and skipped.group(1) in states:
            states[skipped.group(1)] = "skipped"
    done = sum(state in ("completed", "skipped") for state in states.values())
    return {"agents": [{"id": agent_id, "status": state} for agent_id, state in states.items()],
            "completed": done, "total": len(states),
            "percent": round(100 * done / len(states)) if states else 0,
            "current": [agent_id for agent_id, state in states.items() if state == "running"]}


def _persist_job(job: Dict[str, Any]) -> None:
    JOBS_ROOT.mkdir(parents=True, exist_ok=True)
    path = JOBS_ROOT / f"{job['id']}.json"
    temp = path.with_suffix(".tmp")
    snapshot = {key: job.get(key) for key in
                ("id", "company", "mode", "status", "log", "run", "error", "warning",
                 "expected_agents", "_staging_dir")}
    snapshot["progress"] = _job_progress(job)
    temp.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    os.replace(temp, path)


# ---------------------------------------------------------------- endpoints --
@app.get("/api/health")
def health():
    from esg_agents.framework import LLMBrain
    b = LLMBrain(enabled=True)
    modes = {}
    for mode in PROFILES:
        folder = batch_dir(mode)
        run_report = json_file(folder, "agent_run_report.json") or {}
        metrics = json_file(folder, "run_metrics.json") or {}
        modes[mode] = {
            "batch_ready": (folder / "esg_master_scores.csv").exists(),
            "runs": len(list_runs(mode)["runs"]),
            "data_sources": metrics.get("data_sources", []),
            "llm_mode": bool(run_report.get("llm_mode")),
        }
    return {"status": "ok", "llm": b.describe(), "modes": modes}


@app.get("/api/cohort")
def cohort(mode: str = "offline"):
    folder = batch_dir(mode)
    rows = csv_rows(folder, "esg_master_scores.csv")
    metrics = json_file(folder, "run_metrics.json") or {}
    return {"mode": norm_mode(mode), "companies": sorted(rows, key=lambda r: (r.get("Rank") is None, r.get("Rank") or 1e9)),
            "meta": json_file(folder, "run_mode.json"), "llm_usage": metrics.get("llm_usage"),
            "capabilities": mode_capabilities(folder)}


@app.get("/api/metric-coverage")
def metric_coverage(mode: str = "offline", variant: Optional[str] = None):
    allowed_variants = {"offline", "dynamic_llm", "dynamic_no_llm"}
    if variant is not None:
        variant = variant.lower()
        if variant not in allowed_variants:
            raise HTTPException(400, f"unsupported metric coverage variant: {variant}")
        mode = "offline" if variant == "offline" else "dynamic"
        variants = [variant]
        if variant == "dynamic_no_llm":
            variants.append("dynamic")
    else:
        mode = norm_mode(mode)
        variants = ["offline"] if mode == "offline" else [
            "dynamic_llm", "dynamic_no_llm", "dynamic",
        ]

    candidates = []
    for candidate_variant in variants:
        stats_root = BASE / "statistics" / candidate_variant
        if not stats_root.is_dir():
            continue
        for folder in stats_root.iterdir():
            if not folder.is_dir():
                continue
            metadata = json_file(folder, "run_metadata.json")
            saved_variant = metadata.get("run_variant") if metadata else None
            if saved_variant is None and metadata:
                saved_variant = "offline" if metadata.get("mode") == "offline" else "dynamic_no_llm"
            if (metadata and metadata.get("mode") == mode
                    and (variant is None or saved_variant == variant)
                    and (folder / "company_metric_summary.csv").is_file()
                    and (folder / "company_metric_details.csv").is_file()):
                candidates.append((str(metadata.get("generated") or ""), folder.name, folder, metadata))
    if not candidates:
        return {"mode": mode, "variant": variant or mode, "available": False,
                "run_id": None, "generated": None,
                "summary": [], "details": []}

    _, _, folder, metadata = max(candidates, key=lambda item: (item[0], item[1]))
    summary = csv_rows(folder, "company_metric_summary.csv")
    details = csv_rows(folder, "company_metric_details.csv")
    if not summary or not details:
        raise HTTPException(500, f"metric statistics in {folder} are empty or unreadable")
    saved_variant = metadata.get("run_variant") or (
        "offline" if mode == "offline" else "dynamic_no_llm"
    )
    return {"mode": mode, "variant": saved_variant, "available": True,
            "run_id": metadata.get("run_id"), "generated": metadata.get("generated"),
            "llm_requested": metadata.get("llm_requested", False),
            "llm_used": metadata.get("llm_used", False),
            "summary": summary, "details": details}


# ------------------------------------------------------------- run telemetry --
TELE_FILE = re.compile(r"^[A-Za-z0-9_\-]+\.(png|svg)$")


def _tele_variant(variant: str) -> str:
    if variant not in TELE_VARIANTS:
        raise HTTPException(400, "variant must be 'llm' or 'no_llm'")
    return variant


def _tele_target(profile: Optional[str], mode: Optional[str], variant: Optional[str]):
    """(telemetry mode folder, variant folder) from a profile, or from the legacy mode + variant pair."""
    if profile:
        p = request_profile(profile)
        return runstore.telemetry_pair(p)
    return runstore.base_mode(norm_mode(mode)), _tele_variant(variant or "no_llm")


@app.get("/api/telemetry/runs")
def telemetry_runs(profile: Optional[str] = None, scope: Optional[str] = None, mode: str = "offline",
                   variant: str = "no_llm"):
    """Recorded runs of ONE profile (offline | dynamic_llm | dynamic_no_llm), newest first.
    scope: single (one company), batch (cohort) or tests."""
    if scope not in (None, "single", "batch", "tests"):
        raise HTTPException(400, "scope must be single, batch or tests")
    tm, tv = _tele_target(profile, mode, variant)
    return {"profile": runstore.profile_from_telemetry(tm, tv), "scope": scope,
            "runs": tele_common.list_runs(tele_common.outputs_root(), tm, tv, scope=scope)}


@app.get("/api/telemetry/run")
def telemetry_run(run: str, profile: Optional[str] = None, mode: str = "offline", variant: str = "no_llm"):
    tm, tv = _tele_target(profile, mode, variant)
    m = tele_common.load_run(tele_common.outputs_root(), tm, tv, run)
    if m is None:
        raise HTTPException(404, "telemetry run not found")
    return m


@app.get("/api/compare/index")
def compare_index():
    """Which companies (single) and batches have comparison results."""
    base = tele_common.outputs_root() / "compare"
    out = {"single": [], "batch": []}
    for scope in out:
        d = base / scope
        if d.is_dir():
            out[scope] = sorted(p.name for p in d.iterdir() if p.is_dir())
    return out


@app.get("/api/compare")
def compare_get(scope: str, key: str):
    """All comparisons of one company (scope=single) or batch (scope=batch): pair statuses, metrics and chart names."""
    if scope not in ("single", "batch") or not RUN_NAME.match(key):
        raise HTTPException(400, "bad scope or key")
    base = tele_common.outputs_root() / "compare" / scope / key
    idx = tele_common.read_json(base / "index.json")
    if idx is None:
        raise HTTPException(404, "no comparison for this company yet")
    for name, info in (idx.get("comparisons") or {}).items():
        if name != "all_three" and info.get("status") == "ok":
            info["metrics"] = tele_common.read_json(base / name / "comparison_metrics.json")
    return idx


@app.get("/api/compare/file")
def compare_file(scope: str, key: str, pair: str, name: str):
    if scope not in ("single", "batch") or not RUN_NAME.match(key) or not RUN_NAME.match(pair) or not TELE_FILE.match(name):
        raise HTTPException(400, "bad name")
    path = tele_common.outputs_root() / "compare" / scope / key / pair / name
    if not path.is_file():
        raise HTTPException(404, "chart not found")
    return FileResponse(path)


@app.get("/api/history")
def history(mode: str = "offline", run: Optional[str] = None, company: Optional[str] = None):
    """3-year BRSR history (brsr_history.csv) and the per-year filing inventory of one run folder."""
    mode = request_profile(mode)
    folder = (latest_run_for(mode, company) if company and not run else resolve_folder(mode, run))
    if folder is None:
        raise HTTPException(404, "run not found")
    out = {}
    for name in ("brsr_history", "filing_inventory"):
        p = Path(folder) / f"{name}.csv"
        rows = []
        if p.is_file():
            df = pd.read_csv(p)
            if company and "Company_Code" in df:
                df = df[df["Company_Code"].astype(str).str.upper() == company.upper()]
            rows = json.loads(df.to_json(orient="records"))
        out[name] = rows
    return out


@app.get("/api/years")
def years(mode: str = "offline", run: Optional[str] = None, company: Optional[str] = None):
    """Per-year scores, the 3-year recency-weighted master score and the per-year metric table of one company (year-over-year view)."""
    mode = request_profile(mode)
    folder = (latest_run_for(mode, company) if company and not run else resolve_folder(mode, run))
    if folder is None:
        raise HTTPException(404, "run not found")

    def rows(name):
        p = Path(folder) / f"{name}.csv"
        if not p.is_file():
            return []
        df = pd.read_csv(p)
        if company and "Company_Code" in df:
            df = df[df["Company_Code"].astype(str).str.upper() == company.upper()]
        return json.loads(df.to_json(orient="records"))
    return {"year_scores": rows("esg_year_scores"), "master": (rows("esg_multi_year_master") or [None])[0],
            "history": rows("brsr_history"), "inventory": rows("filing_inventory")}


@app.get("/api/telemetry/export")
def telemetry_export(run: str, profile: Optional[str] = None, mode: str = "offline", variant: str = "no_llm"):
    """One zip with run_metrics.json and every chart (PNG + SVG) of a run."""
    import io
    import zipfile
    from fastapi.responses import Response
    tm, tv = _tele_target(profile, mode, variant)
    if not RUN_NAME.match(run):
        raise HTTPException(400, "bad run name")
    d = tele_common.run_path(tele_common.outputs_root(), tm, tv, run)
    if not (d / "run_metrics.json").is_file():
        raise HTTPException(404, "run not found")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in [d / "run_metrics.json"] + sorted((d / "charts").glob("*")) if (d / "charts").is_dir() else [d / "run_metrics.json"]:
            z.write(f, f.relative_to(d).as_posix())
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{run}_telemetry.zip"'})


@app.get("/api/telemetry/compare")
def telemetry_compare(mode: str = "dynamic", company: Optional[str] = None):
    """With-LLM vs Without-LLM ablation for one company (or the batch 'ALL'). Only Dynamic has an LLM."""
    mode = runstore.base_mode(norm_mode(mode))
    base = tele_common.outputs_root() / "runs" / mode / "compare"
    keys = sorted(p.name for p in base.iterdir() if p.is_dir()) if base.is_dir() else []
    if not company:
        return {"mode": mode, "companies": keys, "ablation": None}
    key = tele_common.slug(company)
    return {"mode": mode, "companies": keys, "company_key": key,
            "ablation": tele_common.read_json(tele_common.compare_path(tele_common.outputs_root(), mode, key) / "ablation_metrics.json")}


@app.get("/api/telemetry/file")
def telemetry_file(run: str, name: str, profile: Optional[str] = None, mode: str = "dynamic", variant: str = "no_llm"):
    """One chart (png/svg) of a run; `variant=compare` serves the ablation folder, with `run` = company key."""
    if not RUN_NAME.match(run) or not TELE_FILE.match(name):
        raise HTTPException(400, "bad name")
    root = tele_common.outputs_root()
    if variant == "compare" and not profile:
        path = tele_common.compare_path(root, runstore.base_mode(norm_mode(mode)), run) / name
    else:
        tm, tv = _tele_target(profile, mode, variant)
        path = tele_common.run_path(root, tm, tv, run) / "charts" / name
    if not path.is_file():
        raise HTTPException(404, "chart not found")
    return FileResponse(path)


@app.get("/api/runs")
def runs(mode: str = "offline", include_invalid: bool = False):
    return {"mode": norm_mode(mode), **list_runs(mode, include_invalid)}


@app.delete("/api/runs/{mode}/{run}")
def delete_run(mode: str, run: str, force: bool = False):
    p = resolve_folder(mode, run)
    if p == batch_dir(mode) and not force:
        raise HTTPException(400, "deleting the cohort batch removes the whole ranking; pass force=true to confirm")
    if any(j.get("run") == run and j["status"] == "running" for j in JOBS.values()):
        raise HTTPException(409, "this run is still running; cancel it first")
    shutil.rmtree(p, ignore_errors=True)
    return {"deleted": run}


@app.post("/api/runs/cleanup")
def cleanup_runs(mode: str = "offline"):
    """Delete unfinished/failed runs of this mode (they are hidden from the list anyway)."""
    n = 0
    d0 = runs_dir(mode)
    if d0.exists():
        busy = {j["run"] for j in JOBS.values() if j["status"] == "running" and j.get("run")}
        for d in d0.iterdir():
            if d.is_dir() and not run_info(d, norm_mode(mode))["ok"] and d.name not in busy:
                shutil.rmtree(d, ignore_errors=True)
                n += 1
    return {"removed": n}


class AnalyzeRequest(BaseModel):
    company: str
    hq_city: str = ""
    mode: str = "offline"            # offline | dynamic_llm | dynamic_no_llm   (legacy: "dynamic" + use_llm)
    use_llm: bool = True             # only read for the legacy mode="dynamic"


PROCS: Dict[str, "subprocess.Popen"] = {}
JOB_MAX_SECONDS = int(os.getenv("JOB_MAX_SECONDS", "10800"))          # 3 h hard stop for one job


def _terminate(pid: Optional[int], proc: Optional["subprocess.Popen"] = None) -> None:
    """Stop a run process and its children (the agents spawn threads, not processes, but LLM helpers may)."""
    try:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except Exception:
                proc.kill()
        elif pid:
            import signal
            os.kill(pid, signal.SIGTERM)
    except (OSError, ProcessLookupError, PermissionError):
        pass


def _drop_incomplete(mode: str, job: Dict[str, Any]) -> None:
    """A run that did not finish completely must leave no trace in the dashboard: remove its folder."""
    run = job.get("run")
    if run and run != "batch":
        d = runs_dir(mode) / run
        if d.is_dir() and not run_info(d, norm_mode(mode))["ok"]:
            shutil.rmtree(d, ignore_errors=True)
    if job.get("_staging_dir"):
        shutil.rmtree(job["_staging_dir"], ignore_errors=True)


def reap_incomplete() -> Dict[str, int]:
    """Run at server start: kill leftover run processes, delete unfinished run folders and staging folders."""
    killed = removed = 0
    if JOBS_ROOT.exists():
        for f in JOBS_ROOT.glob("*.json"):
            j = json_file(JOBS_ROOT, f.name) or {}
            if j.get("status") == "running":
                _terminate(j.get("pid"))
                killed += 1
                j["status"], j["error"] = "failed", "terminated: the server restarted before this run finished"
                _drop_incomplete(norm_mode(j.get("mode", "offline")), j)
                JOBS_ROOT.joinpath(f.name).write_text(json.dumps(j, default=str), encoding="utf-8")
    for mode in MODES:
        d0 = runs_dir(mode)
        if d0.exists():
            for d in d0.iterdir():
                if d.is_dir() and not run_info(d, mode)["ok"]:
                    shutil.rmtree(d, ignore_errors=True)
                    removed += 1
    if BASE.exists():
        for d in BASE.glob(".batch_*.staging"):
            shutil.rmtree(d, ignore_errors=True)
            removed += 1
    return {"killed": killed, "removed": removed}


def _run_job(job_id: str, cmd: list, staging_dir: Optional[Path] = None):
    job = JOBS[job_id]
    timer = None
    try:
        p = subprocess.Popen(cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                             env={**os.environ, "ESG_TELEMETRY_TRIGGER": "dashboard"})
        PROCS[job_id] = p
        job["pid"] = getattr(p, "pid", None)
        timer = threading.Timer(JOB_MAX_SECONDS, lambda: (job.update(status="cancelled",
                                error=f"terminated: exceeded {JOB_MAX_SECONDS // 60} minutes"), _terminate(getattr(p, "pid", None), p)))
        timer.daemon = True
        timer.start()
        for line in p.stdout:                                   # type: ignore[union-attr]
            job["log"].append(line.rstrip())
            job["log"] = job["log"][-400:]
            m = re.match(r"Output folder:\s*(.+)", line)
            if m and job.get("run") != "batch":
                job["run"] = Path(m.group(1).strip()).name
                try:
                    folder = Path(m.group(1).strip())
                    folder.mkdir(parents=True, exist_ok=True)
                    (folder / "run_source.json").write_text(json.dumps({"source": "dashboard"}), encoding="utf-8")
                except OSError:
                    pass
            if len(job["log"]) % 20 == 0 or re.search(
                    r"\[(agent\d+)\]\s+(start|completed|stalled|failed|max_steps)", line) or \
                    "[supervisor]" in line and "skipped:" in line:
                _persist_job(job)
        p.wait()
        if job["status"] == "cancelled":                          # cancel button or watchdog
            _drop_incomplete(job["mode"], job)
            _persist_job(job)
            return
        if staging_dir is not None:
            if not _batch_is_complete(staging_dir, p.returncode):
                job["status"] = "failed"
                job["error"] = "Batch did not complete successfully; the previously published results were kept."
                shutil.rmtree(staging_dir, ignore_errors=True)
                return
            job["warning"] = _publish_batch(job["mode"], staging_dir)
            job["status"] = "completed"
        else:
            job["status"] = "completed" if p.returncode == 0 else "failed"
            if job["status"] == "failed" or not run_info(runs_dir(job["mode"]) / (job.get("run") or "_"), job["mode"])["ok"]:
                job["status"] = "failed"
                job.setdefault("error", "the run did not finish completely and was removed")
                _drop_incomplete(job["mode"], job)
        _persist_job(job)
    except Exception as exc:
        job["status"], job["error"] = "failed", str(exc)
        _drop_incomplete(job["mode"], job)
        _persist_job(job)
    finally:
        if timer:
            timer.cancel()
        PROCS.pop(job_id, None)


@app.post("/api/analyze")
def analyze(req: AnalyzeRequest):
    if not req.company.strip():
        raise HTTPException(400, "company is required")
    mode = request_profile(req.mode, req.use_llm)
    job_id = uuid.uuid4().hex[:10]
    cmd = [sys.executable, "run_agents.py", "--company", req.company.strip()] + cli_mode_args(mode)
    if req.hq_city:
        cmd += ["--hq-city", req.hq_city]
    JOBS[job_id] = {"id": job_id, "company": req.company, "mode": mode, "status": "running",
                    "log": [], "run": None, "expected_agents": [f"agent{i}" for i in range(8)]}
    _persist_job(JOBS[job_id])
    threading.Thread(target=_run_job, args=(job_id, cmd), daemon=True).start()
    return {"job_id": job_id, "mode": mode}


@app.post("/api/batch/run")
def batch_run(mode: str = "offline", use_llm: bool = False):
    mode = request_profile(mode, use_llm)
    job_id = uuid.uuid4().hex[:10]
    staging_dir = BASE / f".batch_{mode}_{job_id}.staging"
    cmd = [sys.executable, "run_agents.py"] + cli_mode_args(mode) + ["--out-dir", str(staging_dir)]
    JOBS[job_id] = {"id": job_id, "company": f"ALL ({mode} batch)", "mode": mode,
                    "status": "running", "log": [], "run": "batch",
                    "expected_agents": [f"agent{i}" for i in range(1, 9)],
                    "_staging_dir": str(staging_dir)}
    _persist_job(JOBS[job_id])
    threading.Thread(target=_run_job, args=(job_id, cmd, staging_dir), daemon=True).start()
    return {"job_id": job_id, "mode": mode}


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    j = JOBS.get(job_id)
    if not j or j["status"] != "running":
        raise HTTPException(404, "no running job with this id")
    j["status"], j["error"] = "cancelled", "cancelled by the user; the unfinished run was removed"
    _terminate(j.get("pid"), PROCS.get(job_id))
    return {"cancelled": job_id}


@app.get("/api/jobs/{job_id}")
def job(job_id: str):
    j = JOBS.get(job_id)
    if not j:
        if not re.fullmatch(r"[a-f0-9]{10}", job_id):
            raise HTTPException(404, "unknown job")
        path = JOBS_ROOT / f"{job_id}.json"
        j = json_file(JOBS_ROOT, path.name)
        if not j:
            raise HTTPException(404, "unknown job")
        if j.get("status") == "running":
            j["status"] = "failed"
            j["error"] = "The server restarted before this job completed; the published batch was not changed."
            _persist_job(j)
        JOBS[job_id] = j
    folder = None
    if j["status"] == "running" and j.get("_staging_dir"):
        folder = Path(j["_staging_dir"])
    elif j.get("run"):
        folder = batch_dir(j["mode"]) if j["run"] == "batch" else runs_dir(j["mode"]) / j["run"]
    metrics = json_file(folder, "run_metrics.json") if folder and folder.exists() else None
    agents_done = [l for l in j["log"] if re.search(r"\[agent\d\] (completed|stalled|failed)", l)]
    return {**{k: j[k] for k in ("id", "company", "mode", "status", "run")}, "log_tail": j["log"][-25:],
            "agents_finished": agents_done, "metrics": metrics, "error": j.get("error"),
            "warning": j.get("warning"), "progress": j.get("progress") or _job_progress(j)}


def _cohort_rank(mode: str, code: str) -> Dict[str, Any]:
    rows = csv_rows(batch_dir(mode), "esg_master_scores.csv")
    scored = [r for r in rows if r.get("Master_ESG_Score") is not None]
    mine = next((r for r in rows if str(r.get("Company_Code", "")).upper() == code.upper()), None)
    if not mine or mine.get("Rank") is None:
        return {"rank": None, "of": len(scored)}
    return {"rank": mine["Rank"], "of": len(scored)}


def _ts(value: Any) -> str:
    """Sortable ISO timestamp ('' when unknown)."""
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(value)[:19]).isoformat()
    except (TypeError, ValueError):
        return ""


SOURCE_LABEL = {"dashboard": "Dashboard run", "cli_single": "Single-company run (CLI)", "batch": "Cohort batch (--mode)"}


def _end(started: Any, seconds: Any, finished: Any) -> str:
    """Older runs stored 'started' in local time but 'finished' in UTC. start + duration is on one clock, so use it."""
    from datetime import datetime, timedelta
    st = _ts(started)
    try:
        if st and seconds not in (None, ""):
            return (datetime.fromisoformat(st) + timedelta(seconds=float(seconds))).isoformat()
    except (TypeError, ValueError):
        pass
    return _ts(finished) or st


def run_source(folder: Path, is_batch: bool) -> str:
    if is_batch:
        return "batch"
    return (json_file(folder, "run_source.json") or {}).get("source", "cli_single")


def company_results(mode: str, code: str) -> list:
    """Every finished result for one company in one mode (cohort batch + each single-company run).

    Always newest first: whichever run finished last is the one shown."""
    out = []
    b = batch_dir(mode)
    if csv_rows(b, "esg_master_scores.csv", code):
        meta = json_file(b, "run_mode.json") or {}
        rep = json_file(b, "agent_run_report.json") or {}
        out.append({"run": "batch", "source": "batch", "label": SOURCE_LABEL["batch"],
                    "started": _ts(meta.get("started")),
                    "finished": _end(meta.get("started"), (rep.get("timing") or {}).get("total_seconds"), meta.get("finished")),
                    "seconds": (rep.get("timing") or {}).get("total_seconds"),
                    "llm_used": rep.get("llm_mode"), "live_data": meta.get("live_data")})
    for r in list_runs(mode)["runs"]:
        if code.upper() in [c.upper() for c in r["companies"]]:
            src = run_source(runs_dir(mode) / r["run"], False)
            out.append({"run": r["run"], "source": src, "label": SOURCE_LABEL.get(src, src),
                        "started": _ts(r.get("started")),
                        "finished": _end(r.get("started"), r.get("total_seconds"), r.get("finished")),
                        "seconds": r.get("total_seconds"), "llm_used": r.get("llm_used"), "live_data": r.get("live_data")})
    out.sort(key=lambda x: x["finished"], reverse=True)       # the newest finished result always wins
    return out


def result_info(mode: str, run: str, code: str) -> Dict[str, Any]:
    results = company_results(mode, code)
    key = "batch" if run in (None, "", "batch") else run
    shown = next((x for x in results if x["run"] == key), None)
    latest = results[0] if results else None
    return {"shown": shown, "latest": latest, "is_latest": bool(shown and latest and shown["run"] == latest["run"]),
            "previous": [x for x in results if latest and x["run"] != latest["run"]], "all": results}


def metric_attributes() -> Dict[str, str]:
    """metric name -> SEBI BRSR Core attribute (for grouping the ESG Performance page)."""
    try:
        from esg_agents.engine.anchors import load_anchors
        from esg_agents.engine.core_metrics import BRSR_ATTRIBUTE
        sm = load_anchors()["scored_metrics"]
        return {k: v.get("attribute") or BRSR_ATTRIBUTE.get(k, "") for k, v in sm.items()}
    except Exception:
        return {}


@app.get("/api/report")
def report(mode: str = "offline", run: str = "batch", company: Optional[str] = None):
    """run = run folder name | 'batch'. For a batch folder pass company=CODE."""
    mode = norm_mode(mode)
    folder = resolve_folder(mode, run)
    code = company
    if not code:
        rows = csv_rows(folder, "esg_master_scores.csv")
        if len(rows) != 1:
            raise HTTPException(400, "pass company=CODE for multi-company folders")
        code = rows[0]["Company_Code"]
    code = code.upper()
    scores = csv_rows(folder, "esg_master_scores.csv", code)
    if not scores:
        raise HTTPException(404, f"{code} has no {mode}-mode results yet")
    traces = {}
    tdir = folder / "agent_traces"
    if tdir.exists():
        for f in sorted(tdir.glob("*_trace.json")):
            t = json.loads(f.read_text(encoding="utf-8"))
            r = t["report"]
            traces[r["agent_id"]] = {"name": r["name"], "status": r["status"], "seconds": r["seconds"], "steps": r["steps"],
                                     "decisions": r["decisions_by_source"], "summary": r["summary"], "llm": r["llm_mode"],
                                     "planner_mode": r.get("planner_mode", "on" if r["llm_mode"] else "off"),
                                     "llm_planning_decisions": r.get("llm_planning_decisions", 0),
                                     "llm_planning_calls": r.get("llm_planning_calls", 0),
                                     "llm_judgements": r.get("llm_judgements", 0),
                                     "budget_reason": r.get("budget_reason", "none"),
                                     "llm_planning_seconds": r.get("llm_planning_seconds", 0.0),
                                     "llm_judging_seconds": r.get("llm_judging_seconds", 0.0),
                                     "guardrail_rejections": r.get("guardrail_rejections", []),
                                     "findings": r["findings"], "history": t["history"][-60:]}
    packages = json_file(folder, "esg_evidence_packages.json") or {}
    run_metrics = json_file(folder, "run_metrics.json") or {}
    all_data_sources = run_metrics.get("data_sources", [])
    data_sources = [source for source in all_data_sources
                    if source.get("company_code") in (None, code)]
    run_report = json_file(folder, "agent_run_report.json") or {}
    return {"mode": mode, "run": run, "run_meta": json_file(folder, "run_mode.json"),
            "llm_mode": bool(run_report.get("llm_mode")),
            "capabilities": mode_capabilities(folder, code),
            "result_info": result_info(mode, run, code),
            "cohort_rank": _cohort_rank(mode, code), "company": code, "scores": scores[0],
            "metrics": csv_rows(folder, "esg_metric_scores.csv", code),
            "attributes": metric_attributes(),
            "brsr": csv_rows(folder, "brsr_extracted_metrics.csv", code),
            "trends": csv_rows(folder, "brsr_trends.csv", code),
            "news_summary": csv_rows(folder, "esg_news_company_summary.csv", code),
            "news_articles": csv_rows(folder, "esg_news_sentiment.csv", code)[:25],
            "market": csv_rows(folder, "stock_esg_correlation.csv", code),
            "air": csv_rows(folder, "company_location_environmental_risk.csv", code),
            "consistency": csv_rows(folder, "greenwashing_detection.csv", code),
            "claims": csv_rows(folder, "greenwashing_claims.csv", code),
            "explanation": csv_rows(folder, "multi_agent_explanations.csv", code),
            "evidence_package": packages.get(code), "filings": json_file(folder, "filing_discovery.json"),
            "agents": traces, "run_metrics": run_metrics, "data_sources": data_sources,
            "blackboard": json_file(folder, "agent_blackboard.json")}


@app.get("/api/company/{query}")
def company_lookup(query: str, mode: str = "offline"):
    """The NEWEST finished result of this mode for a company: the cohort batch or a single-company run, whichever
    finished last. Older results stay reachable through result_info.previous but are never shown by default."""
    mode = norm_mode(mode)
    results = company_results(mode, query)
    if results:
        return report(mode=mode, run=results[0]["run"], company=query)
    return report(mode=mode, run="batch", company=query)


@app.get("/api/validation")
def validation(mode: str = "offline"):
    b = batch_dir(mode)
    summary = json_file(b, "validation_summary.json")
    files = {n: csv_rows(b, n) for n in ("validation_nse_top200.csv", "validation_nse_cfa.csv", "validation_esg_stock.csv",
                                         "validation_esg_news.csv", "validation_esg_air.csv", "validation_nse_top200_overlap.csv")}
    return {"mode": norm_mode(mode), "summary": summary, "tables": files,
            "benchmark_files_present": {"nse_top200_sector.csv": (ROOT / "data/benchmark/nse_top200_sector.csv").exists(),
                                        "nse_top200_companies.csv": (ROOT / "data/benchmark/nse_top200_companies.csv").exists(),
                                        "nse_cfa_reference.csv": (ROOT / "data/benchmark/nse_cfa_reference.csv").exists()}}


@app.get("/api/methodology")
def methodology():
    """Scored metrics, anchors, weights and what is deliberately NOT in the score."""
    return json.loads((ROOT / "config" / "anchors.json").read_text(encoding="utf-8"))


@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")
