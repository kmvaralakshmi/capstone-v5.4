# Explainable Multi-Agent ESG Analysis for Indian Companies

This project analyzes Indian listed companies using their SEBI Business Responsibility and Sustainability Reports (BRSR).
It extracts and audits reported metrics, produces ESG scores and explanations, and presents results in a dashboard.
The scoring pipeline favors verified evidence: unavailable or unreliable values are reported as missing or quarantined,
not silently guessed.

Scores are research indicators, not official SEBI ratings. The headline score uses the configured target financial year
(currently FY 2024-25); the optional multi-year score is shown separately.

## Quick start (PowerShell)

From the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

The LLM integration is optional. Configure a supported provider in `.env` to enable LLM-assisted judgments and
narration in Dynamic-with-LLM runs.

## Run the pipeline

The three run profiles keep their results separate:

| Profile | Command | Batch output | Single-company output |
|---|---|---|---|
| Offline | `python run_agents.py --mode offline` | `processed-data/batch_offline/` | `data/runs/offline/` |
| Dynamic with LLM | `python run_agents.py --mode dynamic` | `processed-data/batch_dynamic_llm/` | `data/runs/dynamic_llm/` |
| Dynamic without LLM | `python run_agents.py --mode dynamic --no-llm` | `processed-data/batch_dynamic_no_llm/` | `data/runs/dynamic_no_llm/` |

Examples:

```powershell
python run_agents.py --company TCS --mode offline
python run_agents.py --company TCS --mode dynamic
python run_agents.py --company TCS --mode dynamic --no-llm
python run_agents.py --mode offline --companies TCS INFY
```

Offline mode uses bundled data and never calls the LLM. Dynamic mode requests live data and uses the LLM when available;
it can fall back to rules when the provider is unavailable. Use `--no-llm` to disable the LLM. `--company` runs one
company; `--companies` and `--agents` can limit a batch run. A failed batch does not replace the previous published
batch output.

## Dashboard

```powershell
python -m uvicorn backend.app:app --port 8000
```

Open <http://127.0.0.1:8000>. The profile switch selects Offline, Dynamic with LLM, or Dynamic without LLM. Dashboard
areas include company analysis, ESG performance, Year-over-Year history, market and news analysis, environmental risk,
greenwashing detection, run telemetry, evidence, validation, cohort ranking, and comparisons between profiles.
Some pages appear only when their required data or run type is available.

Run telemetry records timing, agent activity, calls, metric coverage, and charts. Profile comparisons are available for
single-company runs and batch runs once the required profiles have results.

## BRSR history and scoring

The default history window is the latest three financial years. Filings use
`data/companies/<CODE>/<FY>/`; existing target-year files in `data/downloads/xbrl` and `data/downloads/brsr` remain
supported and are copied into the year folders when needed. After validating the target-year filing, Agent 0 attempts
to fetch missing earlier-year filings. Missing years do not stop the run and are not scored as zero.

Each run can write `brsr_history.csv`, `filing_inventory.csv`, `esg_year_scores.csv`, and
`esg_multi_year_master.csv`. Per-year scores use BRSR metrics only and therefore differ from the headline score, which
may include latest-year trust and live signals. The three-year master uses recency weights of 50% / 30% / 20%,
renormalized over available years. If years score different pillars, YoY comparisons use common pillars.

Set `$env:ESG_SKIP_HISTORY_DOWNLOAD = "1"` in PowerShell to use local filing history without downloading missing
historical filings. For details on history downloads, telemetry, migrations, and dashboard features, see
[PATCH_README.md](PATCH_README.md) and [RUN_GUIDE.md](RUN_GUIDE.md).

## Project structure

| Path | Purpose |
|---|---|
| `esg_agents/` | Agents, orchestration, filing history, scoring, and data providers |
| `esg_agents/framework/` | Agent runtime, tools, and optional LLM integration |
| `esg_agents/engine/` | XBRL extraction, metric definitions, evidence, and plausibility audits |
| `backend/`, `frontend/` | FastAPI API and browser dashboard |
| `config/` | Company cohort, locations, and scoring anchors |
| `data/benchmark/` | Bundled market, news, air-quality, and validation datasets |
| `data/companies/` | Company/year BRSR filing folders |
| `data/runs/` | Single-company run results by profile |
| `processed-data/batch_<profile>/` | Latest successfully published cohort result per profile |
| `processed-data/statistics/` | Archived metric availability reports |
| `outputs/runs/`, `outputs/compare/` | Telemetry runs and profile-comparison artifacts |
| `tools/` | Filing downloads, benchmarks, exports, and maintenance utilities |
| `tests/` | Unit and integration tests |
| `docs/` | Agent, methodology, data-source, and limitation documentation |

## Tests and utilities

```powershell
python -m unittest discover -s tests
python tools/export_source_reconciliation.py
python tools/fetch_filing_history.py --company TCS --dry-run
```

Telemetry charts for existing runs can be regenerated with `python -m telemetry.visualizer --all`. To disable telemetry
for a pipeline run, set `$env:ESG_TELEMETRY = "0"` before running it.

The system scores only company-reported, audited BRSR metrics. Market, air-quality, and news signals provide context or
validation evidence rather than direct score inputs. See [CHANGELOG.md](CHANGELOG.md),
[docs/AGENTS.md](docs/AGENTS.md), and [docs/LIMITATIONS_CHECKLIST.md](docs/LIMITATIONS_CHECKLIST.md) for further details.
