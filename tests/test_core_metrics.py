"""v5.6 BRSR Core KPIs: catalogue integrity, extraction against a real filing, no defaulting, reproducible calibration."""
import _env  # noqa: F401  (must be first: redirects agent output to a temp folder)
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from esg_agents.engine import audit as au
from esg_agents.engine.anchors import load_anchors
from esg_agents.engine.core_metrics import BRSR_ATTRIBUTE, CORE_KPIS, extract_core
from esg_agents.engine.metrics import METRIC_UNITS, extract_all
from esg_agents.engine.xbrl import XbrlFiling

TCS = ROOT / "data" / "downloads" / "xbrl" / "TCS_BRSR_2024_25.xml"
ATTRIBUTES = {"GHG footprint", "Water footprint", "Energy footprint", "Embracing circularity",
              "Employee well-being and safety", "Gender diversity", "Inclusive development",
              "Fairness to customers and suppliers", "Open-ness of business", "Governance and ethics"}


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        self.a = load_anchors()
        self.sm = self.a["scored_metrics"]

    def test_scored_count_and_balance(self):
        self.assertGreaterEqual(len(self.sm), 45)                     # publication target: 45-60 KPIs
        for pillar in ("Environmental", "Social", "Governance"):
            self.assertGreaterEqual(sum(1 for m in self.sm.values() if m["pillar"] == pillar), 12, pillar)

    def test_every_scored_metric_is_extracted_audited_and_labelled(self):
        for name, spec in self.sm.items():
            self.assertIn(name, METRIC_UNITS, f"{name} is scored but never extracted")
            self.assertIn(name, au.BOUNDS, f"{name} has no plausibility range")
            self.assertIn(spec["attribute"], ATTRIBUTES, name)
            self.assertNotEqual(spec["anchor_0"], spec["anchor_10"], name)

    def test_new_metrics_record_how_their_anchors_were_set(self):
        for name in CORE_KPIS:
            if name in self.sm:
                self.assertIn(self.sm[name]["calibration"], ("cohort P5/P95", "natural", "fixed"), name)

    def test_context_metrics_are_not_scored(self):
        for name in self.a["context_metrics"]:
            self.assertNotIn(name, self.sm)

    def test_quality_gate_scales_with_the_metric_count(self):
        g = self.a["quality_gate"]
        self.assertLessEqual(g["pass_min_metrics"], len(self.sm))
        self.assertGreaterEqual(g["pass_min_metrics"], int(0.5 * len(self.sm)))

    def test_attribute_table_covers_every_extracted_metric(self):
        for name in METRIC_UNITS:
            self.assertIn(name, BRSR_ATTRIBUTE, name)


@unittest.skipUnless(TCS.exists(), "TCS XBRL not available")
class ExtractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = extract_all(XbrlFiling(str(TCS)))

    def v(self, name):
        return self.out[name].value

    def test_most_kpis_are_found_for_a_large_filer(self):
        found = sum(1 for n in CORE_KPIS if self.out[n].value is not None)
        self.assertGreaterEqual(found, int(0.9 * len(CORE_KPIS)))

    def test_known_values(self):
        self.assertAlmostEqual(self.v("Health Insurance Coverage"), 98.09, delta=0.2)     # headcount-weighted over genders
        self.assertAlmostEqual(self.v("Gender Pay Ratio"), 0.635, delta=0.01)
        self.assertEqual(self.v("BRSR Core Assurance"), 1.0)
        self.assertEqual(self.v("Work-related Fatalities"), 0.0)
        self.assertAlmostEqual(self.v("Related-Party Purchases Percentage"), 19.49, delta=0.2)

    def test_percentages_stay_in_range(self):
        for name, (_p, unit, _a, _f) in CORE_KPIS.items():
            val = self.v(name)
            if unit == "%" and val is not None:
                self.assertTrue(0 <= val <= 100.0001, f"{name}={val}")

    def test_prior_year_is_extracted_where_the_filing_has_it(self):
        self.assertIsNotNone(self.out["Renewable Electricity Percentage"].prior_value)
        self.assertIsNotNone(self.out["Women's Share of Wages"].prior_value)


class NothingIsDefaulted(unittest.TestCase):
    def test_empty_filing_gives_none_with_a_note_never_a_made_up_number(self):
        f = MagicMock()
        f.get.return_value = None
        f.find_prefix.return_value = []
        f.text_fact.return_value = None
        f.facts = []
        got = {}

        def put(name, value, **kw):
            got[name] = (value, kw.get("note", ""))
        extract_core(f, {"energy": 1.0, "water": 1.0, "waste": 1.0, "revenue": 1.0}, put)
        self.assertEqual(set(got), set(CORE_KPIS))
        for name, (value, note) in got.items():
            if name in ("Scope 3 Emissions Disclosed",):          # 'not disclosed' is a real answer (0), explained in the note
                continue
            self.assertIsNone(value, f"{name} invented a value from nothing")


class CalibrationReproducible(unittest.TestCase):
    def test_rebuilding_the_anchors_gives_the_stored_anchors(self):
        batch = ROOT / "processed-data" / "batch_offline"
        f = batch / "brsr_extracted_metrics.csv"
        if not f.exists():
            self.skipTest("offline batch not generated")
        import pandas as pd
        if not pd.read_csv(f)["Metric_Name"].isin(list(CORE_KPIS)).any():
            self.skipTest("processed-data/batch_offline is from an older version: run python run_agents.py --mode offline")
        import calibrate_anchors as ca
        built, stored = ca.build(batch), load_anchors()["scored_metrics"]
        for name, entry in built.items():
            self.assertEqual((entry["anchor_0"], entry["anchor_10"]), (stored[name]["anchor_0"], stored[name]["anchor_10"]), name)


if __name__ == "__main__":
    unittest.main()
