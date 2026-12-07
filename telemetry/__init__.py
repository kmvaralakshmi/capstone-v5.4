"""Run telemetry, ablation tracking and chart generation for the ESG pipeline and its test suite.

    telemetry.run_tracker   collects timings, call counts, peak memory, status, results and test outcomes
    telemetry.visualizer    turns run_metrics.json into PNG/SVG charts (01..06) and the With/Without-LLM ablation
    telemetry.common        paths, labels, the fixed colour palette and small readers used by the dashboard API

Nothing here imports esg_agents at import time, so ESG_MODE can still be set by run_agents.py first.
Set ESG_TELEMETRY=0 to switch the whole layer off.
"""
