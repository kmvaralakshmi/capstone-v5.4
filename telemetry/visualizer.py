"""Automatic charts for every recorded run (PNG @300 DPI + SVG, bbox_inches='tight', fixed colour per agent).

    01_test_coverage             unittest pass/fail per module  +  claim-judgement agreement metrics
    02_execution_latency         per-agent timeline (waterfall) with seconds and % share, LLM reasoning row
    03_agent_contributions       donut: each agent's exact contribution to the final ESG score + greenwashing trust
    04_model_explainability      metric attributions, claim-verdict shares, agent confidence
    05_system_overview_dashboard 2x2: runtime, test pass rate, agent weights, final ESG / greenwashing score
    06_llm_ablation_delta        Dynamic with vs without LLM (mirrored copy of the comparison chart)
    compare/<single|batch>/<key>/<pair>/   all pairwise comparisons + an all-three overview (see refresh_comparisons)
    07_metric_coverage           expected vs found / quarantined / not-found metrics per pillar (+ missing list)

Test runs write chart 01 only. Pipeline runs write 01-05, and 06 as soon as both variants exist for the same
company and run mode (also mirrored to outputs/runs/<mode>/compare/<company>/ and into both runs' charts folders).

    python -m telemetry.visualizer --run-dir outputs/runs/offline/no_llm/TCS_20261205_120000   # re-render one run
    python -m telemetry.visualizer --all                                                       # re-render everything
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .common import (AGENT_META, AGENT_ORDER, CHART_FILES, COVERAGE_COLOR, LLM_META, PROFILE_COLOR, PROFILE_LABEL, SIGN_COLOR, STATUS_COLOR, VARIANT_COLOR,
                     VARIANT_LABEL, VERDICT_COLOR, compare_path, jsonable, outputs_root, read_json, utc_now,
                     write_json)

DPI = 300                                              # per spec; ESG_TELEMETRY_DPI only lowers it for fast unit tests


def _dpi() -> int:
    import os
    try:
        return int(os.getenv("ESG_TELEMETRY_DPI", DPI))
    except ValueError:
        return DPI


def _plt():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({
        "figure.facecolor": "white", "axes.facecolor": "white", "savefig.facecolor": "white",
        "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "grid.alpha": 0.25,
        "axes.axisbelow": True, "font.size": 9.5, "axes.titlesize": 11, "axes.titleweight": "bold",
        "figure.titlesize": 14, "figure.titleweight": "bold", "svg.fonttype": "path", "legend.frameon": False,
    })
    return plt


def _save(fig, charts_dir: Path, stem: str) -> List[str]:
    charts_dir.mkdir(parents=True, exist_ok=True)
    names = []
    for ext in ("png", "svg"):
        kw = {"dpi": _dpi()} if ext == "png" else {}
        fig.savefig(charts_dir / f"{stem}.{ext}", bbox_inches="tight", **kw)
        names.append(f"{stem}.{ext}")
    _plt().close(fig)
    return names


def _fmt_s(sec: Optional[float]) -> str:
    if sec is None:
        return "n/a"
    return f"{sec * 1000:.0f} ms" if sec < 1 else (f"{sec:.2f} s" if sec < 120 else f"{sec / 60:.1f} min")


def _title(m: Dict[str, Any]) -> str:
    llm = VARIANT_LABEL.get(m.get("llm_variant"), "")
    if m.get("kind") == "pipeline" and m.get("llm_enabled") and not m.get("llm_effective"):
        llm += " (requested, 0 LLM calls made)"
    return f"{m.get('company', '')} | {str(m.get('run_mode', '')).upper()} | {llm} | {m.get('run_id', '')}"


def _empty(ax, text: str) -> None:
    ax.text(0.5, 0.5, text, ha="center", va="center", wrap=True, fontsize=10, color="#555555", transform=ax.transAxes)
    ax.set_xticks([])
    ax.set_yticks([])
    ax.grid(False)
    for s in ax.spines.values():
        s.set_visible(False)


def _agent_rows(m: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
    ag = m.get("agents") or {}
    return [(k, ag[k]) for k in AGENT_ORDER if k in ag and ag[k].get("seconds") is not None]


def _test_block(m: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return m.get("tests") if m.get("kind") == "tests" else m.get("latest_tests")


# =====================================================================================================
# 01 test coverage
# =====================================================================================================
def chart_test_coverage(m: Dict[str, Any]):
    plt = _plt()
    tests = _test_block(m)
    mods = (tests or {}).get("modules") or {}
    n = max(len(mods), 1)
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15, max(5.0, 0.42 * n + 2.6)), gridspec_kw={"width_ratios": [1.35, 1]})
    if not mods:
        _empty(ax1, "No unittest run recorded yet.\nRun:  python -m unittest discover -s tests")
    else:
        names = list(mods)[::-1]
        left = [0] * len(names)
        for key, label in (("passed", "Passed"), ("failed", "Failed"), ("errors", "Errors"), ("skipped", "Skipped")):
            vals = [mods[k].get(key, 0) for k in names]
            ax1.barh(names, vals, left=left, color=STATUS_COLOR[key], label=label, edgecolor="white", linewidth=0.6)
            left = [a + b for a, b in zip(left, vals)]
        for i, k in enumerate(names):
            mk = mods[k]
            ax1.text(left[i] + 0.3, i, f"{mk['passed']}/{mk['total']}  |  edge-case {mk['edge_case_passed']}/{mk['edge_case_tests']}",
                     va="center", fontsize=8.5)
        ax1.set_xlim(0, max(left) * 1.38 if left else 1)
        ax1.set_xlabel("tests")
        ax1.legend(loc="lower right", ncol=4, fontsize=8.5)
        when = (tests or {}).get("timestamp") or m.get("timestamp") or ""
        ax1.set_title(f"unittest results per module  ({tests['passed']}/{tests['total']} passed, "
                      f"pass rate {100 * (tests.get('pass_rate') or 0):.1f}%)\nrun {tests.get('run_id', m.get('run_id'))}  {str(when)[:19]}")
    if m.get("kind") == "tests" and mods:
        names = list(mods)[::-1]
        ax2.barh(names, [mods[k]["seconds"] for k in names], color="#56B4E9", edgecolor="white")
        for i, k in enumerate(names):
            ax2.text(mods[k]["seconds"], i, " " + _fmt_s(mods[k]["seconds"]), va="center", fontsize=8.5)
        ax2.set_xlim(0, max(mods[k]["seconds"] for k in names) * 1.25 or 1)
        ax2.set_xlabel("seconds")
        ax2.set_title(f"execution time per module (suite wall {_fmt_s(tests.get('wall_seconds'))})")
    else:
        cj = (m.get("results") or {}).get("claims") or {}
        rows = []
        if cj.get("llm_rule_agreement") is not None:
            rows.append(("LLM vs rule agreement\n(accuracy, n=%d)" % cj.get("llm_judged", 0), cj["llm_rule_agreement"]))
        if cj.get("llm_flag_precision_vs_rule") is not None:
            rows.append(("precision of LLM 'potential\ninconsistency' flags (n=%d)" % cj.get("llm_flagged", 0), cj["llm_flag_precision_vs_rule"]))
        if cj.get("mean_confidence") is not None:
            rows.append(("mean claim-verdict\nconfidence", cj["mean_confidence"]))
        if rows:
            ax2.barh([r[0] for r in rows][::-1], [100 * r[1] for r in rows][::-1], color=AGENT_META["agent5"]["color"], edgecolor="white")
            for i, r in enumerate(rows[::-1]):
                ax2.text(100 * r[1], i, f" {100 * r[1]:.1f}%", va="center", fontsize=9)
            ax2.set_xlim(0, 118)
            ax2.set_xlabel("%")
            ax2.set_title("claim-judgement quality (Agent 5)")
            if cj.get("llm_judged", 0) == 0:
                ax2.text(0.99, 0.02, "no LLM judgements in this run:\nagreement needs a With-LLM run", transform=ax2.transAxes,
                         ha="right", va="bottom", fontsize=8.5, color="#555555")
        else:
            _empty(ax2, "No claim-judgement data in this run.\n(the project has no trained classifier;\nAgent 5 verdicts are rule/LLM judgements)")
    fig.suptitle("Test coverage & judgement quality\n" + _title(m), y=1.02, fontsize=12)
    fig.tight_layout()
    return fig


# =====================================================================================================
# 02 execution latency (waterfall)
# =====================================================================================================
def chart_latency(m: Dict[str, Any]):
    plt = _plt()
    rows = _agent_rows(m)
    llm = (m.get("calls") or {}).get("llm") or {}
    fig, ax = plt.subplots(figsize=(13, max(4.2, 0.55 * (len(rows) + 2) + 1.8)))
    if not rows:
        _empty(ax, "No per-stage timings were recorded for this run.")
        return fig
    total_work = sum(a["seconds"] for _, a in rows) or 1e-9
    labels = [AGENT_META[k]["short"] for k, _ in rows]
    y = list(range(len(rows) + (1 if llm.get("calls") else 0)))[::-1]
    xmax = max((a.get("end") or a["seconds"]) for _, a in rows)
    for yi, (k, a) in zip(y, rows):
        start = a.get("start") or 0.0
        ax.barh(yi, a["seconds"], left=start, color=AGENT_META[k]["color"], edgecolor="#333333", linewidth=0.5, height=0.62)
        ax.text(start + a["seconds"] + xmax * 0.008, yi, f"{_fmt_s(a['seconds'])}  ·  {100 * a['seconds'] / total_work:.1f}%",
                va="center", fontsize=9, fontweight="bold" if a["seconds"] == max(r[1]["seconds"] for r in rows) else None)
    if llm.get("calls"):
        yl = y[-1]
        segs = [(c["start"], max(c["seconds"], xmax * 0.002)) for c in llm.get("timeline", [])]
        ax.broken_barh(segs, (yl - 0.31, 0.62), facecolors=LLM_META["color"], edgecolor="#333333", linewidth=0.4, hatch="//")
        last = max((s + d) for s, d in segs) if segs else 0
        ax.text(last + xmax * 0.008, yl, f"{_fmt_s(llm['seconds'])}  ·  {100 * llm['seconds'] / total_work:.1f}%  "
                f"({llm['calls']} calls, overlaps agent time)", va="center", fontsize=9)
        labels.append(LLM_META["short"])
    ax.set_yticks(y)
    ax.set_yticklabels(labels)
    ax.set_xlim(0, xmax * 1.32)
    ax.set_xlabel("seconds since run start   (bar position = when the agent ran; parallel agents overlap)")
    wall = (m.get("timing") or {}).get("run_seconds") or (m.get("timing") or {}).get("total_seconds")
    stage_wall = (m.get("timing") or {}).get("stage_wall_total_seconds")
    gain = (total_work - stage_wall) if stage_wall is not None else None
    bott = max(rows, key=lambda r: r[1]["seconds"])
    ax.set_title(f"Execution latency by stage  |  wall {_fmt_s(wall)}  ·  sum of agent work {_fmt_s(total_work)}"
                 + (f"  ·  parallel gain {_fmt_s(gain)}" if gain and gain > 0 else "")
                 + f"\nbottleneck: {AGENT_META[bott[0]]['short']} ({100 * bott[1]['seconds'] / total_work:.0f}% of agent work)  |  "
                 f"peak memory {(m.get('resources') or {}).get('peak_rss_mb', 'n/a')} MB  |  "
                 f"LLM calls {llm.get('calls', 0)}  ·  HTTP requests {((m.get('calls') or {}).get('http') or {}).get('requests', 0)}",
                 fontsize=10)
    fig.suptitle(_title(m), y=1.01, fontsize=12)
    fig.tight_layout()
    return fig


# =====================================================================================================
# 03 agent contributions (donut)
# =====================================================================================================
def chart_contributions(m: Dict[str, Any]):
    plt = _plt()
    res = m.get("results") or {}
    contrib = res.get("contributions")
    fig, (ax, ax2) = plt.subplots(1, 2, figsize=(13, 6.2), gridspec_kw={"width_ratios": [1.25, 1]})
    if not contrib:
        _empty(ax, "No scoring results in this run\n(Agent 6 did not complete).")
        ax2.axis("off")
        return fig
    items = [i for i in contrib["items"] if (i["points"] or 0) > 1e-9]
    wedges, _ = ax.pie([i["points"] for i in items], colors=[AGENT_META[i["agent"]]["color"] for i in items], startangle=90,
                       counterclock=False, wedgeprops={"width": 0.38, "edgecolor": "white", "linewidth": 1.6})
    sc = res.get("scores") or {}
    ax.text(0, 0.07, f"{sc.get('master', 0):.1f}", ha="center", va="center", fontsize=26, fontweight="bold")
    ax.text(0, -0.13, "final ESG score\n(0-100)" + ("\nmean of %d cos." % contrib["companies"] if contrib["companies"] > 1 else ""),
            ha="center", va="center", fontsize=9, color="#444444")
    ax.legend(wedges, [f"{AGENT_META[i['agent']]['short']}:  {i['points']:.1f} pts  ({100 * (i['share'] or 0):.1f}%)  ·  weight {100 * i['nominal_weight']:.0f}%"
                       for i in items], loc="upper center", bbox_to_anchor=(0.5, 0.02), fontsize=9)
    ax.set_title("Signal contribution to the final ESG score\n(points; weights in the legend)")
    gw = res.get("greenwashing") or {}
    cl = res.get("claims") or {}
    ax2.axis("off")
    lines = [("Greenwashing / consistency (Agent 5)", True),
             (f"consistency trust:        {_n(sc.get('trust_10'))} / 10", False),
             (f"inconsistency risk:       {_n(gw.get('inconsistency_risk'))} / 10", False),
             (f"claims investigated:      {cl.get('claims', gw.get('claims_investigated', 'n/a'))}", False)]
    for v, c in sorted((cl.get("verdicts") or {}).items(), key=lambda x: -x[1]):
        lines.append((f"   {v.replace('_', ' ')}: {c}", False))
    lines += [("", False), ("Score build-up", True),
              (f"BRSR-only (base) score:  {_n(sc.get('base'))}", False),
              (f"live-signal adjustment:  {_n(sc.get('live_adjustment'), signed=True)}", False),
              (f"final ESG score:         {_n(sc.get('master'))}", False),
              (f"basis: {sc.get('score_basis') or 'n/a'}", False), ("", False),
              ("Aggregation (A6) combines these signals;", False), ("Explainability (A7) explains them (no score weight).", False)]
    ax2.text(0.0, 1.0, "\n".join(t for t, _ in lines), va="top", ha="left", fontsize=10, family="DejaVu Sans Mono", linespacing=1.55)
    fig.suptitle("Agent contributions to the final ESG & greenwashing score\n" + _title(m), y=1.03, fontsize=12)
    fig.tight_layout()
    return fig


def _n(v: Any, nd: int = 2, signed: bool = False) -> str:
    if v is None:
        return "n/a"
    try:
        return f"{float(v):+.{nd}f}" if signed else f"{float(v):.{nd}f}"
    except (TypeError, ValueError):
        return str(v)


# =====================================================================================================
# 04 model explainability
# =====================================================================================================
def chart_explainability(m: Dict[str, Any]):
    plt = _plt()
    res = m.get("results") or {}
    fig = plt.figure(figsize=(15, 8.2))
    gs = fig.add_gridspec(2, 2, width_ratios=[1.45, 1], hspace=0.5, wspace=0.28)
    ax_a, ax_b, ax_c = fig.add_subplot(gs[:, 0]), fig.add_subplot(gs[0, 1]), fig.add_subplot(gs[1, 1])
    top = (res.get("attributions") or {}).get("top") or []
    if top:
        top = sorted(top, key=lambda x: x["phi"])
        labels = [f"{t['pillar'][0]} · {t['metric']}" for t in top]
        vals = [t["phi"] for t in top]
        ax_a.barh(labels, vals, color=[SIGN_COLOR["positive"] if v >= 0 else SIGN_COLOR["negative"] for v in vals], edgecolor="white")
        for i, v in enumerate(vals):
            ax_a.text(v, i, f" {v:+.2f}" if v >= 0 else f"{v:+.2f} ", va="center", ha="left" if v >= 0 else "right", fontsize=8.5)
        ax_a.axvline(0, color="#333333", linewidth=0.8)
        pad = max(abs(v) for v in vals) * 0.18 or 0.1
        ax_a.set_xlim(min(vals + [0]) - pad, max(vals + [0]) + pad)
        ax_a.set_xlabel("points of final ESG score vs a mid-scale (5/10) metric baseline")
        ax_a.set_title("Top metric attributions (E/S/G · metric)" + (f"  -  mean of {res['contributions']['companies']} companies"
                                                                    if (res.get('contributions') or {}).get('companies', 1) > 1 else ""))
        ax_a.legend(handles=[plt.Rectangle((0, 0), 1, 1, color=SIGN_COLOR["positive"]), plt.Rectangle((0, 0), 1, 1, color=SIGN_COLOR["negative"])],
                    labels=["raises the score", "lowers the score"], loc="lower right", fontsize=8.5)
    else:
        _empty(ax_a, "No metric-level scores available for attribution.")
    cj = res.get("claims") or {}
    verd = cj.get("verdicts") or {}
    if verd:
        tot = sum(verd.values())
        keys = sorted(verd, key=lambda k: -verd[k])
        ax_b.barh([k.replace("_", " ") for k in keys][::-1], [100 * verd[k] / tot for k in keys][::-1],
                  color=[VERDICT_COLOR.get(k, "#999999") for k in keys][::-1], edgecolor="white")
        for i, k in enumerate(keys[::-1]):
            ax_b.text(100 * verd[k] / tot, i, f" {100 * verd[k] / tot:.0f}%  (n={verd[k]})", va="center", fontsize=9)
        ax_b.set_xlim(0, 125)
        ax_b.set_xlabel("share of investigated claims (%)")
        gw = res.get("greenwashing") or {}
        ax_b.set_title("Greenwashing verdict distribution" + (f"\nmean inconsistency risk {_n(gw.get('inconsistency_risk'))}/10" if gw else ""))
    else:
        _empty(ax_b, "No greenwashing claims were investigated.")
    conf = res.get("confidence") or {}
    keys = [k for k in AGENT_ORDER if k in conf and conf[k].get("value") is not None]
    if keys:
        ax_c.bar([AGENT_META[k]["short"] for k in keys], [100 * conf[k]["value"] for k in keys],
                 color=[AGENT_META[k]["color"] for k in keys], edgecolor="#333333", linewidth=0.5)
        for i, k in enumerate(keys):
            ax_c.text(i, 100 * conf[k]["value"] + 1.5, f"{100 * conf[k]['value']:.0f}", ha="center", fontsize=9)
        ax_c.set_ylim(0, 112)
        ax_c.set_ylabel("%")
        ax_c.set_title("Agent confidence / coverage")
        ax_c.tick_params(axis="x", labelsize=8)
        for lab in ax_c.get_xticklabels():
            lab.set_rotation(28)
            lab.set_ha("right")
    else:
        _empty(ax_c, "No agent confidence values available.")
    fig.text(0.01, -0.02, "Attribution method: " + ((res.get("attributions") or {}).get("method") or "n/a"), fontsize=8, color="#555555", wrap=True)
    fig.suptitle("Model explainability: metric attribution, greenwashing verdicts and agent confidence\n" + _title(m), y=0.995, fontsize=12)
    return fig


# =====================================================================================================
# 05 system overview (2x2)
# =====================================================================================================
def chart_overview(m: Dict[str, Any]):
    plt = _plt()
    res = m.get("results") or {}
    fig, axs = plt.subplots(2, 2, figsize=(14, 9.5))
    (a1, a2), (a3, a4) = axs
    rows = _agent_rows(m)
    if rows:
        total = sum(a["seconds"] for _, a in rows) or 1e-9
        names = [AGENT_META[k]["short"] for k, _ in rows][::-1]
        a1.barh(names, [a["seconds"] for _, a in rows][::-1], color=[AGENT_META[k]["color"] for k, _ in rows][::-1], edgecolor="#333333", linewidth=0.5)
        for i, (k, a) in enumerate(rows[::-1]):
            a1.text(a["seconds"], i, f" {_fmt_s(a['seconds'])} · {100 * a['seconds'] / total:.0f}%", va="center", fontsize=8.5)
        a1.set_xlim(0, max(a["seconds"] for _, a in rows) * 1.45)
        a1.set_xlabel("seconds")
    else:
        _empty(a1, "no stage timings")
    a1.set_title(f"Runtime breakdown (wall {_fmt_s((m.get('timing') or {}).get('run_seconds') or (m.get('timing') or {}).get('total_seconds'))})")
    t = _test_block(m)
    if t and t.get("total"):
        vals = [t.get(k, 0) for k in ("passed", "failed", "errors", "skipped")]
        w, _ = a2.pie([v for v in vals if v], colors=[STATUS_COLOR[k] for k, v in zip(("passed", "failed", "errors", "skipped"), vals) if v],
                      startangle=90, counterclock=False, wedgeprops={"width": 0.38, "edgecolor": "white"})
        a2.text(0, 0, f"{100 * t['pass_rate']:.1f}%\npass rate", ha="center", va="center", fontsize=15, fontweight="bold")
        a2.legend(w, [f"{k}: {v}" for k, v in zip(("passed", "failed", "errors", "skipped"), vals) if v], loc="upper center",
                  bbox_to_anchor=(0.5, 0.0), ncol=4, fontsize=8.5)
    else:
        _empty(a2, "no unittest run recorded yet")
    a2.set_title(f"Test pass rate ({t['passed']}/{t['total']})" if t and t.get("total") else "Test pass rate")
    contrib = (res.get("contributions") or {}).get("items") or []
    if contrib:
        items = [i for i in contrib if i["nominal_weight"] > 0]
        names = [AGENT_META[i["agent"]]["short"] for i in items][::-1]
        a3.barh(names, [100 * i["nominal_weight"] for i in items][::-1], color=[AGENT_META[i["agent"]]["color"] for i in items][::-1],
                edgecolor="#333333", linewidth=0.5)
        for i, it in enumerate(items[::-1]):
            a3.text(100 * it["nominal_weight"], i, f" {100 * it['nominal_weight']:.1f}%  ({it['points']:.1f} pts)", va="center", fontsize=8.5)
        a3.set_xlim(0, max(100 * i["nominal_weight"] for i in items) * 1.4)
        a3.set_xlabel("weight in the final score (%)")
    else:
        _empty(a3, "no scoring results")
    a3.set_title("Agent weights")
    sc = res.get("scores") or {}
    keys = [("Final ESG", "master"), ("BRSR-only", "base"), ("Environmental", "environmental"), ("Social", "social"), ("Governance", "governance")]
    vals = [(l, sc.get(k)) for l, k in keys if sc.get(k) is not None]
    if vals:
        cols = [AGENT_META["agent6"]["color"], AGENT_META["agent1"]["color"], "#009E73", "#56B4E9", "#E69F00"][:len(vals)]
        a4.bar([v[0] for v in vals], [v[1] for v in vals], color=cols, edgecolor="#333333", linewidth=0.5)
        for i, v in enumerate(vals):
            a4.text(i, v[1] + 1.5, f"{v[1]:.1f}", ha="center", fontsize=9.5, fontweight="bold")
        a4.set_ylim(0, 112)
        a4.set_ylabel("score (0-100)")
        gw = res.get("greenwashing") or {}
        a4.text(0.99, 0.97, f"greenwashing:  trust {_n(sc.get('trust_10'), 1)}/10  ·  inconsistency risk {_n(gw.get('inconsistency_risk'), 1)}/10",
                transform=a4.transAxes, ha="right", va="top", fontsize=9, bbox={"boxstyle": "round", "facecolor": "#F4F4F4", "edgecolor": "#CCCCCC"})
        a4.tick_params(axis="x", labelsize=8.5)
    else:
        _empty(a4, "no scores")
    a4.set_title("Final ESG / greenwashing score")
    fig.suptitle("System overview\n" + _title(m), y=0.995, fontsize=13)
    fig.tight_layout()
    return fig


# =====================================================================================================
# 07 metric coverage
# =====================================================================================================
def chart_metric_coverage(m: Dict[str, Any]):
    plt = _plt()
    mc = (m.get("results") or {}).get("metric_coverage")
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15, 6.2), gridspec_kw={"width_ratios": [1.1, 1]})
    if not mc:
        _empty(ax1, "No metric-coverage data in this run\n(needs esg_metric_scores.csv and data_quality_report.csv).")
        ax2.axis("off")
        return fig
    rows = list(mc["by_pillar"].items()) + [("All pillars", {"expected": mc["expected"], "found": mc["found_usable"],
                                                              "quarantined": mc["quarantined"], "not_found": mc["not_found"],
                                                              "coverage": mc["coverage"]})]
    names = [r[0] for r in rows][::-1]
    left = [0.0] * len(rows)
    for key, label in (("found", "Found & usable"), ("quarantined", "Quarantined"), ("not_found", "Not found")):
        vals = [r[1][key] for r in rows][::-1]
        ax1.barh(names, vals, left=left, color=COVERAGE_COLOR[key], label=label, edgecolor="white", linewidth=0.6)
        left = [a + b for a, b in zip(left, vals)]
    for i, (name, r) in enumerate(rows[::-1]):
        ax1.text(left[i] + mc["expected"] * 0.01, i, f"{r['found']:.1f}/{r['expected']}  ·  {100 * r['coverage']:.0f}%", va="center", fontsize=9)
    ax1.set_xlim(0, max(left) * 1.3)
    ax1.set_xlabel("metrics" + (f" (mean per company, {mc['companies']} companies)" if mc["companies"] > 1 else ""))
    ax1.legend(loc="upper center", bbox_to_anchor=(0.5, -0.13), ncol=3, fontsize=8.5)
    ax1.set_title(f"Metric coverage: {mc['found_usable']:.1f} of {mc['expected']} expected metrics usable ({100 * mc['coverage']:.0f}%)")
    if mc["companies"] == 1 and mc.get("metrics"):
        lists = mc["metrics"]
        ax2.axis("off")
        lines = []
        for key, title in (("quarantined", "Quarantined"), ("not_found", "Not found")):
            lines.append(f"{title} ({len(lists[key])})")
            lines += [f"   - {x}" for x in lists[key][:14]] or ["   (none)"]
            if len(lists[key]) > 14:
                lines.append(f"   ... +{len(lists[key]) - 14} more")
            lines.append("")
        ax2.text(0, 1, "\n".join(lines), va="top", ha="left", fontsize=9, linespacing=1.4)
        ax2.set_title("Metrics without usable evidence")
    elif mc.get("most_missing"):
        mm = mc["most_missing"][::-1]
        ax2.barh([x["metric"] for x in mm], [100 * x["missing_share"] for x in mm], color=COVERAGE_COLOR["not_found"], edgecolor="white")
        for i, x in enumerate(mm):
            ax2.text(100 * x["missing_share"], i, f" {100 * x['missing_share']:.0f}%", va="center", fontsize=8.5)
        ax2.set_xlim(0, 112)
        ax2.set_xlabel("% of companies without a usable value")
        ax2.set_title("Most frequently missing or quarantined metrics")
        ax2.tick_params(axis="y", labelsize=8)
    else:
        _empty(ax2, "Every expected metric is usable.")
    qg = (m.get("results") or {}).get("scores", {}).get("quality_gate") or {}
    fig.suptitle("Metric coverage\n" + _title(m) + ("   |   quality gate: " + ", ".join(f"{k} {v}" for k, v in qg.items()) if qg else ""), y=1.02, fontsize=12)
    fig.tight_layout()
    return fig


# =====================================================================================================
# 06 ablation
# =====================================================================================================
def build_ablation(w: Dict[str, Any], o: Dict[str, Any]) -> Dict[str, Any]:
    """Deltas = With LLM minus Without LLM, from two run_metrics dicts."""
    def sc(m, k):
        return ((m.get("results") or {}).get("scores") or {}).get(k)

    def dl(a, b):
        return None if a is None or b is None else round(float(a) - float(b), 4)
    agents = {}
    for k in AGENT_ORDER:
        a, b = (w.get("agents") or {}).get(k), (o.get("agents") or {}).get(k)
        if a and b and a.get("seconds") is not None and b.get("seconds") is not None:
            agents[k] = {"a": a["seconds"], "b": b["seconds"], "delta_seconds": dl(a["seconds"], b["seconds"]),
                         "delta_pct": round(100 * (a["seconds"] - b["seconds"]) / b["seconds"], 2) if b["seconds"] else None}
    conf = {}
    cw, co = (w.get("results") or {}).get("confidence") or {}, (o.get("results") or {}).get("confidence") or {}
    for k in AGENT_ORDER:
        if k in cw and k in co and cw[k].get("value") is not None and co[k].get("value") is not None:
            conf[k] = {"a": cw[k]["value"], "b": co[k]["value"], "delta": dl(cw[k]["value"], co[k]["value"])}
    scores = {k: {"a": sc(w, k), "b": sc(o, k), "delta": dl(sc(w, k), sc(o, k))}
              for k in ("master", "base", "environmental", "social", "governance", "trust_10", "evidence_confidence")}
    gw, go = (w.get("results") or {}).get("greenwashing") or {}, (o.get("results") or {}).get("greenwashing") or {}
    mcw, mco = ((w.get("results") or {}).get("metric_coverage") or {}), ((o.get("results") or {}).get("metric_coverage") or {})
    scores["metric_coverage"] = {"a": mcw.get("coverage"), "b": mco.get("coverage"),
                                 "delta": dl(mcw.get("coverage"), mco.get("coverage"))}
    scores["inconsistency_risk"] = {"a": gw.get("inconsistency_risk"), "b": go.get("inconsistency_risk"),
                                    "delta": dl(gw.get("inconsistency_risk"), go.get("inconsistency_risk"))}
    per_company = None
    bw, bo = (w.get("results") or {}).get("by_company") or {}, (o.get("results") or {}).get("by_company") or {}
    common = [c for c in bw if c in bo and bw[c].get("master") is not None and bo[c].get("master") is not None]
    if len(common) > 1:
        d = [bw[c]["master"] - bo[c]["master"] for c in common]
        per_company = {"companies": len(common), "mean_abs_delta": round(sum(abs(x) for x in d) / len(d), 4),
                       "max_abs_delta": round(max(abs(x) for x in d), 4), "changed": sum(1 for x in d if abs(x) > 0.005)}
    tw = (w.get("timing") or {}).get("run_seconds") or (w.get("timing") or {}).get("total_seconds")
    to = (o.get("timing") or {}).get("run_seconds") or (o.get("timing") or {}).get("total_seconds")
    return {
        "generated": utc_now(), "run_mode": w.get("run_mode"), "company": w.get("company"), "company_key": w.get("company_key"),
        "scope": w.get("scope"), "profiles": [w.get("profile"), o.get("profile")],
        "labels": {"a": PROFILE_LABEL.get(w.get("profile"), "A"), "b": PROFILE_LABEL.get(o.get("profile"), "B")},
        "runs": {"llm": w.get("run_id"), "no_llm": o.get("run_id")},
        "timing": {"total_a": tw, "total_b": to, "delta_seconds": dl(tw, to),
                   "delta_pct": round(100 * (tw - to) / to, 2) if tw is not None and to else None,
                   "llm_seconds": ((w.get("calls") or {}).get("llm") or {}).get("seconds")},
        "llm_calls": ((w.get("calls") or {}).get("llm") or {}).get("calls"),
        "peak_memory_mb": {"a": (w.get("resources") or {}).get("peak_rss_mb"), "b": (o.get("resources") or {}).get("peak_rss_mb")},
        "agents": agents, "confidence": conf, "scores": scores, "per_company": per_company,
    }


def chart_ablation(w: Dict[str, Any], o: Dict[str, Any], ab: Dict[str, Any]):
    plt = _plt()
    import numpy as np
    cw, co = PROFILE_COLOR[ab["profiles"][0]], PROFILE_COLOR[ab["profiles"][1]]
    LA, LB = ab["labels"]["a"], ab["labels"]["b"]
    fig, axs = plt.subplots(2, 2, figsize=(15, 10))
    (a1, a2), (a3, a4) = axs
    # A latency per stage
    ks = [k for k in AGENT_ORDER if k in ab["agents"]]
    if ks:
        x = np.arange(len(ks))
        vw, vo = [ab["agents"][k]["a"] for k in ks], [ab["agents"][k]["b"] for k in ks]
        a1.bar(x - 0.2, vw, 0.4, color=cw, label=LA, edgecolor="white")
        a1.bar(x + 0.2, vo, 0.4, color=co, label=LB, edgecolor="white")
        for i, k in enumerate(ks):
            d = ab["agents"][k]["delta_seconds"]
            a1.text(i, max(vw[i], vo[i]), f"{'+' if d >= 0 else '-'}{_fmt_s(abs(d))}", ha="center", va="bottom", fontsize=8)
        a1.set_xticks(x)
        a1.set_xticklabels([AGENT_META[k]["short"] for k in ks], fontsize=8, rotation=28, ha="right")
        a1.set_ylabel("seconds")
        a1.legend(fontsize=9)
        t = ab["timing"]
        a1.set_title(f"Stage latency  |  total {_fmt_s(t['total_a'])} vs {_fmt_s(t['total_b'])}"
                     + (f"  ({t['delta_pct']:+.0f}%)" if t.get("delta_pct") is not None else ""))
    else:
        _empty(a1, "no common stage timings")
    # B confidence
    kc = [k for k in AGENT_ORDER if k in ab["confidence"]]
    if kc:
        x = np.arange(len(kc))
        a2.bar(x - 0.2, [100 * ab["confidence"][k]["a"] for k in kc], 0.4, color=cw, label=LA, edgecolor="white")
        a2.bar(x + 0.2, [100 * ab["confidence"][k]["b"] for k in kc], 0.4, color=co, label=LB, edgecolor="white")
        for i, k in enumerate(kc):
            a2.text(i, 100 * max(ab["confidence"][k]["a"], ab["confidence"][k]["b"]) + 1.5,
                    f"{100 * ab['confidence'][k]['delta']:+.1f} pp", ha="center", fontsize=8)
        a2.set_xticks(x)
        a2.set_xticklabels([AGENT_META[k]["short"] for k in kc], fontsize=8, rotation=28, ha="right")
        a2.set_ylim(0, 115)
        a2.set_ylabel("%")
        a2.legend(fontsize=9, loc="lower right")
    else:
        _empty(a2, "no common confidence values")
    a2.set_title("Agent confidence")
    # C scores side by side
    sk = [("Final ESG", "master", 1), ("BRSR-only", "base", 1), ("E", "environmental", 1), ("S", "social", 1), ("G", "governance", 1),
          ("Trust ×10", "trust_10", 10), ("Inconsist.\nrisk ×10", "inconsistency_risk", 10)]
    sk = [s for s in sk if ab["scores"][s[1]]["a"] is not None and ab["scores"][s[1]]["b"] is not None]
    if sk:
        x = np.arange(len(sk))
        a3.bar(x - 0.2, [ab["scores"][k]["a"] * f for _, k, f in sk], 0.4, color=cw, label=LA, edgecolor="white")
        a3.bar(x + 0.2, [ab["scores"][k]["b"] * f for _, k, f in sk], 0.4, color=co, label=LB, edgecolor="white")
        a3.set_xticks(x)
        a3.set_xticklabels([s[0] for s in sk], fontsize=8.5)
        a3.set_ylim(0, 112)
        a3.set_ylabel("score (0-100)")
        a3.legend(fontsize=9, loc="lower right")
    else:
        _empty(a3, "no common scores")
    a3.set_title("Final ESG & greenwashing scores")
    # D delta plot
    dk = [("Final ESG (pts)", "master", 1), ("BRSR-only (pts)", "base", 1), ("Environmental (pts)", "environmental", 1), ("Social (pts)", "social", 1),
          ("Governance (pts)", "governance", 1), ("Consistency trust (/10)", "trust_10", 1), ("Inconsistency risk (/10)", "inconsistency_risk", 1),
          ("Evidence confidence (pp)", "evidence_confidence", 100), ("Metric coverage (pp)", "metric_coverage", 100)]
    dk = [d for d in dk if ab["scores"][d[1]]["delta"] is not None]
    if dk:
        vals = [ab["scores"][k]["delta"] * f for _, k, f in dk][::-1]
        a4.barh([d[0] for d in dk][::-1], vals, color=[SIGN_COLOR["positive"] if v >= 0 else SIGN_COLOR["negative"] for v in vals], edgecolor="white")
        span = max([abs(v) for v in vals] + [0.01])
        for i, v in enumerate(vals):
            a4.text(v + (span * 0.03 if v >= 0 else -span * 0.03), i, f"{v:+.3f}", va="center", ha="left" if v >= 0 else "right", fontsize=8.5)
        a4.axvline(0, color="#333333", linewidth=0.8)
        a4.set_xlim(-span * 1.35, span * 1.35)
        a4.set_xlabel("Δ = With LLM − Without LLM")
        pc = ab.get("per_company")
        if pc:
            a4.text(0.99, 0.02, f"{pc['changed']}/{pc['companies']} companies changed · mean |Δ| {pc['mean_abs_delta']:.3f} · max |Δ| {pc['max_abs_delta']:.3f}",
                    transform=a4.transAxes, ha="right", va="bottom", fontsize=8.5, color="#444444")
    else:
        _empty(a4, "no score deltas")
    a4.set_title("Score shift caused by the LLM (delta)")
    fig.suptitle(f"{LA} vs {LB}: {w.get('company')} ({ab['scope']})\n"
                 f"{LA}: {w.get('run_id')}  |  {LB}: {o.get('run_id')}  |  LLM calls {ab['llm_calls'] or 0} ({_fmt_s(ab['timing']['llm_seconds'])} of LLM time)",
                 y=1.0, fontsize=12.5)
    fig.tight_layout()
    return fig


PAIRS = [("dynamic_llm", "dynamic_no_llm"), ("offline", "dynamic_no_llm"), ("offline", "dynamic_llm")]
LLM_PAIR = "dynamic_llm_vs_dynamic_no_llm"


def pair_name(a: str, b: str) -> str:
    return f"{a}_vs_{b}"


def _latest_run(root: Path, profile: str, key: str, scope: str) -> Optional[Dict[str, Any]]:
    from .runstore import telemetry_pair
    mode, variant = telemetry_pair(profile)
    base = Path(root) / "runs" / mode / variant
    best = None
    if base.is_dir():
        for d in base.iterdir():
            m = read_json(d / "run_metrics.json") if d.is_dir() else None
            if (isinstance(m, dict) and m.get("kind") == "pipeline" and m.get("company_key") == key and m.get("status") == "completed"
                    and (m.get("scope") or ("batch" if key == "ALL" else "single")) == scope and (m.get("results") or {}).get("available")
                    and (variant != "llm" or m.get("llm_effective"))):
                if best is None or str(m.get("timestamp")) > str(best.get("timestamp")):
                    best = m
    if best is not None:
        best.setdefault("profile", profile)
    return best


def chart_three(runs: Dict[str, Dict[str, Any]], key: str, scope: str):
    """All three run types side by side: total time, per-agent time, scores, coverage and confidence."""
    plt = _plt()
    import numpy as np
    profs = [p for p in ("offline", "dynamic_llm", "dynamic_no_llm") if p in runs]
    fig, axs = plt.subplots(2, 2, figsize=(15, 10))
    (a1, a2), (a3, a4) = axs
    cols = {p: PROFILE_COLOR[p] for p in profs}
    tot = [((runs[p].get("timing") or {}).get("run_seconds") or (runs[p].get("timing") or {}).get("total_seconds") or 0) for p in profs]
    a1.bar([PROFILE_LABEL[p] for p in profs], tot, color=[cols[p] for p in profs], edgecolor="white")
    for i, v in enumerate(tot):
        a1.text(i, v, _fmt_s(v), ha="center", va="bottom", fontsize=9)
    a1.set_yscale("log" if max(tot + [1]) / max(min([t for t in tot if t] or [1]), 1e-9) > 30 else "linear")
    a1.set_ylabel("seconds (log scale when spread is large)")
    a1.set_title("Total wall time")
    ks = [k for k in AGENT_ORDER if all(k in (runs[p].get("agents") or {}) for p in profs)]
    x = np.arange(len(ks))
    w = 0.8 / max(len(profs), 1)
    for i, p in enumerate(profs):
        a2.bar(x + (i - (len(profs) - 1) / 2) * w, [(runs[p]["agents"][k].get("seconds") or 0) for k in ks], w, color=cols[p],
               label=PROFILE_LABEL[p], edgecolor="white")
    a2.set_xticks(x)
    a2.set_xticklabels([AGENT_META[k]["short"] for k in ks], rotation=28, ha="right", fontsize=8)
    allv = [(runs[p]["agents"][k].get("seconds") or 0) for p in profs for k in ks]
    pos = [v for v in allv if v > 0]
    if pos and max(pos) / min(pos) > 20:
        a2.set_yscale("log")
    a2.set_ylabel("seconds")
    a2.legend(fontsize=8.5)
    a2.set_title("Latency per agent")
    sk = [("Final ESG", "master", 1), ("E", "environmental", 1), ("S", "social", 1), ("G", "governance", 1)]
    x = np.arange(len(sk))
    for i, p in enumerate(profs):
        sc = ((runs[p].get("results") or {}).get("scores") or {})
        a3.bar(x + (i - (len(profs) - 1) / 2) * w, [(sc.get(k) or 0) * f for _, k, f in sk], w, color=cols[p], label=PROFILE_LABEL[p], edgecolor="white")
    a3.set_xticks(x)
    a3.set_xticklabels([s[0] for s in sk])
    a3.set_ylim(0, 105)
    a3.set_title("Scores (0-100)")
    mk = [("Metric coverage %", lambda r: 100 * (((r.get("results") or {}).get("metric_coverage") or {}).get("coverage") or 0)),
          ("Evidence confidence %", lambda r: 100 * ((((r.get("results") or {}).get("scores") or {}).get("evidence_confidence")) or 0)),
          ("Claim confidence %", lambda r: 100 * ((((r.get("results") or {}).get("claims") or {}).get("mean_confidence")) or 0)),
          ("Consistency trust ×10", lambda r: 10 * ((((r.get("results") or {}).get("scores") or {}).get("trust_10")) or 0))]
    x = np.arange(len(mk))
    for i, p in enumerate(profs):
        a4.bar(x + (i - (len(profs) - 1) / 2) * w, [f(runs[p]) for _, f in mk], w, color=cols[p], label=PROFILE_LABEL[p], edgecolor="white")
    a4.set_xticks(x)
    a4.set_xticklabels([m[0] for m in mk], fontsize=8.5)
    a4.set_ylim(0, 112)
    a4.set_title("Coverage, confidence and consistency")
    fig.suptitle(f"All run types compared: {key} ({scope})", y=1.0, fontsize=13)
    fig.tight_layout()
    return fig


def refresh_comparisons(root: Path, metrics: Dict[str, Any], run_dir: Path) -> Dict[str, Any]:
    """Compare the latest completed run of each run type for this company (or batch). Pairs: Dynamic with vs without LLM,
    Offline vs Dynamic without LLM, Offline vs Dynamic with LLM, plus an all-three overview. Written to
    outputs/compare/<single|batch>/<key>/<pair>/ ; the LLM pair is also mirrored into both runs' charts/ as chart 06."""
    key, scope = metrics.get("company_key"), metrics.get("scope") or ("batch" if metrics.get("company_key") == "ALL" else "single")
    latest = {p: _latest_run(root, p, key, scope) for p in ("offline", "dynamic_llm", "dynamic_no_llm")}
    base = Path(root) / "compare" / scope / key
    out: Dict[str, Any] = {}
    for a, b in PAIRS:
        name = pair_name(a, b)
        ra, rb = latest[a], latest[b]
        if ra is None or rb is None:
            miss = [PROFILE_LABEL[p] for p, r in ((a, ra), (b, rb)) if r is None]
            out[name] = {"status": "waiting", "reason": "no completed " + " / ".join(miss) + f" run yet for {key} ({scope})"}
            continue
        ab = build_ablation(ra, rb)
        names = _save(chart_ablation(ra, rb, ab), base / name, "comparison_delta")
        write_json(base / name / "comparison_metrics.json", ab)
        out[name] = {"status": "ok", "pair": ab["runs"], "dir": f"compare/{scope}/{key}/{name}", "charts": names,
                     "scores": {k: v["delta"] for k, v in ab["scores"].items()}, "timing": ab["timing"], "llm_calls": ab["llm_calls"]}
        if name == LLM_PAIR:                               # chart 06 inside both runs' charts/ folders
            for prof, run in ((a, ra), (b, rb)):
                rd = Path(root) / "runs" / ("offline" if prof == "offline" else "dynamic") / ("llm" if prof == "dynamic_llm" else "no_llm") / run["run_id"]
                for n in names:
                    (rd / "charts").mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(base / name / n, rd / "charts" / n.replace("comparison_delta", CHART_FILES[5]))
                if run.get("run_id") != metrics.get("run_id"):
                    p_ = rd / "run_metrics.json"
                    data = read_json(p_)
                    if isinstance(data, dict):
                        data["ablation"] = out[name]
                        data.setdefault("artifacts", {})["charts"] = sorted(set(data["artifacts"].get("charts", [])) |
                                                                           {n.replace("comparison_delta", CHART_FILES[5]) for n in names})
                        write_json(p_, data)
    have = {p: r for p, r in latest.items() if r is not None}
    if len(have) == 3:
        out["all_three"] = {"status": "ok", "charts": _save(chart_three(have, key, scope), base / "all_three", "comparison_all_three"),
                            "dir": f"compare/{scope}/{key}/all_three",
                            "runs": {p: r["run_id"] for p, r in have.items()}}
    else:
        out["all_three"] = {"status": "waiting", "reason": "needs a completed run of all three run types"}
    write_json(base / "index.json", {"generated": utc_now(), "key": key, "scope": scope, "comparisons": out,
                                     "latest_runs": {p: (r or {}).get("run_id") for p, r in latest.items()}})
    return out


# =====================================================================================================
# entry points
# =====================================================================================================
PIPELINE_CHARTS: List[Tuple[str, Callable[[Dict[str, Any]], Any]]] = [
    (CHART_FILES[0], chart_test_coverage), (CHART_FILES[1], chart_latency), (CHART_FILES[2], chart_contributions),
    (CHART_FILES[3], chart_explainability), (CHART_FILES[4], chart_overview), (CHART_FILES[6], chart_metric_coverage)]


def render_run(metrics: Dict[str, Any], run_dir: Path, root: Optional[Path] = None) -> Dict[str, Any]:
    """Render every chart that applies to this run. Mutates metrics['artifacts'] and metrics['ablation']; the caller saves it."""
    root = outputs_root(root)
    charts_dir = Path(run_dir) / "charts"
    plans = PIPELINE_CHARTS[:1] if metrics.get("kind") == "tests" else PIPELINE_CHARTS
    produced: List[str] = []
    errors: Dict[str, str] = {}
    for stem, fn in plans:
        try:
            produced += _save(fn(metrics), charts_dir, stem)
        except Exception as exc:                          # one broken chart must not block the others
            errors[stem] = f"{type(exc).__name__}: {exc}"
            _plt().close("all")
    if metrics.get("kind") == "pipeline":
        try:
            comps = refresh_comparisons(root, metrics, Path(run_dir))
            metrics["comparisons"] = {k: {kk: vv for kk, vv in v.items() if kk in ("status", "reason", "dir")} for k, v in comps.items()}
            metrics["ablation"] = comps.get(LLM_PAIR) if metrics.get("run_mode") == "dynamic" else None
            produced += [c.replace("comparison_delta", CHART_FILES[5]) for c in (metrics["ablation"] or {}).get("charts", [])]
        except Exception as exc:
            errors["comparisons"] = f"{type(exc).__name__}: {exc}"
            metrics["ablation"] = {"status": "error", "reason": errors["comparisons"]}
            _plt().close("all")
    art = metrics.setdefault("artifacts", {})
    art["charts_dir"] = "charts"
    art["charts"] = sorted(set(produced))
    if errors:
        art["errors"] = errors
        for stem, err in errors.items():
            print(f"[telemetry] chart {stem} failed: {err}", file=sys.stderr, flush=True)
    return metrics


def rerender(run_dir: Path, root: Optional[Path] = None) -> List[str]:
    run_dir = Path(run_dir)
    m = read_json(run_dir / "run_metrics.json")
    if not isinstance(m, dict):
        raise FileNotFoundError(f"no run_metrics.json in {run_dir}")
    if root is None:                                      # <root>/runs/<mode>/<variant>/<run_id>
        root = run_dir.parents[3]
    m = render_run(m, run_dir, root)
    write_json(run_dir / "run_metrics.json", m)
    return m["artifacts"]["charts"]


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-dir", help="re-render the charts of one run folder")
    ap.add_argument("--all", action="store_true", help="re-render every run under the outputs folder")
    ap.add_argument("--root", help="outputs folder (default: ./outputs or ESG_TELEMETRY_DIR)")
    a = ap.parse_args(argv)
    root = outputs_root(Path(a.root) if a.root else None)
    dirs: List[Path] = []
    if a.run_dir:
        dirs = [Path(a.run_dir)]
    elif a.all:
        dirs = sorted(p.parent for p in (root / "runs").glob("*/*/*/run_metrics.json") if p.parent.parent.name in ("llm", "no_llm"))
    else:
        ap.error("pass --run-dir <folder> or --all")
    for d in dirs:
        try:
            print(f"{d}: {len(rerender(d, root))} chart files")
        except Exception as exc:
            print(f"{d}: failed - {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
