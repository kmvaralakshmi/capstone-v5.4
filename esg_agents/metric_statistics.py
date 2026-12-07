"""Build and archive per-company ESG metric availability reports."""
from __future__ import annotations

import json
import os
import re
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Mapping, Tuple

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]


def _read_csv(path: Path, required_columns: set[str]) -> pd.DataFrame:
    if not path.is_file():
        raise FileNotFoundError(f"required metric statistics input is missing: {path}")
    frame = pd.read_csv(path, keep_default_na=False)
    missing_columns = required_columns.difference(frame.columns)
    if missing_columns:
        raise ValueError(f"{path} is missing required columns: {', '.join(sorted(missing_columns))}")
    return frame


def _metric_registry() -> Dict[str, str]:
    path = ROOT / "config" / "anchors.json"
    anchors = json.loads(path.read_text(encoding="utf-8"))
    metrics = anchors.get("scored_metrics")
    if not isinstance(metrics, dict) or not metrics:
        raise ValueError(f"no scored metric registry found in {path}")
    return {name: spec["pillar"] for name, spec in metrics.items()}


def statistics_variant(mode: str, llm_used: bool) -> str:
    if mode not in {"offline", "dynamic"}:
        raise ValueError(f"unsupported run mode for metric statistics: {mode}")
    if mode == "offline":
        return "offline"
    return "dynamic_llm" if llm_used else "dynamic_no_llm"


def build_metric_statistics(
    run_dir: Path,
    mode: str,
    run_id: str,
    metric_registry: Mapping[str, str] | None = None,
    *,
    llm_requested: bool = False,
    llm_used: bool = False,
) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """Return one company summary row and one detail row per expected metric."""
    run_dir = Path(run_dir)
    registry = dict(metric_registry or _metric_registry())
    if mode not in {"offline", "dynamic"}:
        raise ValueError(f"unsupported run mode for metric statistics: {mode}")
    if not registry:
        raise ValueError("the scored metric registry cannot be empty")
    variant = statistics_variant(mode, llm_used)

    quality = _read_csv(
        run_dir / "data_quality_report.csv",
        {"Company_Code", "Usable_Scored_Metrics", "Quarantined_Metrics", "Quality_Gate_Status"},
    )
    scores = _read_csv(
        run_dir / "esg_metric_scores.csv",
        {"Company_Code", "Metric_Name", "Status"},
    )
    master = _read_csv(
        run_dir / "esg_master_scores.csv",
        {"Company_Code", "Company_Name", "Quality_Gate_Status"},
    )

    for frame, name in ((quality, "data-quality"), (master, "master-score")):
        if frame["Company_Code"].duplicated().any():
            raise ValueError(f"{name} input contains duplicate company codes")
    if scores.duplicated(["Company_Code", "Metric_Name"]).any():
        raise ValueError("metric-score input contains duplicate company/metric rows")

    master_by_code = master.set_index("Company_Code").to_dict("index")
    quality_by_code = quality.set_index("Company_Code").to_dict("index")
    if set(master_by_code) != set(quality_by_code):
        raise ValueError("company codes differ between master-score and data-quality inputs")
    unknown_companies = sorted(set(scores["Company_Code"]) - set(master_by_code))
    if unknown_companies:
        raise ValueError(f"metric-score input contains unknown companies: {', '.join(unknown_companies)}")

    unknown_scored = sorted(set(scores["Metric_Name"]) - set(registry))
    if unknown_scored:
        raise ValueError(f"metric-score input contains unregistered metrics: {', '.join(unknown_scored)}")

    score_status = {
        (row["Company_Code"], row["Metric_Name"]): row["Status"]
        for row in scores.to_dict("records")
    }
    summary_rows = []
    detail_rows = []

    for code, master_row in master_by_code.items():
        quality_row = quality_by_code[code]
        quarantined = {
            metric.strip()
            for metric in quality_row["Quarantined_Metrics"].split("|")
            if metric.strip() in registry
        }
        found = {metric for company, metric in score_status if company == code}
        try:
            reported_usable = int(quality_row["Usable_Scored_Metrics"])
        except ValueError as exc:
            raise ValueError(f"{code} has an invalid usable metric count") from exc
        if reported_usable != len(found):
            raise ValueError(
                f"{code} usable metric count differs between data-quality and metric-score inputs"
            )
        overlap = found.intersection(quarantined)
        if overlap:
            raise ValueError(
                f"{code} metrics are both scored and quarantined: {', '.join(sorted(overlap))}"
            )

        missing = set(registry) - found - quarantined
        for metric, pillar in registry.items():
            if metric in found:
                availability = "FOUND_USABLE"
                audit_status = score_status[(code, metric)]
            elif metric in quarantined:
                availability = "QUARANTINED"
                audit_status = ""
            else:
                availability = "MISSING"
                audit_status = ""
            detail_rows.append({
                "Run_ID": run_id,
                "Mode": mode,
                "Run_Variant": variant,
                "LLM_Requested": llm_requested,
                "LLM_Used": llm_used,
                "Company_Code": code,
                "Company_Name": master_row["Company_Name"],
                "Pillar": pillar,
                "Metric_Name": metric,
                "Availability_Status": availability,
                "Audit_Status": audit_status,
            })

        quality_gate = quality_row["Quality_Gate_Status"]
        if master_row["Quality_Gate_Status"] != quality_gate:
            raise ValueError(f"{code} quality-gate status differs between input reports")
        summary_rows.append({
            "Run_ID": run_id,
            "Mode": mode,
            "Run_Variant": variant,
            "LLM_Requested": llm_requested,
            "LLM_Used": llm_used,
            "Company_Code": code,
            "Company_Name": master_row["Company_Name"],
            "Expected_ESG_Metrics": len(registry),
            "Found_Usable_Metrics": len(found),
            "Not_Found_Metrics": len(missing),
            "Quarantined_Metrics": len(quarantined),
            "Quality_Gate_Status": quality_gate,
        })

    return pd.DataFrame(summary_rows), pd.DataFrame(detail_rows)


def write_metric_statistics(
    run_dir: Path,
    mode: str,
    run_id: str,
    statistics_root: Path | None = None,
    metric_registry: Mapping[str, str] | None = None,
    *,
    llm_requested: bool = False,
    llm_used: bool = False,
) -> Path:
    """Atomically archive a run under its mode/LLM variant without replacing prior runs."""
    registry = dict(metric_registry or _metric_registry())
    variant = statistics_variant(mode, llm_used)
    summary, details = build_metric_statistics(
        run_dir, mode, run_id, registry,
        llm_requested=llm_requested, llm_used=llm_used,
    )
    root = Path(statistics_root) if statistics_root is not None else ROOT / "processed-data" / "statistics"
    variant_root = root / variant
    variant_root.mkdir(parents=True, exist_ok=True)

    folder_name = re.sub(r"[^A-Za-z0-9._-]+", "_", run_id).strip("._-")
    if not folder_name:
        raise ValueError("run_id cannot be converted to a safe statistics folder name")
    temporary = Path(tempfile.mkdtemp(prefix=f".{folder_name}.", dir=variant_root))
    try:
        summary.to_csv(temporary / "company_metric_summary.csv", index=False)
        details.to_csv(temporary / "company_metric_details.csv", index=False)
        (temporary / "run_metadata.json").write_text(json.dumps({
            "run_id": run_id,
            "mode": mode,
            "run_variant": variant,
            "llm_requested": llm_requested,
            "llm_used": llm_used,
            "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "companies": len(summary),
            "expected_metrics_per_company": len(registry),
            "found_definition": "A metric has a usable scored value; quarantined values are counted separately.",
            "missing_definition": "A metric has no usable scored value and is not classified as quarantined.",
        }, indent=2), encoding="utf-8")
        target = variant_root / folder_name
        while True:
            try:
                os.rename(temporary, target)
                break
            except FileExistsError:
                target = variant_root / f"{folder_name}_{uuid.uuid4().hex[:8]}"
    finally:
        if temporary.exists():
            for child in temporary.iterdir():
                child.unlink()
            temporary.rmdir()
    return target
