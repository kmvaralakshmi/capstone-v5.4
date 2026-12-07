# capstone full patch (telemetry + 3 run types + layout + comparisons + 3-year data)

Apply to the ORIGINAL capstone-v5.4 project (this zip contains every added/changed file, with project-relative paths):
```powershell
cd D:\capstone-v5.4
Expand-Archive -Path .\capstone_full_patch.zip -DestinationPath . -Force
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt            # adds matplotlib, psutil
```
Nothing of your data is deleted. Legacy dynamic / offline-with-LLM folders are moved (not deleted) on first dashboard start,
or explicitly: `python -m telemetry.runstore migrate --dry-run` then `python -m telemetry.runstore migrate`.

## 1. Run types and storage (never mixed)
Three run types: **Offline**, **Dynamic with LLM**, **Dynamic without LLM** (top switch, own colour each, light/dark = your toggle).
| | single company | batch (cohort) |
|---|---|---|
| Offline | `data/runs/offline/<CODE>_<ts>` | `processed-data/batch_offline` |
| Dynamic with LLM | `data/runs/dynamic_llm/...` | `processed-data/batch_dynamic_llm` |
| Dynamic without LLM | `data/runs/dynamic_no_llm/...` | `processed-data/batch_dynamic_no_llm` |
Offline never uses the LLM (`--mode offline --llm` is an error). De-duplication: a new run with the same result fingerprint
(scores + metric values + claim verdicts) as an older run of the same company and run type replaces it; its timing is kept as `repeat_runs`.

## 2. Dashboard
- **Right rail:** `Overall Analysis` | `Comparison`. The left sidebar appears only under Overall Analysis.
- **Left sidebar** (only pages with data show): Analyze, Dashboard, ESG Performance, Market, News, Environmental Risk, Greenwashing,
  Agent Activity (Dynamic with LLM only), Run Telemetry, Sources & Evidence, Validation (Dynamic only), Cohort Ranking.
  Removed as separate pages: Metric Coverage and Performance (both live inside Run Telemetry).
- **Analyze:** single-company runs of the selected run type, grouped by company; click a company to expand its runs (CLI + dashboard). Batch runs appear only in Cohort Ranking. The "Runs of <company>" box is gone from the Dashboard.
- **Run Telemetry** (per run type; `Single-company runs | Batch runs`): stages, metric coverage per pillar and per financial year, charts 01-07,
  reproducibility fingerprint + zip export, repeat-run statistics, regression flag vs previous run, data-source mix (live/cached/fallback),
  rule-vs-LLM claim table, slowest companies (batch).
- **Comparison** (separate for Single companies and Batch): Dynamic with vs without LLM, Offline vs Dynamic without LLM, Offline vs Dynamic with LLM, All three.
  Generated automatically after each run once the needed run types exist: `outputs/compare/<single|batch>/<key>/<pair>/`.
- **ESG Performance** shows a multi-year history table (latest 3 years).

## 3. Three years of filings
Folder per company and year: `data/companies/<CODE>/<FY>/<CODE>_BRSR_<YYYY_YY>.xml` and `<CODE>_BR_<YY-YY>.pdf`.
```powershell
python tools/organize_filings.py --apply                  # copy your existing 2024-25 files into data\companies\<CODE>\2024-25\ (optional; the old folders still work)
python tools/fetch_filing_history.py --company TCS --dry-run   # what is missing
python tools/fetch_filing_history.py --company TCS        # try ONE company first (needs internet / NSE access)
python tools/fetch_filing_history.py                      # all companies, latest 3 years (XBRL + PDF); add --only xbrl|pdf
```
`fetch_filing_history.py` drives your existing tools (`discover_brsr_xbrl.py`, `download_brsr_reports.py`) for each earlier year
(NSE only; the hand-curated FY2024-25 manifest URLs are not used for older years). A PDF is accepted for an earlier year only if that year is
the one the document talks about most. Report: `data/companies/filing_download_report.csv`.
**Scoring is unchanged (latest year).** Each run now also writes `brsr_history.csv` (value per company / year / metric) and `filing_inventory.csv`;
a missing earlier-year filing falls back to the prior-year column of the next year's XBRL (marked `XBRL_PRIOR_COLUMN`).
Not verified here: the downloads themselves (no NSE access in my environment). Older BRSR filings report fewer fields, so coverage per year will be lower; it is reported per year, not hidden.

## 4. Run (PowerShell, inside .venv)
```powershell
python run_agents.py --company TCS --mode offline
python run_agents.py --company TCS --mode dynamic --llm
python run_agents.py --company TCS --mode dynamic --no-llm
python run_agents.py --mode offline                      # batch (same for --mode dynamic [--no-llm])
python -m unittest discover -s tests
python -m uvicorn backend.app:app --port 8000            # http://127.0.0.1:8000
```
Re-draw charts for existing runs: `python -m telemetry.visualizer --all`. Disable telemetry: `$env:ESG_TELEMETRY="0"`.
After applying: re-run `python run_agents.py --mode offline` once (your current batch_offline was made with --llm and is quarantined).

## 5. Files
Added: `telemetry/` (`__init__, common, run_tracker, visualizer, runstore`), `esg_agents/filings.py`, `esg_agents/multi_year.py`,
`tools/fetch_filing_history.py`, `tools/organize_filings.py`, `tests/test_telemetry.py`, `tests/test_profiles.py`, `tests/test_filings.py`.
Modified: `run_agents.py`, `backend/app.py`, `frontend/{app.js,index.html,styles.css}`, `esg_agents/agent0_filing_discovery.py`, `agent1_brsr_extraction.py`,
`agent2_environmental.py`, `agent5_greenwashing.py` (filing lookup through `filings.py`; Agent 1 also writes the history), `tests/_env.py`, `tests/test_v55.py`,
`tools/evaluate_mode_agreement.py`, `tools/export_paper_numbers.py`, `requirements.txt`.

## 6. Notes
- No SHAP/LIME or trained classifier exists in this project, so none were invented; chart 04 uses an exact additive metric attribution (see PATCH notes in chart footer).
- Edge-case counts per test module are a name/docstring heuristic. The golden-score / traceability test failures you saw were not touched by this patch.
- Tests: `python -m unittest discover -s tests` records itself under `outputs/runs/` (trigger `test_suite`).
