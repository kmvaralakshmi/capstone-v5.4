"""Download the latest N financial years (default 3) of BRSR XBRL + PDF for every company, one folder per company/year.

    python tools/fetch_filing_history.py                       # all companies, latest 3 years, XBRL + PDF
    python tools/fetch_filing_history.py --company TCS         # one company
    python tools/fetch_filing_history.py --years 3 --only xbrl # only XBRL (or --only pdf)
    python tools/fetch_filing_history.py --dry-run             # show what is missing, download nothing

Layout:  data/companies/<CODE>/<FY>/<CODE>_BRSR_<YYYY_YY>.xml  and  <CODE>_BR_<YY-YY>.pdf
Files already present (including your existing data/downloads/ files for the latest year) are never re-downloaded.

This is a thin driver around your existing tools: tools/discover_brsr_xbrl.py (NSE BRSR API) and
tools/download_brsr_reports.py (NSE announcements -> validation). Both are parametrised for the requested financial year here,
so their logic is unchanged. For earlier years the hand-curated FY2024-25 manifest URLs are NOT used (they point at the
latest report); only the NSE route is. A PDF is accepted for an earlier year only if that year is the one the document talks
about most (a FY2024-25 report also mentions 2023-24 as comparatives). Report: data/companies/filing_download_report.csv
"""
from __future__ import annotations

import argparse
import csv
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from esg_agents import filings  # noqa: E402


def fetch_xbrl(code: str, info: dict, fy: str, session, dx) -> dict:
    dx.TARGET_FINANCIAL_YEAR = fy                       # the discovery tool derives period / year pair / filing window from this
    dx.XDIR = filings.year_dir(code, fy)
    dx.XDIR.mkdir(parents=True, exist_ok=True)
    row = dx.discover(code, info, session)
    return {"kind": "xbrl", "status": row.get("status"), "file": row.get("path", ""), "detail": str(row.get("detail", ""))[:300]}


def fetch_pdf(code: str, company: dict, fy: str, dl) -> dict:
    out_dir = filings.year_dir(code, fy)
    out_dir.mkdir(parents=True, exist_ok=True)
    start = filings.fy_start(fy)
    pats = [dl.normalize_text(p) for p in filings.fy_patterns(fy)]

    def validate_fy(text, _company):
        norm = dl.normalize_text(text)
        hit = next((p for p in pats if p in norm), None)
        if not hit:
            return False, f"FY {fy} could not be confirmed"
        dom = filings.dominant_fy(text)
        if dom not in (None, fy):                         # the document is mostly about another year
            return False, f"document is mostly about FY {dom}, not FY {fy}"
        return True, f"FY {fy} matched: {hit}"

    def search_fy(path):
        try:
            from pypdf import PdfReader
            for page in PdfReader(str(path)).pages:
                norm = dl.normalize_text(page.extract_text() or "")
                if any(p in norm for p in pats):
                    return True
        except Exception:
            return False
        return False

    dl.TARGET_FY = fy
    dl.OUTPUT_DIR = out_dir
    dl.AUDIT_LOG = filings.COMPANIES_DIR / "brsr_download_log.csv"
    dl.NSE_DISCOVERY_FROM, dl.NSE_DISCOVERY_TO = f"01-04-{start + 1}", f"31-10-{start + 1}"
    dl.canonical_path = lambda c: out_dir / f"{c}_BR_{filings.fy_short(fy)}.pdf"
    dl.validate_financial_year = validate_fy
    dl.search_document_for_financial_year = search_fy
    dl.ensure_audit_log()
    latest = fy == filings.fy_list()[0]
    cfg = dict(company)
    if not latest:                                        # manifest URLs are for the latest year only
        cfg["sources"] = [{"priority": 1, "name": "NSE", "url": "AUTO"}]
        cfg["financial_year"] = fy
    result = dl.process_company(code, cfg)
    p = filings.pdf_path(code, fy)
    return {"kind": "pdf", "status": result, "file": str(p.relative_to(ROOT)) if p else "", "detail": ""}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--company", help="one company code, e.g. TCS")
    ap.add_argument("--years", type=int, default=filings.FILING_YEARS, help="latest N financial years (default 3)")
    ap.add_argument("--fy", help="only this financial year, e.g. 2023-24 (used by Agent 0)")
    ap.add_argument("--only", choices=["xbrl", "pdf"])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--delay", type=float, default=1.5, help="seconds between NSE requests")
    a = ap.parse_args()

    from esg_agents.common import COMPANIES
    codes = [a.company.upper()] if a.company else list(COMPANIES)
    fys = [filings.fy_label(filings.fy_start(a.fy))] if a.fy else filings.fy_list(n=a.years)
    print(f"Financial years: {', '.join(fys)} | companies: {len(codes)} | target folder: {filings.COMPANIES_DIR}")
    todo = []
    for code in codes:
        for fy in fys:
            for kind, have in (("xbrl", filings.xbrl_path(code, fy)), ("pdf", filings.pdf_path(code, fy))):
                if (a.only in (None, kind)) and have is None:
                    todo.append((code, fy, kind))
    print(f"Missing files: {len(todo)}")
    if a.dry_run or not todo:
        for t in todo[:200]:
            print("  missing:", *t)
        return 0

    import requests
    import tools.discover_brsr_xbrl as dx
    infos = dict(dx.get_companies())
    session = requests.Session()
    session.headers.update(dx.HEADERS)
    dl = None
    if any(k == "pdf" for _, _, k in todo):
        import tools.download_brsr_reports as dl
    report = []
    for i, (code, fy, kind) in enumerate(todo, 1):
        print(f"\n[{i}/{len(todo)}] {code} FY{fy} {kind}")
        try:
            if kind == "xbrl":
                res = fetch_xbrl(code, infos.get(code, {}), fy, session, dx)
            else:
                company = dl.BRSR_MANIFEST.get(code)
                if company is None:
                    res = {"kind": "pdf", "status": "no_manifest_entry", "file": "", "detail": "company is not in tools/brsr_manifest.py"}
                else:
                    res = fetch_pdf(code, company, fy, dl)
        except KeyboardInterrupt:
            print("interrupted")
            break
        except Exception as exc:
            res = {"kind": kind, "status": "error", "file": "", "detail": f"{type(exc).__name__}: {exc}"}
        report.append({"company_code": code, "financial_year": fy, **res})
        print(f"  -> {res['status']} {res['file']}")
        time.sleep(a.delay)
    out = filings.COMPANIES_DIR / "filing_download_report.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    new = not out.exists()
    with out.open("a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["company_code", "financial_year", "kind", "status", "file", "detail"])
        if new:
            w.writeheader()
        w.writerows(report)
    print(f"\nReport: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
