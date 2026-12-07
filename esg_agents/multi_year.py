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


def build_history(codes: Iterable[str], target_rows: Dict[str, Dict[str, Dict[str, Any]]], target_fy: str,
                  years: Optional[int] = None) -> pd.DataFrame:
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
            if path is not None:
                try:
                    filing = XbrlFiling(path)
                    period = filing.period()
                    if tuple(period) != filings.fy_period(fy):
                        note = f"file period {period[0]}..{period[1]} is not FY{fy}; skipped"
                    else:
                        got = {n: e for n, e in extract_all(filing, {}).items() if e.found}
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


def write_history(out_dir: Path, codes: Iterable[str], target_rows: Dict[str, Dict[str, Dict[str, Any]]], target_fy: str) -> Dict[str, Any]:
    out_dir = Path(out_dir)
    codes = list(codes)
    hist = build_history(codes, target_rows, target_fy)
    hist.to_csv(out_dir / "brsr_history.csv", index=False)
    pd.DataFrame(filings.inventory(codes, target_fy)).to_csv(out_dir / "filing_inventory.csv", index=False)
    per_year = hist[hist["Metric_Name"] != ""].groupby("Financial_Year")["Metric_Name"].count().to_dict() if len(hist) else {}
    return {"rows": int(len(hist)), "values_per_year": per_year}
