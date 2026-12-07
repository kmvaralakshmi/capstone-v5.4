"""Adds the dynamic-mode live-signal sentence and the dynamic metric count to YOUR esg_agents/agent7_explainability.py.

Why a script and not a replacement file: your agent7 is newer than the copy the patch was written against (it has
_narrative_package), so overwriting it would delete your changes. This edits your file in place, makes a .bak copy
first, skips anything already applied, and reports each edit.

Run from the project folder:   python tools/apply_live_blend_to_agent7.py
"""
import pathlib
import shutil
import sys

path = pathlib.Path("esg_agents/agent7_explainability.py")
text = path.read_text(encoding="utf-8")

EDITS = [
    ("evidence: score fields",
     '''"usable_scored_metrics": int(r["Usable_Metrics"]), "rank": clean(r["Rank"])}''',
     '''"usable_scored_metrics": int(r["Usable_Metrics"]), "rank": clean(r["Rank"]),
                        "total_scored_metrics": int(r["Scored_Metrics_Total"]) if is_num(r.get("Scored_Metrics_Total")) else 16,
                        "base_brsr_score": clean(r.get("Base_ESG_Score")),
                        "live_adjustment": clean(r.get("Live_Adjustment")) if is_num(r.get("Live_Weight_Used")) and float(r.get("Live_Weight_Used") or 0) > 0 else None,
                        "live_signals_used": str(r.get("Live_Signals_Used") or ""),
                        "live_weight_pct": round(float(r["Live_Weight_Used"]) * 100, 1) if is_num(r.get("Live_Weight_Used")) and float(r.get("Live_Weight_Used") or 0) > 0 else None}'''),
    ("template: withheld text count",
     "Only {s['usable_scored_metrics']} of 16 scored BRSR",
     "Only {s['usable_scored_metrics']} of {s.get('total_scored_metrics', 16)} scored BRSR"),
    ("template: overall sentence + live sentence",
     '''({s['usable_scored_metrics']}/16 scored metrics) [S1]."]''',
     '''({s['usable_scored_metrics']}/{s.get('total_scored_metrics', 16)} scored metrics) [S1]."]
        if s.get("live_adjustment") is not None and s.get("live_signals_used"):
            parts.append(f"Live signals ({s['live_signals_used'].replace('_', ' ')}, {s['live_weight_pct']:g}% of the score) moved the BRSR-only score of {fmt(s['base_brsr_score'], 1)} by {s['live_adjustment']:+.1f} points [S1].")'''),
    ("limitations text count",
     "of 16 scored BRSR metrics were trusted",
     "of {int(r['Scored_Metrics_Total']) if is_num(r.get('Scored_Metrics_Total')) else 16} scored BRSR metrics were trusted"),
]

shutil.copy(path, path.with_suffix(".py.bak"))
done = 0
for name, old, new in EDITS:
    if new in text:
        print(f"[skip]    {name}: already applied")
    elif old in text:
        text = text.replace(old, new, 1)
        done += 1
        print(f"[applied] {name}")
    else:
        print(f"[MISSING] {name}: the expected line is not in your file - send me your agent7 and I will adapt it")
path.write_text(text, encoding="utf-8")
print(f"done: {done} edit(s) applied; backup at {path.with_suffix('.py.bak')}")
sys.exit(0)
