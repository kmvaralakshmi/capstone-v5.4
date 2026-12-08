"""Run profiles (offline | dynamic_llm | dynamic_no_llm): separate storage, fingerprints, de-duplication, migration."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

import _env  # noqa: F401
from telemetry import runstore

ROOT = Path(__file__).resolve().parents[1]


def make_run(folder: Path, code="TCS", master=75.0, verdict="consistent", llm=False, query=None, started="2026-12-06T10:00:00"):
    folder.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([{"Company_Code": code, "Master_ESG_Score": master, "Environmental_Score": 70.0, "Risk_Level": "Low"}]
                 ).to_csv(folder / "esg_master_scores.csv", index=False)
    pd.DataFrame([{"Company_Code": code, "Metric_Name": "Renewable Energy Percentage", "Metric_Value": 12.5, "Score_0_10": 6.0}]
                 ).to_csv(folder / "esg_metric_scores.csv", index=False)
    pd.DataFrame([{"Company_Code": code, "Claim_ID": "C1", "Verdict": verdict, "Confidence": 0.8}]
                 ).to_csv(folder / "greenwashing_claims.csv", index=False)
    (folder / "run_mode.json").write_text(json.dumps({"llm_requested": llm, "query": query or code, "started": started,
                                                      "status": "completed"}), encoding="utf-8")
    return folder


class Profiles(unittest.TestCase):
    def test_profile_mapping_and_cli_arguments(self):
        self.assertEqual(runstore.profile_of("offline", True), "offline")      # offline never uses the LLM
        self.assertEqual(runstore.profile_of("dynamic", True), "dynamic_llm")
        self.assertEqual(runstore.profile_of("dynamic", False), "dynamic_no_llm")
        self.assertEqual(runstore.telemetry_pair("dynamic_no_llm"), ("dynamic", "no_llm"))
        from backend import app
        self.assertEqual(app.cli_mode_args("offline"), ["--mode", "offline"])
        self.assertEqual(app.cli_mode_args("dynamic_llm"), ["--mode", "dynamic"])
        self.assertEqual(app.cli_mode_args("dynamic_no_llm"), ["--mode", "dynamic", "--no-llm"])
        self.assertEqual(app.request_profile("dynamic", True), "dynamic_llm")        # legacy request shape
        self.assertEqual(app.request_profile("dynamic", False), "dynamic_no_llm")
        self.assertEqual(app.request_profile("dynamic_no_llm"), "dynamic_no_llm")

    def test_offline_mode_rejects_the_llm_flag(self):
        p = subprocess.run([sys.executable, "run_agents.py", "--mode", "offline", "--llm"], cwd=ROOT,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 2)
        self.assertIn("never uses the LLM", p.stderr)

    def test_each_profile_has_its_own_folders(self):
        names = {runstore.runs_root(p).name for p in runstore.PROFILES} | {runstore.batch_root(p).name for p in runstore.PROFILES}
        self.assertEqual(len(names), 6)
        self.assertEqual(runstore.batch_root("dynamic_llm").name, "batch_dynamic_llm")


class Fingerprint(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="prof_"))

    def test_same_results_same_fingerprint_regardless_of_timestamps(self):
        a = make_run(self.tmp / "a", started="2026-12-06T10:00:00")
        b = make_run(self.tmp / "b", started="2026-12-07T23:59:00")
        self.assertEqual(runstore.fingerprint(a), runstore.fingerprint(b))

    def test_any_changed_score_metric_or_verdict_changes_it(self):
        base = runstore.fingerprint(make_run(self.tmp / "a"))
        self.assertNotEqual(base, runstore.fingerprint(make_run(self.tmp / "b", master=75.5)))
        self.assertNotEqual(base, runstore.fingerprint(make_run(self.tmp / "c", verdict="potential_inconsistency")))
        m = make_run(self.tmp / "d")
        pd.DataFrame([{"Company_Code": "TCS", "Metric_Name": "Renewable Energy Percentage", "Metric_Value": 13.0, "Score_0_10": 6.0}]
                     ).to_csv(m / "esg_metric_scores.csv", index=False)
        self.assertNotEqual(base, runstore.fingerprint(m))

    def test_different_per_year_scores_make_runs_differ(self):
        def with_years(folder, s2223):
            pd.DataFrame([{"Company_Code": "TCS", "Financial_Year": "2022-23", "Status": "available", "BRSR_Score": s2223,
                           "Environmental_Score": 50.0, "Social_Score": 70.0, "Governance_Score": 90.0, "Usable_Metrics": 34}]
                         ).to_csv(folder / "esg_year_scores.csv", index=False)
            return runstore.fingerprint(folder)
        a = with_years(make_run(self.tmp / "a"), 72.98)
        b = with_years(make_run(self.tmp / "b"), 72.98)
        c = with_years(make_run(self.tmp / "c"), 74.10)             # same headline, different 2022-23 result
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_run_without_scores_has_no_fingerprint(self):
        (self.tmp / "x").mkdir()
        self.assertIsNone(runstore.fingerprint(self.tmp / "x"))


class Dedupe(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="prof_"))

    def test_identical_older_run_is_deleted_and_different_one_is_kept(self):
        old_same = make_run(self.tmp / "TCS_1")
        old_diff = make_run(self.tmp / "TCS_2", master=60.0)
        other_company = make_run(self.tmp / "INFY_1", code="INFY")
        new = make_run(self.tmp / "TCS_3")
        removed = runstore.dedupe_single(new, runstore.fingerprint(new))
        self.assertEqual([r["run"] for r in removed], ["TCS_1"])
        self.assertFalse(old_same.exists())
        self.assertTrue(old_diff.exists() and other_company.exists() and new.exists())

    def test_telemetry_dedupe_keeps_timings_as_repeat_runs(self):
        root = self.tmp / "outputs"
        d = root / "runs" / "dynamic" / "llm" / "TCS_20261206_100000"
        d.mkdir(parents=True)
        (d / "run_metrics.json").write_text(json.dumps({
            "kind": "pipeline", "run_id": d.name, "company_key": "TCS", "scope": "single", "fingerprint": "abc",
            "timestamp": "2026-12-06T10:00:00", "timing": {"run_seconds": 370.0}, "resources": {"peak_rss_mb": 500},
            "agents": {"agent5": {"seconds": 178.0}}, "calls": {"llm": {"calls": 28}}}), encoding="utf-8")
        reps = runstore.dedupe_telemetry(root, "dynamic_llm", "TCS", "single", "abc", "TCS_NEW")
        self.assertEqual(len(reps), 1)
        self.assertEqual((reps[0]["run_seconds"], reps[0]["llm_calls"]), (370.0, 28))
        self.assertFalse(d.exists())
        # different fingerprint, scope or profile is never touched
        d2 = root / "runs" / "dynamic" / "no_llm" / "TCS_X"
        d2.mkdir(parents=True)
        (d2 / "run_metrics.json").write_text(json.dumps({"kind": "pipeline", "run_id": "TCS_X", "company_key": "TCS",
                                                         "scope": "single", "fingerprint": "abc"}), encoding="utf-8")
        self.assertEqual(runstore.dedupe_telemetry(root, "dynamic_llm", "TCS", "single", "abc", "NEW"), [])
        self.assertTrue(d2.exists())


class Migration(unittest.TestCase):
    def test_legacy_folders_are_sorted_into_profiles_and_nothing_is_deleted(self):
        repo = Path(tempfile.mkdtemp(prefix="mig_"))
        make_run(repo / "data" / "runs" / "dynamic" / "TCS_a", llm=True)
        make_run(repo / "data" / "runs" / "dynamic" / "TCS_b", llm=False, master=70.0)
        make_run(repo / "data" / "runs" / "offline" / "TCS_c", llm=True, master=71.0)       # offline-with-LLM no longer exists
        make_run(repo / "data" / "runs" / "offline" / "TCS_d", llm=False, master=72.0)
        make_run(repo / "processed-data" / "batch_dynamic", llm=True)
        make_run(repo / "processed-data" / "batch_offline", llm=True)
        dry = runstore.migrate_legacy(repo, dry_run=True)
        self.assertEqual(len(dry["moved"]), 5)
        self.assertTrue((repo / "data" / "runs" / "dynamic" / "TCS_a").exists())        # dry run changes nothing
        done = runstore.migrate_legacy(repo)
        self.assertEqual(len(done["moved"]), 5)
        self.assertTrue((repo / "data" / "runs" / "dynamic_llm" / "TCS_a").is_dir())
        self.assertTrue((repo / "data" / "runs" / "dynamic_no_llm" / "TCS_b").is_dir())
        self.assertTrue((repo / "data" / "runs" / "offline" / "TCS_d").is_dir())        # deterministic offline run stays
        self.assertFalse((repo / "data" / "runs" / "offline" / "TCS_c").exists())
        self.assertTrue((repo / "processed-data" / "batch_dynamic_llm" / "esg_master_scores.csv").is_file())
        self.assertFalse((repo / "processed-data" / "batch_offline").exists())          # offline batch must be re-run
        quarantined = list((repo / "data" / "_quarantine").rglob("esg_master_scores.csv"))
        self.assertEqual(len(quarantined), 2)                                            # moved, not deleted
        self.assertEqual(runstore.migrate_legacy(repo)["moved"], [])                      # idempotent


if __name__ == "__main__":
    unittest.main()
