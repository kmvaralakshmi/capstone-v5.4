"""Multi-year BRSR history (latest 3 financial years) and the per-year filing inventory.

Scoring is NOT changed: the final ESG score still uses the target year only. This module adds
    brsr_history.csv        one row per company / financial year / metric  (value, unit, source)
    filing_inventory.csv    which XBRL / PDF exists for every company and year
Each earlier year comes from its own XBRL when it is on disk; if not, the PRIOR-YEAR column of the next year's filing is used
(source 'XBRL_PRIOR_COLUMN'). A broken or mismatching older filing is recorded and skipped, never fatal."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import pandas as pd

from . import filings

# metrics whose value depends on a unit the original BRSR taxonomy does not declare (energy multiple, revenue unit)
_LEGACY_NEEDS_AUDIT = {"Total Energy Consumption", "Energy Intensity", "Energy Intensity per INR crore", "Water Intensity per INR crore",
                       "Waste Intensity per INR crore", "GHG Intensity"}
YEAR_WEIGHTS = (0.5, 0.3, 0.2)        # latest, previous, the one before; re-normalised over the years that exist


def audited_year_rows(codes: Iterable[str], target_fy: str, years: Optional[int] = None) -> Dict[str, Dict[str, Dict[str, Dict[str, Any]]]]:
    """Run Agent 1's own extract -> PDF check -> plausibility audit (unit-scale repair, quarantine, PDF fallback) on every EARLIER
    year that has a filing, so all years are judged the same way. {fy: {code: {metric: row}}}. Never raises; set
    ESG_AUDIT_EARLIER_YEARS=0 to use raw XBRL values for earlier years instead."""
    import os
    out: Dict[str, Dict[str, Dict[str, Dict[str, Any]]]] = {}
    if os.getenv("ESG_AUDIT_EARLIER_YEARS", "1") == "0":
        return out
    from .agent1_brsr_extraction import BRSRExtractionAgent
    codes = list(codes)
    for fy in filings.fy_list(target_fy, years)[1:]:
        todo = [c for c in codes if filings.xbrl_path(c, fy)]
        if not todo:
            continue
        try:
            agent = BRSRExtractionAgent(verbose=False, companies=todo, fy=fy)
            agent.run()
            rows = {c: r for c, r in agent.memory["rows"].items() if r and agent.memory["status"].get(c) in ("read", "verified", "audited")}
            if rows:
                out[fy] = rows
        except Exception as exc:                                                     # raw XBRL values are the fallback
            print(f"[multi_year] audit of FY{fy} skipped: {type(exc).__name__}: {exc}")
    return out


def build_history(codes: Iterable[str], target_rows: Dict[str, Dict[str, Dict[str, Any]]], target_fy: str,
                  years: Optional[int] = None, year_rows: Optional[Dict[str, Dict[str, Dict[str, Dict[str, Any]]]]] = None) -> pd.DataFrame:
    """target_rows: Agent 1's rows for the target year ({code: {metric: row}}, with Metric_Value / Prior_Year_Value / Unit)."""
    from .engine.metrics import extract_all
    from .engine.xbrl import XbrlFiling
    fys = filings.fy_list(target_fy, years)
    out: List[Dict[str, Any]] = []
    for code in codes:
        rows = target_rows.get(code) or {}
        for name, r in rows.items():                                              # target year: from the audited rows
            out.append({"Company_Code": code, "Financial_Year": fys[0], "Metric_Name": name, "Unit": r.get("Unit"),
                        "Metric_Value": r.get("Metric_Value"), "Source": str(r.get("Final_Source") or "XBRL"), "Note": ""})
        seen_prior = {name: r.get("Prior_Year_Value") for name, r in rows.items()}
        for i, fy in enumerate(fys[1:], start=1):
            path = filings.xbrl_path(code, fy)
            got: Dict[str, Any] = {}
            note = ""
            audited = ((year_rows or {}).get(fy) or {}).get(code)
            if audited:                                                              # audited rows: same checks as the latest year
                usable = {n: r for n, r in audited.items() if r.get("Metric_Value") is not None and r.get("Metric_Value") == r.get("Metric_Value")
                          and r.get("Validation_Status") != "QUARANTINED"}
                for name, r in usable.items():
                    out.append({"Company_Code": code, "Financial_Year": fy, "Metric_Name": name, "Unit": r.get("Unit"),
                                "Metric_Value": r.get("Metric_Value"), "Source": str(r.get("Final_Source") or "XBRL"),
                                "Note": "" if r.get("Audit_Status") in ("passed", "not_audited") else str(r.get("Audit_Note") or "")[:160]})
                if usable:
                    continue
            if path is not None and not audited:
                try:
                    filing = XbrlFiling(path)
                    period = filing.period()
                    if tuple(period) != filings.fy_period(fy):
                        note = f"file period {period[0]}..{period[1]} is not FY{fy}; skipped"
                    else:
                        got = {n: e for n, e in extract_all(filing, {}).items() if e.found}
                        if filing.is_legacy_taxonomy:       # original taxonomy: energy multiple and revenue unit are undeclared;
                            got = {n: e for n, e in got.items() if n not in _LEGACY_NEEDS_AUDIT}   # only the audit may fix them
                except Exception as exc:
                    note = f"unreadable: {type(exc).__name__}: {exc}"
            for name, e in got.items():
                out.append({"Company_Code": code, "Financial_Year": fy, "Metric_Name": name, "Unit": e.unit,
                            "Metric_Value": e.value, "Source": "XBRL_FY", "Note": ""})
            if not got:
                added = False
                if i == 1:                                                        # FY-1 from the prior column of the target filing
                    for name, v in seen_prior.items():
                        if v is not None and v == v:
                            added = True
                            out.append({"Company_Code": code, "Financial_Year": fy, "Metric_Name": name, "Unit": rows[name].get("Unit"),
                                        "Metric_Value": v, "Source": "XBRL_PRIOR_COLUMN", "Note": note or "no FY file on disk"})
                if note and not added:
                    out.append({"Company_Code": code, "Financial_Year": fy, "Metric_Name": "", "Unit": "", "Metric_Value": None,
                                "Source": "NONE", "Note": note})
    cols = ["Company_Code", "Financial_Year", "Metric_Name", "Unit", "Metric_Value", "Source", "Note"]
    return pd.DataFrame(out, columns=cols)


def write_history(out_dir: Path, codes: Iterable[str], target_rows: Dict[str, Dict[str, Dict[str, Any]]], target_fy: str,
                  year_rows: Optional[Dict[str, Dict[str, Dict[str, Dict[str, Any]]]]] = None) -> Dict[str, Any]:
    out_dir = Path(out_dir)
    codes = list(codes)
    hist = build_history(codes, target_rows, target_fy, None, year_rows)
    hist.to_csv(out_dir / "brsr_history.csv", index=False)
    pd.DataFrame(filings.inventory(codes, target_fy)).to_csv(out_dir / "filing_inventory.csv", index=False)
    per_year = hist[hist["Metric_Name"] != ""].groupby("Financial_Year")["Metric_Name"].count().to_dict() if len(hist) else {}
    return {"rows": int(len(hist)), "values_per_year": per_year}


# =====================================================================================================
# per-year scores and the 3-year recency-weighted master score
# =====================================================================================================
def year_scores(hist: pd.DataFrame, codes: Iterable[str], anchors: Dict[str, Any], target_fy: str,
                headline: Optional[Dict[str, Optional[float]]] = None, years: Optional[int] = None) -> pd.DataFrame:
    """Score every financial year independently with the SAME function the pipeline uses for the latest year
    (agent6 compute_score). Trust (Agent 5) and live signals are not applied here: they exist for the latest report only, so
    the BRSR-metric score is the like-for-like number across years. A year without a usable filing is 'not available'."""
    from .agent6_master_scoring import PILLARS, compute_score
    headline = headline or {}
    fys = filings.fy_list(target_fy, years)
    rows: List[Dict[str, Any]] = []
    for code in codes:
        for i, fy in enumerate(fys):
            sub = hist[(hist["Company_Code"] == code) & (hist["Financial_Year"] == fy) & (hist["Metric_Name"] != "")
                       & hist["Metric_Value"].notna()] if len(hist) else hist
            row = {"Company_Code": code, "Financial_Year": fy, "Year_Index": i, "Status": "not available", "Basis": "",
                   "BRSR_Score": None, "Environmental_Score": None, "Social_Score": None, "Governance_Score": None,
                   "Pillars_Scored": "", "Usable_Metrics": 0, "Quality_Gate": "", "Headline_Master": headline.get(code) if i == 0 else None, "Note": ""}
            if len(sub):
                values = {r.Metric_Name: {"value": float(r.Metric_Value), "confidence": 1.0} for r in sub.itertuples()}
                res = compute_score(values, None, anchors)
                srcs = set(sub["Source"].astype(str))
                row.update({"Basis": ("audited XBRL + PDF" if i == 0 or not (srcs & {"XBRL_FY", "XBRL_PRIOR_COLUMN"}) else
                                     ("prior-year column of the next filing" if srcs == {"XBRL_PRIOR_COLUMN"} else "XBRL only (not audited)")),
                            "Usable_Metrics": res["usable"], "Quality_Gate": res["gate"]})
                if res["master"] is not None:
                    row["Pillars_Scored"] = ",".join(p[0] for p in PILLARS if res["pillar_scores"][p] is not None)
                    row.update({"Status": "available", "BRSR_Score": round(res["master"], 2),
                                **{f"{p}_Score": (round(10 * res["pillar_scores"][p], 2) if res["pillar_scores"][p] is not None else None) for p in PILLARS}})
                else:
                    row["Status"], row["Note"] = "insufficient evidence", "too few usable metrics to score a pillar"
            else:
                row["Note"] = "no filing / no usable metrics for this year"
            rows.append(row)
    return pd.DataFrame(rows)


def _like_for_like(a: pd.Series, b: pd.Series, pillar_weights: Dict[str, float]) -> Optional[float]:
    """Latest minus previous, using only the pillars both years could score (so a missing pillar is not read as a change)."""
    names = {"E": "Environmental", "S": "Social", "G": "Governance"}
    common = [k for k in "ESG" if k in str(a["Pillars_Scored"]) and k in str(b["Pillars_Scored"])]
    if not common:
        return None
    w = {k: float(pillar_weights.get(names[k], 1.0)) for k in common}
    tot = sum(w.values())
    sa = sum(w[k] * float(a[f"{names[k]}_Score"]) for k in common) / tot
    sb = sum(w[k] * float(b[f"{names[k]}_Score"]) for k in common) / tot
    return round(sa - sb, 2)


def weighted_master(scores: pd.DataFrame, pillar_weights: Optional[Dict[str, float]] = None) -> pd.DataFrame:
    """Recency-weighted master per company: 50 / 30 / 20 over the years that are available, re-normalised so that a missing
    older year never counts as zero and never fails the run."""
    out: List[Dict[str, Any]] = []
    for code, g in scores.groupby("Company_Code", sort=False):
        avail = g[g["Status"] == "available"].sort_values("Year_Index")
        missing = [f"{r.Financial_Year} ({r.Status})" for r in g.sort_values("Year_Index").itertuples() if r.Status != "available"]
        row: Dict[str, Any] = {"Company_Code": code, "Master_3Y_Weighted": None, "Years_Used": "", "Weights_Used": "",
                               "Missing_Years": "; ".join(missing), "Latest_Year": None, "Latest_Year_Score": None,
                               "Compared_With": None, "Previous_Year_Score": None, "YoY_Change": None,
                               "YoY_Basis": "", "Pillars_Comparable": None, "Comparability_Note": "",
                               "Headline_Master": (g.sort_values("Year_Index")["Headline_Master"].iloc[0] if len(g) else None)}
        if len(avail):
            w = {int(r.Year_Index): YEAR_WEIGHTS[int(r.Year_Index)] for r in avail.itertuples() if int(r.Year_Index) < len(YEAR_WEIGHTS)}
            tot = sum(w.values())
            norm = {k: v / tot for k, v in w.items()}
            row["Master_3Y_Weighted"] = round(sum(norm[int(r.Year_Index)] * float(r.BRSR_Score) for r in avail.itertuples() if int(r.Year_Index) in norm), 2)
            row["Years_Used"] = ", ".join(r.Financial_Year for r in avail.itertuples() if int(r.Year_Index) in norm)
            row["Weights_Used"] = "; ".join(f"{r.Financial_Year}:{norm[int(r.Year_Index)]:.3f}" for r in avail.itertuples() if int(r.Year_Index) in norm)
            first = avail.iloc[0]
            row["Latest_Year"], row["Latest_Year_Score"] = first["Financial_Year"], float(first["BRSR_Score"])
            if len(avail) > 1:
                prev = avail.iloc[1]
                row["Compared_With"], row["Previous_Year_Score"] = prev["Financial_Year"], float(prev["BRSR_Score"])
                same = str(first["Pillars_Scored"]) == str(prev["Pillars_Scored"])
                row["Pillars_Comparable"] = bool(same)
                if same:
                    row["YoY_Change"], row["YoY_Basis"] = round(float(first["BRSR_Score"]) - float(prev["BRSR_Score"]), 2), "same pillars"
                else:
                    row["YoY_Change"] = _like_for_like(first, prev, pillar_weights or {})
                    row["YoY_Basis"] = "common pillars only"
                    row["Comparability_Note"] = (f"{prev['Financial_Year']} could score pillars {prev['Pillars_Scored'] or 'none'} only, "
                                                 f"{first['Financial_Year']} scored {first['Pillars_Scored']}: YoY uses the common pillars")
        out.append(row)
    return pd.DataFrame(out)


def write_year_scores(out_dir: Path, anchors: Dict[str, Any], target_fy: str, headline: Optional[Dict[str, Optional[float]]] = None) -> Dict[str, Any]:
    """Reads brsr_history.csv (Agent 1), writes esg_year_scores.csv and esg_multi_year_master.csv. Never touches the master scores."""
    out_dir = Path(out_dir)
    p = out_dir / "brsr_history.csv"
    if not p.is_file():
        return {"written": False, "reason": "no brsr_history.csv"}
    hist = pd.read_csv(p)
    codes = list(dict.fromkeys(hist["Company_Code"])) if len(hist) else []
    scores = year_scores(hist, codes, anchors, target_fy, headline)
    master = weighted_master(scores, anchors.get("pillar_weights")) if len(scores) else pd.DataFrame()
    scores.to_csv(out_dir / "esg_year_scores.csv", index=False)
    master.to_csv(out_dir / "esg_multi_year_master.csv", index=False)
    return {"written": True, "companies": len(codes), "with_3y_master": int(master["Master_3Y_Weighted"].notna().sum()) if len(master) else 0}
