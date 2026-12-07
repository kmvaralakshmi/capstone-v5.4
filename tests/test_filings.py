"""Three-year filings: per-company folders, year helpers, FY detection, multi-year history, downloader plumbing."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import _env  # noqa: F401
from esg_agents import filings, multi_year


class YearHelpers(unittest.TestCase):
    def test_latest_three_years_and_file_naming(self):
        self.assertEqual(filings.fy_list("2024-25", 3), ["2024-25", "2023-24", "2022-23"])
        self.assertEqual(filings.fy_list("2000-01", 2), ["2000-01", "1999-00"])
        self.assertEqual((filings.fy_us("2023-24"), filings.fy_short("2023-24")), ("2023_24", "23-24"))
        self.assertEqual(filings.fy_period("2023-24"), ("2023-04-01", "2024-03-31"))
        self.assertTrue(any("financial year 2023-24" in p for p in filings.fy_patterns("2023-24")))

    def test_a_report_is_assigned_to_the_year_it_talks_about_most(self):
        fy2425 = "BRSR FY 2024-25 ... FY 2024-25 ... 2024-25 ... comparatives 2023-24 and FY 2023-24"
        fy2324 = "BRSR FY 2023-24 ... 2023-24 ... FY 2023-24 ... prior year 2022-23, target by 2024-25"
        self.assertEqual(filings.dominant_fy(fy2425), "2024-25")
        self.assertEqual(filings.dominant_fy(fy2324), "2023-24")
        self.assertIsNone(filings.dominant_fy("2023-24 and 2024-25"))        # tie = ambiguous, never guessed
        self.assertIsNone(filings.dominant_fy("no years here"))


class Resolver(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fil_"))
        self.p = [patch.object(filings, "COMPANIES_DIR", self.tmp / "companies"),
                  patch.object(filings, "LEGACY_XBRL", self.tmp / "xbrl"), patch.object(filings, "LEGACY_PDF", self.tmp / "brsr"),
                  patch.object(filings, "ROOT", self.tmp)]
        for x in self.p:
            x.start()
            self.addCleanup(x.stop)

    def touch(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
        return path

    def test_company_year_folders_come_first_and_each_year_is_separate(self):
        a = self.touch(filings.year_dir("TCS", "2023-24") / "TCS_BRSR_2023_24.xml")
        b = self.touch(filings.year_dir("TCS", "2024-25") / "TCS_BRSR_2024_25.xml")
        self.assertEqual(filings.xbrl_path("TCS", "2023-24"), a)
        self.assertEqual(filings.xbrl_path("TCS", "2024-25"), b)
        self.assertIsNone(filings.xbrl_path("TCS", "2022-23"))
        self.assertIsNone(filings.xbrl_path("INFY", "2024-25"))

    def test_legacy_flat_folder_is_used_for_the_target_year_only(self):
        legacy = self.touch(self.tmp / "xbrl" / "TCS_BRSR_2024_25.xml")
        pdf = self.touch(self.tmp / "brsr" / "TCS_BR_24-25.pdf")
        self.assertEqual(filings.xbrl_path("TCS", "2024-25"), legacy)
        self.assertEqual(filings.pdf_path("TCS", "2024-25"), pdf)
        self.assertIsNone(filings.xbrl_path("TCS", "2023-24"))            # an old year never falls back to the latest file
        self.assertIsNone(filings.pdf_path("TCS", "2023-24"))

    def test_inventory_lists_every_company_and_year(self):
        self.touch(filings.year_dir("TCS", "2024-25") / "TCS_BRSR_2024_25.xml")
        rows = filings.inventory(["TCS", "INFY"], "2024-25", 3)
        self.assertEqual(len(rows), 6)
        tcs = {r["Financial_Year"]: r for r in rows if r["Company_Code"] == "TCS"}
        self.assertTrue(tcs["2024-25"]["XBRL"] and not tcs["2023-24"]["XBRL"] and not tcs["2022-23"]["PDF"])


class History(unittest.TestCase):
    def test_prior_year_column_fills_the_year_before_when_no_file_exists(self):
        rows = {"TCS": {"Renewable Energy Percentage": {"Metric_Value": 79.0, "Prior_Year_Value": 70.0, "Unit": "%", "Final_Source": "XBRL_EXACT"}}}
        with patch.object(filings, "xbrl_path", return_value=None):
            h = multi_year.build_history(["TCS"], rows, "2024-25", 3)
        got = {(r.Financial_Year, r.Source): r.Metric_Value for r in h.itertuples()}
        self.assertEqual(got[("2024-25", "XBRL_EXACT")], 79.0)
        self.assertEqual(got[("2023-24", "XBRL_PRIOR_COLUMN")], 70.0)
        self.assertNotIn("2022-23", {r.Financial_Year for r in h.itertuples() if r.Metric_Name})

    def test_a_filing_for_the_wrong_year_is_recorded_and_skipped(self):
        real = filings.xbrl_path("TCS", "2024-25")
        if real is None:
            self.skipTest("TCS FY2024-25 XBRL not on disk")
        rows = {"TCS": {"X": {"Metric_Value": 1.0, "Prior_Year_Value": None, "Unit": "%", "Final_Source": "XBRL_EXACT"}}}
        with patch.object(filings, "xbrl_path", side_effect=lambda c, fy=None: real if fy == "2023-24" else None):
            h = multi_year.build_history(["TCS"], rows, "2024-25", 2)
        self.assertTrue(any("is not FY2023-24" in str(n) for n in h["Note"]))      # FY2024-25 file offered as FY2023-24

    def test_a_filing_with_the_right_period_is_extracted(self):
        real = filings.xbrl_path("TCS", "2024-25")
        if real is None:
            self.skipTest("TCS FY2024-25 XBRL not on disk")
        rows = {"TCS": {}}
        with patch.object(filings, "xbrl_path", side_effect=lambda c, fy=None: real if fy == "2023-24" else None), \
                patch.object(filings, "fy_period", return_value=("2024-04-01", "2025-03-31")):
            h = multi_year.build_history(["TCS"], rows, "2024-25", 2)
        old = h[(h["Financial_Year"] == "2023-24") & (h["Source"] == "XBRL_FY")]
        self.assertGreater(len(old), 10)


class Tools(unittest.TestCase):
    def test_downloader_dry_run_lists_missing_files_without_network(self):
        import subprocess
        import sys
        p = subprocess.run([sys.executable, "tools/fetch_filing_history.py", "--company", "TCS", "--dry-run"],
                           cwd=filings.ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Financial years: 2024-25, 2023-24, 2022-23", p.stdout)
        self.assertIn("missing: TCS 2023-24 xbrl", p.stdout)


if __name__ == "__main__":
    unittest.main()
