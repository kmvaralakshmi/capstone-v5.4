"""BRSR Core KPI extraction (v5.6): the metrics added on top of the original 23.

Every KPI is read from named concepts of the SEBI BRSR XBRL taxonomy (2025-05-31) - nothing is estimated and nothing
is defaulted. A KPI whose inputs are missing is returned as None with a note. Each KPI is a small function
`fn(filing, sc, py)` -> dict | None where `py=True` asks for the prior-year value (used for the year-over-year trend).

Which KPIs are *scored*, their direction and anchors live in config/anchors.json (calibrated from the cohort by
tools/calibrate_anchors.py); this module only knows where each number comes from.

BRSR Core attribute (SEBI circular of 12-Jul-2023) is recorded per KPI so the dashboard can group by it.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from .xbrl import Fact, XbrlFiling, truthy

# kWh / KL / tonne conversion tables live in metrics.py; imported lazily to avoid a circular import
_ATTR_GHG, _ATTR_WATER, _ATTR_ENERGY = "GHG footprint", "Water footprint", "Energy footprint"
_ATTR_CIRC, _ATTR_WELL = "Embracing circularity", "Employee well-being and safety"
_ATTR_GENDER, _ATTR_INCL = "Gender diversity", "Inclusive development"
_ATTR_FAIR, _ATTR_OPEN = "Fairness to customers and suppliers", "Open-ness of business"
_ATTR_GOV = "Governance and ethics"


_LEGACY_FAMILY = ("energy", "water", "waste")      # index of _tables(): kWh / KL / tonne conversion tables


def _c(ctx: str, py: bool) -> str:
    """Current-year context -> prior-year context."""
    if not py:
        return ctx
    return "DPYMain" if ctx == "DCYMain" else ctx + "_PY"


def _val(filing: XbrlFiling, concept: str, ctx: str = "DCYMain", py: bool = False) -> Optional[float]:
    f = filing.get(concept, _c(ctx, py))
    return f.value if f is not None and f.value is not None else None


def _vals(filing: XbrlFiling, prefix: str, ctx_regex: str) -> List[Fact]:
    return [f for f in filing.find_prefix(prefix, ctx_regex) if f.value is not None]


def _res(value: Optional[float], concept: str = "", context: str = "", raw: str = "", derived: bool = True,
         inputs: Optional[List[str]] = None, note: str = "", ambiguous: bool = False) -> Dict[str, Any]:
    return {"value": value, "concept": concept, "context": context, "raw": raw, "derived": derived,
            "inputs": inputs or [], "note": note, "ambiguous": ambiguous}


def _none(note: str) -> Dict[str, Any]:
    return _res(None, note=note)


# ----------------------------------------------------------------------- unit helpers (shared tables in metrics.py)
def _tables():
    from . import metrics as m
    return m._ENERGY_TO_KWH, m._WATER_TO_KL, m._MASS_TO_T, m._unit_key


def _converted(filing: XbrlFiling, concept: str, table_idx: int, ctx: str = "DCYMain", py: bool = False) -> Optional[float]:
    """Numeric fact converted to kWh (0) / KL (1) / tonnes (2) using the unit label of the fact itself."""
    tabs = _tables()
    f = filing.get(concept, _c(ctx, py))
    if f is None or f.value is None:
        return None
    key = tabs[3](filing, f, _LEGACY_FAMILY[table_idx])     # family only matters for original-taxonomy "pure" facts
    table = tabs[table_idx]
    return f.value * table[key] if key in table else None


def _revenue(filing: XbrlFiling, sc: Dict[str, float], py: bool) -> Optional[float]:
    from .metrics import _revenue_inr
    r = _revenue_inr(filing, "DPYMain" if py else "DCYMain")
    return r.value * sc["revenue"] if r else None


def _pct(num: Optional[float], den: Optional[float]) -> Optional[float]:
    if num is None or den is None or den <= 0:
        return None
    return num / den * 100.0


# =================================================================== ENVIRONMENTAL
def energy_per_crore(filing, sc, py=False):
    tot = _converted(filing, "TotalEnergyConsumedFromRenewableAndNonRenewableSources", 0, py=py)
    rv = _revenue(filing, sc, py)
    if tot is None or not rv:
        return _none("needs total energy and revenue")
    return _res(tot * sc["energy"] / (rv / 1e7), "TotalEnergy / RevenueFromOperations", "DCYMain",
                inputs=["TotalEnergyConsumedFromRenewableAndNonRenewableSources", "RevenueFromOperations"])


def water_per_crore(filing, sc, py=False):
    w = _converted(filing, "TotalVolumeOfWaterConsumption", 1, py=py)
    rv = _revenue(filing, sc, py)
    if w is None or not rv:
        return _none("needs water consumption and revenue")
    return _res(w * sc["water"] / (rv / 1e7), "TotalVolumeOfWaterConsumption / RevenueFromOperations", "DCYMain",
                inputs=["TotalVolumeOfWaterConsumption", "RevenueFromOperations"])


def waste_per_crore(filing, sc, py=False):
    w = _converted(filing, "TotalWasteGenerated", 2, py=py)
    rv = _revenue(filing, sc, py)
    if w is None or not rv:
        return _none("needs waste generated and revenue")
    return _res(w * sc["waste"] / (rv / 1e7), "TotalWasteGenerated / RevenueFromOperations", "DCYMain",
                inputs=["TotalWasteGenerated", "RevenueFromOperations"])


def renewable_electricity(filing, sc, py=False):
    r = _converted(filing, "TotalElectricityConsumptionFromRenewableSources", 0, py=py)
    n = _converted(filing, "TotalElectricityConsumptionFromNonRenewableSources", 0, py=py)
    v = _pct(r, (r or 0) + (n or 0)) if r is not None and n is not None else None
    if v is None:
        return _none("electricity consumption (renewable and non-renewable) not both reported")
    return _res(v, "ElectricityFromRenewable / (Renewable + NonRenewable)", "DCYMain",
                inputs=["TotalElectricityConsumptionFromRenewableSources", "TotalElectricityConsumptionFromNonRenewableSources"])


def _discharge_facts(filing: XbrlFiling, ctx: str):
    """(untreated facts, treated facts, legacy?) of the water discharged in `ctx`.

    Current taxonomy: unchanged - every WaterDischargeTo* fact, split on the exact suffixes WithOutTreatment / WithTreatment.
    Original taxonomy (FY2022-23): the third-party destination is named WaterDischargeBySentToThirdParties* and 'Without'
    is written 'WithoutTreatment', so both spellings and both prefixes are read; the parts must add up to the filing's own
    TotalWaterDischargedInKilolitres or the breakdown is rejected (a partial discharge table is never scored)."""
    facts = [f for f in filing.find_prefix("WaterDischargeTo", "^" + ctx + "$") if f.value is not None]
    if not filing.is_legacy_taxonomy:
        return ([f for f in facts if f.concept.endswith("WithOutTreatment")],
                [f for f in facts if f.concept.endswith("WithTreatment")], False)
    facts += [f for f in filing.find_prefix("WaterDischargeBy", "^" + ctx + "$") if f.value is not None]
    low = [(f, f.concept.lower()) for f in facts]
    return ([f for f, c in low if c.endswith("withouttreatment")], [f for f, c in low if c.endswith("withtreatment")], True)


def untreated_discharge(filing, sc, py=False):
    ctx = _c("DCYMain", py)
    without, treated, legacy = _discharge_facts(filing, ctx)
    if not (without or treated):
        return _none("water discharge by destination not reported")
    tabs = _tables()

    def kl(f):
        k = tabs[3](filing, f, "water")
        return f.value * tabs[1][k] if k in tabs[1] else None
    wo = [kl(f) for f in without]
    wt = [kl(f) for f in treated]
    if any(x is None for x in wo + wt):
        return _none("unrecognised unit on a water-discharge fact")
    total = sum(wo) + sum(wt)
    if legacy:
        declared = _converted(filing, "TotalWaterDischargedInKilolitres", 1, py=py)
        if declared is not None and abs(total - declared) > 0.005 * max(declared, 1.0):
            return _none(f"discharge breakdown ({total:g}) does not add up to the reported total ({declared:g})")
    if total <= 0:
        return _res(0.0, "WaterDischargeTo*", ctx, note="no water discharged (zero-liquid-discharge)", inputs=["WaterDischargeTo*"])
    return _res(sum(wo) / total * 100.0, "WaterDischargeTo*WithOutTreatment / total discharge", ctx, inputs=["WaterDischargeTo*"])


def _waste_share(parts: List[str]):
    def fn(filing, sc, py=False):
        tot = _converted(filing, "TotalWasteGenerated", 2, py=py)
        got = [_converted(filing, p, 2, py=py) for p in parts]
        if tot is None or tot <= 0 or all(g is None for g in got):
            return _none("needs total waste and the waste categories")
        return _res(sum(g or 0.0 for g in got) / tot * 100.0, " + ".join(parts) + " / TotalWasteGenerated", "DCYMain",
                    inputs=parts + ["TotalWasteGenerated"])
    return fn


hazardous_share = _waste_share(["OtherHazardousWaste", "BioMedicalWaste", "BatteryWaste", "RadioactiveWaste"])
plastic_ewaste_share = _waste_share(["PlasticWaste", "EWaste"])
landfill_share = _waste_share(["WasteDisposedByLandfilling"])
recycled_reused_share = _waste_share(["WasteRecoveredThroughRecycled", "WasteRecoveredThroughReUsed"])


_TCO2E_TEXT = re.compile(r"(?:tonnes?|tons?)\s+of\s*co\s*2|\bt\s*co\s*2\s*e?\b", re.I)


def _scope3(filing: XbrlFiling, py: bool = False) -> Optional[float]:
    """Total Scope 3 emissions (tCO2e) or None.

    Current taxonomy: the numeric fact, as before. Original taxonomy: TotalScope3Emissions is written WITHOUT a unitRef, so it
    is not a numeric fact to the parser. Its number is accepted only when the filer's own sibling fact
    UnitOfTotalScope3Emissions says tonnes of CO2 equivalent (that declaration covers both reporting columns)."""
    v = _val(filing, "TotalScope3Emissions", py=py)
    if v is not None or not filing.is_legacy_taxonomy:
        return v
    n = filing.unitless_number("TotalScope3Emissions", _c("DCYMain", py))
    unit = filing.text_fact("UnitOfTotalScope3Emissions", "DCYMain")
    return n if (n is not None and unit and _TCO2E_TEXT.search(unit)) else None


def scope3_disclosed(filing, sc, py=False):
    if py:
        return _none("")
    v = _scope3(filing)
    return _res(1.0 if (v is not None and v > 0) else 0.0, "TotalScope3Emissions", "DCYMain",
                raw="" if v is None else str(v), derived=False,
                note="" if v else "Scope 3 emissions not disclosed (voluntary in BRSR)")


def scope3_value(filing, sc, py=False):
    v = _scope3(filing, py)
    return _res(v, "TotalScope3Emissions", "DCYMain", derived=False, note="" if v is not None else "Scope 3 not disclosed")


def env_law_compliance(filing, sc, py=False):
    return _flag(filing, "IsTheEntityCompliantWithTheApplicableEnvironmentalLaw", py)


def env_data_assurance(filing, sc, py=False):
    """Share of the environmental KPI blocks (energy, water, discharge, waste, GHG...) with external assurance."""
    if py:
        return _none("")
    answers = []
    for f in filing.facts:
        if f.context == "DCYMain" and "IndependentAssessmentOrEvaluationOrAssuranceHasBeenCarriedOutByAnExternalAgencyFor" in f.concept:
            b = _yes(f.text)
            if b is not None:
                answers.append(1.0 if b else 0.0)
    if not answers:
        return _none("external-assurance questions not answered")
    return _res(sum(answers) / len(answers) * 100.0, "IndependentAssessmentOrAssuranceCarriedOutByExternalAgencyFor*", "DCYMain",
                inputs=[f"{len(answers)} yes/no answers"])


def sustainably_sourced(filing, sc, py=False):
    v = _val(filing, "PercentageOfInputsWereSourcedSustainably", py=py)
    return _res(None if v is None else v * 100.0, "PercentageOfInputsWereSourcedSustainably", "DCYMain", derived=False,
                note="" if v is not None else "sustainable sourcing share not reported")


def water_withdrawal(filing, sc, py=False):
    v = _converted(filing, "TotalVolumeOfWaterWithdrawal", 1, py=py)
    return _res(None if v is None else v * sc["water"], "TotalVolumeOfWaterWithdrawal", "DCYMain", derived=False,
                note="" if v is not None else "water withdrawal not reported")


# ============================================================ flags (yes/no questions)
def _flag(filing: XbrlFiling, concept: str, py: bool = False, ctx: str = "DCYMain", prefix: bool = False):
    if py:
        return _none("")
    if prefix:
        hit = next(iter(filing.find_prefix(concept, "^" + ctx + "$")), None)
        t = hit.text if hit else None
    else:
        t = filing.text_fact(concept, ctx)
    b = _yes(t)
    return _res(None if b is None else (1.0 if b else 0.0), concept, ctx, raw=t or "", derived=False,
                note="" if b is not None else "question not answered in XBRL")


def _yes(text: Optional[str]) -> Optional[bool]:
    """'Yes', 'Yes assurance', 'Yes assessment' -> True; 'No' -> False; anything else -> None (not answered)."""
    b = truthy(text)
    if b is not None or not text:
        return b
    t = text.strip().lower()
    return True if t.startswith("yes") else False if t.startswith("no") else None


def accessible_premises(filing, sc, py=False):
    return _flag(filing, "AreThePremisesOrOfficesOfTheEntityAccessibleToDifferentlyAbledEmployeesAndWorkers", py)


def equal_opportunity_policy(filing, sc, py=False):
    return _flag(filing, "DoesTheEntityHaveAnEqualOpportunityPolicyAsPerTheRightsOfPersonsWithDisabilitiesAct2016", py)


def ohs_management_system(filing, sc, py=False):
    return _flag(filing, "WhetherAnOccupationalHealthAndSafetyManagementSystemHasBeenImplementedByTheEntity", py)


def brsr_core_assurance(filing, sc, py=False):
    """1.0 = independent assurance of BRSR Core, 0.5 = assessment only, 0 = none."""
    if py:
        return _none("")
    c = "WhetherTheCompanyHasUndertakenAssessmentOrAssuranceOfTheBRSRCore"
    t = filing.text_fact(c)
    b = _yes(t)
    if b is None:
        return _none("BRSR Core assurance question not answered in XBRL")
    v = 0.0 if not b else 0.5 if "assessment" in (t or "").lower() else 1.0
    return _res(v, c, "DCYMain", raw=t or "", derived=False)


def coi_process(filing, sc, py=False):
    return _flag(filing, "DoesTheEntityHaveProcessesInPlaceToAvoidOrManageConflictOfInterestsInvolvingMembersOfTheBoard", py)


def board_approved_policies(filing, sc, py=False):
    if py:
        return _none("")
    answers = []
    for p in range(1, 10):
        t = filing.text_fact("HasThePolicyBeenApprovedByTheBoard", f"D_Principle{p}")
        b = _yes(t)
        if b is not None:
            answers.append(1.0 if b else 0.0)
    if not answers:
        return _none("board-approval question not answered")
    return _res(sum(answers) / len(answers) * 100.0, "HasThePolicyBeenApprovedByTheBoard", "D_Principle1..9",
                derived=True, inputs=[f"{len(answers)} principles answered"])


# ======================================================================== SOCIAL
_GENDERS = ("Male", "Female", "OtherGender")


def _weighted_coverage(filing: XbrlFiling, benefit: str, genders=_GENDERS, py: bool = False) -> Optional[Tuple[float, str]]:
    """Share of permanent employees covered by a benefit, weighting each gender's coverage by its headcount."""
    num = den = 0.0
    used = []
    for g in genders:
        cov = filing.get("PercentageOfWellBeingOfEmployeesOrWorkers",
                         _c(f"D_{g}_{benefit}_PermanentEmployees_Table1A", py))
        hc = filing.get("NumberOfEmployeesOrWorkersIncludingDifferentlyAbled",
                        _c(f"D_{g}_PermanentEmployees_TableA", py))
        if cov is None or cov.value is None:
            continue
        w = hc.value if (hc is not None and hc.value is not None) else None
        if w is None:
            if len(genders) == 1:
                return cov.value * 100.0, cov.context
            continue
        num += cov.value * w
        den += w
        used.append(cov.context)
    return (num / den * 100.0, ";".join(used)) if den > 0 else None


def _coverage_fn(benefit: str, genders=_GENDERS):
    def fn(filing, sc, py=False):
        r = _weighted_coverage(filing, benefit, genders, py)
        if r is None:
            return _none(f"{benefit} coverage not reported")
        return _res(r[0], "PercentageOfWellBeingOfEmployeesOrWorkers", r[1], derived=len(genders) > 1,
                    inputs=["PercentageOfWellBeingOfEmployeesOrWorkers", "NumberOfEmployeesOrWorkersIncludingDifferentlyAbled"])
    return fn


health_cover = _coverage_fn("HealthInsurance")
accident_cover = _coverage_fn("AccidentInsurance")
maternity_cover = _coverage_fn("MaternityBenefits", ("Female",))
paternity_cover = _coverage_fn("PaternityBenefits", ("Male",))


def fatalities(filing, sc, py=False):
    e = _val(filing, "NumberOfFatalities", "D_Employees", py)
    w = _val(filing, "NumberOfFatalities", "D_Workers", py)
    if e is None and w is None:
        return _none("fatalities not reported")
    return _res((e or 0.0) + (w or 0.0), "NumberOfFatalities", "D_Employees+D_Workers", derived=True,
                inputs=["NumberOfFatalities"])


def injuries_per_1000(filing, sc, py=False):
    inj = _val(filing, "TotalRecordableWorkRelatedInjuries", "D_Employees", py)
    emp = _val(filing, "NumberOfEmployeesOrWorkersIncludingDifferentlyAbled", "D_Gender_PermanentEmployees_TableA", py)
    if inj is None or not emp:
        return _none("needs recordable injuries and permanent employee count")
    return _res(inj / emp * 1000.0, "TotalRecordableWorkRelatedInjuries / permanent employees", "D_Employees",
                inputs=["TotalRecordableWorkRelatedInjuries", "NumberOfEmployeesOrWorkersIncludingDifferentlyAbled"])


def women_wage_share(filing, sc, py=False):
    v = _pct(_val(filing, "GrossWagesPaidToFemale", py=py), _val(filing, "TotalWagesPaid", py=py))
    if v is None:
        return _none("needs gross wages paid to females and total wages paid")
    return _res(v, "GrossWagesPaidToFemale / TotalWagesPaid", "DCYMain", inputs=["GrossWagesPaidToFemale", "TotalWagesPaid"])


def gender_pay_ratio(filing, sc, py=False):
    if py:
        return _none("")
    c = "MedianOfRemunerationOrSalaryOrWagesOfEmployeesOtherThanBodAndKMP"
    f, m = _val(filing, c, "D_Female_p5"), _val(filing, c, "D_Male_p5")
    if not f or not m or m <= 0:
        return _none("median remuneration of female and male employees not both reported")
    return _res(f / m, c + " (female / male)", "D_Female_p5/D_Male_p5", inputs=[c])


def nonmetro_wages(filing, sc, py=False):
    parts = {k: _val(filing, "DiscloseWagesPaidToPersonsEmployed", f"D_{k}", py) for k in ("Rural", "SemiUrban", "Urban", "Metropolitan")}
    if any(v is None for v in parts.values()):
        return _none("wages by location class not fully reported")
    total = sum(parts.values())
    if total <= 0:
        return _none("wages by location class are zero")
    return _res((total - parts["Metropolitan"]) / total * 100.0, "DiscloseWagesPaidToPersonsEmployed (non-metropolitan / all)",
                "D_Rural+D_SemiUrban+D_Urban / D_*", inputs=["DiscloseWagesPaidToPersonsEmployed"])


def _fraction_fn(concept_prefix: str, label: str):
    def fn(filing, sc, py=False):
        ctx = _c("DCYMain", py)
        hit = next(iter(_vals(filing, concept_prefix, "^" + ctx + "$")), None)
        return _res(None if hit is None else hit.value * 100.0, concept_prefix, ctx, raw=hit.text if hit else "", derived=False,
                    note="" if hit is not None else f"{label} not reported")
    return fn


msme_sourcing = _fraction_fn("PercentageOfDirectlySourcedFromMSMEsOrSmallProducers", "MSME / small-producer sourcing")
district_sourcing = _fraction_fn("PercentageOfSourcedDirectlyFromWithinTheDistrictAndNeighbouringDistric", "local sourcing")
hs_assessed = _fraction_fn("PercentageOfHealthAndSafetyPracticesOfYourPlantsAndOfficesThatWereAsse", "health & safety assessment")
vc_hs_assessed = _fraction_fn("PercentageOfHealthAndSafetyPracticesOfValueChainPartnersP3", "value-chain safety assessment")


def data_breaches(filing, sc, py=False):
    v = _val(filing, "NumberOfInstancesOfDataBreachesAlongWithImpact", py=py)
    return _res(v, "NumberOfInstancesOfDataBreachesAlongWithImpact", "DCYMain", derived=False,
                note="" if v is not None else "data breaches not reported")


def complaints_pending_share(filing, sc, py=False):
    rec = sum(f.value for f in _vals(filing, "ConsumerComplaintsReceivedDuringTheYear", r"^D_[A-Za-z]+$"))
    pen = sum(f.value for f in _vals(filing, "ConsumerComplaintsPendingResolutionAtEndOfYear", r"^I_[A-Za-z]+$"))
    if py:
        return _none("")
    if rec <= 0:
        return _none("no consumer complaints received (share undefined)")
    return _res(min(pen, rec) / rec * 100.0, "ConsumerComplaintsPending / ConsumerComplaintsReceived", "D_*/I_*",
                inputs=["ConsumerComplaintsReceivedDuringTheYear", "ConsumerComplaintsPendingResolutionAtEndOfYear"])


def complaints_received(filing, sc, py=False):
    if py:
        return _none("")
    facts = _vals(filing, "ConsumerComplaintsReceivedDuringTheYear", r"^D_[A-Za-z]+$")
    return _res(sum(f.value for f in facts) if facts else None, "ConsumerComplaintsReceivedDuringTheYear", "D_*", derived=True,
                note="" if facts else "consumer complaints not reported")


def posh_per_1000(filing, sc, py=False):
    n = _val(filing, "TotalComplaintsReportedUnderSexualHarassmentOfWomenAtWorkplace", py=py)
    emp = _val(filing, "NumberOfEmployeesOrWorkersIncludingDifferentlyAbled", "D_Gender_PermanentEmployees_TableA", py)
    if n is None or not emp:
        return _none("needs POSH complaints and permanent employee count")
    return _res(n / emp * 1000.0, "TotalComplaintsReportedUnderSexualHarassment / permanent employees", "DCYMain",
                inputs=["TotalComplaintsReportedUnderSexualHarassmentOfWomenAtWorkplace"])


# ===================================================================== GOVERNANCE
def _amount_share(num: str, den: str, label: str):
    def fn(filing, sc, py=False):
        v = _pct(_val(filing, num, py=py), _val(filing, den, py=py))
        if v is None:
            return _none(f"needs {label}")
        return _res(v, f"{num} / {den}", "DCYMain", inputs=[num, den])
    return fn


rpt_purchases = _amount_share("AmountOfPurchasesFromRelatedParties", "AmountOfTotalPurchasesForShareOfRelatedPartyTransactions", "related-party purchases and total purchases")
rpt_sales = _amount_share("AmountOfSalesToRelatedParties", "AmountOfTotalSalesForShareOfRelatedPartyTransactions", "related-party sales and total sales")
rpt_loans = _amount_share("AmountOfLoansAndAdvancesGivenToRelatedParties", "AmountOfTotalLoansAndAdvances", "related-party loans and total loans")
rpt_investments = _amount_share("AmountOfInvestmentsInRelatedParties", "AmountOfTotalInvestments", "related-party investments and total investments")
dealer_concentration = _amount_share("AmountOfSalesToTopTenDealersOrDistributors", "AmountOfTotalSalesToDealersOrDistributors", "top-10 dealer sales and total dealer sales")
trading_concentration = _amount_share("AmountOfPurchasesFromTopTenTradingHouses", "AmountOfTotalPurchasesFromTradingHouses", "top-10 trading-house purchases and total")


def _awareness(segment: str):
    def fn(filing, sc, py=False):
        if py:
            return _none("")
        v = _val(filing, "PercentageOfPersonsInRespectiveCategoryCoveredByTheAwarenessProgrammes", f"D_{segment}")
        return _res(None if v is None else min(v, 1.0) * 100.0, "PercentageOfPersonsInRespectiveCategoryCoveredByTheAwarenessProgrammes",
                    f"D_{segment}", derived=False, note="" if v is not None else "ethics-awareness coverage not reported")
    return fn


board_awareness = _awareness("BoardOfDirectorsSegment")
kmp_awareness = _awareness("KeyManagerialPersonnelSegment")
employee_awareness = _awareness("EmployeesOtherThanBoDAndKMPsSegment")


# =========================================================================== registry
# name -> (pillar, unit, BRSR Core attribute, extractor)
CORE_KPIS: Dict[str, Tuple[str, str, str, Callable]] = {
    # Environmental
    "Energy Intensity per INR crore": ("Environmental", "kWh/INR crore", _ATTR_ENERGY, energy_per_crore),
    "Water Intensity per INR crore": ("Environmental", "KL/INR crore", _ATTR_WATER, water_per_crore),
    "Waste Intensity per INR crore": ("Environmental", "tonnes/INR crore", _ATTR_CIRC, waste_per_crore),
    "Renewable Electricity Percentage": ("Environmental", "%", _ATTR_ENERGY, renewable_electricity),
    "Untreated Water Discharge Percentage": ("Environmental", "%", _ATTR_WATER, untreated_discharge),
    "Hazardous Waste Percentage": ("Environmental", "%", _ATTR_CIRC, hazardous_share),
    "Plastic and E-waste Percentage": ("Environmental", "%", _ATTR_CIRC, plastic_ewaste_share),
    "Landfill Disposal Percentage": ("Environmental", "%", _ATTR_CIRC, landfill_share),
    "Waste Recycled or Reused Percentage": ("Environmental", "%", _ATTR_CIRC, recycled_reused_share),
    "Scope 3 Emissions Disclosed": ("Environmental", "flag", _ATTR_GHG, scope3_disclosed),
    "Environmental Law Compliance": ("Environmental", "flag", _ATTR_GOV, env_law_compliance),
    "Environmental Data Assurance Coverage": ("Environmental", "%", _ATTR_GOV, env_data_assurance),
    "Scope 3 Emissions": ("Environmental", "tCO2e", _ATTR_GHG, scope3_value),
    "Sustainably Sourced Inputs Percentage": ("Environmental", "%", _ATTR_CIRC, sustainably_sourced),
    "Total Water Withdrawal": ("Environmental", "KL", _ATTR_WATER, water_withdrawal),
    # Social
    "Health Insurance Coverage": ("Social", "%", _ATTR_WELL, health_cover),
    "Accident Insurance Coverage": ("Social", "%", _ATTR_WELL, accident_cover),
    "Maternity Benefits Coverage": ("Social", "%", _ATTR_GENDER, maternity_cover),
    "Paternity Benefits Coverage": ("Social", "%", _ATTR_GENDER, paternity_cover),
    "Work-related Fatalities": ("Social", "count", _ATTR_WELL, fatalities),
    "Recordable Injuries per 1000 Employees": ("Social", "per 1,000 employees", _ATTR_WELL, injuries_per_1000),
    "Women's Share of Wages": ("Social", "%", _ATTR_GENDER, women_wage_share),
    "Gender Pay Ratio": ("Social", "female/male median", _ATTR_GENDER, gender_pay_ratio),
    "Non-metro Wages Percentage": ("Social", "%", _ATTR_INCL, nonmetro_wages),
    "MSME and Small Producer Sourcing": ("Social", "%", _ATTR_INCL, msme_sourcing),
    "Local District Sourcing": ("Social", "%", _ATTR_INCL, district_sourcing),
    "Health and Safety Assessment Coverage": ("Social", "%", _ATTR_WELL, hs_assessed),
    "Customer Data Breaches": ("Social", "count", _ATTR_FAIR, data_breaches),
    "Customer Complaints Pending Percentage": ("Social", "%", _ATTR_FAIR, complaints_pending_share),
    "Accessible Premises": ("Social", "flag", _ATTR_INCL, accessible_premises),
    "Equal Opportunity Policy": ("Social", "flag", _ATTR_INCL, equal_opportunity_policy),
    "Occupational Health and Safety System": ("Social", "flag", _ATTR_WELL, ohs_management_system),
    "Value Chain Safety Assessment": ("Social", "%", _ATTR_FAIR, vc_hs_assessed),
    "POSH Complaints per 1000 Employees": ("Social", "per 1,000 employees", _ATTR_GENDER, posh_per_1000),
    "Customer Complaints Received": ("Social", "count", _ATTR_FAIR, complaints_received),
    # Governance
    "Related-Party Purchases Percentage": ("Governance", "%", _ATTR_OPEN, rpt_purchases),
    "Related-Party Sales Percentage": ("Governance", "%", _ATTR_OPEN, rpt_sales),
    "Related-Party Loans Percentage": ("Governance", "%", _ATTR_OPEN, rpt_loans),
    "Related-Party Investments Percentage": ("Governance", "%", _ATTR_OPEN, rpt_investments),
    "Top-10 Dealer Sales Concentration": ("Governance", "%", _ATTR_FAIR, dealer_concentration),
    "Top-10 Trading-House Purchase Concentration": ("Governance", "%", _ATTR_FAIR, trading_concentration),
    "Board Ethics Awareness Coverage": ("Governance", "%", _ATTR_GOV, board_awareness),
    "KMP Ethics Awareness Coverage": ("Governance", "%", _ATTR_GOV, kmp_awareness),
    "Employee Ethics Awareness Coverage": ("Governance", "%", _ATTR_GOV, employee_awareness),
    "Board-Approved Policy Coverage": ("Governance", "%", _ATTR_GOV, board_approved_policies),
    "BRSR Core Assurance": ("Governance", "flag", _ATTR_GOV, brsr_core_assurance),
    "Conflict-of-Interest Process": ("Governance", "flag", _ATTR_GOV, coi_process),
}

CORE_UNITS: Dict[str, Tuple[str, str]] = {k: (v[0], v[1]) for k, v in CORE_KPIS.items()}

# attribute of the ORIGINAL metrics, so every metric (old and new) can be grouped by BRSR Core attribute
BRSR_ATTRIBUTE: Dict[str, str] = {
    "Renewable Energy Percentage": _ATTR_ENERGY, "Energy Intensity": _ATTR_ENERGY, "Total Energy Consumption": _ATTR_ENERGY,
    "GHG Intensity": _ATTR_GHG, "Scope 1 and 2 Emissions": _ATTR_GHG,
    "Water Intensity": _ATTR_WATER, "Total Water Consumption": _ATTR_WATER,
    "Waste Recovered Percentage": _ATTR_CIRC, "Total Waste Generated": _ATTR_CIRC,
    "Female Employees Percentage": _ATTR_GENDER, "Female Directors Percentage": _ATTR_GENDER,
    "Employee Turnover Rate": _ATTR_WELL, "Lost Time Injury Frequency Rate": _ATTR_WELL, "Employee Wellbeing Spend": _ATTR_WELL,
    "Human Rights Training Coverage": _ATTR_GOV, "Differently Abled Employees Percentage": _ATTR_INCL, "Total Employees": _ATTR_WELL,
    "Board and KMP Disciplinary Actions": _ATTR_OPEN, "Board and KMP Conflict of Interest Complaints": _ATTR_OPEN,
    "Anti-Corruption Policy": _ATTR_GOV, "Cybersecurity and Data Privacy Policy": _ATTR_FAIR,
    "Board Sustainability Committee": _ATTR_GOV, "Board Size": _ATTR_GOV,
    **{k: v[2] for k, v in CORE_KPIS.items()},
}


def extract_core(filing: XbrlFiling, sc: Dict[str, float], put: Callable[..., None]) -> None:
    """Extract every core KPI through `put` (the same recorder metrics.extract_all uses)."""
    for name, (_pillar, _unit, _attr, fn) in CORE_KPIS.items():
        try:
            cur = fn(filing, sc, False)
        except Exception as exc:                      # one malformed fact must never stop the other KPIs
            put(name, None, note=f"extraction error: {type(exc).__name__}")
            continue
        prior = None
        try:
            pr = fn(filing, sc, True)
            prior = pr["value"] if pr else None
        except Exception:
            prior = None
        put(name, cur["value"], concept=cur["concept"], context=cur["context"], raw=cur["raw"], derived=cur["derived"],
            inputs=cur["inputs"], prior=prior, note=cur["note"], ambiguous=cur["ambiguous"])
