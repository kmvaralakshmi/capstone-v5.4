from pathlib import Path
import unittest

import _env  # noqa: F401
from esg_agents.agent1_brsr_extraction import BRSRExtractionAgent
from esg_agents.engine.audit import pdf_metric_value
from esg_agents.engine.pdf import load_pages


class DirectPdfMetricTests(unittest.TestCase):
    def test_energy_denominators_are_normalized_and_adjacent_rows_are_excluded(self):
        cases = (
            ("million rupees", "0.8", 10.0),
            ("lakh rupees", "0.08", 100.0),
            ("crore rupees", "8", 1.0),
            ("rupee", "0.0000008", 1e7),
        )
        for denominator, value, multiplier in cases:
            with self.subTest(denominator=denominator):
                page = (
                    f"Energy intensity per rupee of turnover "
                    f"(GJ per {denominator}) {value} "
                    "Water intensity in terms of physical output 9999"
                )
                result = pdf_metric_value([page], "Energy Intensity per INR crore")
                self.assertIsNotNone(result)
                self.assertAlmostEqual(result.value, float(value) * (1000 / 3.6) * multiplier)

    def test_water_and_ghg_units_are_converted(self):
        water = pdf_metric_value(
            ["Water intensity per rupee of turnover (litres per million rupees) 7100"],
            "Water Intensity per INR crore",
        )
        ghg = pdf_metric_value(
            ["Total Scope 1 and Scope 2 emission intensity per rupee of turnover "
             "(metric tons CO2e per million rupees) 0.10"],
            "GHG Intensity",
        )
        self.assertAlmostEqual(water.value, 71.0)
        self.assertAlmostEqual(ghg.value, 1.0)

    def test_ambiguous_or_non_inr_denominators_are_not_accepted(self):
        result = pdf_metric_value(
            ["Energy intensity per rupee of turnover (GJ per million USD) 0.8"],
            "Energy Intensity per INR crore",
        )
        self.assertIsNone(result)
        generic_label_only = pdf_metric_value(
            ["Water intensity per rupee of turnover (Water consumed / turnover) 1.19"],
            "Water Intensity per INR crore",
        )
        self.assertIsNone(generic_label_only)

    def test_fiscal_year_header_is_not_treated_as_missing_and_wage_value_is_read(self):
        pages = [
            "Gross wages paid to females as % of total wages paid by the entity "
            "FY 2024-25 (Current Financial Year) FY 2023-24 (Previous Financial Year)",
            "Gross wages paid to females as % of total wages paid by the entity "
            "FY 2024-25 27.49% FY 2023-24 27.07% Gross wages paid to males as %",
        ]
        result = pdf_metric_value(pages, "Women's Share of Wages")
        self.assertEqual(result.value, 27.49)
        self.assertEqual(result.page, 2)

    def test_explicit_dash_is_not_reported_and_binary_no_is_zero(self):
        missing = pdf_metric_value(
            ["Gross wages paid to females as % of total wages paid by the entity - "
             "Gross wages paid to males as %"],
            "Women's Share of Wages",
        )
        no_system = pdf_metric_value(
            ["Whether an occupational health and safety management system has been "
             "implemented by the entity? (Yes/No) No, not implemented."],
            "Occupational Health and Safety System",
        )
        self.assertEqual(missing.status, "not_reported")
        self.assertIsNone(missing.value)
        self.assertEqual(no_system.value, 0.0)

    def test_company_audit_recovers_kpit_wage_share_and_affle_no(self):
        kpit = BRSRExtractionAgent(companies=["KPITTECH"], verbose=False)
        self.assertTrue(kpit.t_read("KPITTECH")["ok"])
        self.assertTrue(kpit.t_verify("KPITTECH")["ok"])
        kpit.t_audit("KPITTECH")
        wage = kpit.memory["rows"]["KPITTECH"]["Women's Share of Wages"]
        self.assertEqual(wage["Metric_Value"], 27.49)
        self.assertEqual(wage["Final_Source"], "PDF_DIRECT")
        self.assertEqual(wage["PDF_Page"], 38)

        rebuilt = kpit._build_rows("KPITTECH", kpit._extract("KPITTECH"))
        self.assertEqual(rebuilt["Women's Share of Wages"]["Metric_Value"], 27.49)
        self.assertEqual(rebuilt["Women's Share of Wages"]["Final_Source"], "PDF_DIRECT")

        affle = BRSRExtractionAgent(companies=["AFFLE"], verbose=False)
        self.assertTrue(affle.t_read("AFFLE")["ok"])
        self.assertTrue(affle.t_verify("AFFLE")["ok"])
        affle.t_audit("AFFLE")
        system = affle.memory["rows"]["AFFLE"]["Occupational Health and Safety System"]
        self.assertEqual(system["Metric_Value"], 0.0)
        self.assertEqual(system["Final_Source"], "PDF_DIRECT")
        self.assertEqual(system["PDF_Status"], "DIRECT_PDF")

    def test_company_audit_uses_hcltech_intensity_units_and_page_evidence(self):
        root = Path(__file__).resolve().parents[1]
        pdf = next((root / "data" / "downloads" / "brsr").glob("HCLTECH_BR_*.pdf"))
        pages = load_pages(pdf)
        expected = {
            "GHG Intensity": (1.0, 66),
            "Energy Intensity per INR crore": (2222.2222222222, 47),
            "Water Intensity per INR crore": (7.1, 48),
            "Waste Intensity per INR crore": (0.015, 51),
        }
        for metric, (value, page) in expected.items():
            with self.subTest(metric=metric):
                result = pdf_metric_value(pages, metric)
                self.assertAlmostEqual(result.value, value)
                self.assertEqual(result.page, page)

        agent = BRSRExtractionAgent(companies=["HCLTECH"], verbose=False)
        self.assertTrue(agent.t_read("HCLTECH")["ok"])
        self.assertTrue(agent.t_verify("HCLTECH")["ok"])
        agent.t_audit("HCLTECH")
        for metric, (value, page) in expected.items():
            row = agent.memory["rows"]["HCLTECH"][metric]
            self.assertAlmostEqual(row["Metric_Value"], value)
            self.assertEqual(row["Final_Source"], "PDF_DIRECT")
            self.assertEqual(row["PDF_Page"], page)


if __name__ == "__main__":
    unittest.main()
