"""Calibrate the anchors of the v5.6 BRSR Core KPIs from the cohort, reproducibly.

    python tools/calibrate_anchors.py                      # reads processed-data/batch_offline
    python tools/calibrate_anchors.py --batch processed-data/batch_offline --dry-run

Each scored KPI is mapped to a 0-10 score between two anchors (anchor_0 -> 0, anchor_10 -> 10). For KPIs whose natural
scale is not obvious the anchors are the 5th and 95th percentile of the AUDITED cohort values (VALID / REPAIRED rows of
brsr_extracted_metrics.csv), so the score says "where this company sits in the cohort". Percent-coverage KPIs
(share of employees insured, share of staff trained, ...) use their natural 0-100 scale, because 84 % coverage should
not score 0 just because the cohort is better. Flags and counts use fixed anchors.

A KPI is marked `hygiene` (counts at hygiene_weight, as in the original 16 metrics) when >= 60 % of the cohort already
sits at full marks: it separates the few laggards but says little about the leaders.

The 16 metrics of v5.4/5.5 are not touched (their anchors are expert-set and documented). Everything this script writes
is tagged `"calibration": "cohort P5/P95 ..."` or `"natural"`/`"fixed"`, with the cohort size, so a reviewer can trace it.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from esg_agents.engine.core_metrics import BRSR_ATTRIBUTE, CORE_KPIS  # noqa: E402

ANCHORS = ROOT / "config" / "anchors.json"
HYGIENE_SATURATION = 0.60

# name: (kind, direction, scale, extra)       kind: cal = percentile anchors | nat = natural bounds | fix = fixed anchors
#   direction: 'higher' (bigger is better) or 'lower';  extra: (anchor_0, anchor_10) for nat/fix, force_hygiene
SPEC = {
    # ---- Environmental
    "Energy Intensity per INR crore": ("cal", "lower", "log", {"why": "kWh per INR crore of revenue (log scale: intensities are roughly log-normal)."}),
    "Water Intensity per INR crore": ("cal", "lower", "log", {"why": "KL of water consumed per INR crore of revenue (log scale)."}),
    "Waste Intensity per INR crore": ("cal", "lower", "log", {"why": "Tonnes of waste generated per INR crore of revenue (log scale)."}),
    "Renewable Electricity Percentage": ("cal", "higher", "linear", {"why": "Share of purchased electricity from renewable sources (BRSR Core: energy footprint)."}),
    "Untreated Water Discharge Percentage": ("fix", "lower", "linear", {"a": (20, 0), "hygiene": True, "why": "Share of discharged water released without treatment; nearly every office-based firm is at 0."}),
    "Hazardous Waste Percentage": ("cal", "lower", "linear", {"why": "Hazardous, bio-medical, battery and radioactive waste as a share of all waste."}),
    "Plastic and E-waste Percentage": ("cal", "lower", "linear", {"why": "Plastic plus e-waste as a share of all waste."}),
    "Landfill Disposal Percentage": ("cal", "lower", "linear", {"why": "Share of waste sent to landfill (BRSR Core: circularity)."}),
    "Waste Recycled or Reused Percentage": ("cal", "higher", "linear", {"why": "Share of waste recovered through recycling or re-use."}),
    "Scope 3 Emissions Disclosed": ("fix", "higher", "linear", {"a": (0, 1), "hygiene": True, "why": "Scope 3 (value chain) emissions disclosed (yes = 10); voluntary in BRSR."}),
    "Environmental Law Compliance": ("fix", "higher", "linear", {"a": (0, 1), "hygiene": True, "why": "Entity states it complies with applicable environmental law (yes = 10)."}),
    "Environmental Data Assurance Coverage": ("nat", "higher", "linear", {"a": (0, 100), "why": "Share of environmental KPI blocks (energy, water, discharge, waste, GHG) with external assurance."}),
    # ---- Social
    "Health Insurance Coverage": ("nat", "higher", "linear", {"a": (0, 100), "why": "Permanent employees covered by health insurance, weighted by gender headcount."}),
    "Accident Insurance Coverage": ("nat", "higher", "linear", {"a": (0, 100), "why": "Permanent employees covered by accident insurance."}),
    "Maternity Benefits Coverage": ("nat", "higher", "linear", {"a": (0, 100), "why": "Female permanent employees with maternity benefits."}),
    "Paternity Benefits Coverage": ("nat", "higher", "linear", {"a": (0, 100), "why": "Male permanent employees with paternity benefits."}),
    "Work-related Fatalities": ("fix", "lower", "linear", {"a": (3, 0), "hygiene": True, "why": "Employee and worker fatalities (zero = 10)."}),
    "Recordable Injuries per 1000 Employees": ("cal", "lower", "linear", {"why": "Recordable work-related injuries per 1,000 permanent employees."}),
    "Women's Share of Wages": ("cal", "higher", "linear", {"why": "Gross wages paid to women as a share of all wages (BRSR Core: gender diversity)."}),
    "Gender Pay Ratio": ("nat", "higher", "linear", {"a": (0.5, 1.0), "why": "Median remuneration of women / men employees; 1.0 is parity, 0.5 or less scores 0."}),
    "Non-metro Wages Percentage": ("cal", "higher", "linear", {"why": "Wages paid in rural, semi-urban and urban (non-metro) locations (BRSR Core: job creation in smaller towns)."}),
    "MSME and Small Producer Sourcing": ("cal", "higher", "linear", {"why": "Input material sourced directly from MSMEs and small producers (BRSR Core: inclusive development)."}),
    "Local District Sourcing": ("cal", "higher", "linear", {"why": "Input material sourced from the district and neighbouring districts."}),
    "Health and Safety Assessment Coverage": ("nat", "higher", "linear", {"a": (0, 100), "why": "Plants and offices assessed for health and safety practices."}),
    "Customer Data Breaches": ("fix", "lower", "linear", {"a": (2, 0), "hygiene": True, "why": "Reported data-breach instances (zero = 10)."}),
    "Accessible Premises": ("fix", "higher", "linear", {"a": (0, 1), "hygiene": True, "why": "Premises accessible to differently-abled employees (yes = 10)."}),
    "Equal Opportunity Policy": ("fix", "higher", "linear", {"a": (0, 1), "hygiene": True, "why": "Equal-opportunity policy under the RPwD Act 2016 (yes = 10)."}),
    "Occupational Health and Safety System": ("fix", "higher", "linear", {"a": (0, 1), "hygiene": True, "why": "Occupational health and safety management system implemented (yes = 10)."}),
    # ---- Governance
    "Related-Party Purchases Percentage": ("cal", "lower", "linear", {"why": "Purchases from related parties as a share of total purchases (BRSR Core: open-ness of business)."}),
    "Related-Party Sales Percentage": ("cal", "lower", "linear", {"why": "Sales to related parties as a share of total sales (BRSR Core: open-ness of business)."}),
    "Board Ethics Awareness Coverage": ("nat", "higher", "linear", {"a": (0, 100), "why": "Directors covered by ethics / anti-corruption awareness programmes."}),
    "KMP Ethics Awareness Coverage": ("nat", "higher", "linear", {"a": (0, 100), "why": "Key managerial personnel covered by awareness programmes."}),
    "Employee Ethics Awareness Coverage": ("nat", "higher", "linear", {"a": (0, 100), "why": "Employees covered by awareness programmes."}),
    "Board-Approved Policy Coverage": ("nat", "higher", "linear", {"a": (0, 100), "why": "Share of the nine NGRBC principles whose policy is approved by the board."}),
    "BRSR Core Assurance": ("fix", "higher", "linear", {"a": (0, 1), "hygiene": False, "why": "Independent assurance of BRSR Core (full assurance = 10, assessment only = 5, none = 0)."}),
    "Conflict-of-Interest Process": ("fix", "higher", "linear", {"a": (0, 1), "hygiene": True, "why": "Processes to avoid or manage conflicts of interest of board members (yes = 10)."}),
}

# tracked in every extract but NOT scored (no spread, too little coverage, or direction is ambiguous)
CONTEXT_NEW = ["Scope 3 Emissions", "Sustainably Sourced Inputs Percentage", "Total Water Withdrawal", "Value Chain Safety Assessment",
               "POSH Complaints per 1000 Employees", "Customer Complaints Received", "Customer Complaints Pending Percentage",
               "Related-Party Loans Percentage", "Related-Party Investments Percentage", "Top-10 Dealer Sales Concentration",
               "Top-10 Trading-House Purchase Concentration"]

GATE = {"pass_min_metrics": 31, "pass_min_per_pillar": 8, "partial_min_metrics": 16, "partial_min_pillars": 2}


def observed(batch: Path) -> pd.DataFrame:
    d = pd.read_csv(batch / "brsr_extracted_metrics.csv")
    return d[d["Validation_Status"].isin(["VALID", "REPAIRED"]) & d["Metric_Value"].notna()]


def pct(v: np.ndarray, p: float) -> float:
    return float(np.percentile(v, p))


def round_sig(x: float, sig: int = 3) -> float:
    if x == 0 or not math.isfinite(x):
        return 0.0
    return round(x, sig - int(math.floor(math.log10(abs(x)))) - 1)


def build(batch: Path) -> dict:
    obs = observed(batch)
    out = {}
    for name, (kind, direction, scale, extra) in SPEC.items():
        pillar = CORE_KPIS[name][0]
        v = obs[obs["Metric_Name"] == name]["Metric_Value"].astype(float).values
        n = len(v)
        entry = {"pillar": pillar, "attribute": BRSR_ATTRIBUTE[name], "rationale": extra["why"]}
        if kind in ("nat", "fix"):
            a0, a10 = extra["a"]
            entry.update({"anchor_0": a0, "anchor_10": a10, "source": f"{'natural scale' if kind == 'nat' else 'fixed'}; cohort n={n}",
                          "calibration": "natural" if kind == "nat" else "fixed"})
        else:
            vv = v[v > 0] if scale == "log" else v
            if len(vv) < 10:
                raise SystemExit(f"{name}: only {len(vv)} cohort values - cannot calibrate")
            lo, hi = pct(vv, 5), pct(vv, 95)
            if hi - lo <= 0:
                raise SystemExit(f"{name}: zero spread between P5 and P95 - give it a fixed or natural anchor")
            lo, hi = round_sig(lo), round_sig(hi)
            a0, a10 = (lo, hi) if direction == "higher" else (hi, lo)
            entry.update({"anchor_0": a0, "anchor_10": a10,
                          "source": f"cohort P5/P95, n={len(vv)} audited FY2024-25 values", "calibration": "cohort P5/P95"})
        if scale == "log":
            entry["scale"] = "log"
        # hygiene: most of the cohort already at full marks
        best = entry["anchor_10"]
        if len(v):
            at_best = float(np.mean(v >= best)) if entry["anchor_10"] > entry["anchor_0"] else float(np.mean(v <= best))
        else:
            at_best = 0.0
        entry["share_at_full_marks"] = round(at_best, 2)
        if extra.get("hygiene") is True or (extra.get("hygiene") is None and at_best >= HYGIENE_SATURATION):
            entry["hygiene"] = True
        out[name] = entry
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", default=str(ROOT / "processed-data" / "batch_offline"))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    anchors = json.loads(ANCHORS.read_text(encoding="utf-8"))
    new = build(Path(args.batch))
    scored = anchors["scored_metrics"]
    for name in list(scored):                       # drop a previous calibration of the same KPIs before re-writing
        if name in SPEC:
            del scored[name]
    for name, entry in scored.items():              # label the original metrics with their BRSR Core attribute
        entry.setdefault("attribute", BRSR_ATTRIBUTE.get(name, ""))
    # keep a stable, readable order: environmental, social, governance
    scored.update(new)
    order = {"Environmental": 0, "Social": 1, "Governance": 2}
    anchors["scored_metrics"] = dict(sorted(scored.items(), key=lambda kv: order[kv[1]["pillar"]]))
    ctx = anchors["context_metrics"]
    for name in CONTEXT_NEW:
        if name not in ctx:
            ctx.append(name)
    anchors["quality_gate"] = dict(GATE)
    anchors["min_metrics_per_pillar"] = 4
    anchors["version"] = "5.6"
    anchors["note"] = (anchors["note"].split(" v5.6:")[0] +
                       " v5.6: 36 BRSR Core KPIs were added (tools/calibrate_anchors.py). Percent-coverage KPIs use the natural 0-100 scale, "
                       "flags and counts use fixed anchors, the rest use the cohort 5th/95th percentile of audited values. A KPI is "
                       "'hygiene' when >= 60% of the cohort is already at full marks. The 16 original metrics keep their expert anchors.")
    if args.dry_run:
        for k, v in new.items():
            print(f"{k:46} {v['anchor_0']!s:>10} -> {v['anchor_10']!s:<10} {'hygiene' if v.get('hygiene') else '':8} {v['calibration']}")
        return
    ANCHORS.write_text(json.dumps(anchors, indent=1, ensure_ascii=False), encoding="utf-8")
    n = {p: sum(1 for m in anchors["scored_metrics"].values() if m["pillar"] == p) for p in order}
    print(f"wrote {ANCHORS.name}: {len(anchors['scored_metrics'])} scored metrics {n}; {len(anchors['context_metrics'])} context metrics")


if __name__ == "__main__":
    main()
