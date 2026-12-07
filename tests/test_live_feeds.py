"""Live news / live air-quality providers, tested with fake HTTP replies (no network needed)."""
import _env  # noqa: F401  (must be first: redirects agent output to a temp folder)
import os
import unittest
from unittest.mock import MagicMock, patch

import pandas as pd

from esg_agents import data_providers as dp
from esg_agents.agent2_environmental import EnvironmentalAgent, cpcb_sub_index
from esg_agents.agent3_news_sentiment import NewsSentimentAgent, rule_nature
from esg_agents.telemetry import RunTracker

GOOGLE_RSS = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>
<item><title>TCS fined over emission violation at Pune campus - Example Times</title>
<link>https://news.google.com/rss/articles/abc</link><pubDate>{d}</pubDate>
<source url="https://www.exampletimes.com">Example Times</source></item>
<item><title>TCS launches renewable energy push - Green Daily</title>
<link>https://news.google.com/rss/articles/def</link><pubDate>{d}</pubDate>
<source url="https://greendaily.in">Green Daily</source></item></channel></rss>"""


def _rss():
    from email.utils import format_datetime
    from datetime import datetime, timezone
    return GOOGLE_RSS.format(d=format_datetime(datetime.now(timezone.utc)))


def _resp(status=200, text="", js=None, headers=None):
    r = MagicMock()
    r.status_code, r.text, r.content, r.headers = status, text, text.encode(), headers or {}
    r.json.return_value = js
    r.raise_for_status.side_effect = None if status < 400 else RuntimeError(f"HTTP {status}")
    return r


class NewsProviderTests(unittest.TestCase):
    def setUp(self):
        dp.reset_gdelt_circuit()
        self.patches = [patch.object(dp, "_cache_get", return_value=None), patch.object(dp, "_cache_put"),
                        patch.object(dp, "_cache_get_stale", return_value=None),
                        patch.object(dp, "GDELT_MIN_INTERVAL", 0.0), patch("time.sleep")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_query_name_drops_parentheses(self):
        self.assertEqual(dp.news_query_name("Eternal (formerly Zomato)"), "Eternal")

    def test_rss_parser_normalises_google_rows(self):
        rows = dp.parse_news_rss(_rss(), "google")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["title"], "TCS fined over emission violation at Pune campus")
        self.assertEqual(rows[0]["domain"], "www.exampletimes.com")
        self.assertRegex(rows[0]["seendate"], r"^\d{8}T\d{6}Z$")

    def test_gdelt_429_falls_through_to_google_news(self):
        def fake_get(url, **kw):
            if "gdeltproject" in url:
                return _resp(429, "Please limit requests to one every 5 seconds")
            return _resp(200, _rss())
        with patch("requests.get", side_effect=fake_get):
            res = dp.fetch_news("Tata Consultancy Services", company_code="TCS")
        self.assertTrue(res.ok)
        self.assertEqual(res.source, "Google News RSS")
        self.assertTrue(res.fallback_used)
        self.assertEqual(len(res.payload), 2)
        self.assertIn("GDELT failed", res.provenance["note"])
        self.assertEqual(res.provenance["kind"], "live")

    def test_gdelt_success_is_used_first(self):
        art = [{"title": "TCS emissions fall", "url": "u", "seendate": "20261120T100000Z", "domain": "d"}]
        with patch("requests.get", return_value=_resp(200, "{}", js={"articles": art})):
            res = dp.fetch_news("Tata Consultancy Services")
        self.assertEqual((res.source, res.fallback_used), ("GDELT", False))

    def test_all_providers_failing_is_reported_not_hidden(self):
        with patch("requests.get", return_value=_resp(503, "down")):
            res = dp.fetch_news("Tata Consultancy Services")
        self.assertFalse(res.ok)
        self.assertEqual(res.provenance["status"], "failed")

    def test_live_headlines_flow_through_agent3_without_an_llm(self):
        def fake_get(url, **kw):
            return _resp(429, "slow down") if "gdeltproject" in url else _resp(200, _rss())
        with patch("requests.get", side_effect=fake_get):
            t = RunTracker("news-live")
            a = NewsSentimentAgent(verbose=False, companies=["TCS"], dynamic=True, tracker=t)
            with t.stage("acq"):
                out = a.t_load()
            self.assertEqual(out["source"], "Google News RSS")
            a.t_attribute(True)
            scored = a.t_score()
        self.assertGreaterEqual(scored["esg_relevant"], 2)

    def test_rule_path_keeps_esg_headlines_when_no_llm_judged_them(self):
        a = NewsSentimentAgent(verbose=False, companies=["TCS"])
        a.memory["corpus"] = pd.DataFrame({
            "Title": ["TCS fined Rs 5 crore over emission violation", "TCS wins deal with European bank"],
            "Description": ["", ""], "Content": ["", ""], "Date": pd.to_datetime(["2026-11-01"] * 2), "URL": ["a", "b"]})
        a.t_attribute(True)
        self.assertEqual(a.t_score()["esg_relevant"], 1)
        self.assertEqual(a.memory["scored"].iloc[0]["Nature"], "verified_finding")
        self.assertEqual(rule_nature("TCS faces probe over labour norms"), "allegation")


class AirProviderTests(unittest.TestCase):
    def _payload(self, pm25=120.0):
        times = pd.date_range(end=pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None).floor("h"), periods=48, freq="h")
        h = {"time": [t.strftime("%Y-%m-%dT%H:%M") for t in times], "pm2_5": [pm25] * 48, "pm10": [200.0] * 48,
             "nitrogen_dioxide": [50.0] * 48, "sulphur_dioxide": [10.0] * 48,
             "carbon_monoxide": [900.0] * 48, "ozone": [40.0] * 48}
        return {"hourly": h}

    def test_fractional_concentrations_are_scored(self):
        self.assertAlmostEqual(cpcb_sub_index("PM2.5", 30.4), 51, delta=1)
        self.assertEqual(cpcb_sub_index("PM2.5", 900), 500)

    def test_open_meteo_rows_use_cpcb_averaging(self):
        rows = dp.open_meteo_rows([self._payload()], ["mumbai"])
        by = {r["pollutant_id"]: r["pollutant_avg"] for r in rows}
        self.assertEqual(set(by), {"PM2.5", "PM10", "NO2", "SO2", "CO", "OZONE"})
        self.assertAlmostEqual(by["PM2.5"], 120.0)
        self.assertAlmostEqual(by["CO"], 0.9)          # ug/m3 -> mg/m3

    def test_live_air_falls_back_to_open_meteo_without_a_key(self):
        with patch.dict(os.environ, {"DATA_GOV_IN_API_KEY": ""}), \
                patch.object(dp, "_cache_get", return_value=None), patch.object(dp, "_cache_put"), \
                patch("requests.get", return_value=_resp(200, "{}", js=[self._payload(), self._payload(60)])):
            t = RunTracker("air-live")
            res = dp.fetch_live_air(["mumbai", "pune"], t)
        self.assertEqual(res.provenance["kind"], "live")
        self.assertIn("Open-Meteo", res.provenance["source"])
        rec = next(x for x in t.data_sources if x["key"] == "air_quality:cpcb")
        self.assertEqual(rec["kind"], "live")

    def test_agent2_reports_live_aqi_next_to_the_baseline(self):
        frame = pd.DataFrame(dp.open_meteo_rows([self._payload(), self._payload(60)], ["mumbai", "pune"]))
        live = dp.DataResult("success", "Open-Meteo", frame)
        live.provenance = {"category": "air_quality", "source": "Open-Meteo CAMS (modelled, CPCB AQI method)",
                           "kind": "live", "as_of": None, "rows": len(frame), "status": "success", "note": ""}
        with patch.object(dp, "fetch_live_air", return_value=live):
            a = EnvironmentalAgent(verbose=False, companies=["TCS"], dynamic=True)
            self.assertTrue(a.t_load()["ok"])
            out = a.t_score("TCS")
        self.assertTrue(out["ok"])
        rows = pd.DataFrame(a.memory["rows"])
        mumbai = rows[rows["City"] == "Mumbai"].iloc[0]
        self.assertIsNotNone(mumbai["Live_AQI"])
        self.assertGreater(mumbai["Live_AQI"], 100)
        self.assertIn("CPCB city_day", mumbai["AQI_Source"])      # the 3-year baseline still drives the score
        pune = rows[rows["City"] == "Pune"].iloc[0]
        self.assertIn("Open-Meteo", pune["AQI_Source"])           # no history for Pune: live reading is the evidence

    def test_cpcb_new_column_names_are_normalised(self):
        raw = pd.DataFrame([{"City": "Mumbai", "Station": "Bandra", "Pollutant_Id": "PM2.5", "Avg_Value": "88",
                             "Min_Value": "NA", "Max_Value": "120", "Last_Update": "01-12-2026 10:00:00"}])
        out = dp.normalize_cpcb_frame(raw)
        self.assertIn("pollutant_avg", out.columns)
        with self.assertRaises(ValueError):
            dp.normalize_cpcb_frame(pd.DataFrame([{"foo": 1}]))

    def test_agent2_survives_a_live_frame_with_the_wrong_schema(self):
        bad = dp.DataResult("success", "data.gov.in CPCB", pd.DataFrame([{"foo": 1}]))
        bad.provenance = {"category": "air_quality", "source": "data.gov.in CPCB", "kind": "live", "rows": 1,
                          "status": "success", "note": ""}
        with patch.object(dp, "fetch_live_air", return_value=bad):
            a = EnvironmentalAgent(verbose=False, companies=["TCS"], dynamic=True)
            self.assertTrue(a.t_load()["ok"])
            self.assertTrue(a.t_score("TCS")["ok"])

    def test_offline_agent2_never_reports_live_values(self):
        a = EnvironmentalAgent(verbose=False, companies=["TCS"], dynamic=False)
        a.t_load()
        a.t_score("TCS")
        self.assertTrue(all(r["Live_AQI"] is None for r in a.memory["rows"]))


class SameStoryTests(unittest.TestCase):
    def test_one_syndicated_story_counts_once(self):
        from esg_agents.agent3_news_sentiment import merge_same_story
        titles = ["US freezes green card program for Infosys, TCS, Microsoft",
                  "US freezes Microsoft, Adobe, Infosys green-card applications over alleged fraud",
                  "US freezes Microsoft, Adobe, Infosys green-card applications over alleged fraud",
                  "US Visa Chaos: Tata, Wipro, Infosys among IT firms suspended from US green card programme",
                  "Six Young Researchers Win Infosys Prize 2026, From Climate Economics to Quantum Simulation",
                  "Infosys unveils renewable energy target for 2030"]
        att = pd.DataFrame({"Company_Code": ["INFY"] * 6, "Title": titles,
                            "Date": pd.to_datetime(["2026-10-09", "2026-10-08", "2026-10-09", "2026-10-08",
                                                    "2026-11-13", "2026-11-14"])})
        out, merged = merge_same_story(att, {"INFY": ["Infosys"]})
        self.assertEqual(len(out), 3)          # green-card story once, prize once, renewable target once
        self.assertEqual(merged, 3)
        self.assertEqual(int(out["Story_Copies"].max()), 4)


class LiveBlendTests(unittest.TestCase):
    def setUp(self):
        from esg_agents.engine.anchors import load_anchors
        self.anchors = load_anchors()

    def test_blend_uses_only_available_signals(self):
        from esg_agents.agent6_master_scoring import blend_live
        w = self.anchors["live_signals"]["weights"]
        out = blend_live(80.0, {"News_Score_10": 4.0, "Env_Context_Score_10": 6.0}, self.anchors)   # no market
        wsum = w["news"] + w["air_quality"]
        live = 10 * (w["news"] * 4 + w["air_quality"] * 6) / wsum
        self.assertAlmostEqual(out["weight"], wsum)
        self.assertAlmostEqual(out["master"], (1 - wsum) * 80 + wsum * live)
        self.assertEqual(set(out["used"]), {"news", "air_quality"})

    def test_no_signal_means_no_change_and_nothing_is_defaulted(self):
        from esg_agents.agent6_master_scoring import blend_live
        out = blend_live(80.0, {"News_Score_10": None}, self.anchors)
        self.assertEqual((out["master"], out["weight"], out["adjustment"]), (80.0, 0.0, 0.0))

    def test_offline_agent6_ignores_live_signals(self):
        from esg_agents.agent6_master_scoring import MasterScoringAgent
        a = MasterScoringAgent(verbose=False, companies=["TCS"], dynamic=False)
        self.assertFalse(a.dynamic)


class Agent8OrderGuard(unittest.TestCase):
    """Regression: an LLM planner picked run_nse_top200 first and the batch died with TypeError after ~54 minutes."""

    def _agent(self):
        from esg_agents.agent8_validation_research import ValidationResearchAgent
        return ValidationResearchAgent(verbose=False)

    def test_analysis_before_load_is_rejected_by_the_guardrail(self):
        from esg_agents.framework.llm import Decision
        a = self._agent()
        state = {"loaded": False, "pending": ["nse_top200"], "interpreted": False}
        self.assertIn("load_results", a.check_args(Decision("run_nse_top200"), state))
        self.assertIsNone(a.check_args(Decision("load_results"), state))

    def test_interpret_and_finalize_wait_for_the_analyses(self):
        from esg_agents.framework.llm import Decision
        a = self._agent()
        s = {"loaded": True, "pending": ["esg_news"], "interpreted": False}
        self.assertIsNotNone(a.check_args(Decision("interpret"), s))
        self.assertIsNotNone(a.check_args(Decision("finalize"), s))
        self.assertIsNone(a.check_args(Decision("finalize"), {"loaded": True, "pending": [], "interpreted": True}))

    def test_running_an_analysis_on_unloaded_data_loads_it_instead_of_crashing(self):
        a = self._agent()
        out = a.t_run("nse_top200")                  # memory["data"] is None here
        self.assertIn("ok", out)                     # a result dict, never a TypeError


class NewestResultTests(unittest.TestCase):
    """Dashboard must show the newest finished result; older runs are only listed as 'previous'."""

    def _make(self, root, batch_finished, run_finished):
        import json
        import pathlib
        root = pathlib.Path(root)
        b = root / "batch_dynamic"
        b.mkdir(parents=True)
        (b / "esg_master_scores.csv").write_text("Company_Code,Company_Name,Master_ESG_Score,Rank\nTCS,TCS,80,5\n")
        (b / "run_mode.json").write_text(json.dumps({"finished": batch_finished, "kind": "batch", "live_data": True}))
        r = root / "data_runs" / "dynamic" / "TCS_20261125_161751"
        r.mkdir(parents=True)
        (r / "esg_master_scores.csv").write_text("Company_Code,Company_Name,Master_ESG_Score,Rank\nTCS,TCS,80,5\n")
        (r / "run_mode.json").write_text(json.dumps({"finished": run_finished, "kind": "on_demand"}))
        (r / "agent_run_report.json").write_text(json.dumps(
            {"agents": [{"status": "completed"}], "companies": ["TCS"], "finished": run_finished}))

    def test_batch_newer_than_single_run_wins(self):
        import tempfile
        from backend import app as be
        with tempfile.TemporaryDirectory() as d, patch.object(be, "BASE", __import__("pathlib").Path(d)), \
                patch.object(be, "RUNS_ROOT", __import__("pathlib").Path(d) / "data_runs"):
            self._make(d, "2026-12-01T19:00:00", "2026-11-25T16:17:51")
            res = be.company_results("dynamic", "TCS")
            self.assertEqual(res[0]["run"], "batch")
            info = be.result_info("dynamic", "TCS_20261125_161751", "TCS")
            self.assertFalse(info["is_latest"])
            self.assertEqual(info["latest"]["run"], "batch")

    def test_single_run_newer_than_batch_wins(self):
        import tempfile
        from backend import app as be
        with tempfile.TemporaryDirectory() as d, patch.object(be, "BASE", __import__("pathlib").Path(d)), \
                patch.object(be, "RUNS_ROOT", __import__("pathlib").Path(d) / "data_runs"):
            self._make(d, "2026-11-20T10:00:00", "2026-11-25T16:17:51")
            self.assertEqual(be.company_results("dynamic", "TCS")[0]["run"], "TCS_20261125_161751")


class RunLifecycleTests(unittest.TestCase):
    def test_end_time_uses_start_plus_duration(self):
        from backend import app as be
        self.assertEqual(be._end("2026-11-25T16:14:00", 120, "2026-11-25T10:46:00"), "2026-11-25T16:16:00")

    def test_newest_always_wins_whatever_the_source(self):
        import tempfile, pathlib
        from backend import app as be
        with tempfile.TemporaryDirectory() as d, patch.object(be, "BASE", pathlib.Path(d)), \
                patch.object(be, "RUNS_ROOT", pathlib.Path(d) / "data_runs"):
            NewestResultTests()._make(d, "2026-12-01T19:00:00", "2026-11-25T16:17:51")
            self.assertEqual(be.company_results("dynamic", "TCS")[0]["run"], "batch")
            self.assertEqual(be.company_results("dynamic", "TCS")[0]["source"], "batch")

    def test_startup_reaper_removes_unfinished_runs_and_staging(self):
        import tempfile, pathlib
        from backend import app as be
        with tempfile.TemporaryDirectory() as d, patch.object(be, "BASE", pathlib.Path(d)), \
                patch.object(be, "RUNS_ROOT", pathlib.Path(d) / "data_runs"), \
                patch.object(be, "JOBS_ROOT", pathlib.Path(d) / "jobs"):
            half = pathlib.Path(d) / "data_runs" / "dynamic" / "TCS_half"
            half.mkdir(parents=True)
            (half / "partial.csv").write_text("x")
            stage = pathlib.Path(d) / ".batch_dynamic_x.staging"
            stage.mkdir()
            out = be.reap_incomplete()
            self.assertFalse(half.exists())
            self.assertFalse(stage.exists())
            self.assertGreaterEqual(out["removed"], 2)


if __name__ == "__main__":
    unittest.main()
