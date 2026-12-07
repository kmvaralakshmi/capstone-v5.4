"""Tests for the run-telemetry layer: collector, LLM instrumentation, charts, ablation pairing, test recorder."""
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import pandas as pd

import _env  # noqa: F401
import os
os.environ.setdefault("ESG_TELEMETRY_DPI", "60")        # unit tests only: speed; real runs always use 300 DPI
from telemetry import run_tracker, visualizer
from telemetry.common import list_runs, load_run

ROOT = Path(__file__).resolve().parents[1]


class FakeBrain:
    """Minimal stand-in for LLMBrain: counts only when `available`."""

    def __init__(self, available=True):
        self.available = available

    def decide(self, *a, **k):
        time.sleep(0.01)
        return object() if self.available else None

    def write(self, *a, **k):
        time.sleep(0.01)
        return "text" if self.available else None

    def judge(self, *a, **k):
        return {"verdict": "consistent"} if self.write() else None

    def healthcheck(self, *a, **k):
        return True, "ok"


class FakeTracker:
    spans = []

    def summary(self):
        return {"total_seconds": 1.0, "stage_wall_total_seconds": 0.9, "overhead_seconds": 0.1, "stages": {}, "bottleneck": None}


class FakeSupervisor:
    def __init__(self, available=True):
        self.brain, self.tracker = FakeBrain(available), FakeTracker()

    def _run_one(self, key):
        time.sleep(0.02)
        return {"agent_id": key, "status": "completed", "seconds": 0.02, "summary": "ok"}


def write_run_outputs(out: Path, master=72.34, base=75.55, trust=6.62, w=0.15, delta=0.0):
    """A tiny but realistic result folder (one company, dynamic-style live blend)."""
    out.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([{
        "Company_Code": "TCS", "Company_Name": "TCS", "Master_ESG_Score": master + delta, "Base_ESG_Score": base,
        "Environmental_Score": 74.1, "Social_Score": 63.4, "Governance_Score": 88.7, "Trust_Score_10": trust,
        "Live_Weight_Used": w, "Live_Signals_Used": "news, air_quality, market" if w else "", "Live_Adjustment": master - base,
        "Context_News_Score_10": 5.87, "Context_Env_AQI_Score_10": 3.660308816748827, "Context_Market_Score_10": 6.91,
        "Evidence_Confidence": 0.922, "Quality_Gate_Status": "Pass", "Risk_Level": "Low", "Score_Basis": "test"}]
    ).to_csv(out / "esg_master_scores.csv", index=False)
    from telemetry.common import ROOT as _R
    reg = json.loads((_R / "config" / "anchors.json").read_text(encoding="utf-8"))["scored_metrics"]
    names = list(reg)[:4]
    pd.DataFrame([{"Company_Code": "TCS", "Metric_Name": n, "Score_0_10": 6.0, "Confidence": 0.9, "Status": "Usable"}
                  for n in names[:3]]).to_csv(out / "esg_metric_scores.csv", index=False)
    pd.DataFrame([{"Company_Code": "TCS", "Usable_Scored_Metrics": 3, "Quarantined_Metrics": names[3],
                   "Quality_Gate_Status": "Pass"}]).to_csv(out / "data_quality_report.csv", index=False)
    pd.DataFrame([{"Company_Code": "TCS", "Inconsistency_Risk_Score": 3.4, "Trust_Score": trust, "Risk_Level": "Moderate",
                   "Claims_Investigated": 3}]).to_csv(out / "greenwashing_detection.csv", index=False)
    pd.DataFrame([{"Company_Code": "TCS", "Claim_ID": f"C{i}", "Verdict": v, "Confidence": 0.8, "Judgement_Source": "rule"}
                  for i, v in enumerate(["consistent", "potential_inconsistency", "consistent"])]
                 ).to_csv(out / "greenwashing_claims.csv", index=False)


def record(root: Path, out: Path, llm: bool, effective: bool = None, company="TCS", mode="dynamic", **kw):
    effective = llm if effective is None else effective
    write_run_outputs(out, **kw)
    tele = run_tracker.TelemetryRun(mode, llm, company=company, root=root)
    tele.quiet = True
    sup = FakeSupervisor(available=effective)
    tele.attach(sup)
    sup._run_one("agent1")
    sup._run_one("agent6")
    sup.brain.write()
    sup.brain.judge()
    report = {"run_id": "x", "llm_mode": effective, "llm": "fake", "companies": [company],
              "agents": [{"agent_id": "agent1", "status": "completed", "seconds": 0.02, "summary": "ok"},
                         {"agent_id": "agent6", "status": "completed", "seconds": 0.02, "summary": "ok"}],
              "timing": sup.tracker.summary()}
    tele.finish(report, out_dir=out, ok=True)
    return tele


class TelemetryCollector(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tele_"))
        self.addCleanup(run_tracker._unpatch_requests)

    def test_layout_schema_and_charts(self):
        tele = record(self.tmp, self.tmp / "out", llm=False)
        d = self.tmp / "runs" / "dynamic" / "no_llm" / tele.run_id
        m = json.loads((d / "run_metrics.json").read_text(encoding="utf-8"))
        for key in ("run_mode", "llm_enabled", "company", "timestamp", "status", "timing", "agents", "resources", "calls", "results"):
            self.assertIn(key, m)
        self.assertEqual((m["run_mode"], m["llm_enabled"], m["status"]), ("dynamic", False, "completed"))
        self.assertIn("agent1", m["agents"])
        self.assertGreater(m["agents"]["agent1"]["seconds"], 0)
        for stem in ("01_test_coverage", "02_execution_latency", "03_agent_contributions", "04_model_explainability",
                     "05_system_overview_dashboard"):
            png, svg = d / "charts" / f"{stem}.png", d / "charts" / f"{stem}.svg"
            self.assertTrue(png.read_bytes().startswith(b"\x89PNG"), stem)
            self.assertIn(b"<svg", svg.read_bytes()[:600], stem)
        self.assertEqual(load_run(self.tmp, "dynamic", "no_llm", tele.run_id)["run_id"], tele.run_id)
        self.assertEqual(len(list_runs(self.tmp, "dynamic", "no_llm")), 1)

    def test_contributions_add_up_to_the_master_score(self):
        out = self.tmp / "o"
        write_run_outputs(out)
        c = run_tracker.collect_results(out)["contributions"]
        self.assertAlmostEqual(sum(i["points"] for i in c["items"]), 72.34, delta=0.05)   # inputs here are rounded
        self.assertAlmostEqual(c["residual_mean"], 0.0, delta=0.05)
        self.assertEqual({i["agent"] for i in c["items"] if i["points"] > 0}, {"agent1", "agent5", "agent3", "agent2", "agent4"})

    def test_metric_coverage_counts_found_quarantined_and_missing(self):
        out = self.tmp / "o"
        write_run_outputs(out)
        mc = run_tracker.collect_results(out)["metric_coverage"]
        self.assertEqual((mc["found_usable"], mc["quarantined"]), (3.0, 1.0))
        self.assertEqual(mc["found_usable"] + mc["quarantined"] + mc["not_found"], mc["expected"])
        self.assertAlmostEqual(mc["coverage"], 3 / mc["expected"], places=3)
        self.assertEqual(len(mc["metrics"]["quarantined"]), 1)
        tele = record(self.tmp, self.tmp / "p", llm=False)
        self.assertTrue((self.tmp / "runs" / "dynamic" / "no_llm" / tele.run_id / "charts" / "07_metric_coverage.png").is_file())

    def test_offline_contributions_have_no_live_signals(self):
        out = self.tmp / "o"
        write_run_outputs(out, master=75.55, w=0.0)
        c = run_tracker.collect_results(out)["contributions"]
        self.assertEqual({i["agent"] for i in c["items"] if i["points"] > 0}, {"agent1", "agent5"})

    def test_llm_calls_are_counted_only_when_a_model_is_really_reachable(self):
        on = record(self.tmp, self.tmp / "a", llm=True)
        m = load_run(self.tmp, "dynamic", "llm", on.run_id)
        self.assertGreaterEqual(m["calls"]["llm"]["calls"], 2)
        self.assertTrue(m["llm_effective"])
        self.assertEqual(m["calls"]["llm"]["judge_requests"], 1)
        off = record(self.tmp, self.tmp / "b", llm=True, effective=False, company="INFY")
        m2 = load_run(self.tmp, "dynamic", "llm", off.run_id)
        self.assertEqual(m2["calls"]["llm"]["calls"], 0)
        self.assertFalse(m2["llm_effective"])
        self.assertEqual(m2["ablation"]["status"], "waiting")      # a run that made 0 LLM calls is not a With-LLM run

    def test_ablation_chart_needs_both_variants_and_is_mirrored(self):
        a = record(self.tmp, self.tmp / "a", llm=False)
        self.assertEqual(load_run(self.tmp, "dynamic", "no_llm", a.run_id)["ablation"]["status"], "waiting")
        b = record(self.tmp, self.tmp / "b", llm=True, delta=0.8)
        mb = load_run(self.tmp, "dynamic", "llm", b.run_id)
        self.assertEqual(mb["ablation"]["status"], "ok")
        self.assertAlmostEqual(mb["ablation"]["scores"]["master"], 0.8, places=3)
        name = "06_llm_ablation_delta.png"
        cmp_dir = self.tmp / "compare" / "single" / "TCS" / "dynamic_llm_vs_dynamic_no_llm"
        self.assertTrue((cmp_dir / "comparison_delta.png").is_file() and (cmp_dir / "comparison_metrics.json").is_file())
        self.assertTrue((self.tmp / "runs" / "dynamic" / "llm" / b.run_id / "charts" / name).is_file())
        self.assertTrue((self.tmp / "runs" / "dynamic" / "no_llm" / a.run_id / "charts" / name).is_file())
        self.assertEqual(load_run(self.tmp, "dynamic", "no_llm", a.run_id)["ablation"]["status"], "ok")

    def test_three_run_types_give_every_pair_and_an_all_three_overview(self):
        record(self.tmp, self.tmp / "o", llm=False, mode="offline")
        record(self.tmp, self.tmp / "n", llm=False)
        last = record(self.tmp, self.tmp / "l", llm=True, delta=0.5)
        m = load_run(self.tmp, "dynamic", "llm", last.run_id)
        self.assertEqual({k: v["status"] for k, v in m["comparisons"].items()},
                         {"dynamic_llm_vs_dynamic_no_llm": "ok", "offline_vs_dynamic_no_llm": "ok", "offline_vs_dynamic_llm": "ok",
                          "all_three": "ok"})
        base = self.tmp / "compare" / "single" / "TCS"
        for pair in ("offline_vs_dynamic_no_llm", "offline_vs_dynamic_llm"):
            self.assertTrue((base / pair / "comparison_delta.png").is_file(), pair)
        self.assertTrue((base / "all_three" / "comparison_all_three.png").is_file())
        info = json.loads((base / "dynamic_llm_vs_dynamic_no_llm" / "comparison_metrics.json").read_text(encoding="utf-8"))
        self.assertEqual(info["labels"], {"a": "Dynamic with LLM", "b": "Dynamic without LLM"})

    def test_batch_and_single_comparisons_never_mix(self):
        record(self.tmp, self.tmp / "a", llm=False, company="ALL")
        b = record(self.tmp, self.tmp / "b", llm=True, company="TCS")
        self.assertEqual(load_run(self.tmp, "dynamic", "llm", b.run_id)["ablation"]["status"], "waiting")
        self.assertTrue((self.tmp / "compare" / "single" / "TCS").is_dir() and (self.tmp / "compare" / "batch" / "ALL").is_dir())

    def test_extras_regression_repeat_stats_and_data_sources(self):
        a = record(self.tmp, self.tmp / "a", llm=False)
        time.sleep(1.1)
        b = record(self.tmp, self.tmp / "b", llm=False, delta=2.5)                      # different score -> not a duplicate
        m = load_run(self.tmp, "dynamic", "no_llm", b.run_id)
        self.assertEqual(m["regression"]["previous_run"], a.run_id)
        self.assertAlmostEqual(m["regression"]["master_delta"], 2.5, places=2)
        self.assertEqual(m["regression"]["status"], "attention")
        self.assertIn("data_sources", m)
        self.assertEqual(m["scope"], "single")
        from telemetry import runstore
        stats = runstore.repeat_stats({"timing": {"run_seconds": 2.0}, "repeat_runs": [{"run_seconds": 4.0}, {"run_seconds": 3.0}]})
        self.assertEqual((stats["runs"], stats["mean_seconds"]), (3, 3.0))
        self.assertIsNone(runstore.repeat_stats({"timing": {"run_seconds": 2.0}, "repeat_runs": []}))

    def test_different_companies_are_never_paired(self):
        record(self.tmp, self.tmp / "a", llm=False, company="TCS")
        other = record(self.tmp, self.tmp / "b", llm=True, company="INFY")
        self.assertEqual(load_run(self.tmp, "dynamic", "llm", other.run_id)["ablation"]["status"], "waiting")

    def test_disabled_by_environment(self):
        import os
        old = os.environ.get("ESG_TELEMETRY")
        os.environ["ESG_TELEMETRY"] = "0"
        try:
            self.assertIsNone(run_tracker.start_pipeline_run("offline", False, "TCS", root=self.tmp))
        finally:
            os.environ.pop("ESG_TELEMETRY") if old is None else os.environ.update(ESG_TELEMETRY=old)

    def test_missing_results_do_not_break_the_charts(self):
        """A run whose Agent 6 never completed has no score files: charts still render (as 'no data' panels)."""
        empty = self.tmp / "empty"
        empty.mkdir()
        tele = run_tracker.TelemetryRun("offline", False, company="ZZZ", root=self.tmp)
        tele.quiet = True
        tele.finish({"agents": []}, out_dir=empty, ok=False)
        d = self.tmp / "runs" / "offline" / "no_llm" / tele.run_id
        self.assertEqual(json.loads((d / "run_metrics.json").read_text(encoding="utf-8"))["status"], "failed")
        self.assertTrue((d / "charts" / "03_agent_contributions.png").is_file())


class TestRecorder(unittest.TestCase):
    def test_outcomes_edge_cases_and_modules(self):
        class Sample(unittest.TestCase):
            def test_ok(self):
                pass

            def test_empty_input_is_handled(self):
                self.assertEqual(1, 1)

            def test_fails(self):
                self.assertEqual(1, 2)

            def test_errors(self):
                raise ValueError("boom")

            @unittest.skip("not now")
            def test_skipped(self):
                pass

        result = unittest.TestResult()
        rec = run_tracker.TestRunRecorder()
        rec.attach(result)
        unittest.defaultTestLoader.loadTestsFromTestCase(Sample).run(result)
        s = rec.summarize()
        self.assertEqual((s["total"], s["passed"], s["failed"], s["errors"], s["skipped"]), (5, 2, 1, 1, 1))
        self.assertEqual((s["edge_case_tests"], s["edge_case_passed"]), (1, 1))
        self.assertEqual(len(s["failures"]), 2)
        self.assertIn("test_telemetry", s["modules"])

    def test_write_test_run_creates_chart_01_and_latest_pointer(self):
        tmp = Path(tempfile.mkdtemp(prefix="tele_"))
        summary = {"total": 3, "passed": 2, "failed": 1, "errors": 0, "skipped": 0, "edge_case_tests": 1, "edge_case_passed": 1,
                   "pass_rate": 0.6667, "sum_test_seconds": 0.3, "slowest": [], "failures": [],
                   "modules": {"test_a": {"total": 2, "passed": 2, "failed": 0, "errors": 0, "skipped": 0, "seconds": 0.1,
                                          "edge_case_tests": 1, "edge_case_passed": 1, "pass_rate": 1.0, "edge_case_share": 0.5},
                               "test_b": {"total": 1, "passed": 0, "failed": 1, "errors": 0, "skipped": 0, "seconds": 0.2,
                                          "edge_case_tests": 0, "edge_case_passed": 0, "pass_rate": 0.0, "edge_case_share": 0.0}}}
        d = run_tracker.write_test_run(summary, "2026-01-01T00:00:00+00:00", 0.5, {"peak_rss_mb": 100.0}, 3, root=tmp,
                                       run_mode="offline", llm_enabled=False, quiet=True)
        self.assertEqual(d.parent.parent.name + "/" + d.parent.name, "offline/no_llm")
        self.assertTrue((d / "charts" / "01_test_coverage.png").is_file())
        self.assertFalse((d / "charts" / "02_execution_latency.png").exists())
        self.assertEqual(json.loads((tmp / "latest_tests.json").read_text(encoding="utf-8"))["total"], 3)


class CommandLine(unittest.TestCase):
    def test_llm_and_no_llm_are_mutually_exclusive_and_documented(self):
        p = subprocess.run([sys.executable, "run_agents.py", "--llm", "--no-llm"], cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 2)
        self.assertIn("cannot be combined", p.stderr)
        h = subprocess.run([sys.executable, "run_agents.py", "--help"], cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertIn("--llm", h.stdout)


if __name__ == "__main__":
    unittest.main()
