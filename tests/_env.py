"""Import first in every test module: sends all agent output to a throw-away folder.

It also switches on run telemetry for the suite: every `python -m unittest ...` run in this process is recorded
(pass/fail per module, edge-case tests, timings) and charted under outputs/runs/ (set ESG_TELEMETRY=0 to disable)."""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("ESG_OUT_DIR", tempfile.mkdtemp(prefix="esg_test_"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault("ESG_TELEMETRY_TRIGGER", "test_suite")      # pipeline runs spawned by tests are labelled
try:
    from telemetry.run_tracker import install_test_hook
    install_test_hook()
except Exception as _exc:                                          # telemetry must never break the tests
    print(f"[telemetry] test hook not installed: {type(_exc).__name__}: {_exc}", file=sys.stderr)
