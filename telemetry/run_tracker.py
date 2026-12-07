"""Run telemetry collector: timing, call counts, peak memory, status, results and unittest outcomes.

PIPELINE RUNS   (wired into run_agents.py)
    tele = start_pipeline_run(run_mode=..., llm_enabled=..., company=...)
    tele.attach(supervisor)                 # wraps every agent run + the LLM brain + HTTP requests
    tele.finish(report, out_dir=...)        # writes run_metrics.json and triggers the charts

TEST RUNS       (wired into tests/_env.py, so `python -m unittest discover -s tests` is recorded automatically)
    install_test_hook()                     # patches unittest.TextTestRunner once per process

Output (always, after every run):
    outputs/runs/<run_mode>/<llm|no_llm>/<run_id>/run_metrics.json
    outputs/runs/<run_mode>/<llm|no_llm>/<run_id>/charts/*.png|svg      (see telemetry.visualizer)

Telemetry never changes a result and never raises into the caller: every public entry point swallows its own
errors and prints one warning line. Set ESG_TELEMETRY=0 to disable it.

Note: this module must not import esg_agents (run_agents.py sets ESG_MODE before that package is imported).
"""
from __future__ import annotations

import functools
import os
import platform
import re
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from .common import (AGENT_META, ROOT, SCHEMA_VERSION, jsonable, outputs_root, read_json, run_path, slug,
                     telemetry_enabled, utc_now, variant_name, write_json)

try:                                                     # peak memory: psutil when installed, else best effort
    import psutil
except Exception:                                        # pragma: no cover
    psutil = None


def _warn(msg: str) -> None:
    print(f"[telemetry] {msg}", file=sys.stderr, flush=True)


# =====================================================================================================
# peak memory
# =====================================================================================================
class MemorySampler:
    """Samples the resident set size of this process in a background thread and keeps the peak."""

    def __init__(self, interval: float = 0.05):
        self.interval = interval
        self.peak_mb: Optional[float] = None
        self.start_mb: Optional[float] = None
        self.samples = 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._proc = psutil.Process(os.getpid()) if psutil else None

    def current_mb(self) -> Optional[float]:
        if self._proc is not None:
            try:
                return self._proc.memory_info().rss / 1_048_576
            except Exception:
                return None
        try:                                             # POSIX fallback: peak RSS so far (no sampling thread needed)
            import resource
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            return peak / (1_048_576 if sys.platform == "darwin" else 1024)
        except Exception:
            return None

    def _sample(self) -> None:
        mb = self.current_mb()
        if mb is not None:
            self.samples += 1
            self.peak_mb = mb if self.peak_mb is None else max(self.peak_mb, mb)

    def start(self) -> "MemorySampler":
        self.start_mb = self.current_mb()
        self.peak_mb = self.start_mb
        if self._proc is not None:
            self._thread = threading.Thread(target=self._loop, name="telemetry-mem", daemon=True)
            self._thread.start()
        return self

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            self._sample()

    def stop(self) -> Dict[str, Any]:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.0)
        self._sample()
        return {"peak_rss_mb": _r(self.peak_mb), "start_rss_mb": _r(self.start_mb), "end_rss_mb": _r(self.current_mb()),
                "samples": self.samples, "method": "psutil" if self._proc is not None else "resource.ru_maxrss"}


def _r(x: Optional[float], nd: int = 2) -> Optional[float]:
    return None if x is None else round(float(x), nd)


# =====================================================================================================
# LLM + HTTP call instrumentation
# =====================================================================================================
class CallLog:
    """Thread-safe log of LLM calls (real model round-trips only) and outbound HTTP requests."""

    def __init__(self, t0: float):
        self.t0 = t0
        self._lock = threading.Lock()
        self.llm: List[Dict[str, Any]] = []
        self.judge_requests = 0
        self.http: List[Dict[str, Any]] = []
        self._tls = threading.local()

    def add_llm(self, kind: str, start: float, seconds: float, ok: bool) -> None:
        with self._lock:
            self.llm.append({"kind": kind, "start": round(start - self.t0, 4), "seconds": round(seconds, 4), "ok": bool(ok)})

    def add_http(self, host: str, start: float, seconds: float, ok: bool) -> None:
        with self._lock:
            self.http.append({"host": host, "start": round(start - self.t0, 4), "seconds": round(seconds, 4), "ok": bool(ok)})

    def llm_summary(self) -> Dict[str, Any]:
        with self._lock:
            calls = list(self.llm)
        by_kind: Dict[str, Dict[str, Any]] = {}
        for c in calls:
            k = by_kind.setdefault(c["kind"], {"calls": 0, "seconds": 0.0, "failed": 0})
            k["calls"] += 1
            k["seconds"] = round(k["seconds"] + c["seconds"], 4)
            k["failed"] += 0 if c["ok"] else 1
        return {"calls": len(calls), "seconds": round(sum(c["seconds"] for c in calls), 4),
                "failed": sum(0 if c["ok"] else 1 for c in calls), "judge_requests": self.judge_requests,
                "by_kind": by_kind, "timeline": calls[:500]}

    def http_summary(self) -> Dict[str, Any]:
        with self._lock:
            calls = list(self.http)
        by_host: Dict[str, Dict[str, Any]] = {}
        for c in calls:
            h = by_host.setdefault(c["host"], {"calls": 0, "seconds": 0.0, "failed": 0})
            h["calls"] += 1
            h["seconds"] = round(h["seconds"] + c["seconds"], 4)
            h["failed"] += 0 if c["ok"] else 1
        return {"requests": len(calls), "seconds": round(sum(c["seconds"] for c in calls), 4),
                "failed": sum(0 if c["ok"] else 1 for c in calls), "by_host": by_host}


def instrument_brain(brain: Any, log: CallLog) -> None:
    """Wrap decide / write / healthcheck on ONE LLMBrain instance (judge calls write, so it is only tagged).

    A call is counted only when the brain is really available, i.e. a model round-trip is attempted."""
    def wrap(name: str, ok_of):
        orig = getattr(brain, name, None)
        if orig is None:
            return

        @functools.wraps(orig)
        def inner(*args, **kwargs):
            if not getattr(brain, "available", False):
                return orig(*args, **kwargs)
            kind = name
            if name == "write":
                kind = "judge" if getattr(log._tls, "in_judge", False) else "narration"
            start = time.perf_counter()
            ok = False
            try:
                out = orig(*args, **kwargs)
                ok = bool(ok_of(out))
                return out
            finally:
                log.add_llm(kind, start, time.perf_counter() - start, ok)
        setattr(brain, name, inner)

    wrap("decide", lambda r: r is not None)
    wrap("write", lambda r: bool(r))
    wrap("healthcheck", lambda r: bool(r[0]) if isinstance(r, tuple) else bool(r))

    orig_judge = getattr(brain, "judge", None)
    if orig_judge is not None:
        @functools.wraps(orig_judge)
        def judge(*args, **kwargs):
            log.judge_requests += 1
            log._tls.in_judge = True
            try:
                return orig_judge(*args, **kwargs)
            finally:
                log._tls.in_judge = False
        setattr(brain, "judge", judge)


_HTTP_PATCH_LOCK = threading.Lock()
_HTTP_ACTIVE: Dict[str, Any] = {"log": None, "orig": None}


def _patch_requests(log: CallLog) -> None:
    """Count outbound `requests` calls (GDELT, RSS, Open-Meteo, data.gov.in ...) for the duration of one run."""
    try:
        import requests
    except Exception:                                    # pragma: no cover
        return
    with _HTTP_PATCH_LOCK:
        if _HTTP_ACTIVE["orig"] is not None:
            _HTTP_ACTIVE["log"] = log
            return
        orig = requests.sessions.Session.request
        _HTTP_ACTIVE.update(log=log, orig=orig)

        @functools.wraps(orig)
        def counting(self, method, url, *args, **kwargs):
            active = _HTTP_ACTIVE["log"]
            start = time.perf_counter()
            ok = False
            try:
                resp = orig(self, method, url, *args, **kwargs)
                ok = getattr(resp, "status_code", 500) < 400
                return resp
            finally:
                if active is not None:
                    try:
                        active.add_http(urlparse(str(url)).netloc or "unknown", start, time.perf_counter() - start, ok)
                    except Exception:
                        pass
        requests.sessions.Session.request = counting


def _unpatch_requests() -> None:
    try:
        import requests
    except Exception:                                    # pragma: no cover
        return
    with _HTTP_PATCH_LOCK:
        if _HTTP_ACTIVE["orig"] is not None:
            requests.sessions.Session.request = _HTTP_ACTIVE["orig"]
        _HTTP_ACTIVE.update(log=None, orig=None)


# =====================================================================================================
# results extraction (reads the run's own CSVs; no esg_agents import)
# =====================================================================================================
def _csv(out: Path, name: str):
    try:
        import pandas as pd
        p = Path(out) / name
        return pd.read_csv(p) if p.is_file() else None
    except Exception:
        return None


def _mean(series) -> Optional[float]:
    try:
        s = series.dropna().astype(float)
        return None if s.empty else round(float(s.mean()), 4)
    except Exception:
        return None


def _is_true(v: Any) -> bool:
    return str(v).strip().lower() in ("true", "1", "yes", "agree", "agreed", "match")


def collect_results(out_dir: Path, config_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Scores, per-agent score contributions, metric attributions, claim verdicts and agent confidence."""
    import math
    out = Path(out_dir)
    cfg = Path(config_dir) if config_dir else ROOT / "config"
    anchors = read_json(cfg / "anchors.json") or {}
    res: Dict[str, Any] = {"available": False}

    ms = _csv(out, "esg_master_scores.csv")
    if ms is None or ms.empty:
        return res
    res["available"] = True
    scored = ms[ms["Master_ESG_Score"].notna()] if "Master_ESG_Score" in ms else ms.iloc[0:0]
    gd = _csv(out, "greenwashing_detection.csv")
    claims = _csv(out, "greenwashing_claims.csv")
    metrics = _csv(out, "esg_metric_scores.csv")

    # ---- scores -------------------------------------------------------------------------------
    def col(name):
        return _mean(scored[name]) if name in scored else None
    res["scores"] = {
        "companies": int(len(ms)), "scored": int(len(scored)),
        "master": col("Master_ESG_Score"), "base": col("Base_ESG_Score"),
        "environmental": col("Environmental_Score"), "social": col("Social_Score"), "governance": col("Governance_Score"),
        "live_adjustment": col("Live_Adjustment"), "trust_10": col("Trust_Score_10"),
        "evidence_confidence": col("Evidence_Confidence"),
        "quality_gate": ms["Quality_Gate_Status"].value_counts().to_dict() if "Quality_Gate_Status" in ms else {},
        "risk_level": ms["Risk_Level"].value_counts().to_dict() if "Risk_Level" in ms else {},
        "score_basis": str(ms["Score_Basis"].iloc[0]) if "Score_Basis" in ms and len(ms) else None,
    }
    infl = {}
    if gd is not None and "Company_Code" in gd and "Inconsistency_Risk_Score" in gd:
        infl = gd.set_index("Company_Code")["Inconsistency_Risk_Score"].to_dict()
    by_company: Dict[str, Any] = {}
    for _, r in ms.iterrows():
        code = str(r.get("Company_Code"))
        by_company[code] = {k: (None if (isinstance(r.get(c), float) and math.isnan(r.get(c))) else r.get(c))
                            for k, c in (("master", "Master_ESG_Score"), ("base", "Base_ESG_Score"),
                                         ("environmental", "Environmental_Score"), ("social", "Social_Score"),
                                         ("governance", "Governance_Score"), ("trust_10", "Trust_Score_10"),
                                         ("evidence_confidence", "Evidence_Confidence"))
                            if c in ms.columns}
        by_company[code]["inconsistency_risk"] = infl.get(code)
    res["by_company"] = by_company if len(by_company) <= 120 else {}

    # ---- per-agent contribution to the final score (exact: sums to the master score) ------------
    wt = float(anchors.get("trust_weight", 0.0) or 0.0)
    live_w = ((anchors.get("live_signals") or {}).get("weights")) or {}
    sig_cols = {"news": "Context_News_Score_10", "air_quality": "Context_Env_AQI_Score_10", "market": "Context_Market_Score_10"}
    sig_agent = {"news": "agent3", "air_quality": "agent2", "market": "agent4"}
    pts = {a: 0.0 for a in ("agent1", "agent5", "agent3", "agent2", "agent4")}
    nominal = {a: 0.0 for a in pts}
    residual = 0.0
    n = 0
    for _, r in scored.iterrows():
        W = float(r.get("Live_Weight_Used") or 0.0) if not _isnan(r.get("Live_Weight_Used")) else 0.0
        used = [s.strip() for s in str(r.get("Live_Signals_Used") or "").split(",") if s.strip() in sig_cols]
        base = r.get("Base_ESG_Score")
        base = float(r["Master_ESG_Score"]) if _isnan(base) else float(base)
        trust = r.get("Trust_Score_10")
        w_t = wt if not _isnan(trust) else 0.0
        trust_pts = w_t * float(trust) * 10 if w_t else 0.0
        row_pts = {"agent1": (1 - W) * (base - trust_pts), "agent5": (1 - W) * trust_pts,
                   "agent3": 0.0, "agent2": 0.0, "agent4": 0.0}
        row_nom = {"agent1": (1 - W) * (1 - w_t), "agent5": (1 - W) * w_t, "agent3": 0.0, "agent2": 0.0, "agent4": 0.0}
        for s in used:
            sc = r.get(sig_cols[s])
            if not _isnan(sc):
                row_pts[sig_agent[s]] += float(live_w.get(s, 0.0)) * float(sc) * 10
            row_nom[sig_agent[s]] += float(live_w.get(s, 0.0))
        for a in pts:
            pts[a] += row_pts[a]
            nominal[a] += row_nom[a]
        residual += float(r["Master_ESG_Score"]) - sum(row_pts.values())
        n += 1
    if n:
        total = sum(pts.values()) / n
        res["contributions"] = {
            "method": "master = (1-W)*BRSR + (1-W)*wt*Trust*10 + sum(live weight * live score * 10); exact additive split",
            "companies": n, "master_mean": round(total, 3), "residual_mean": round(residual / n, 4),
            "items": [{"agent": a, "label": AGENT_META[a]["label"], "points": round(pts[a] / n, 3),
                       "share": round((pts[a] / n) / total, 4) if total else None,
                       "nominal_weight": round(nominal[a] / n, 4)} for a in ("agent1", "agent5", "agent3", "agent2", "agent4")]}

    # ---- metric attribution (exact additive decomposition vs a mid-scale baseline) --------------
    sm = anchors.get("scored_metrics") or {}
    if metrics is not None and not metrics.empty and sm and "Score_0_10" in metrics:
        pw = anchors.get("pillar_weights") or {}
        hyg = float(anchors.get("hygiene_weight", 1.0))
        min_pm = int(anchors.get("min_metrics_per_pillar", 1))
        agg: Dict[str, Dict[str, Any]] = {}
        for code, grp in metrics.groupby("Company_Code"):
            mrow = ms[ms["Company_Code"] == code]
            if mrow.empty or _isnan(mrow.iloc[0].get("Master_ESG_Score")):
                continue
            mrow = mrow.iloc[0]
            W = 0.0 if _isnan(mrow.get("Live_Weight_Used")) else float(mrow.get("Live_Weight_Used"))
            w_t = wt if not _isnan(mrow.get("Trust_Score_10")) else 0.0
            use = grp[grp["Metric_Name"].isin(sm.keys()) & grp["Score_0_10"].notna()]
            per_p: Dict[str, List[Any]] = {}
            for _, mr in use.iterrows():
                per_p.setdefault(str(sm[mr["Metric_Name"]]["pillar"]), []).append(mr)
            avail = {p: rows for p, rows in per_p.items() if len(rows) >= min_pm}
            wsum = sum(float(pw.get(p, 0.0)) for p in avail)
            if not wsum:
                continue
            for p, rows in avail.items():
                ws = [hyg if sm[r_["Metric_Name"]].get("hygiene") else 1.0 for r_ in rows]
                for r_, w_i in zip(rows, ws):
                    coef = (1 - W) * (1 - w_t) * (float(pw.get(p, 0.0)) / wsum) * (w_i / sum(ws))
                    phi = coef * (float(r_["Score_0_10"]) - 5.0) * 10
                    a = agg.setdefault(r_["Metric_Name"], {"metric": r_["Metric_Name"], "pillar": p, "phi": [], "score": []})
                    a["phi"].append(phi)
                    a["score"].append(float(r_["Score_0_10"]))
        items = [{"metric": a["metric"], "pillar": a["pillar"], "phi": round(sum(a["phi"]) / len(a["phi"]), 4),
                  "mean_score_0_10": round(sum(a["score"]) / len(a["score"]), 3), "n": len(a["phi"])} for a in agg.values()]
        items.sort(key=lambda x: abs(x["phi"]), reverse=True)
        res["attributions"] = {
            "method": "exact additive attribution of the weighted linear scorer vs a mid-scale (5/10) metric baseline "
                      "(equals the Shapley value for this linear model; SHAP/LIME are not used by this project)",
            "metrics": len(items), "top": items[:15],
            "sum_phi_mean": round(sum(i["phi"] for i in items), 3)}

    # ---- metric coverage (expected vs found-usable / quarantined / not found, as in the Metric Coverage page) ----
    reg = {n: str(sp["pillar"]) for n, sp in sm.items()}
    if metrics is not None and reg:
        dq = _csv(out, "data_quality_report.csv")
        quar_by = {}
        if dq is not None and "Company_Code" in dq and "Quarantined_Metrics" in dq:
            for _, r in dq.iterrows():
                raw = r.get("Quarantined_Metrics")
                quar_by[str(r["Company_Code"])] = {x.strip() for x in ("" if _isnan(raw) else str(raw)).split("|") if x.strip() in reg}
        pillars = sorted(set(reg.values()))
        codes = [str(c) for c in ms["Company_Code"]]
        per_co: Dict[str, Any] = {}
        pill_tot = {p: {"found": 0.0, "quarantined": 0.0, "not_found": 0.0} for p in pillars}
        miss_count: Dict[str, int] = {}
        lists: Dict[str, Any] = {}
        for code in codes:
            found = set(metrics.loc[metrics["Company_Code"] == code, "Metric_Name"]) & set(reg)
            quar = quar_by.get(code, set()) - found
            miss = set(reg) - found - quar
            per_co[code] = {"found": len(found), "quarantined": len(quar), "not_found": len(miss),
                            "coverage": round(len(found) / len(reg), 4)}
            for p in pillars:
                for key, grp in (("found", found), ("quarantined", quar), ("not_found", miss)):
                    pill_tot[p][key] += sum(1 for m_ in grp if reg[m_] == p)
            for m_ in miss | quar:
                miss_count[m_] = miss_count.get(m_, 0) + 1
            lists = {"found": sorted(found), "quarantined": sorted(quar), "not_found": sorted(miss)}
        nco = max(len(codes), 1)
        tot_found = sum(v["found"] for v in per_co.values()) / nco
        res["metric_coverage"] = {
            "expected": len(reg), "companies": len(codes),
            "found_usable": round(tot_found, 2),
            "quarantined": round(sum(v["quarantined"] for v in per_co.values()) / nco, 2),
            "not_found": round(sum(v["not_found"] for v in per_co.values()) / nco, 2),
            "coverage": round(tot_found / len(reg), 4),
            "by_pillar": {p: {"expected": sum(1 for v in reg.values() if v == p),
                              **{k: round(v / nco, 2) for k, v in pill_tot[p].items()},
                              "coverage": round(pill_tot[p]["found"] / nco / max(sum(1 for v in reg.values() if v == p), 1), 4)}
                          for p in pillars},
            "by_company": per_co if len(per_co) <= 120 else {},
            "most_missing": [{"metric": m_, "pillar": reg[m_], "missing_share": round(c / nco, 4)}
                             for m_, c in sorted(miss_count.items(), key=lambda kv: -kv[1])[:12]],
            "metrics": lists if len(codes) == 1 else None,
            "audit_status": metrics["Status"].astype(str).value_counts().to_dict() if "Status" in metrics else {}}
        hist = _csv(out, "brsr_history.csv")                      # latest 3 financial years (esg_agents/multi_year.py)
        if hist is not None and {"Financial_Year", "Metric_Name", "Metric_Value", "Company_Code"} <= set(hist.columns):
            h = hist[hist["Metric_Name"].isin(reg) & hist["Metric_Value"].notna()]
            by_year = {}
            for fy, g in h.groupby("Financial_Year"):
                n_co = int(g["Company_Code"].nunique())
                by_year[str(fy)] = {"companies_with_data": n_co, "values": int(len(g)),
                                    "coverage": round(len(g) / (len(reg) * max(n_co, 1)), 4),
                                    "sources": g["Source"].astype(str).value_counts().to_dict() if "Source" in g else {}}
            res["metric_coverage"]["by_year"] = dict(sorted(by_year.items(), reverse=True))

    # ---- greenwashing / claim verdicts ----------------------------------------------------------
    if gd is not None and not gd.empty:
        res["greenwashing"] = {
            "companies": int(len(gd)), "inconsistency_risk": _mean(gd["Inconsistency_Risk_Score"]) if "Inconsistency_Risk_Score" in gd else None,
            "trust": _mean(gd["Trust_Score"]) if "Trust_Score" in gd else None,
            "risk_level": gd["Risk_Level"].value_counts().to_dict() if "Risk_Level" in gd else {},
            "claims_investigated": int(gd["Claims_Investigated"].fillna(0).sum()) if "Claims_Investigated" in gd else None,
            "inconsistency_distribution": [round(float(x), 3) for x in gd["Inconsistency_Risk_Score"].dropna().tolist()][:200]
            if "Inconsistency_Risk_Score" in gd else []}
    if claims is not None and not claims.empty and "Verdict" in claims:
        verdicts = claims["Verdict"].astype(str).value_counts().to_dict()
        cj: Dict[str, Any] = {"claims": int(len(claims)), "verdicts": verdicts,
                              "mean_confidence": _mean(claims["Confidence"]) if "Confidence" in claims else None,
                              "judgement_source": claims["Judgement_Source"].astype(str).value_counts().to_dict()
                              if "Judgement_Source" in claims else {},
                              "confidence_values": [round(float(x), 3) for x in claims["Confidence"].dropna().tolist()][:500]
                              if "Confidence" in claims else []}
        if "LLM_Verdict" in claims:
            judged = claims[claims["LLM_Verdict"].notna() & (claims["LLM_Verdict"].astype(str) != "")]
            cj["llm_judged"] = int(len(judged))
            if len(judged) and "Verdict_Agreement" in judged:
                agree = judged["Verdict_Agreement"].map(_is_true)
                cj["llm_rule_agreement"] = round(float(agree.mean()), 4)
                flagged = judged[judged["LLM_Verdict"].astype(str) == "potential_inconsistency"]
                cj["llm_flagged"] = int(len(flagged))
                cj["llm_flag_precision_vs_rule"] = (round(float(flagged["Verdict_Agreement"].map(_is_true).mean()), 4)
                                                    if len(flagged) else None)
        tcols = [c for c in ("Company_Code", "Claim_ID", "Claim", "Verdict", "Judgement_Source", "LLM_Verdict", "Verdict_Agreement",
                             "Confidence") if c in claims]
        sub = claims
        if "LLM_Verdict" in claims and "Verdict_Agreement" in claims:
            judged_mask = claims["LLM_Verdict"].notna() & (claims["LLM_Verdict"].astype(str) != "")
            cj["disagreements"] = int((judged_mask & ~claims["Verdict_Agreement"].map(_is_true)).sum())
            if len(ms) > 1:                                    # batch: only the rule-vs-LLM disagreements are worth a table
                sub = claims[judged_mask & ~claims["Verdict_Agreement"].map(_is_true)]
        cj["table_note"] = "all claims" if sub is claims else "rule vs LLM disagreements only (batch)"
        cj["table"] = [{c: (str(r[c])[:170] if c == "Claim" else (None if _isnan(r[c]) else r[c])) for c in tcols}
                       for _, r in sub.head(60).iterrows()]
        res["claims"] = cj

    # ---- per-company time (batch): slowest companies in Agent 1 extraction ---------------------
    tm = _csv(out, "agent1_extraction_timing.csv")
    if tm is not None and len(tm) > 1 and {"Company_Code", "Seconds"} <= set(tm.columns):
        tm = tm.sort_values("Seconds", ascending=False)
        res["company_times"] = {"companies": int(len(tm)), "mean_seconds": round(float(tm["Seconds"].mean()), 3),
                                "max_seconds": round(float(tm["Seconds"].max()), 3), "stage": "Agent 1 extraction",
                                "slowest": [{"company": str(r["Company_Code"]), "seconds": round(float(r["Seconds"]), 3)}
                                            for _, r in tm.head(12).iterrows()]}
    # ---- confidence per agent (each agent's own confidence / coverage signal) ------------------
    conf: Dict[str, Any] = {}
    if metrics is not None and "Confidence" in metrics:
        conf["agent1"] = {"value": _mean(metrics["Confidence"]), "basis": "mean extraction confidence of scored metrics"}
    env = _csv(out, "company_location_environmental_risk.csv")
    if env is not None and "Evidence_Confidence" in env:
        conf["agent2"] = {"value": _mean(env["Evidence_Confidence"]), "basis": "mean location-evidence confidence"}
    news = _csv(out, "esg_news_company_summary.csv")
    if news is not None and "Sentiment_Reliability" in news:
        conf["agent3"] = {"value": _mean(news["Sentiment_Reliability"]), "basis": "mean sentiment reliability (shrinkage)"}
    mk = _csv(out, "stock_esg_correlation.csv")
    if mk is not None and "Coverage" in mk and len(mk):
        conf["agent4"] = {"value": round(float((mk["Coverage"] == "price_data").mean()), 4), "basis": "share of companies with price data (coverage, not a confidence)"}
    if "claims" in res and res["claims"].get("mean_confidence") is not None:
        conf["agent5"] = {"value": res["claims"]["mean_confidence"], "basis": "mean claim-verdict confidence"}
    if res["scores"].get("evidence_confidence") is not None:
        conf["agent6"] = {"value": res["scores"]["evidence_confidence"], "basis": "mean evidence confidence of the final score"}
    res["confidence"] = conf
    return res


def _isnan(v: Any) -> bool:
    try:
        return v is None or v != v
    except Exception:
        return True


# =====================================================================================================
# pipeline run
# =====================================================================================================
def _new_run_id(root: Path, mode: str, variant: str, prefix: str) -> str:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_id, n = f"{prefix}_{ts}", 1
    while run_path(root, mode, variant, run_id).exists():
        n += 1
        run_id = f"{prefix}_{ts}_{n}"
    run_path(root, mode, variant, run_id).mkdir(parents=True, exist_ok=False)
    return run_id


class TelemetryRun:
    """One recorded run (pipeline). Use start_pipeline_run() rather than constructing this directly."""

    kind = "pipeline"

    def __init__(self, run_mode: str, llm_enabled: bool, company: str = "ALL", companies: Optional[List[str]] = None,
                 trigger: Optional[str] = None, root: Optional[Path] = None, argv: Optional[List[str]] = None,
                 scope: Optional[str] = None, profile: Optional[str] = None):
        self.root = outputs_root(root)
        self.scope = scope or ("batch" if (company or "ALL") == "ALL" or "+" in (company or "") else "single")
        self.run_mode = run_mode if run_mode in ("offline", "dynamic") else "offline"
        self.llm_enabled = bool(llm_enabled)
        self.variant = variant_name(self.llm_enabled)
        self.profile = profile or ("offline" if self.run_mode == "offline" else ("dynamic_llm" if self.llm_enabled else "dynamic_no_llm"))
        self.company = company or "ALL"
        self.company_key = slug(self.company)
        self.companies = list(companies or [])
        self.trigger = trigger or os.getenv("ESG_TELEMETRY_TRIGGER", "cli")
        self.argv = list(argv or [])
        self.run_id = _new_run_id(self.root, self.run_mode, self.variant, self.company_key)
        self.dir = run_path(self.root, self.run_mode, self.variant, self.run_id)
        self.started_at = utc_now()
        self._t0 = time.perf_counter()
        self._run_t0: Optional[float] = None             # set by attach(): offsets below are relative to it
        self.calls = CallLog(self._t0)
        self.mem = MemorySampler().start()
        self._agents: Dict[str, Dict[str, Any]] = {}
        self._timers: List[Dict[str, Any]] = []
        self._lock = threading.Lock()
        self._sup: Any = None
        self.quiet = False
        self._finished = False
        _patch_requests(self.calls)

    # ---- generic stage timer (any code can use it) ------------------------------------------------
    @contextmanager
    def timer(self, name: str, **meta):
        start = time.perf_counter()
        status = "completed"
        try:
            yield
        except BaseException:
            status = "failed"
            raise
        finally:
            with self._lock:
                self._timers.append({"name": name, "start": round(start - (self._run_t0 or self._t0), 4),
                                     "seconds": round(time.perf_counter() - start, 4), "status": status, **meta})

    # ---- supervisor hooks -----------------------------------------------------------------------
    def attach(self, sup: Any) -> None:
        """Instrument a Supervisor: per-agent perf_counter timers + status + RSS, the LLM brain, HTTP requests."""
        self._sup = sup
        self._run_t0 = self.calls.t0 = time.perf_counter()
        try:
            instrument_brain(sup.brain, self.calls)
        except Exception as exc:
            _warn(f"could not instrument the LLM brain: {exc}")
        orig = sup._run_one
        run = self

        @functools.wraps(orig)
        def run_one(key: str):
            start = time.perf_counter()
            status, err = "completed", None
            try:
                rep = orig(key)
                status = str((rep or {}).get("status", "completed"))
                return rep
            except BaseException as exc:
                status, err = "failed", f"{type(exc).__name__}: {exc}"
                raise
            finally:
                end = time.perf_counter()
                with run._lock:
                    base = run._run_t0 or run._t0
                    run._agents[key] = {"start": round(start - base, 4), "end": round(end - base, 4),
                                        "seconds": round(end - start, 4), "status": status, "error": err,
                                        "rss_mb_at_end": _r(run.mem.current_mb())}
        sup._run_one = run_one

    # ---- finish -----------------------------------------------------------------------------------
    def finish(self, report: Optional[Dict[str, Any]] = None, out_dir: Optional[Path] = None, ok: Optional[bool] = None,
               error: Optional[str] = None, fingerprint: Optional[str] = None) -> Optional[Path]:
        if self._finished:
            return self.dir / "run_metrics.json"
        self._finished = True
        try:
            return self._finish(report, out_dir, ok, error, fingerprint)
        except Exception as exc:                          # telemetry must never break a run
            _warn(f"could not write run telemetry: {type(exc).__name__}: {exc}")
            traceback.print_exc(file=sys.stderr)
            return None
        finally:
            _unpatch_requests()

    def _finish(self, report, out_dir, ok, error, fingerprint=None) -> Path:
        wall = time.perf_counter() - self._t0
        mem = self.mem.stop()
        report = report or {}
        timing_in = report.get("timing") or (self._sup.tracker.summary() if self._sup is not None else {})
        spans = list(getattr(getattr(self._sup, "tracker", None), "spans", []) or [])
        reps = {r.get("agent_id"): r for r in (report.get("agents") or []) if isinstance(r, dict)}

        agents: Dict[str, Any] = {}
        for key in sorted(set(self._agents) | set(reps)):
            mine, rep = self._agents.get(key, {}), reps.get(key, {})
            agents[key] = {
                "label": AGENT_META.get(key, {}).get("label", key),
                "status": mine.get("status") or rep.get("status") or "unknown",
                "seconds": mine.get("seconds", rep.get("seconds")),
                "start": mine.get("start"), "end": mine.get("end"), "rss_mb_at_end": mine.get("rss_mb_at_end"),
                "steps": rep.get("steps"), "summary": rep.get("summary"), "error": mine.get("error"),
                "llm_mode": rep.get("llm_mode"), "llm_planning_calls": rep.get("llm_planning_calls", 0),
                "llm_planning_decisions": rep.get("llm_planning_decisions", 0), "llm_judgements": rep.get("llm_judgements", 0),
                "judge_calls": rep.get("judge_calls", 0), "llm_planning_seconds": rep.get("llm_planning_seconds", 0.0),
                "llm_judging_seconds": rep.get("llm_judging_seconds", 0.0), "budget_reason": rep.get("budget_reason"),
                "decisions_by_source": rep.get("decisions_by_source"),
            }
        fetches = [{"name": s.get("name"), "stage": s.get("stage"), "source": s.get("source"), "status": s.get("status"),
                    "seconds": s.get("duration"), "fallback_used": bool(s.get("fallback_used")), "error": s.get("error")}
                   for s in spans if s.get("kind") == "fetch"]
        stages = {name: {"wall_seconds": v.get("stage_wall_seconds"), "sum_seconds": v.get("sum_seconds"), "spans": v.get("spans")}
                  for name, v in (timing_in.get("stages") or {}).items()}
        llm = self.calls.llm_summary()
        http = self.calls.http_summary()
        agent_status = [a["status"] for a in agents.values()]
        if ok is None:
            ok = bool(agents) and all(s in ("completed", "skipped") for s in agent_status)
        status = "completed" if ok and not error else ("failed" if error or not agents else "partial")

        out = Path(out_dir) if out_dir else None
        results = collect_results(out) if out is not None and out.is_dir() else {"available": False}
        usage = (read_json(out / "run_metrics.json") or {}) if out is not None else {}
        data_sources = [{k: s_.get(k) for k in ("category", "source", "kind", "status", "as_of", "rows", "note")}
                        for s_ in (usage.get("data_sources") or [])][:60]
        llm_available = bool(report.get("llm_mode")) or llm["calls"] > 0
        metrics: Dict[str, Any] = {
            "schema_version": SCHEMA_VERSION, "kind": "pipeline", "trigger": self.trigger,
            "scope": self.scope, "profile": self.profile, "fingerprint": fingerprint, "repeat_runs": [],
            "run_id": self.run_id, "run_mode": self.run_mode, "llm_enabled": self.llm_enabled, "llm_variant": self.variant,
            "llm_available": llm_available, "llm_effective": llm["calls"] > 0,
            "llm_description": report.get("llm"), "llm_problem": report.get("llm_problem"),
            "company": self.company, "company_key": self.company_key, "companies": report.get("companies") or self.companies,
            "timestamp": self.started_at, "finished_at": utc_now(), "status": status, "error": error,
            "argv": self.argv, "source_run_dir": str(out) if out else None,
            "system": {"python": platform.python_version(), "platform": platform.platform(), "cpu_count": os.cpu_count(),
                       "memory_method": mem["method"]},
            "timing": {"total_seconds": round(wall, 4),
                       "startup_seconds": round((self._run_t0 or self._t0) - self._t0, 4),
                       "run_seconds": round(time.perf_counter() - (self._run_t0 or self._t0), 4),
                       "pipeline_seconds": timing_in.get("total_seconds"),
                       "stage_wall_total_seconds": timing_in.get("stage_wall_total_seconds"),
                       "overhead_seconds": timing_in.get("overhead_seconds"), "stages": stages,
                       "bottleneck": timing_in.get("bottleneck"), "custom_timers": self._timers},
            "agents": agents, "fetches": fetches,
            "resources": mem,
            "calls": {"llm": llm, "http": http,
                      "data_fetches": {"total": len(fetches), "fallbacks": sum(1 for f in fetches if f["fallback_used"]),
                                       "failed": sum(1 for f in fetches if f["status"] == "failed")},
                      "llm_usage": usage.get("llm_usage"),
                      "planner_usage": {k: v for k, v in (usage.get("planner_usage") or {}).items() if k != "agents"} or None},
            "results": results, "tests": None, "latest_tests": _latest_tests(self.root),
            "artifacts": {"charts_dir": "charts", "charts": []}, "ablation": None,
            "data_sources": data_sources, "regression": None, "repeat_stats": None, "comparisons": None,
        }
        if fingerprint and status == "completed":         # identical results as an older run: keep this one
            try:
                from . import runstore
                metrics["repeat_runs"] = runstore.dedupe_telemetry(self.root, self.profile, self.company_key, self.scope,
                                                                   fingerprint, self.run_id)
            except Exception as exc:
                _warn(f"dedupe skipped: {type(exc).__name__}: {exc}")
        try:
            from . import runstore
            metrics["repeat_stats"] = runstore.repeat_stats(metrics)
            metrics["regression"] = runstore.compute_regression(self.root, self.profile, metrics)
        except Exception as exc:
            _warn(f"regression / repeat stats skipped: {type(exc).__name__}: {exc}")
        path = self.dir / "run_metrics.json"
        write_json(path, metrics)
        charts_t0 = time.perf_counter()
        try:
            from . import visualizer
            visualizer.render_run(metrics, self.dir, self.root)
        except Exception as exc:
            metrics["artifacts"]["error"] = f"{type(exc).__name__}: {exc}"
            _warn(f"chart generation failed: {exc}")
            traceback.print_exc(file=sys.stderr)
        metrics["timing"]["telemetry_chart_seconds"] = round(time.perf_counter() - charts_t0, 4)
        write_json(path, metrics)
        if not self.quiet:
            print(f"[telemetry] run metrics: {path}", flush=True)
        return path


def _latest_tests(root: Path) -> Optional[Dict[str, Any]]:
    return read_json(Path(root) / "latest_tests.json")


def start_pipeline_run(run_mode: str, llm_enabled: bool, company: str = "ALL", companies: Optional[List[str]] = None,
                       trigger: Optional[str] = None, root: Optional[Path] = None,
                       argv: Optional[List[str]] = None, scope: Optional[str] = None,
                       profile: Optional[str] = None) -> Optional[TelemetryRun]:
    """Create and start a TelemetryRun; returns None (never raises) when telemetry is off or cannot start."""
    if not telemetry_enabled():
        return None
    try:
        return TelemetryRun(run_mode, llm_enabled, company, companies, trigger, root, argv, scope, profile)
    except Exception as exc:
        _warn(f"telemetry disabled for this run: {type(exc).__name__}: {exc}")
        return None


# =====================================================================================================
# unittest hook
# =====================================================================================================
EDGE_WORDS = re.compile(
    r"(edge|empty|missing|invalid|malformed|none|null|nan|zero|negative|boundary|corner|fallback|reject|quarantin|"
    r"insufficient|unavailable|unknown|outside|duplicate|ambiguous|withheld|degrad|timeout|truncat|implausible|"
    r"no_data|not_reported|unreadable|corrupt|out_of_range|overflow)", re.I)


def _module_of(test: Any) -> str:
    mod = getattr(type(test), "__module__", "") or ""
    if mod.startswith("unittest"):                       # _ErrorHolder (setUpClass / import failures)
        m = re.search(r"\(([\w\.]+)\)", str(getattr(test, "description", "") or test))
        mod = m.group(1).split(".")[0] if m else "unittest"
    return mod.split(".")[-1] if mod.startswith("tests.") else mod


class TestRunRecorder:
    """Attached to one unittest result object; records outcome, duration and edge-case flag for every test."""

    def __init__(self):
        self.records: Dict[str, Dict[str, Any]] = {}
        self._starts: Dict[str, float] = {}
        self._lock = threading.Lock()

    def _rec(self, test: Any) -> Dict[str, Any]:
        tid = test.id() if hasattr(test, "id") else str(test)
        with self._lock:
            return self.records.setdefault(tid, {"id": tid, "module": _module_of(test), "outcome": None, "seconds": 0.0,
                                                 "edge_case": bool(self._is_edge(test)), "message": None})

    @staticmethod
    def _is_edge(test: Any) -> bool:
        name = getattr(test, "_testMethodName", "") or ""
        doc = (getattr(test, "_testMethodDoc", "") or "").strip().splitlines()
        return bool(EDGE_WORDS.search(name + " " + (doc[0] if doc else "")))

    def attach(self, result: Any) -> None:
        rec = self

        def wrap(name, outcome, msg_from=None):
            orig = getattr(result, name, None)
            if orig is None:
                return

            @functools.wraps(orig)
            def inner(test, *args, **kwargs):
                try:
                    r = rec._rec(test)
                    r["outcome"] = outcome
                    if msg_from is not None and args:
                        err = args[0]
                        r["message"] = (str(err[1]) if isinstance(err, tuple) and len(err) > 1 else str(err)).strip().splitlines()[0][:240] \
                            if str(err).strip() else None
                except Exception:
                    pass
                return orig(test, *args, **kwargs)
            setattr(result, name, inner)

        wrap("addSuccess", "passed")
        wrap("addFailure", "failed", True)
        wrap("addError", "errors", True)
        wrap("addSkip", "skipped")
        wrap("addExpectedFailure", "passed")
        wrap("addUnexpectedSuccess", "failed")

        orig_sub = getattr(result, "addSubTest", None)
        if orig_sub is not None:
            @functools.wraps(orig_sub)
            def add_sub(test, subtest, err):
                try:
                    if err is not None:
                        r = rec._rec(test)
                        failure = issubclass(err[0], getattr(test, "failureException", AssertionError))
                        if r["outcome"] != "errors":
                            r["outcome"] = "failed" if failure else "errors"
                        r["message"] = r["message"] or str(err[1]).strip().splitlines()[0][:240]
                except Exception:
                    pass
                return orig_sub(test, subtest, err)
            setattr(result, "addSubTest", add_sub)

        orig_start, orig_stop = result.startTest, result.stopTest

        @functools.wraps(orig_start)
        def start(test):
            rec._starts[test.id()] = time.perf_counter()
            rec._rec(test)
            return orig_start(test)

        @functools.wraps(orig_stop)
        def stop(test):
            try:
                t0 = rec._starts.pop(test.id(), None)
                r = rec._rec(test)
                if t0 is not None:
                    r["seconds"] = round(time.perf_counter() - t0, 4)
            except Exception:
                pass
            return orig_stop(test)
        result.startTest, result.stopTest = start, stop

    def summarize(self) -> Dict[str, Any]:
        mods: Dict[str, Dict[str, Any]] = {}
        for r in self.records.values():
            outcome = r["outcome"] or "passed"            # a test with no recorded outcome finished cleanly
            m = mods.setdefault(r["module"], {"total": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0,
                                               "seconds": 0.0, "edge_case_tests": 0, "edge_case_passed": 0})
            m["total"] += 1
            m[outcome] = m.get(outcome, 0) + 1
            m["seconds"] = round(m["seconds"] + r["seconds"], 4)
            if r["edge_case"]:
                m["edge_case_tests"] += 1
                m["edge_case_passed"] += 1 if outcome == "passed" else 0
        for m in mods.values():
            m["pass_rate"] = round(m["passed"] / m["total"], 4) if m["total"] else None
            m["edge_case_share"] = round(m["edge_case_tests"] / m["total"], 4) if m["total"] else None
        tot = {k: sum(m[k] for m in mods.values()) for k in ("total", "passed", "failed", "errors", "skipped",
                                                              "edge_case_tests", "edge_case_passed")}
        slow = sorted(self.records.values(), key=lambda r: r["seconds"], reverse=True)[:8]
        bad = [{"id": r["id"], "outcome": r["outcome"], "message": r["message"]}
               for r in self.records.values() if r["outcome"] in ("failed", "errors")][:25]
        return {**tot, "pass_rate": round(tot["passed"] / tot["total"], 4) if tot["total"] else None,
                "sum_test_seconds": round(sum(r["seconds"] for r in self.records.values()), 4),
                "modules": dict(sorted(mods.items())),
                "slowest": [{"id": r["id"], "seconds": r["seconds"]} for r in slow], "failures": bad,
                "edge_case_method": "heuristic: test name or first docstring line contains an edge-case keyword "
                                    "(empty, missing, invalid, nan, zero, fallback, reject, ...)"}


_TEST_HOOK = {"installed": False}


def install_test_hook(root: Optional[Path] = None) -> bool:
    """Patch unittest.TextTestRunner once so EVERY unittest run in this process is recorded and charted."""
    if _TEST_HOOK["installed"] or not telemetry_enabled():
        return False
    import unittest
    _TEST_HOOK["installed"] = True
    orig_make, orig_run = unittest.TextTestRunner._makeResult, unittest.TextTestRunner.run

    def make_result(self):
        result = orig_make(self)
        try:
            rec = TestRunRecorder()
            rec.attach(result)
            result._telemetry_recorder = rec
        except Exception as exc:                          # pragma: no cover
            _warn(f"could not attach to the test result: {exc}")
        return result

    def run(self, test):
        started_at, t0 = utc_now(), time.perf_counter()
        mem = MemorySampler().start()
        result = orig_run(self, test)
        try:
            rec = getattr(result, "_telemetry_recorder", None)
            if rec is not None:
                write_test_run(rec.summarize(), started_at, time.perf_counter() - t0, mem.stop(),
                               result.testsRun, root)
        except Exception as exc:
            _warn(f"could not write test telemetry: {type(exc).__name__}: {exc}")
        return result

    unittest.TextTestRunner._makeResult = make_result
    unittest.TextTestRunner.run = run
    return True


def write_test_run(tests: Dict[str, Any], started_at: str, wall_seconds: float, mem: Dict[str, Any],
                   tests_run: int, root: Optional[Path] = None, run_mode: Optional[str] = None,
                   llm_enabled: Optional[bool] = None, quiet: bool = False) -> Path:
    root = outputs_root(root)
    mode = (run_mode or os.getenv("ESG_MODE", "offline")).lower()
    mode = mode if mode in ("offline", "dynamic") else "offline"
    llm = bool(llm_enabled) if llm_enabled is not None else os.getenv("ESG_TELEMETRY_LLM", "0") == "1"
    variant = variant_name(llm)
    run_id = _new_run_id(root, mode, variant, "TESTS")
    d = run_path(root, mode, variant, run_id)
    metrics = {
        "schema_version": SCHEMA_VERSION, "kind": "tests", "trigger": os.getenv("ESG_TELEMETRY_TRIGGER", "cli"),
        "run_id": run_id, "run_mode": mode, "llm_enabled": llm, "llm_variant": variant, "llm_available": None,
        "llm_effective": None, "company": "TESTS", "company_key": "TESTS", "companies": [],
        "timestamp": started_at, "finished_at": utc_now(),
        "status": "completed" if not (tests["failed"] or tests["errors"]) else "failed", "error": None,
        "system": {"python": platform.python_version(), "platform": platform.platform(), "cpu_count": os.cpu_count(),
                   "memory_method": mem.get("method")},
        "timing": {"total_seconds": round(wall_seconds, 4), "stages": {}, "agents": {}},
        "resources": mem, "calls": {}, "results": {"available": False},
        "tests": {**tests, "tests_run": tests_run, "wall_seconds": round(wall_seconds, 4)},
        "artifacts": {"charts_dir": "charts", "charts": []}, "ablation": None,
    }
    write_json(d / "run_metrics.json", metrics)
    write_json(root / "latest_tests.json", {"run_id": run_id, "run_mode": mode, "llm_variant": variant,
                                            "timestamp": started_at, "dir": str(d), **metrics["tests"]})
    try:
        from . import visualizer
        visualizer.render_run(metrics, d, root)
    except Exception as exc:
        metrics["artifacts"]["error"] = f"{type(exc).__name__}: {exc}"
        _warn(f"chart generation failed: {exc}")
    write_json(d / "run_metrics.json", metrics)
    t = metrics["tests"]
    if not quiet:
        print(f"[telemetry] tests: {t['passed']}/{t['total']} passed, {t['failed']} failed, {t['errors']} errors, "
          f"{t['skipped']} skipped | {d / 'run_metrics.json'}", file=sys.stderr, flush=True)
    return d
