# Phase 1 patch: three run types, separate storage, de-duplication
Apply on top of the telemetry patch (unzip over the project root, `-Force`).

## What changed
- **Three run types** everywhere: `offline`, `dynamic_llm`, `dynamic_no_llm` (top toggle: Offline | Dynamic with LLM | Dynamic without LLM, each with its own colour; light/dark stays your manual toggle).
- **Offline never uses the LLM again**: `--mode offline --llm` is now an error (the LLM changed extracted metrics, which is what broke the anchors test).
- **Separate storage per run type**
  - single runs: `data/runs/<offline|dynamic_llm|dynamic_no_llm>/<CODE>_<timestamp>/`
  - batch (cohort): `processed-data/batch_offline`, `batch_dynamic_llm`, `batch_dynamic_no_llm`
  - the old `batch_dynamic` / `data/runs/dynamic` are moved automatically (see Migration)
- **De-duplication (full fingerprint)**: fingerprint = final scores + every metric value/score + every claim verdict (never timestamps/timings). A new run with the same fingerprint as an older run of the same company and run type is kept; the older run's folder is deleted and its timing is stored as `repeat_runs` in the kept run's telemetry. Runs whose numbers differ are never overwritten.
- **Telemetry** is now per run type and split `Single-company runs | Batch runs` (plus `LLM ablation` for the two Dynamic types). Records carry `scope`, `profile`, `fingerprint`, `repeat_runs`.
- Fixed: the cohort page's "Run batch" button called an undefined function.
- Tools `evaluate_mode_agreement.py` / `export_paper_numbers.py` now default to `batch_dynamic_llm` / `data/runs/dynamic_llm`.

## Migration (nothing is deleted)
```powershell
python -m telemetry.runstore migrate --dry-run     # preview
python -m telemetry.runstore migrate               # or just start the dashboard: it runs automatically
```
- legacy `data/runs/dynamic/*` and `batch_dynamic` -> `dynamic_llm` or `dynamic_no_llm` (decided by each run's `run_mode.json`)
- offline runs/batches made with `--llm`, and `outputs/runs/offline/llm` + `compare`, go to `data/_quarantine/offline_with_llm_<time>/`
- the offline batch you have now is an LLM batch, so it is quarantined: **re-run `python run_agents.py --mode offline`** to rebuild `batch_offline` (this also fixes `test_rebuilding_the_anchors_gives_the_stored_anchors`)
- a log is written to `data/migration_log.json`

## Run (PowerShell, inside .venv)
```powershell
python run_agents.py --company TCS --mode offline                 # Offline
python run_agents.py --company TCS --mode dynamic --llm           # Dynamic with LLM
python run_agents.py --company TCS --mode dynamic --no-llm        # Dynamic without LLM
python run_agents.py --mode offline                               # batch (add --mode dynamic [--no-llm] for the others)
python -m unittest discover -s tests
python -m uvicorn backend.app:app --port 8000
```

## Files
Added: `telemetry/runstore.py`, `tests/test_profiles.py`, `PHASE1_README.md`
Modified: `run_agents.py`, `backend/app.py`, `frontend/app.js`, `frontend/index.html`, `frontend/styles.css`, `telemetry/common.py`, `telemetry/run_tracker.py`, `tests/test_v55.py` (health test now knows the 3 profiles), `tools/evaluate_mode_agreement.py`, `tools/export_paper_numbers.py`

## Not in this phase
Left-sidebar rules, right-hand Overall Analysis / Comparison rails, Analyze list grouped by company, Metric Coverage inside telemetry (Phase 2); Comparison page (Phase 3); 3-year data (Phase 4).
