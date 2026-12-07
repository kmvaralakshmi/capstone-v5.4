"""Copy (or move) the existing flat BRSR files into per-company / per-year folders.

    python tools/organize_filings.py              # preview
    python tools/organize_filings.py --apply      # copy data/downloads/{xbrl,brsr} files to data/companies/<CODE>/<FY>/
    python tools/organize_filings.py --apply --move

The pipeline already falls back to the flat folders for the latest year, so this step is optional but recommended:
it gives every company its own folder (data/companies/<CODE>/2024-25/...)."""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from esg_agents import filings  # noqa: E402


def plan():
    rows = []
    if filings.LEGACY_XBRL.is_dir():
        for p in sorted(filings.LEGACY_XBRL.iterdir()):
            m = re.match(r"^(.+?)_BRSR_(20\d{2})_(\d{2})\.(xml|xbrl)$", p.name, re.I)
            if m:
                rows.append((p, filings.year_dir(m.group(1).upper(), f"{m.group(2)}-{m.group(3)}") / p.name))
    if filings.LEGACY_PDF.is_dir():
        for p in sorted(filings.LEGACY_PDF.glob("*_BR_*.pdf")):
            m = re.match(r"^(.+?)_BR_(\d{2})-(\d{2})\.pdf$", p.name, re.I)
            if m:
                rows.append((p, filings.year_dir(m.group(1).upper(), f"20{m.group(2)}-{m.group(3)}") / p.name))
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--move", action="store_true")
    a = ap.parse_args()
    rows = plan()
    done = 0
    for src, dst in rows:
        if dst.exists():
            continue
        print(("move" if a.move else "copy") + f": {src.relative_to(ROOT)} -> {dst.relative_to(ROOT)}")
        if a.apply:
            dst.parent.mkdir(parents=True, exist_ok=True)
            (shutil.move if a.move else shutil.copy2)(str(src), str(dst))
            done += 1
    print(f"{len(rows)} file(s) found; {done} {'processed' if a.apply else 'would be processed (use --apply)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
