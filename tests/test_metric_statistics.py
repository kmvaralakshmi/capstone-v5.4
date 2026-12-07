import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd

import _env  # noqa: F401
from esg_agents.metric_statistics import build_metric_statistics, write_metric_statistics


class MetricStatisticsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="metric_statistics_")
        self.root = Path(self.temp.name)
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()
        self.registry = {
            "Energy": "Environmental",
            "Emissions": "Environmental",
            "Training": "Social",
            "Board Policy": "Governance",
        }
        pd.DataFrame([
            {
                "Company_Code": "AAA",
                "Usable_Scored_Metrics": 2,
                "Missing_Scored_Metrics": "Emissions | Board Policy",
                "Quarantined_Metrics": "Emissions",
                "Quality_Gate_Status": "Pass",
            },
            {
                "Company_Code": "BBB",
                "Usable_Scored_Metrics": 4,
                "Missing_Scored_Metrics": "",
                "Quarantined_Metrics": "",
                "Quality_Gate_Status": "Pass",
            },
        ]).to_csv(self.run_dir / "data_quality_report.csv", index=False)
        pd.DataFrame([
            {"Company_Code": "AAA", "Metric_Name": "Energy", "Status": "VALID"},
            {"Company_Code": "AAA", "Metric_Name": "Training", "Status": "REPAIRED"},
            {"Company_Code": "BBB", "Metric_Name": "Energy", "Status": "VALID"},
            {"Company_Code": "BBB", "Metric_Name": "Emissions", "Status": "VALID"},
            {"Company_Code": "BBB", "Metric_Name": "Training", "Status": "VALID"},
            {"Company_Code": "BBB", "Metric_Name": "Board Policy", "Status": "VALID"},
        ]).to_csv(self.run_dir / "esg_metric_scores.csv", index=False)
        pd.DataFrame([
            {"Company_Code": "AAA", "Company_Name": "Company A", "Quality_Gate_Status": "Pass"},
            {"Company_Code": "BBB", "Company_Name": "Company B", "Quality_Gate_Status": "Pass"},
        ]).to_csv(self.run_dir / "esg_master_scores.csv", index=False)

    def tearDown(self):
        self.temp.cleanup()

    def test_summary_separates_missing_from_quarantined_and_details_every_metric(self):
        summary, details = build_metric_statistics(
            self.run_dir, "offline", "test-run", self.registry
        )
        company_a = summary.set_index("Company_Code").loc["AAA"]
        self.assertEqual(company_a["Expected_ESG_Metrics"], 4)
        self.assertEqual(company_a["Found_Usable_Metrics"], 2)
        self.assertEqual(company_a["Not_Found_Metrics"], 1)
        self.assertEqual(company_a["Quarantined_Metrics"], 1)
        self.assertEqual(
            company_a["Found_Usable_Metrics"]
            + company_a["Not_Found_Metrics"]
            + company_a["Quarantined_Metrics"],
            company_a["Expected_ESG_Metrics"],
        )

        a_details = details[details["Company_Code"] == "AAA"].set_index("Metric_Name")
        self.assertEqual(len(a_details), 4)
        self.assertEqual(a_details.loc["Energy", "Availability_Status"], "FOUND_USABLE")
        self.assertEqual(a_details.loc["Training", "Audit_Status"], "REPAIRED")
        self.assertEqual(a_details.loc["Emissions", "Availability_Status"], "QUARANTINED")
        self.assertEqual(a_details.loc["Board Policy", "Availability_Status"], "MISSING")

    def test_archives_dynamic_runs_under_separate_llm_variants(self):
        stats_root = self.root / "statistics"
        offline = write_metric_statistics(
            self.run_dir, "offline", "same-run", stats_root, self.registry
        )
        dynamic_no_llm = write_metric_statistics(
            self.run_dir, "dynamic", "no-llm-run", stats_root, self.registry,
            llm_requested=False, llm_used=False,
        )
        requested_not_used = write_metric_statistics(
            self.run_dir, "dynamic", "requested-not-used-run", stats_root, self.registry,
            llm_requested=True, llm_used=False,
        )
        dynamic_llm = write_metric_statistics(
            self.run_dir, "dynamic", "llm-run", stats_root, self.registry,
            llm_requested=True, llm_used=True,
        )
        self.assertEqual(offline.parent.name, "offline")
        self.assertEqual(dynamic_no_llm.parent.name, "dynamic_no_llm")
        self.assertEqual(requested_not_used.parent.name, "dynamic_no_llm")
        self.assertEqual(dynamic_llm.parent.name, "dynamic_llm")
        summary = pd.read_csv(offline / "company_metric_summary.csv")
        details = pd.read_csv(dynamic_llm / "company_metric_details.csv")
        metadata = json.loads((offline / "run_metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(len(summary), 2)
        self.assertEqual(len(details), 8)
        self.assertEqual(metadata["expected_metrics_per_company"], 4)
        self.assertEqual(metadata["run_variant"], "offline")
        self.assertTrue(pd.read_csv(dynamic_llm / "company_metric_summary.csv")["LLM_Used"].all())
        fallback_metadata = json.loads(
            (requested_not_used / "run_metadata.json").read_text(encoding="utf-8")
        )
        self.assertTrue(fallback_metadata["llm_requested"])
        self.assertFalse(fallback_metadata["llm_used"])

    def test_api_serves_latest_report_for_each_mode_and_llm_variant(self):
        import backend.app as app

        original_base = app.BASE
        app.BASE = self.root / "processed-data"
        stats_root = app.BASE / "statistics"
        try:
            old_offline = write_metric_statistics(
                self.run_dir, "offline", "old-run", stats_root, self.registry
            )
            latest_offline = write_metric_statistics(
                self.run_dir, "offline", "latest-run", stats_root, self.registry
            )
            dynamic_no_llm = write_metric_statistics(
                self.run_dir, "dynamic", "dynamic-no-llm-run", stats_root, self.registry,
                llm_requested=False, llm_used=False,
            )
            dynamic_llm = write_metric_statistics(
                self.run_dir, "dynamic", "dynamic-llm-run", stats_root, self.registry,
                llm_requested=True, llm_used=True,
            )
            for folder, generated in (
                (old_offline, "2026-01-01T00:00:00+00:00"),
                (latest_offline, "2026-02-01T00:00:00+00:00"),
                (dynamic_no_llm, "2026-01-15T00:00:00+00:00"),
                (dynamic_llm, "2026-03-01T00:00:00+00:00"),
            ):
                metadata_path = folder / "run_metadata.json"
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                metadata["generated"] = generated
                metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

            offline = app.metric_coverage("offline")
            dynamic_result = app.metric_coverage("dynamic")
            dynamic_no_llm_result = app.metric_coverage(variant="dynamic_no_llm")
            dynamic_llm_result = app.metric_coverage(variant="dynamic_llm")
            self.assertEqual(offline["run_id"], "latest-run")
            self.assertEqual(dynamic_result["run_id"], "dynamic-llm-run")
            self.assertEqual(dynamic_no_llm_result["run_id"], "dynamic-no-llm-run")
            self.assertEqual(dynamic_llm_result["run_id"], "dynamic-llm-run")
            self.assertEqual(len(offline["summary"]), 2)
            self.assertEqual(len(dynamic_result["details"]), 8)
        finally:
            app.BASE = original_base


if __name__ == "__main__":
    unittest.main()
