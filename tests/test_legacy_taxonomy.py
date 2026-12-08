"""FY2022-23 (original BRSR taxonomy, in-capmkt-ent-2021-09-30) extraction, and proof that newer filings are untouched.

Uses the TCS files in data/companies/TCS/<FY>/ (skipped when they are not on disk)."""
import json
import unittest
from pathlib import Path

import _env  # noqa: F401
from esg_agents import filings
from esg_agents.engine import audit as au
from esg_agents.engine.metrics import extract_all
from esg_agents.engine.xbrl import XbrlFiling

GOLDEN = Path(__file__).parent / "golden" / "tcs_modern_extraction_pre_legacy_patch.json"
# Not in the original taxonomy at all (BRSR Core, 2023+): must stay missing, never aliased or imputed.
ABSENT_IN_2022_23 = {"BRSR Core Assurance", "Employee Wellbeing Spend", "POSH Complaints per 1000 Employees",
                     "Related-Party Purchases Percentage", "Related-Party Sales Percentage", "Related-Party Loans Percentage",
                     "Related-Party Investments Percentage", "Top-10 Dealer Sales Concentration",
                     "Top-10 Trading-House Purchase Concentration", "Non-metro Wages Percentage", "Women's Share of Wages"}


def _open(fy):
    p = filings.xbrl_path("TCS", fy)
    return XbrlFiling(p) if p else None


class Detection(unittest.TestCase):
    def test_only_the_original_taxonomy_is_legacy(self):
        for fy, expected in (("2022-23", True), ("2023-24", False), ("2024-25", False)):
            f = _open(fy)
            if f is None:
                self.skipTest(f"TCS {fy} not on disk")
            self.assertEqual(f.is_legacy_taxonomy, expected, fy)

    def test_alias_is_not_consulted_for_a_current_taxonomy_filing(self):
        f = _open("2024-25")
        if f is None:
            self.skipTest("TCS 2024-25 not on disk")
        self.assertIsNone(f.get("TotalEnergyConsumption"))              # alias target is not read back as a name
        self.assertIsNone(f.unitless_number("TotalScope3Emissions"))    # a unit-bearing fact is not "unitless"


class ModernFilingsUnchanged(unittest.TestCase):
    def test_2023_24_and_2024_25_extraction_equals_the_pre_patch_snapshot(self):
        gold = json.loads(GOLDEN.read_text())
        for fy, expected in gold.items():
            f = _open(fy)
            if f is None:
                self.skipTest(f"TCS {fy} not on disk")
            got = {n: {"value": e.value, "prior": e.prior_value, "concept": e.concept, "context": e.context, "unit": e.unit,
                       "derived": e.derived, "note": e.note, "amb": e.scale_ambiguous} for n, e in extract_all(f, {}).items()}
            self.assertEqual(got, expected, fy)


class Legacy2022_23(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = _open("2022-23")
        if cls.f is None:
            raise unittest.SkipTest("TCS 2022-23 not on disk")
        cls.ex = extract_all(cls.f, {})

    def test_energy_total_alias_and_ratios_need_no_unit(self):
        self.assertEqual(self.f.get("TotalEnergyConsumedFromRenewableAndNonRenewableSources").text, "1505016079")
        self.assertAlmostEqual(self.ex["Renewable Energy Percentage"].value, 830543637 / 1505016079 * 100, places=6)
        self.assertAlmostEqual(self.ex["Renewable Electricity Percentage"].value, 830388643 / (830388643 + 602410331) * 100, places=6)
        self.assertAlmostEqual(self.ex["Waste Recovered Percentage"].value, 196917 / 199386.63 * 100, places=6)

    def test_water_and_waste_use_the_sebi_format_units(self):
        self.assertEqual(self.ex["Total Water Consumption"].value, 2082781.0)
        self.assertEqual(self.ex["Total Water Withdrawal"].value, 2288688.0)
        self.assertEqual(self.ex["Total Waste Generated"].value, 199386.63)
        self.assertIn("SEBI format unit", self.ex["Total Water Consumption"].note)

    def test_energy_starts_as_joules_and_is_never_silently_a_plausible_value(self):
        ok, _ = au.plausible("Total Energy Consumption", self.ex["Total Energy Consumption"].value)
        self.assertFalse(ok)          # forces the audit to establish the multiple instead of trusting a default

    def test_untreated_discharge_reads_third_party_destination_and_reconciles(self):
        self.assertAlmostEqual(self.ex["Untreated Water Discharge Percentage"].value, 92510 / 159690 * 100, places=6)

    def test_scope3_unitless_fact_needs_the_declared_unit(self):
        self.assertEqual(self.ex["Scope 3 Emissions"].value, 366605.0)
        self.assertEqual(self.ex["Scope 3 Emissions Disclosed"].value, 1.0)

    def test_metrics_not_in_the_original_taxonomy_stay_missing(self):
        for name in ABSENT_IN_2022_23:
            self.assertIsNone(self.ex[name].value, name)

    def test_printed_intensity_selects_the_revenue_scale(self):
        e, r = 1505016079, 2254580000
        self.assertEqual([s for s in (1.0, 1e3, 1e5) if au.printed_intensity_agrees(e, r * s, "0.0007")], [1e3])
        self.assertIsNone(au.printed_intensity_agrees(e, r, "0"))          # a rounded-to-zero figure is not evidence


class Legacy2022_23Audit(unittest.TestCase):
    def test_agent1_audit_establishes_scales_and_keeps_ghg_pdf_value(self):
        if _open("2022-23") is None or filings.pdf_path("TCS", "2022-23") is None:
            self.skipTest("TCS 2022-23 XBRL/PDF not on disk")
        from esg_agents.agent1_brsr_extraction import BRSRExtractionAgent
        a = BRSRExtractionAgent(verbose=False, companies=["TCS"], fy="2022-23")
        a.run()
        rows = a.memory["rows"]["TCS"]
        self.assertEqual(a.memory["scales"]["TCS"], {"energy": 1e6, "revenue": 1e3})
        self.assertAlmostEqual(rows["Total Energy Consumption"]["Metric_Value"], 1505016079 / 3.6 / 1e6, places=4)   # GWh
        self.assertAlmostEqual(rows["Energy Intensity per INR crore"]["Metric_Value"], 1505016079 / 3.6 / 225458, delta=0.5)
        self.assertEqual((rows["GHG Intensity"]["Metric_Value"], rows["GHG Intensity"]["Final_Source"]), (0.5, "PDF_DIRECT"))
        self.assertEqual(sum(1 for n in ABSENT_IN_2022_23 if rows[n]["Metric_Value"] is not None), 0)


if __name__ == "__main__":
    unittest.main()
