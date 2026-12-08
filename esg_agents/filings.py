"""Per-company, per-financial-year filing folders (latest 3 years) and the helpers that find them.

    data/companies/<CODE>/<FY>/<CODE>_BRSR_<YYYY_YY>.xml     BRSR XBRL   (e.g. data/companies/TCS/2023-24/TCS_BRSR_2023_24.xml)
    data/companies/<CODE>/<FY>/<CODE>_BR_<YY-YY>.pdf         BRSR / annual-report PDF

Scoring always uses the TARGET financial year (common.TARGET_FY); earlier years feed the multi-year history.
For the target year the old flat folders (data/downloads/xbrl, data/downloads/brsr) are still read as a fallback, so
nothing already downloaded stops working. No import of esg_agents.common at import time (it creates folders).
"""
from __future__ import annotations

import os
import re
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
COMPANIES_DIR = ROOT / "data" / "companies"
LEGACY_XBRL = ROOT / "data" / "downloads" / "xbrl"
LEGACY_PDF = ROOT / "data" / "downloads" / "brsr"
FILING_YEARS = max(1, int(os.getenv("ESG_FILING_YEARS", "3")))


def _target() -> str:
    from .common import TARGET_FY
    return TARGET_FY


def fy_start(fy: str) -> int:
    m = re.match(r"\s*(20\d{2})", str(fy))
    if not m:
        raise ValueError(f"not a financial year: {fy!r}")
    return int(m.group(1))


def fy_label(start: int) -> str:
    return f"{start}-{(start + 1) % 100:02d}"


def fy_list(target: Optional[str] = None, n: Optional[int] = None) -> List[str]:
    """Latest n financial years, newest first: ['2024-25', '2023-24', '2022-23']."""
    s = fy_start(target or _target())
    return [fy_label(s - i) for i in range(n or FILING_YEARS)]


def fy_us(fy: str) -> str:                       # 2024-25 -> 2024_25  (XBRL file naming)
    return fy_label(fy_start(fy)).replace("-", "_")


def fy_short(fy: str) -> str:                    # 2024-25 -> 24-25    (PDF file naming)
    s = fy_start(fy)
    return f"{s % 100:02d}-{(s + 1) % 100:02d}"


def fy_period(fy: str) -> Tuple[str, str]:
    s = fy_start(fy)
    return f"{s}-04-01", f"{s + 1}-03-31"


def fy_patterns(fy: str) -> List[str]:
    """Phrases that name this financial year in a BRSR / annual report."""
    s = fy_start(fy)
    e, e2 = s + 1, (s + 1) % 100
    return [f"fy {s}-{e2:02d}", f"fy{s}-{e2:02d}", f"financial year {s}-{e2:02d}", f"financial year {s} {e2:02d}",
            f"financial year {s}-{e}", f"financial year {s} {e}", f"april 1 {s} to march 31 {e}",
            f"1 april {s} to 31 march {e}", f"1 april {s} to 31st march {e}", f"april {s} to march {e}",
            f"{s}-{e2:02d}", f"{s} {e}", f"year ended march 31 {e}", f"year ended march 31st {e}"]


_FY_TOKEN = re.compile(r"(?<!\d)(20\d{2})\s*[-\u2013/ ]\s*(20\d{2}|\d{2})(?!\d)")


def dominant_fy(text: str) -> Optional[str]:
    """The financial year a document talks about most. A FY2024-25 report also mentions 2023-24 (comparatives), so
    'contains the phrase' is not enough to tell the years apart: the most frequent year token decides."""
    counts: Counter = Counter()
    for a, b in _FY_TOKEN.findall(text or ""):
        a_i = int(a)
        b_i = int(b) if len(b) == 4 else (a_i // 100) * 100 + int(b)
        if b_i == a_i + 1:
            counts[fy_label(a_i)] += 1
    if not counts:
        return None
    top = counts.most_common()
    return top[0][0] if len(top) == 1 or top[0][1] > top[1][1] else None      # None = ambiguous tie


def year_dir(code: str, fy: str) -> Path:
    return COMPANIES_DIR / code / fy_label(fy_start(fy))


def xbrl_path(code: str, fy: Optional[str] = None) -> Optional[Path]:
    fy = fy or _target()
    d = year_dir(code, fy)
    if d.is_dir():
        hit = sorted(p for p in d.iterdir() if p.suffix.lower() in (".xml", ".xbrl") and p.stem.upper().startswith(code.upper() + "_"))
        if hit:
            return hit[0]
    if fy_label(fy_start(fy)) == fy_label(fy_start(_target())):          # legacy flat folder = target year only
        for pat in (f"{code}_BRSR_*.xml", f"{code}_*.xml"):
            hit = sorted(LEGACY_XBRL.glob(pat)) if LEGACY_XBRL.is_dir() else []
            if hit:
                return hit[0]
    return None


def pdf_path(code: str, fy: Optional[str] = None) -> Optional[Path]:
    fy = fy or _target()
    d = year_dir(code, fy)
    if d.is_dir():
        hit = sorted(d.glob(f"{code}_BR_*.pdf"))
        if hit:
            return hit[0]
    if fy_label(fy_start(fy)) == fy_label(fy_start(_target())):
        hit = sorted(LEGACY_PDF.glob(f"{code}_BR_*.pdf")) if LEGACY_PDF.is_dir() else []
        if hit:
            return hit[0]
    return None


def copy_legacy_to_company_folder(code: str) -> List[str]:
    """COPY (never move or overwrite) the old flat target-year files into data/companies/<CODE>/<FY>/. Originals stay."""
    import shutil
    fy = _target()
    copied: List[str] = []
    d = year_dir(code, fy)
    for legacy, suffixes in ((LEGACY_XBRL, (".xml", ".xbrl")), (LEGACY_PDF, (".pdf",))):
        if not legacy.is_dir():
            continue
        pats = (f"{code}_BRSR_*", f"{code}_*") if legacy is LEGACY_XBRL else (f"{code}_BR_*",)
        src = next((p for pat in pats for p in sorted(legacy.glob(pat)) if p.suffix.lower() in suffixes), None)
        if src is None:
            continue
        dst = d / src.name
        if not dst.exists():
            d.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied.append(str(dst))
    return copied


def _marker(code: str, fy: str) -> Path:
    return year_dir(code, fy) / ".not_available.json"


def recently_missing(code: str, fy: str) -> bool:
    """True if a download for this year already failed within ESG_HISTORY_RETRY_HOURS (default 24): do not hammer NSE every run."""
    import json
    import time
    try:
        hours = float(os.getenv("ESG_HISTORY_RETRY_HOURS", "24"))
        data = json.loads(_marker(code, fy).read_text(encoding="utf-8"))
        return hours > 0 and (time.time() - float(data.get("checked", 0))) < hours * 3600
    except (OSError, ValueError):
        return False


def mark_missing(code: str, fy: str) -> None:
    import json
    import time
    d = year_dir(code, fy)
    d.mkdir(parents=True, exist_ok=True)
    _marker(code, fy).write_text(json.dumps({"checked": time.time(), "note": "no filing could be downloaded"}), encoding="utf-8")


def inventory(codes: List[str], target: Optional[str] = None, n: Optional[int] = None) -> List[Dict[str, object]]:
    rows = []
    for code in codes:
        for fy in fy_list(target, n):
            x, p = xbrl_path(code, fy), pdf_path(code, fy)
            rows.append({"Company_Code": code, "Financial_Year": fy, "Status": "available" if (x or p) else "not available",
                         "XBRL": bool(x), "PDF": bool(p),
                         "XBRL_File": str(x.relative_to(ROOT)) if x else "", "PDF_File": str(p.relative_to(ROOT)) if p else ""})
    return rows
