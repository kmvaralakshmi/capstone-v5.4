"""Per-year scoring, the 3-year recency-weighted master, and the 3-year Agent 0 extension."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

import _env  # noqa: F401
from esg_agents import filings, multi_year
from esg_agents.agent0_filing_discovery import FilingDiscoveryAgent
from esg_agents.agent6_master_scoring import compute_score
from esg_agents.engine.anchors import load_anchors

ANCH = load_anchors()


def hist_for(code="TCS", years=("2024-25", "2023-24", "2022-23"), pillar_cut=None, level=0.5):
    """Metric history with every scored metric at the same relative level (so each year's score is predictable)."""
    rows = []
    for fy in years:
        for name, spec in ANCH["scored_metrics"].items():
            if pillar_cut and fy == pillar_cut[0] and spec["pillar"] == pillar_cut[1]:
                continue
            a0, a10 = float(spec["anchor_0"]), float(spec["anchor_10"])
            rows.append({"Company_Code": code, "Financial_Year": fy, "Metric_Name": name, "Unit": "", "Source": "XBRL_FY",
                         "Metric_Value": a0 + level * (a10 - a0), "Note": ""})
    return pd.DataFrame(rows)


def scores_frame(vals):
    """vals: {fy: score or None} -> year_scores-shaped frame for weighted_master."""
    rows = []
    for i, (fy, v) in enumerate(vals.items()):
        rows.append({"Company_Code": "X", "Financial_Year": fy, "Year_Index": i, "Status": "available" if v is not None else "not available",
                     "BRSR_Score": v, "Pillars_Scored": "E,S,G" if v is not None else "", "Environmental_Score": v, "Social_Score": v,
                     "Governance_Score": v, "Headline_Master": 70.0 if i == 0 else None})
    return pd.DataFrame(rows)


class WeightedMaster(unittest.TestCase):
    def test_three_years_use_50_30_20(self):
        m = multi_year.weighted_master(scores_frame({"2024-25": 80.0, "2023-24": 70.0, "2022-23": 60.0})).iloc[0]
        self.assertAlmostEqual(m["Master_3Y_Weighted"], 0.5 * 80 + 0.3 * 70 + 0.2 * 60, places=2)
        self.assertEqual(m["Missing_Years"], "")

    def test_a_missing_oldest_year_renormalises_and_is_never_zero(self):
        m = multi_year.weighted_master(scores_frame({"2024-25": 80.0, "2023-24": 70.0, "2022-23": None})).iloc[0]
        self.assertAlmostEqual(m["Master_3Y_Weighted"], (0.5 * 80 + 0.3 * 70) / 0.8, places=2)       # 76.25, not 59
        self.assertIn("2022-23 (not available)", m["Missing_Years"])
        self.assertEqual(m["Years_Used"], "2024-25, 2023-24")

    def test_a_missing_middle_year_uses_the_remaining_weights(self):
        m = multi_year.weighted_master(scores_frame({"2024-25": 80.0, "2023-24": None, "2022-23": 60.0})).iloc[0]
        self.assertAlmostEqual(m["Master_3Y_Weighted"], (0.5 * 80 + 0.2 * 60) / 0.7, places=2)
        self.assertEqual(m["Compared_With"], "2022-23")

    def test_only_the_latest_year_gives_that_score_and_no_yoy(self):
        m = multi_year.weighted_master(scores_frame({"2024-25": 80.0, "2023-24": None, "2022-23": None})).iloc[0]
        self.assertAlmostEqual(m["Master_3Y_Weighted"], 80.0)
        self.assertTrue(pd.isna(m["YoY_Change"]))

    def test_yoy_is_latest_minus_previous_available_year(self):
        m = multi_year.weighted_master(scores_frame({"2024-25": 80.0, "2023-24": 74.5, "2022-23": 60.0})).iloc[0]
        self.assertAlmostEqual(m["YoY_Change"], 5.5)
        self.assertEqual(m["YoY_Basis"], "same pillars")


class YearScores(unittest.TestCase):
    def test_every_year_uses_the_pipelines_own_scoring_function(self):
        h = hist_for()
        ys = multi_year.year_scores(h, ["TCS"], ANCH, "2024-25")
        values = {r.Metric_Name: {"value": r.Metric_Value, "confidence": 1.0} for r in h[h["Financial_Year"] == "2024-25"].itertuples()}
        self.assertAlmostEqual(ys.iloc[0]["BRSR_Score"], round(compute_score(values, None, ANCH)["master"], 2), places=2)
        self.assertTrue(all(ys["Status"] == "available"))
        self.assertEqual(ys.iloc[0]["Headline_Master"] if "Headline_Master" in ys else None, None)   # none supplied

    def test_a_year_with_no_filing_is_not_available_and_not_zero(self):
        h = hist_for(years=("2024-25", "2023-24"))
        ys = multi_year.year_scores(h, ["TCS"], ANCH, "2024-25").set_index("Financial_Year")
        self.assertEqual(ys.loc["2022-23", "Status"], "not available")
        self.assertTrue(pd.isna(ys.loc["2022-23", "BRSR_Score"]))

    def test_a_year_missing_a_pillar_is_flagged_and_yoy_uses_common_pillars(self):
        h = hist_for(pillar_cut=("2023-24", "Governance"), level=0.5)
        ys = multi_year.year_scores(h, ["TCS"], ANCH, "2024-25", {"TCS": 77.0})
        m = multi_year.weighted_master(ys, ANCH["pillar_weights"]).iloc[0]
        self.assertFalse(m["Pillars_Comparable"])
        self.assertEqual(m["YoY_Basis"], "common pillars only")
        self.assertAlmostEqual(m["YoY_Change"], 0.0, places=1)           # identical E/S levels: no change once G is excluded
        self.assertEqual(m["Headline_Master"], 77.0)                      # the headline stays what the pipeline reported

    def test_the_latest_year_number_is_independent_of_older_years(self):
        a = multi_year.year_scores(hist_for(years=("2024-25",)), ["TCS"], ANCH, "2024-25").iloc[0]["BRSR_Score"]
        b = multi_year.year_scores(hist_for(), ["TCS"], ANCH, "2024-25").iloc[0]["BRSR_Score"]
        self.assertEqual(a, b)


class AuditedEarlierYears(unittest.TestCase):
    """The same Agent 1 audit runs for an earlier year. The 2024-25 TCS file stands in for an older filing."""

    def setUp(self):
        self.real = filings.xbrl_path("TCS", "2024-25")
        if self.real is None:
            self.skipTest("TCS FY2024-25 XBRL not on disk")
        from esg_agents.common import PROCESSED, TARGET_PERIOD
        self.processed, self.period = PROCESSED, TARGET_PERIOD

    def masquerade(self, period=True):
        real = self.real
        ps = [patch.object(filings, "xbrl_path", side_effect=lambda c, fy=None: real if fy == "2023-24" else None),
              patch.object(filings, "pdf_path", return_value=None)]
        if period:
            ps.append(patch.object(filings, "fy_period", return_value=self.period))
        for x in ps:
            x.start()
            self.addCleanup(x.stop)

    def test_an_earlier_year_is_audited_with_the_same_steps_and_writes_nothing(self):
        self.masquerade()
        out = multi_year.audited_year_rows(["TCS"], "2024-25", 2)
        rows = out["2023-24"]["TCS"]
        self.assertTrue(all(r["Financial_Year"] == "2023-24" for r in rows.values()))
        self.assertGreater(sum(1 for r in rows.values() if r["Metric_Value"] is not None), 40)
        self.assertFalse((self.processed / "brsr_extracted_metrics.csv").exists())        # earlier years never write the batch files

    def test_hand_entered_2024_25_overrides_are_not_applied_to_earlier_years(self):
        self.masquerade()
        rows = multi_year.audited_year_rows(["TCS"], "2024-25", 2)["2023-24"]["TCS"]
        self.assertNotIn("MANUAL_PDF", {r["Final_Source"] for r in rows.values()})
        self.assertFalse(any(r.get("Source_Override") for r in rows.values()))

    def test_a_filing_for_another_period_is_not_scored(self):
        self.masquerade(period=False)                                                    # real fy_period(2023-24) != the file's period
        self.assertEqual(multi_year.audited_year_rows(["TCS"], "2024-25", 2), {})

    def test_the_switch_turns_the_audit_off(self):
        self.masquerade()
        with patch.dict(os.environ, {"ESG_AUDIT_EARLIER_YEARS": "0"}):
            self.assertEqual(multi_year.audited_year_rows(["TCS"], "2024-25", 2), {})

    def test_history_prefers_audited_rows_and_drops_quarantined_values(self):
        audited = {"2023-24": {"TCS": {
            "GHG Intensity": {"Metric_Value": 0.397, "Unit": "t", "Final_Source": "XBRL_RESCALED", "Validation_Status": "REPAIRED", "Audit_Status": "repaired", "Audit_Note": "scale x1e-3"},
            "Water Intensity": {"Metric_Value": None, "Unit": "", "Final_Source": "NONE", "Validation_Status": "QUARANTINED", "Audit_Status": "quarantined", "Audit_Note": ""}}}}
        rows = {"TCS": {"GHG Intensity": {"Metric_Value": 0.298, "Prior_Year_Value": 0.31, "Unit": "t", "Final_Source": "XBRL_EXACT"}}}
        with patch.object(filings, "xbrl_path", return_value=None):
            h = multi_year.build_history(["TCS"], rows, "2024-25", 2, audited)
        old = h[h["Financial_Year"] == "2023-24"]
        self.assertEqual(list(old["Metric_Name"]), ["GHG Intensity"])
        self.assertEqual((old.iloc[0]["Metric_Value"], old.iloc[0]["Source"]), (0.397, "XBRL_RESCALED"))     # not the prior-year column

    def test_year_basis_labels_audited_years_as_such(self):
        h = pd.DataFrame([{"Company_Code": "TCS", "Financial_Year": fy, "Metric_Name": n, "Unit": "", "Metric_Value": 1.0, "Source": src, "Note": ""}
                          for fy, src in (("2024-25", "XBRL_EXACT"), ("2023-24", "PDF_DIRECT"), ("2022-23", "XBRL_FY")) for n in list(ANCH["scored_metrics"])[:5]])
        b = multi_year.year_scores(h, ["TCS"], ANCH, "2024-25").set_index("Financial_Year")["Basis"]
        self.assertEqual((b["2023-24"], b["2022-23"]), ("audited XBRL + PDF", "XBRL only (not audited)"))


class Agent0ThreeYears(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="a0_"))
        self.p = [patch.object(filings, "COMPANIES_DIR", self.tmp / "companies"), patch.object(filings, "LEGACY_XBRL", self.tmp / "xbrl"),
                  patch.object(filings, "LEGACY_PDF", self.tmp / "brsr"), patch.object(filings, "ROOT", self.tmp)]
        for x in self.p:
            x.start()
            self.addCleanup(x.stop)

    def agent(self):
        ag = FilingDiscoveryAgent(verbose=False, companies=["TCS"])
        ag.memory["resolved"]["TCS"] = "TCS"
        ag.memory["local"]["TCS"] = {"pdf": True, "xbrl": True}
        ag.memory["valid"]["TCS"] = {"pdf": True, "xbrl": True}
        return ag

    def test_earlier_years_are_requested_after_the_target_year_is_validated(self):
        s = self.agent().observe()
        self.assertEqual([fy for _, fy in s["need_history"]], ["2023-24", "2022-23"])

    def test_not_requested_before_the_target_year_is_validated(self):
        ag = self.agent()
        ag.memory["valid"].clear()
        self.assertEqual(ag.observe()["need_history"], [])

    def test_a_failed_download_is_recorded_not_fatal_and_not_retried_immediately(self):
        ag = self.agent()
        with patch.object(ag, "_run_script", return_value=(1, "NSE returned 404")):
            r = ag.t_history("TCS", "2022-23")
        self.assertFalse(r["ok"])
        self.assertEqual(ag.memory["history"][("TCS", "2022-23")], {"xbrl": False, "pdf": False, "returncode": 1})
        self.assertTrue(filings.recently_missing("TCS", "2022-23"))
        self.assertNotIn("2022-23", [fy for _, fy in ag.observe()["need_history"]])      # cooldown; the other year is still pending
        with patch.dict(os.environ, {"ESG_HISTORY_RETRY_HOURS": "0"}):
            ag2 = self.agent()
            self.assertIn("2022-23", [fy for _, fy in ag2.observe()["need_history"]])

    def test_a_downloaded_year_is_found_and_not_fetched_again(self):
        ag = self.agent()
        d = filings.year_dir("TCS", "2023-24")
        d.mkdir(parents=True)
        (d / "TCS_BRSR_2023_24.xml").write_text("x")
        (d / "TCS_BR_23-24.pdf").write_text("x")
        self.assertEqual([fy for _, fy in ag.observe()["need_history"]], ["2022-23"])

    def test_the_skip_switch_downloads_nothing(self):
        with patch.dict(os.environ, {"ESG_SKIP_HISTORY_DOWNLOAD": "1"}):
            ag = self.agent()
            self.assertEqual(ag.observe()["need_history"], [])
            with patch.object(ag, "_run_script", side_effect=AssertionError("must not download")):
                self.assertFalse(ag.t_history("TCS", "2023-24")["ok"])

    def test_existing_files_are_copied_never_moved_or_overwritten(self):
        (self.tmp / "xbrl").mkdir()
        (self.tmp / "brsr").mkdir()
        x = self.tmp / "xbrl" / "TCS_BRSR_2024_25.xml"
        x.write_text("original")
        with patch("esg_agents.filings._target", return_value="2024-25"):
            copied = filings.copy_legacy_to_company_folder("TCS")
            self.assertEqual(len(copied), 1)
            self.assertTrue(x.exists() and x.read_text() == "original")                  # the original stays
            dst = filings.year_dir("TCS", "2024-25") / x.name
            dst.write_text("edited by user")
            self.assertEqual(filings.copy_legacy_to_company_folder("TCS"), [])           # never overwrites
            self.assertEqual(dst.read_text(), "edited by user")


if __name__ == "__main__":
    unittest.main()
