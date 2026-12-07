# v5.6 notes (paste into CHANGELOG.md / RUN_GUIDE.md)

## CHANGELOG entry
## v5.6 - BRSR Core coverage (52 scored metrics)
- 36 new KPIs read from named concepts of the SEBI BRSR XBRL taxonomy (2025-05-31): `esg_agents/engine/core_metrics.py`.
  Scored metrics go from 16 to 52 (Environmental 17, Social 21, Governance 14), covering all nine BRSR Core attributes;
  11 more KPIs are tracked as context only (no spread, thin coverage or ambiguous direction).
- Each KPI is grouped by its BRSR Core attribute on the ESG Performance page. Nothing is estimated or defaulted: a missing
  input gives "not reported". Prior-year values are extracted where the filing has them, so trends work for the new KPIs.
- Anchors are data-driven and reproducible: `python tools/calibrate_anchors.py` sets them from the 5th/95th percentile of
  the audited cohort (percent-coverage KPIs use the natural 0-100 scale; flags and counts use fixed anchors). A KPI is
  `hygiene` (lower weight) when >= 60 % of the cohort is already at full marks. The original 16 keep their expert anchors.
- Quality gate scaled to the metric count (pass >= 31 usable metrics and >= 8 per pillar); min_metrics_per_pillar 4.
- Audit: plausibility ranges for every new KPI; range checks of scale-dependent KPIs wait until open scale issues resolve.
- Explanations get no percentage trend when the prior value is 0 (undefined); this also fixed an invalid-JSON error in the API.
- Scores and ranks change (Spearman 0.74 against v5.5 on the 46-company cohort): re-run both batches; golden regenerated.

## RUN_GUIDE section
### The 52 scored metrics
Metrics, their BRSR Core attribute and anchors are in `config/anchors.json`; where each number comes from is in
`esg_agents/engine/core_metrics.py`. To recalibrate the anchors after the cohort or filings change:

    python run_agents.py --mode offline          # produces the audited values
    python tools/calibrate_anchors.py --dry-run  # review the anchors it would write
    python tools/calibrate_anchors.py            # write them, then re-run both batches
