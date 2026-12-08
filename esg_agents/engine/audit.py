"""Plausibility audit and scale repair for extracted BRSR metrics (deterministic).

Filers sometimes enter a quantity in the wrong unit (revenue in crore, energy in joules ...). The
XBRL unit label cannot be trusted in those cases, so each absolute quantity is checked through the
intensity it implies. Candidate rescalings are generated here; choosing among several plausible
candidates is a judgement made by Agent 1 and verified by code.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .pdf import _NUM, _to_float

# Hard physical / definitional bounds of the *final* metric value.
BOUNDS: Dict[str, Tuple[float, float]] = {
    "Total Energy Consumption": (0.01, 5000),
    "Total Water Consumption": (1.0, 1.0e8),
    "Total Waste Generated": (0.1, 1.0e6),
    "Scope 1 and 2 Emissions": (1.0, 5.0e6),
    "Renewable Energy Percentage": (0, 100), "Waste Recovered Percentage": (0, 100),
    "Female Employees Percentage": (0, 100), "Employee Turnover Rate": (0, 200),
    "Human Rights Training Coverage": (0, 105), "Differently Abled Employees Percentage": (0, 100),
    "Female Directors Percentage": (0, 100), "Lost Time Injury Frequency Rate": (0, 100),
    # Wide on purpose: asset-heavy firms (towers, logistics) legitimately have very high per-employee
    # intensity, so only gross unit errors (orders of magnitude) are treated as implausible.
    "Energy Intensity": (1.0, 1.0e7),         # kWh per permanent employee
    "Water Intensity": (0.005, 5.0e4),        # KL per employee
    "GHG Intensity": (0.0005, 5.0e4),         # tCO2e per INR crore revenue
    "Total Employees": (20, 3.0e6), "Board Size": (3, 30),
    "Board and KMP Disciplinary Actions": (0, 1e4), "Board and KMP Conflict of Interest Complaints": (0, 1e4),
    "Anti-Corruption Policy": (0, 1), "Cybersecurity and Data Privacy Policy": (0, 1), "Board Sustainability Committee": (0, 1),
    "Employee Wellbeing Spend": (0, 50),
    # ---- v5.6 BRSR Core KPIs (percentages are 0-100; per-crore intensities are wide: only unit errors are rejected)
    "Energy Intensity per INR crore": (1.0, 1.0e8), "Water Intensity per INR crore": (0.001, 1.0e6),
    "Waste Intensity per INR crore": (1.0e-5, 1.0e4),
    "Renewable Electricity Percentage": (0, 100), "Untreated Water Discharge Percentage": (0, 100),
    "Hazardous Waste Percentage": (0, 100), "Plastic and E-waste Percentage": (0, 100), "Landfill Disposal Percentage": (0, 100),
    "Waste Recycled or Reused Percentage": (0, 100), "Environmental Data Assurance Coverage": (0, 100),
    "Sustainably Sourced Inputs Percentage": (0, 100), "Scope 3 Emissions": (1.0, 1.0e9), "Total Water Withdrawal": (1.0, 1.0e9),
    "Scope 3 Emissions Disclosed": (0, 1), "Environmental Law Compliance": (0, 1),
    "Health Insurance Coverage": (0, 100), "Accident Insurance Coverage": (0, 100), "Maternity Benefits Coverage": (0, 100),
    "Paternity Benefits Coverage": (0, 100), "Work-related Fatalities": (0, 1.0e4), "Recordable Injuries per 1000 Employees": (0, 1000),
    "Women's Share of Wages": (0, 100), "Gender Pay Ratio": (0.05, 20), "Non-metro Wages Percentage": (0, 100),
    "MSME and Small Producer Sourcing": (0, 100), "Local District Sourcing": (0, 100), "Health and Safety Assessment Coverage": (0, 100),
    "Customer Data Breaches": (0, 1.0e5), "Customer Complaints Pending Percentage": (0, 100), "Value Chain Safety Assessment": (0, 100),
    "POSH Complaints per 1000 Employees": (0, 100), "Customer Complaints Received": (0, 1.0e7),
    "Accessible Premises": (0, 1), "Equal Opportunity Policy": (0, 1), "Occupational Health and Safety System": (0, 1),
    "Related-Party Purchases Percentage": (0, 100), "Related-Party Sales Percentage": (0, 100),
    "Related-Party Loans Percentage": (0, 100), "Related-Party Investments Percentage": (0, 100),
    "Top-10 Dealer Sales Concentration": (0, 100), "Top-10 Trading-House Purchase Concentration": (0, 100),
    "Board Ethics Awareness Coverage": (0, 100), "KMP Ethics Awareness Coverage": (0, 100), "Employee Ethics Awareness Coverage": (0, 100),
    "Board-Approved Policy Coverage": (0, 100), "BRSR Core Assurance": (0, 1), "Conflict-of-Interest Process": (0, 1),
}
REVENUE_PER_EMPLOYEE_CRORE = (0.002, 60.0)

CANDIDATE_SCALES = (1e-9, 1e-7, 1e-6, 1e-5, 1e-3, 1.0, 1e3, 1e5, 1e6, 1e7, 1e9)

# base quantity -> the metric whose plausibility reveals a mis-scaled input
SCALE_TARGETS = {"energy": "Energy Intensity", "ghg": "GHG Intensity", "water": "Water Intensity"}


def plausible(metric: str, value: Optional[float]) -> Tuple[bool, str]:
    if value is None:
        return True, ""
    if metric in ("Total Water Consumption", "Total Waste Generated", "Scope 1 and 2 Emissions") and value == 0:
        return False, "NOT_REPORTED: exact zero is not a reported positive quantity"
    lo, hi = BOUNDS.get(metric, (float("-inf"), float("inf")))
    if value < lo or value > hi:
        return False, f"{value:.6g} outside plausible range [{lo:g}, {hi:g}]"
    return True, ""


def revenue_plausible(revenue_inr: Optional[float], employees: Optional[float]) -> bool:
    if not revenue_inr or not employees:
        return True
    per = revenue_inr / 1e7 / employees
    return REVENUE_PER_EMPLOYEE_CRORE[0] <= per <= REVENUE_PER_EMPLOYEE_CRORE[1]


def revenue_scale_candidates(revenue_inr: float, employees: float) -> List[float]:
    return [s for s in (1.0, 1e3, 1e5, 1e6, 1e7, 1e9) if revenue_plausible(revenue_inr * s, employees)]


def printed_intensity_agrees(numerator: Optional[float], denominator: Optional[float], printed_text: Optional[str]) -> Optional[bool]:
    """Does numerator / denominator reproduce an intensity the filer printed (to its printed precision)?

    True / False when the printed figure is informative; None when it is not (missing, zero, or so coarsely rounded that
    one unit of its last decimal is half of the value or more). Used to tell apart revenue scales that are
    each plausible on their own: the filer's own ratio fixes the order of magnitude of the denominator."""
    try:
        txt = (printed_text or "").strip().replace(",", "")
        printed = float(txt)
    except ValueError:
        return None
    if not numerator or not denominator or printed <= 0:
        return None
    decimals = len(txt.split(".")[1]) if "." in txt else 0
    ulp = 10.0 ** -decimals
    if ulp / printed >= 0.5:
        return None
    return abs(numerator / denominator - printed) <= ulp


def intensity_scale_candidates(metric: str, evaluate) -> List[float]:
    """`evaluate(scale)` returns the intensity for a candidate scale. Plausible scales are returned
    ordered by closeness to 1 (smallest correction first)."""
    ok = []
    for s in CANDIDATE_SCALES:
        v = evaluate(s)
        if v is not None and plausible(metric, v)[0]:
            ok.append(s)
    return sorted(ok, key=lambda s: abs(__import__("math").log10(s)))


def total_scale_candidates(metric: str, value: Optional[float]) -> List[float]:
    """Power-of-ten corrections that put an absolute quantity inside its hard bounds."""
    if value is None:
        return []
    return [scale for scale in CANDIDATE_SCALES
            if not math.isclose(scale, 1.0) and plausible(metric, value * scale)[0]]


@dataclass(frozen=True)
class PdfMetricValue:
    value: Optional[float]
    page: int
    evidence: str
    unit: str = ""
    status: str = "reported"


_PDF_ROW_LABELS = {
    "Total Energy Consumption": re.compile(r"total energy consumed\s*\(a\s*\+\s*b\s*\+\s*c\s*\+\s*d\s*\+\s*e\s*\+\s*f\s*\)", re.I),
    "Total Water Consumption": re.compile(r"total volume of water consumption", re.I),
    "Total Waste Generated": re.compile(r"total\s*\(\s*a\s*\+\s*b\s*\+\s*c\s*\+\s*d\s*\+\s*e\s*\+\s*f\s*\+\s*g\s*\+\s*h\s*\)", re.I),
    "Energy Intensity": re.compile(r"energy intensity in terms of physical output", re.I),
    "Water Intensity": re.compile(r"water intensity in terms of physical output", re.I),
    "GHG Intensity": re.compile(r"total scope 1 and scope 2 emission intensity per rupee of turnover", re.I),
}


def _following_number(lines: List[str], index: int, lookahead: int = 6,
                      allow_energy_unit: bool = False) -> Optional[float]:
    for line in lines[index + 1:index + lookahead + 1]:
        if re.search(r"[A-Za-z]", line) and not (
                allow_energy_unit and re.fullmatch(r"\s*[\d,]+(?:\.\d+)?\s*(?:GJ|MJ|TJ|kWh|MWh|GWh|kJ)\s*", line, re.I)):
            continue
        for token in _NUM.findall(line):
            number = _to_float(token)
            if number is not None:
                return number
    return None


def _unit_multiplier(metric: str, text: str) -> float:
    unit_text = text.lower().replace(",", "")
    if metric == "Total Energy Consumption":
        if re.search(r"\bTJ\b", unit_text, re.I):
            return 1e6 / 3600
        if re.search(r"\bGJ\b", unit_text, re.I):
            return 1 / 3600
        if re.search(r"\bMJ\b", unit_text, re.I):
            return 1 / 3.6e6
        if re.search(r"\bkJ\b", unit_text, re.I):
            return 1 / 3.6e9
        if re.search(r"\bkWh\b", unit_text, re.I):
            return 1 / 1e6
        if re.search(r"\bMWh\b", unit_text, re.I):
            return 1 / 1e3
        return 1.0
    if metric in ("Energy Intensity", "Energy Intensity per INR crore"):
        if re.search(r"\bGJ\b", unit_text, re.I):
            return 1000 / 3.6
        if re.search(r"\bMJ\b", unit_text, re.I):
            return 1 / 3.6
        return 1.0
    if metric in ("Total Water Consumption", "Water Intensity per INR crore") and re.search(r"\b(?:litres?|l)\b", unit_text, re.I):
        return 1e-3
    if metric in ("Total Waste Generated", "Waste Intensity per INR crore") and re.search(r"\bkg\b", unit_text, re.I):
        return 1e-3
    return 1.0


_DIRECT_PDF_ROWS = {
    "GHG Intensity": re.compile(
        r"total\s+scope\s*1\s+and\s+scope\s*2.{0,240}?turnover", re.I
    ),
    "Energy Intensity per INR crore": re.compile(
        r"energy\s+intensity\s+per\s+.{1,100}?turnover", re.I
    ),
    "Water Intensity per INR crore": re.compile(
        r"water\s+intensity\s+per\s+.{1,100}?turnover", re.I
    ),
    "Waste Intensity per INR crore": re.compile(
        r"waste\s+intensity\s+per\s+.{1,100}?turnover", re.I
    ),
    "Women's Share of Wages": re.compile(
        r"gross\s+wages\s+paid\s+to\s+females?.{0,180}?(?:%|percentage)", re.I
    ),
}

_DIRECT_PDF_ROW_STOPS = {
    "GHG Intensity": re.compile(
        r"total\s+scope\s*1\s+and\s+scope\s*2.{0,140}?"
        r"(?:physical\s+output|optional)", re.I
    ),
    "Energy Intensity per INR crore": re.compile(
        r"energy\s+intensity\s+(?:in\s+terms\s+of\s+physical\s+output|optional)|"
        r"water\s+intensity", re.I
    ),
    "Water Intensity per INR crore": re.compile(
        r"water\s+intensity\s+(?:in\s+terms\s+of\s+physical\s+output|optional)|"
        r"waste\s+intensity", re.I
    ),
    "Waste Intensity per INR crore": re.compile(
        r"waste\s+intensity\s+(?:in\s+terms\s+of\s+physical\s+output|optional)|"
        r"total\s+waste\s+recovered", re.I
    ),
    "Women's Share of Wages": re.compile(
        r"gross\s+wages\s+paid\s+to\s+males?|number\s+of\s+employees", re.I
    ),
}


def _pdf_number_tokens(text: str) -> List[float]:
    cleaned = re.sub(r"\([^()]*\)", " ", text)
    cleaned = re.sub(r"(?i)\bfy\s*20\d{2}[-/]\d{2,4}\b", " ", cleaned)
    cleaned = re.sub(r"(?i)\bscope\s*[123]\b", " ", cleaned)
    cleaned = re.sub(r"(?i)\b(?:co2e?|ch4|n2o|sf6|nf3)\b", " ", cleaned)
    values = []
    for token in _NUM.findall(cleaned):
        value = _to_float(token)
        if value is not None:
            values.append(value)
    return values


def _explicitly_not_reported(text: str) -> bool:
    cleaned = re.sub(r"(?i)\bfy\s*20\d{2}[-/]\s*\d{2,4}\b", " ", text)
    if re.search(r"\b(?:not\s+reported|not\s+applicable|n/?a)\b", cleaned, re.I):
        return True
    return bool(re.search(r"(?:^|\s)[\-–—](?:\s|$)", cleaned))


def _revenue_denominator_multiplier(text: str) -> Optional[float]:
    lower = text.lower()
    if re.search(r"\b(?:usd|us\s*dollar|ppp)\b", lower):
        return None
    if re.search(r"\b(?:crores?|crore)\b", lower):
        return 1.0
    if re.search(r"\bmillions?\b", lower):
        return 10.0
    if re.search(r"\blakhs?\b", lower):
        return 100.0
    if re.search(r"\b(?:rupees?|inr|rs\.?)\b|₹", lower):
        return 1e7
    return None


def _source_numerator_multiplier(metric: str, row_context: str) -> Optional[float]:
    unit_lower = row_context.lower()
    if metric == "GHG Intensity":
        if re.search(r"\bkg\s*(?:of\s*)?co2e?\b", unit_lower):
            numerator = 1e-3
        elif re.search(r"\bkt\s*(?:of\s*)?co2e?\b", unit_lower):
            numerator = 1e3
        elif re.search(r"\b(?:metric\s+tons?|metric\s+tonnes?|tco2e?|mtco2e?)\b", unit_lower):
            numerator = 1.0
        else:
            return None
    elif metric == "Energy Intensity per INR crore":
        energy_units = (
            (r"\b(?:terajoules?|tj)\b", 1e6 / 3.6),
            (r"\b(?:gigajoules?|gj)\b", 1000 / 3.6),
            (r"\b(?:megajoules?|mj)\b", 1 / 3.6),
            (r"\bkilowatt[\s-]*hours?\b|\bkwh\b", 1.0),
            (r"\bmegawatt[\s-]*hours?\b|\bmwh\b", 1e3),
            (r"\bgigawatt[\s-]*hours?\b|\bgwh\b", 1e6),
        )
        numerator = next((factor for pattern, factor in energy_units
                          if re.search(pattern, row_context, re.I)), None)
        if numerator is None:
            return None
    elif metric == "Water Intensity per INR crore":
        if re.search(r"\b(?:kilolitres?|kiloliters?|kl|m3)\b", unit_lower):
            numerator = 1.0
        elif re.search(r"\b(?:litres?|liters?|l)\b", unit_lower):
            numerator = 1e-3
        elif re.search(r"\b(?:megalitres?|megaliters?|ml)\b", unit_lower):
            numerator = 1e3
        else:
            return None
    else:
        if re.search(r"\bkilograms?\b|\bkg\b", unit_lower):
            numerator = 1e-3
        elif re.search(r"\b(?:metric\s+tons?|metric\s+tonnes?|tonnes?|tons?|mt)\b", unit_lower):
            numerator = 1.0
        else:
            return None
    return numerator


def _source_intensity_multiplier(metric: str, unit_context: str) -> Optional[float]:
    denominator = _revenue_denominator_multiplier(unit_context)
    numerator = _source_numerator_multiplier(metric, unit_context)
    if denominator is None or numerator is None:
        return None
    return numerator * denominator


def _direct_pdf_metric_value(pages: List[str], metric: str) -> Optional[PdfMetricValue]:
    pattern = _DIRECT_PDF_ROWS.get(metric)
    if pattern is None:
        return None
    stop_pattern = _DIRECT_PDF_ROW_STOPS[metric]
    rows = []
    for page_no, page in enumerate(pages, start=1):
        text = re.sub(r"\s+", " ", page)
        matches = list(pattern.finditer(text))
        for index, match in enumerate(matches):
            if re.search(r"adjusted\s+for|purchasing\s+power|per\s+employee", match.group(), re.I):
                continue
            later = [item.start() for item in matches[index + 1:]]
            stop = stop_pattern.search(text, match.end())
            boundaries = later + ([stop.start()] if stop else [])
            end = min(boundaries) if boundaries else len(text)
            segment = text[match.end():end]
            row_context = text[match.start():end]
            evidence = re.sub(r"\s+", " ", text[match.start():min(end, match.start() + 520)]).strip()
            rows.append((page_no, segment, row_context, evidence))

    for row_record in rows:
        page_no, segment, row_context, evidence = row_record
        if metric == "Women's Share of Wages":
            values = _pdf_number_tokens(segment)
            if values:
                return PdfMetricValue(values[0], page_no, evidence, "%")
            if _explicitly_not_reported(segment):
                return PdfMetricValue(None, page_no, evidence, "%", "not_reported")
            continue

        denominator = _revenue_denominator_multiplier(segment)
        multiplier = _source_intensity_multiplier(metric, segment)
        values = _pdf_number_tokens(segment)
        if (multiplier is None and metric == "Waste Intensity per INR crore"
                and denominator is not None and values):
            printed_value = values[0]
            corroborated_unit = False
            for other_record in rows:
                if other_record is row_record:
                    continue
                _, other_segment, _, _ = other_record
                other_values = _pdf_number_tokens(other_segment)
                if (other_values
                        and math.isclose(other_values[0], printed_value, rel_tol=0.005, abs_tol=1e-12)
                        and _source_numerator_multiplier(metric, other_segment) is not None):
                    corroborated_unit = True
                    break
            if corroborated_unit:
                multiplier = denominator
        if multiplier is not None and values:
            return PdfMetricValue(values[0] * multiplier, page_no, evidence, row_context)
        if _explicitly_not_reported(segment) and multiplier is not None:
            return PdfMetricValue(None, page_no, evidence, row_context, "not_reported")
    return None


def pdf_metric_value(pages: List[str], metric: str) -> Optional[PdfMetricValue]:
    """Read a metric value from its labeled PDF row and convert it to the canonical metric unit."""
    if metric in _DIRECT_PDF_ROWS:
        return _direct_pdf_metric_value(pages, metric)
    if metric == "Occupational Health and Safety System":
        pattern = re.compile(
            r"whether\s+an\s+occupational\s+health\s+and\s+safety\s+management\s+system"
            r".{0,180}?(?:implemented|established)", re.I
        )
        for page_no, text in enumerate(pages, start=1):
            match = pattern.search(text)
            if not match:
                continue
            answer_text = text[match.end():match.end() + 260]
            answer_text = re.sub(r"\(\s*yes\s*/\s*no\s*\)", " ", answer_text, flags=re.I)
            answer_text = re.sub(r"\bif\s+yes\b[^?.]{0,180}[?.]", " ", answer_text, flags=re.I)
            answer = re.search(r"\b(yes|no)\b", answer_text, re.I)
            if answer:
                value = 1.0 if answer.group(1).lower() == "yes" else 0.0
                evidence = re.sub(r"\s+", " ", text[match.start():match.end() + 260]).strip()[:420]
                return PdfMetricValue(value, page_no, evidence, "Yes/No")
        return None
    if metric == "Scope 1 and 2 Emissions":
        components = []
        for scope in (1, 2):
            label = re.compile(rf"total scope {scope} emissions\b", re.I)
            found = None
            for page_no, text in enumerate(pages, start=1):
                lines = text.splitlines()
                for index, line in enumerate(lines):
                    if label.search(line):
                        value = _following_number(lines, index)
                        if value is not None:
                            excerpt = " ".join(lines[index:index + 5])
                            found = PdfMetricValue(value, page_no, re.sub(r"\s+", " ", excerpt)[:300])
                            break
                if found is not None:
                    break
            if found is None:
                return None
            components.append(found)
        if components[0].page != components[1].page:
            return None
        evidence = f"Scope 1: {components[0].evidence}; Scope 2: {components[1].evidence}"
        return PdfMetricValue(sum(item.value for item in components), components[0].page, evidence[:500])

    pattern = _PDF_ROW_LABELS.get(metric)
    if pattern is None:
        return None
    for page_no, text in enumerate(pages, start=1):
        lines = text.splitlines()
        if metric == "Total Waste Generated" and not re.search(r"total waste generated\s*\(in metric tonnes\)", text, re.I):
            continue
        for index, line in enumerate(lines):
            if not pattern.search(line):
                continue
            value = _following_number(lines, index, allow_energy_unit=metric == "Total Energy Consumption")
            if value is None:
                continue
            excerpt = " ".join(lines[index:index + 7])
            value *= _unit_multiplier(metric, excerpt)
            return PdfMetricValue(value, page_no, re.sub(r"\s+", " ", excerpt)[:400])
    return None


def power_of_ten_scale(xbrl_value: Optional[float], pdf_value: Optional[float]) -> Optional[float]:
    """Return the XBRL multiplier that aligns with PDF within 0.5%, or None."""
    if xbrl_value is None or pdf_value is None or pdf_value == 0:
        return None
    ratio = xbrl_value / pdf_value
    if ratio <= 0 or not math.isfinite(ratio):
        return None
    exponent = round(math.log10(ratio))
    if math.isclose(ratio, 10.0 ** exponent, rel_tol=0.005):
        return 10.0 ** -exponent
    return None


def manual_unit_value(metric: str, value: float, unit: str) -> float:
    """Convert a manually transcribed PDF quantity to the application's canonical unit."""
    return value * _unit_multiplier(metric, unit)


def company_cross_checks(values: Dict[str, Optional[float]], employees: Optional[float]) -> Tuple[bool, str]:
    """Check independent physical ratios for any quantities available in this company record."""
    checks = []
    energy = values.get("Total Energy Consumption")
    emissions = values.get("Scope 1 and 2 Emissions")
    water = values.get("Total Water Consumption")
    if energy and emissions:
        checks.append(("tCO2e per kWh", emissions / (energy * 1e6), 1e-4, 2e-3))
    if employees and water:
        checks.append(("water KL per employee", water / employees, 0.05, 500))
    if employees and energy:
        checks.append(("energy kWh per employee", energy * 1e6 / employees, 20, 50000))
    failed = [f"{name}={value:.6g} outside [{low:g}, {high:g}]"
              for name, value, low, high in checks if not low <= value <= high]
    return not failed, "; ".join(failed)
