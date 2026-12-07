"""Dynamic data providers with caching, fallback and telemetry.

    market  : Yahoo Finance via `yfinance` (free, no key, covers every NSE ticker
              as SYMBOL.NS)  ->  fallback: bundled price fixture + optional snapshot
    news    : GDELT DOC 2.0 API (free, no key)  ->  fallback: bundled news CSV
    air     : data.gov.in CPCB feed when DATA_GOV_IN_API_KEY is set, otherwise
              the bundled CPCB snapshot; OpenAQ v3 is an optional provider helper

NOTE: Yahoo is not an official NSE feed. It is used because the official NSE
historical endpoints need session handling/licensing; MarketProvider is a small
interface, so an NSE-bhavcopy provider can be added without touching agents.

Each fetch returns a DataResult with explicit source provenance and (when a
RunTracker is given) records its span and provenance for the run report.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from .common import ROOT

CACHE = ROOT / "data" / "cache"
HTTP_TIMEOUT = int(os.getenv("HTTP_TIMEOUT_SECONDS", "25"))


@dataclass
class DataResult:
    status: str                       # success | cached | fallback | failed
    source: str
    payload: Any = None
    seconds: float = 0.0
    fallback_used: bool = False
    error: Optional[str] = None
    retrieved_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    provenance: Dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status in ("success", "cached", "fallback") and self.payload is not None


def _cache_path(kind: str, key: str) -> Path:
    d = CACHE / kind
    d.mkdir(parents=True, exist_ok=True)
    return d / (hashlib.sha256(key.encode()).hexdigest()[:24] + ".json")


def _cache_get(kind: str, key: str, max_age_s: int):
    p = _cache_path(kind, key)
    if p.exists() and time.time() - p.stat().st_mtime < max_age_s:
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def _cache_put(kind: str, key: str, value) -> None:
    _cache_path(kind, key).write_text(json.dumps(value, default=str), encoding="utf-8")


def _cache_get_stale(kind: str, key: str) -> Optional[Any]:
    p = _cache_path(kind, key)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _date_bounds(values, dayfirst: bool = False):
    dates = pd.to_datetime(pd.Series(values), errors="coerce", utc=True, dayfirst=dayfirst).dropna()
    if dates.empty:
        return None, None
    return dates.min().date().isoformat(), dates.max().date().isoformat()


def _record_source(tracker, key: str, record: Dict[str, Any]) -> None:
    if tracker is not None:
        tracker.record_data_source(key, record)


# ----------------------------------------------------------------- market ---
def market_metrics(close: pd.Series, fy_start="2024-04-01", fy_end="2025-03-31",
                   as_of: Optional[str] = None) -> Dict[str, Any]:
    """Return/volatility/drawdown figures from a date-indexed close series."""
    s = close.dropna().sort_index()
    if as_of:
        s = s[s.index <= pd.Timestamp(as_of)]
    if len(s) < 60:
        return {}
    end = s.index.max()

    def ret(days):
        w = s[s.index >= end - pd.Timedelta(days=days)]
        return None if len(w) < 5 else float(w.iloc[-1] / w.iloc[0] - 1) * 100

    fy = s[(s.index >= fy_start) & (s.index <= fy_end)]
    fy_ret = None if len(fy) < 100 else float(fy.iloc[-1] / fy.iloc[0] - 1) * 100
    base = fy if len(fy) >= 100 else s[s.index >= end - pd.Timedelta(days=365)]
    daily = base.pct_change().dropna()
    return {"Return_1M_Pct": ret(30), "Return_3M_Pct": ret(91), "Return_6M_Pct": ret(182),
            "Return_1Y_Pct": ret(365), "Return_3Y_Pct": ret(365 * 3),
            "FY_Return_Pct": fy_ret,
            "Volatility_Pct": float(daily.std() * np.sqrt(252) * 100) if len(daily) > 20 else None,
            "Max_Drawdown_Pct": float((base / base.cummax() - 1).min() * 100) if len(base) > 20 else None,
            "Data_Points": int(len(s)), "Window_End": str(end.date()),
            "Window_Policy": "capped_to_offline_history" if as_of else "latest_available"}


_STATIC = {"df": None}


def _static_frame() -> Optional[pd.DataFrame]:
    """Offline prices: the bundled benchmark fixture plus an optional snapshot produced by
    tools/fetch_market_snapshot.py (run once with internet access; keeps later runs reproducible)."""
    if _STATIC["df"] is None:
        files = [ROOT / "data" / "benchmark" / "stock" / "prices_fixture.csv",
                 ROOT / "data" / "benchmark" / "stock" / "market_snapshot.csv"]
        frames = []
        for f in files:
            if f.exists():
                d = pd.read_csv(f, usecols=["Date", "Close", "Ticker"])
                d["Ticker"] = d["Ticker"].str.replace(".BO", ".NS", regex=False)
                frames.append(d)
        _STATIC["df"] = pd.concat(frames).drop_duplicates(["Ticker", "Date"], keep="last") if frames else pd.DataFrame()
    return _STATIC["df"]


def _static_close(ticker: str) -> Optional[pd.Series]:
    all_ = _static_frame()
    if all_ is None or all_.empty:
        return None
    d = all_[all_["Ticker"] == ticker]
    if d.empty:
        return None
    d["Date"] = pd.to_datetime(d["Date"], errors="coerce")
    d = d.dropna(subset=["Date"]).set_index("Date")["Close"]
    return d if len(d) else None


def _static_window_end(ticker: str, alternates: List[str]) -> Optional[str]:
    for symbol in [ticker] + alternates:
        close = _static_close(symbol)
        if close is not None:
            return str(close.index.max().date())
    return None


def fetch_market(ticker: str, dynamic: bool = True, tracker=None, stage: str = "data_acquisition",
                 alternates: Optional[List[str]] = None, company_code: Optional[str] = None,
                 fallback_reason: Optional[str] = None) -> DataResult:
    t0 = time.perf_counter()
    span = tracker.span(f"market:{ticker}", stage, "yfinance" if dynamic else "static") if tracker else None
    rec = span.__enter__() if span else {}
    try:
        res = _fetch_market_inner(ticker, dynamic, alternates or [])
        if res.ok and not dynamic and fallback_reason is None:
            res.status, res.fallback_used, res.error = "success", False, None
        elif res.ok and fallback_reason:
            res.status, res.fallback_used, res.error = "fallback", True, fallback_reason
        res.seconds = round(time.perf_counter() - t0, 3)
        if res.status == "cached":
            kind = "cache"
        elif dynamic and res.fallback_used:
            kind = "bundled"
        elif dynamic:
            kind = "live"
        elif fallback_reason:
            kind = "bundled"
        else:
            kind = "static"
        payload = res.payload if isinstance(res.payload, dict) else {}
        res.provenance = {
            "category": "prices", "company_code": company_code, "source": res.source,
            "kind": kind, "as_of": payload.get("Window_End"),
            "rows": int(payload.get("Data_Points", 0)),
            "status": "failed" if not res.ok else "fallback" if res.fallback_used else "success",
            "note": res.error or "",
        }
        _record_source(tracker, f"prices:{company_code or ticker}", res.provenance)
        rec.update({"status": "success" if res.ok else "failed", "fallback_used": res.fallback_used,
                    "source": res.source, "error": res.error})
        if res.fallback_used and dynamic:
            rec["status"] = "failed"
        if span:
            span.__exit__(None, None, None)
        return res
    except Exception as exc:  # pragma: no cover
        failure = DataResult("failed", "Yahoo Finance", error=str(exc))
        failure.provenance = {
            "category": "prices", "company_code": company_code, "source": failure.source,
            "kind": "live" if dynamic else "static", "as_of": None, "rows": 0,
            "status": "failed", "note": str(exc),
        }
        _record_source(tracker, f"prices:{company_code or ticker}", failure.provenance)
        if span:
            span.__exit__(type(exc), exc, None)
        return failure


def _fetch_market_inner(ticker: str, dynamic: bool, alternates: List[str]) -> DataResult:
    err = None
    if dynamic:
        # Dynamic prices are capped to the offline window end so the two modes can be compared like for like. Set
        # MARKET_ALIGN_TO_OFFLINE=0 to use today's latest prices instead.
        as_of = _static_window_end(ticker, alternates) if os.getenv("MARKET_ALIGN_TO_OFFLINE", "1") != "0" else None
        for tk in [ticker] + list(alternates):
            cached = _cache_get("market", tk + "|raw", 6 * 3600)
            if cached:
                s = pd.Series(cached["close"], index=pd.to_datetime(cached["dates"]))
                return DataResult("cached", "yfinance(cache)",
                                  market_metrics(s, as_of=as_of) | {"Source": f"yfinance(cache) {tk}"})
            try:
                import yfinance as yf
                # auto_adjust=False: raw closing prices, the same basis as the bundled fixture (dividend-adjusted closes made
                # the dynamic 1Y/3Y returns look 3-7 points better than the offline ones for the same window)
                h = yf.Ticker(tk).history(period="4y", auto_adjust=False)
                if h is not None and len(h) > 60:
                    s = h["Close"].copy()
                    s.index = pd.to_datetime(s.index).tz_localize(None)
                    _cache_put("market", tk + "|raw", {"dates": [str(i.date()) for i in s.index], "close": [float(x) for x in s.values]})
                    return DataResult("success", "yfinance",
                                      market_metrics(s, as_of=as_of) | {"Source": f"yfinance {tk}"})
                err = f"yfinance: no data for {tk}"
            except Exception as exc:
                err = f"yfinance {tk}: {type(exc).__name__}: {exc}"
    s = _static_close(ticker)
    if s is not None:
        m = market_metrics(s)
        if m:
            return DataResult("fallback", "static price fixture/snapshot", m | {"Source": "static"}, fallback_used=True, error=err)
    return DataResult("failed", "market", None, error=err or "no price data available")


# ------------------------------------------------------------------- news ---
# Provider ladder (all free, no key):  GDELT DOC 2.0  ->  Google News RSS  ->  Bing News RSS  -> stale cache.
# GDELT is the best source but answers HTTP 429 unless requests are >= 5 s apart (it also throttles per IP), so
# every GDELT call goes through one process-wide throttle. When it still fails the RSS providers are tried for the
# SAME company immediately, so "live news" no longer depends on a single flaky endpoint.
GDELT_TIMEOUT = int(os.getenv("GDELT_TIMEOUT_SECONDS", "15"))
GDELT_MIN_INTERVAL = float(os.getenv("GDELT_MIN_INTERVAL_SECONDS", "5.5"))
NEWS_PROVIDERS = [p.strip().lower() for p in os.getenv("NEWS_PROVIDERS", "gdelt,google,bing").split(",") if p.strip()]
NEWS_WINDOW_DAYS = int(os.getenv("NEWS_WINDOW_DAYS", "90"))
USER_AGENT = os.getenv("HTTP_USER_AGENT", "Mozilla/5.0 (compatible; ESG-Capstone/5.5; academic research)")
_GDELT = {"fails": 0, "ok": 0, "last_error": None, "last_call": 0.0}
_NEWS = {"all_fail": 0}
_GDELT_LOCK = threading.Lock()
ESG_QUERY_TERMS = ("ESG OR sustainability OR emissions OR pollution OR governance OR fraud OR penalty "
                   "OR lawsuit OR diversity OR layoffs OR climate")


def reset_gdelt_circuit() -> None:
    _GDELT.update({"fails": 0, "ok": 0, "last_error": None})
    _NEWS["all_fail"] = 0


def gdelt_last_error() -> Optional[str]:
    return _GDELT["last_error"]


def news_query_name(name: str) -> str:
    """'Eternal (formerly Zomato)' -> 'Eternal'; parentheses/quotes inside a GDELT or RSS phrase break the query."""
    name = re.sub(r"\(.*?\)", " ", name or "")
    name = re.sub(r"\b(formerly|erstwhile|earlier known as)\b.*$", " ", name, flags=re.I)
    return re.sub(r"[\"'()]", " ", re.sub(r"\s+", " ", name)).strip()


def _gdelt_throttle() -> None:
    """Block until >= GDELT_MIN_INTERVAL seconds passed since the previous GDELT request (any thread)."""
    with _GDELT_LOCK:
        wait = GDELT_MIN_INTERVAL - (time.monotonic() - _GDELT["last_call"])
        if wait > 0:
            time.sleep(wait)
        _GDELT["last_call"] = time.monotonic()


def _fmt_seendate(ts) -> str:
    t = pd.Timestamp(ts)
    if t.tzinfo is not None:
        t = t.tz_convert("UTC")
    return t.strftime("%Y%m%dT%H%M%SZ")


def _gdelt_articles(name: str, timespan: str, maxrecords: int) -> List[Dict[str, Any]]:
    import requests
    q = f'"{name}" ({ESG_QUERY_TERMS}) sourcelang:english'
    params = {"query": q, "mode": "ArtList", "format": "json", "maxrecords": maxrecords,
              "timespan": timespan, "sort": "DateDesc"}
    last = None
    for attempt in range(3):
        _gdelt_throttle()
        try:
            r = requests.get("https://api.gdeltproject.org/api/v2/doc/doc", params=params,
                             timeout=GDELT_TIMEOUT, headers={"User-Agent": USER_AGENT})
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
            last = f"{type(exc).__name__}: {exc}"[:160]
            time.sleep(2.0 * (attempt + 1))
            continue
        if r.status_code == 429:
            retry_after = r.headers.get("Retry-After", "")
            last = "HTTP 429: GDELT rate limit"
            time.sleep(min(60.0, float(retry_after)) if retry_after.isdigit() else 8.0 * (attempt + 1))
            continue
        if r.status_code >= 500:
            last = f"HTTP {r.status_code}"
            time.sleep(3.0 * (attempt + 1))
            continue
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:120]}")
        try:
            return (r.json() or {}).get("articles", []) or []
        except ValueError:      # GDELT answers plain text for an invalid query / too-short phrase
            raise RuntimeError(f"non-JSON reply: {r.text[:120]!r}")
    raise RuntimeError(last or "no usable reply")


def parse_news_rss(xml_text: str, provider: str) -> List[Dict[str, Any]]:
    """Normalise a Google/Bing News RSS document to GDELT-shaped rows {title,url,seendate,domain,language}."""
    from email.utils import parsedate_to_datetime
    from urllib.parse import parse_qs, urlparse
    import xml.etree.ElementTree as ET
    out: List[Dict[str, Any]] = []
    root = ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        if not title or not link:
            continue
        publisher, domain = "", ""
        for child in item:
            tag = child.tag.split("}")[-1].lower()
            if tag == "source":
                publisher = (child.text or "").strip()
                domain = urlparse(child.attrib.get("url", "")).netloc
        if provider == "bing":
            real = parse_qs(urlparse(link).query).get("url")
            if real:
                link = real[0]
            domain = domain or urlparse(link).netloc
        if publisher and title.endswith(" - " + publisher):        # Google appends " - Publisher"
            title = title[: -len(publisher) - 3].rstrip()
        try:
            seen = _fmt_seendate(parsedate_to_datetime(item.findtext("pubDate") or ""))
        except Exception:
            seen = ""
        out.append({"title": title, "url": link, "seendate": seen, "domain": domain or publisher,
                    "language": "English"})
    return out


RSS_MIN_INTERVAL = float(os.getenv("RSS_MIN_INTERVAL_SECONDS", "2.5"))
_RSS_LOCK = threading.Lock()
_RSS_LAST = {"google": 0.0, "bing": 0.0}


def _rss_throttle(provider: str) -> None:
    """Google/Bing answer HTTP 429 when asked for 46 companies back to back; space the requests out."""
    with _RSS_LOCK:
        wait = RSS_MIN_INTERVAL - (time.monotonic() - _RSS_LAST[provider])
        if wait > 0:
            time.sleep(wait)
        _RSS_LAST[provider] = time.monotonic()


def _rss_articles(provider: str, name: str, window_days: int) -> List[Dict[str, Any]]:
    import requests
    terms = f'"{name}" ({ESG_QUERY_TERMS})'
    if provider == "google":
        url = "https://news.google.com/rss/search"
        params = {"q": f"{terms} when:{window_days}d", "hl": "en-IN", "gl": "IN", "ceid": "IN:en"}
    else:
        url = "https://www.bing.com/news/search"
        params = {"q": terms, "format": "rss", "setmkt": "en-IN", "qft": "sortbydate=\"1\""}
    r = None
    for attempt in range(3):
        _rss_throttle(provider)
        r = requests.get(url, params=params, timeout=HTTP_TIMEOUT, headers={"User-Agent": USER_AGENT})
        if r.status_code == 429 and attempt < 2:
            time.sleep(10.0 * (attempt + 1))           # rate limited: back off, then retry
            continue
        break
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    rows = parse_news_rss(r.content, provider)
    cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=window_days)
    kept = [x for x in rows if not x["seendate"] or
            pd.to_datetime(x["seendate"], format="%Y%m%dT%H%M%SZ", errors="coerce", utc=True) >= cutoff]
    return kept[:150]


PROVIDER_LABEL = {"gdelt": "GDELT", "google": "Google News RSS", "bing": "Bing News RSS"}


def fetch_news(query_name: str, tracker=None, stage: str = "data_acquisition",
               timespan: str = "", maxrecords: int = 120,
               company_code: Optional[str] = None) -> DataResult:
    """Recent news headlines (titles/urls/dates) for one company, trying live providers in order.

    GDELT is throttled to one request per GDELT_MIN_INTERVAL_SECONDS across all threads; after 2 GDELT failures
    in a row it is skipped for the rest of the batch (the RSS providers are still tried per company). Only if
    every provider fails does the caller fall back to the bundled corpus."""
    t0 = time.perf_counter()
    span = tracker.span(f"news:{query_name}", stage, "GDELT/Google/Bing") if tracker else None
    rec = span.__enter__() if span else {}
    name = news_query_name(query_name)
    key = f"{name}|v3|{timespan or NEWS_WINDOW_DAYS}"
    cached = _cache_get("news", key, 3 * 3600)
    attempts: List[str] = []
    res: Optional[DataResult] = None
    if cached is not None:
        res = DataResult("cached", f"{cached.get('provider', 'news')}(cache)", cached.get("articles", []))
    elif _NEWS["all_fail"] >= 3:
        stale = _cache_get_stale("news", key)
        msg = f"circuit open (no news provider reachable): {_GDELT['last_error']}"
        res = (DataResult("cached", "news(stale-cache)", stale.get("articles", []), fallback_used=True, error=msg)
               if stale else DataResult("failed", "news", None, error=msg))
    else:
        for provider in NEWS_PROVIDERS:
            if provider == "gdelt" and _GDELT["fails"] >= 2:
                attempts.append("GDELT skipped (2 consecutive failures)")
                continue
            try:
                if provider == "gdelt":
                    arts = _gdelt_articles(name, timespan or f"{max(1, NEWS_WINDOW_DAYS // 30)}m", maxrecords)
                elif provider in ("google", "bing"):
                    arts = _rss_articles(provider, name, NEWS_WINDOW_DAYS)
                else:
                    continue
            except Exception as exc:
                msg = f"{PROVIDER_LABEL.get(provider, provider)} failed: {type(exc).__name__}: {exc}"[:200]
                attempts.append(msg)
                if provider == "gdelt":
                    _GDELT["fails"] += 1
                    _GDELT["last_error"] = msg
                continue
            if provider == "gdelt":
                _GDELT["fails"] = 0
                _GDELT["ok"] += 1
            # an empty list is a valid answer ("nothing published"), but keep looking if an earlier provider failed
            if not arts and attempts and provider != NEWS_PROVIDERS[-1]:
                attempts.append(f"{PROVIDER_LABEL[provider]} returned no articles")
                continue
            _cache_put("news", key, {"provider": PROVIDER_LABEL[provider], "articles": arts})
            _NEWS["all_fail"] = 0
            res = DataResult("success", PROVIDER_LABEL[provider], arts,
                             fallback_used=bool(attempts and provider != NEWS_PROVIDERS[0]),
                             error="; ".join(attempts) or None)
            break
        if res is None:
            stale = _cache_get_stale("news", key)
            _NEWS["all_fail"] += 1
            err = "; ".join(attempts) or "no news provider configured"
            res = (DataResult("cached", "news(stale-cache)", stale.get("articles", []), fallback_used=True, error=err)
                   if stale else DataResult("failed", "news", None, error=err))
    res.seconds = round(time.perf_counter() - t0, 3)
    rows = res.payload if isinstance(res.payload, list) else []
    date_min, date_max = _date_bounds([row.get("seendate") for row in rows if isinstance(row, dict)])
    kind = "cache" if res.status == "cached" else "live"
    res.provenance = {
        "category": "news", "company_code": company_code, "source": res.source,
        "kind": kind, "date_min": date_min, "date_max": date_max, "rows": len(rows),
        "status": "failed" if not res.ok else "fallback" if res.fallback_used else "success",
        "note": res.error or "",
    }
    _record_source(tracker, f"news:{company_code or query_name}", res.provenance)
    rec.update({"status": "failed" if not res.ok else "success",
                "fallback_used": res.fallback_used, "source": res.source, "error": res.error})
    if span:
        span.__exit__(None, None, None)
    return res


# -------------------------------------------------------------------- air ---
def fetch_openaq_city(city: str, tracker=None, stage: str = "data_acquisition") -> DataResult:
    span = tracker.span(f"air_quality:openaq:{city}", stage, "OpenAQ v3") if tracker else None
    rec = span.__enter__() if span else {}

    def finish(result: DataResult, external_attempted: bool = True) -> DataResult:
        _record_source(tracker, f"air_quality:openaq:{city}", result.provenance)
        rec.update({"source": result.source,
                    "status": "failed" if external_attempted and not result.ok else "success" if result.ok else "skipped",
                    "error": result.error})
        if span:
            span.__exit__(None, None, None)
        return result

    key = os.getenv("OPENAQ_API_KEY")
    if not key:
        res = DataResult("failed", "OpenAQ v3", None, error="OPENAQ_API_KEY not set (optional)")
        res.provenance = {"category": "air_quality", "source": res.source, "kind": "live",
                          "as_of": None, "rows": 0, "status": "failed", "note": res.error}
        return finish(res, external_attempted=False)
    t0 = time.perf_counter()
    try:
        import requests
        r = requests.get("https://api.openaq.org/v3/locations", headers={"X-API-Key": key},
                         params={"limit": 20, "iso": "IN", "parameters_id": 2},   # 2 = PM2.5
                         timeout=HTTP_TIMEOUT)
        r.raise_for_status()
        rows = [x for x in r.json().get("results", []) if city.lower() in json.dumps(x).lower()]
        res = DataResult("success", "OpenAQ v3", rows, seconds=round(time.perf_counter() - t0, 3))
        res.provenance = {"category": "air_quality", "source": res.source, "kind": "live",
                          "as_of": res.retrieved_at[:10], "rows": len(rows),
                          "status": "success", "note": ""}
        return finish(res)
    except Exception as exc:
        res = DataResult("failed", "OpenAQ v3", None, error=f"{type(exc).__name__}: {exc}")
        res.provenance = {"category": "air_quality", "source": res.source, "kind": "live",
                          "as_of": None, "rows": 0, "status": "failed", "note": res.error}
        return finish(res)


CPCB_RESOURCE = "3b01bcb8-0b14-4abf-b6f2-c1bfd384ba69"       # data.gov.in: real-time AQI (CPCB), pollutant rows
CPCB_TTL_HOURS = 3
CPCB_READ_TIMEOUT = int(os.getenv("CPCB_READ_TIMEOUT_SECONDS", "45"))
CPCB_CACHE_PATH = ROOT / "data" / "cache" / "air_quality" / "cpcb_realtime.json"
CPCB_SNAPSHOT_PATH = ROOT / "data" / "benchmark" / "air_quality" / "realtime_aqi.csv"


CPCB_COLUMN_ALIASES = {
    "avg_value": "pollutant_avg", "avg": "pollutant_avg", "pollutant_average": "pollutant_avg",
    "min_value": "pollutant_min", "min": "pollutant_min", "max_value": "pollutant_max", "max": "pollutant_max",
    "pollutant": "pollutant_id", "pollutant_name": "pollutant_id", "parameter": "pollutant_id",
    "last_updated": "last_update", "lastupdate": "last_update", "timestamp": "last_update",
    "station_name": "station", "city_name": "city",
}
CPCB_REQUIRED = ("city", "station", "pollutant_id", "pollutant_avg")
_POLLUTANT_NAMES = {"PM2.5": "PM2.5", "PM-2.5": "PM2.5", "PM25": "PM2.5", "PM10": "PM10", "PM-10": "PM10",
                    "NO2": "NO2", "SO2": "SO2", "CO": "CO", "OZONE": "OZONE", "O3": "OZONE", "NH3": "NH3"}


def normalize_cpcb_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """data.gov.in has served this resource with different column names over time (pollutant_avg vs avg_value...).
    Map them to the names the agents use and raise ValueError, naming the columns found, if it cannot be done."""
    out = frame.copy()
    out.columns = [str(c).strip().lower() for c in out.columns]
    out = out.rename(columns={k: v for k, v in CPCB_COLUMN_ALIASES.items() if k in out.columns and v not in out.columns})
    missing = [c for c in CPCB_REQUIRED if c not in out.columns]
    if missing:
        raise ValueError(f"unexpected data.gov.in schema, missing {missing}; got {list(out.columns)[:12]}")
    out["pollutant_id"] = out["pollutant_id"].astype(str).str.strip().str.upper().map(
        lambda v: _POLLUTANT_NAMES.get(v, v))
    return out


def fetch_cpcb_realtime(tracker=None, force: bool = False) -> DataResult:
    """Live CPCB real-time pollutant rows from data.gov.in (needs DATA_GOV_IN_API_KEY).

    Returns the selected rows and their provenance. Responses are cached for
    CPCB_TTL_HOURS; a missing key or failed live request is explicit in the record."""
    import requests

    t0 = time.perf_counter()
    span = tracker.span("air_quality:cpcb", "data_acquisition", "data.gov.in CPCB") if tracker else None
    rec = span.__enter__() if span else {}

    def finish(result: DataResult, external_failed: bool = False) -> DataResult:
        result.seconds = round(time.perf_counter() - t0, 3)
        _record_source(tracker, "air_quality:cpcb", result.provenance)
        rec.update({"source": result.source, "status": "failed" if external_failed else "success",
                    "fallback_used": result.fallback_used, "error": result.error})
        if span:
            span.__exit__(None, None, None)
        return result

    def bundled(note: str, error: Optional[str] = None, external_failed: bool = False) -> DataResult:
        frame = pd.read_csv(CPCB_SNAPSHOT_PATH) if CPCB_SNAPSHOT_PATH.exists() else pd.DataFrame()
        date_min, date_max = _date_bounds(frame["last_update"], dayfirst=True) if "last_update" in frame else (None, None)
        date = date_max if date_min == date_max else None
        result = DataResult("fallback", "bundled CPCB snapshot", frame,
                            fallback_used=True, error=error)
        result.provenance = {
            "category": "air_quality", "source": "CPCB realtime_aqi.csv", "kind": "bundled",
            "as_of": date, "date_min": date_min, "date_max": date_max, "rows": len(frame),
            "status": "failed" if external_failed else "fallback", "note": note,
        }
        return finish(result, external_failed)

    key = os.getenv("DATA_GOV_IN_API_KEY", "").strip()
    if not key:
        return bundled("DATA_GOV_IN_API_KEY not set: bundled CPCB snapshot")

    if CPCB_CACHE_PATH.exists() and not force and time.time() - CPCB_CACHE_PATH.stat().st_mtime < CPCB_TTL_HOURS * 3600:
        try:
            frame = normalize_cpcb_frame(pd.DataFrame(json.loads(CPCB_CACHE_PATH.read_text(encoding="utf-8"))))
            date_min, date_max = _date_bounds(frame["last_update"], dayfirst=True) if "last_update" in frame else (None, None)
            result = DataResult("cached", "data.gov.in CPCB cache", frame)
            result.provenance = {
                "category": "air_quality", "source": result.source, "kind": "cache",
                "as_of": date_max if date_min == date_max else None, "date_min": date_min,
                "date_max": date_max, "rows": len(frame), "status": "success",
                "note": f"cached CPCB response (under {CPCB_TTL_HOURS} hours old)",
            }
            return finish(result)
        except (OSError, ValueError, TypeError, KeyError):
            pass

    rows, offset, limit = [], 0, 500
    try:
        from requests.adapters import HTTPAdapter
        from urllib3.util.retry import Retry
        session = requests.Session()
        session.headers["User-Agent"] = USER_AGENT
        session.mount("https://", HTTPAdapter(max_retries=Retry(
            total=2, backoff_factor=1.5, status_forcelist=(429, 500, 502, 503, 504), allowed_methods=("GET",))))
        while True:
            response = session.get(
                f"https://api.data.gov.in/resource/{CPCB_RESOURCE}",
                params={"api-key": key, "format": "json", "limit": limit, "offset": offset},
                timeout=(8, CPCB_READ_TIMEOUT),
            )
            response.raise_for_status()
            page = response.json().get("records", [])
            rows.extend(page)
            if len(page) < limit or offset > 20000:
                break
            offset += limit
    except Exception as exc:
        note = f"data.gov.in fetch failed ({type(exc).__name__}): bundled CPCB snapshot used"
        return bundled(note, error=note, external_failed=True)
    if not rows:
        note = "data.gov.in returned no rows: bundled CPCB snapshot used"
        return bundled(note, error=note, external_failed=True)

    try:
        frame = normalize_cpcb_frame(pd.DataFrame(rows))
    except ValueError as exc:
        note = f"data.gov.in {exc}: bundled CPCB snapshot used"
        return bundled(note[:300], error=note[:300], external_failed=True)
    CPCB_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CPCB_CACHE_PATH.write_text(frame.to_json(orient="records"), encoding="utf-8")
    date_min, date_max = _date_bounds(frame["last_update"], dayfirst=True) if "last_update" in frame else (None, None)
    result = DataResult("success", "data.gov.in CPCB", frame)
    result.provenance = {
        "category": "air_quality", "source": result.source, "kind": "live",
        "as_of": date_max if date_min == date_max else None, "date_min": date_min,
        "date_max": date_max, "rows": len(frame), "status": "success", "note": "",
    }
    return finish(result)


# ------------------------------------------------ live air quality, no key ---
# data.gov.in needs a personal key and is frequently slow or rate-limited. Open-Meteo's air-quality API
# (CAMS global atmospheric composition forecasts, free, no key) gives hourly pollutant concentrations for any
# coordinate. It is a MODELLED field, not a monitoring station, so it is labelled as such and carries a lower
# confidence than a CPCB station reading. Concentrations are converted to the Indian AQI with the same CPCB
# breakpoints the rest of the system uses (Agent 2 computes the sub-indices).
OPEN_METEO_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
OPEN_METEO_TTL_HOURS = 1
CITY_COORDS: Dict[str, tuple] = {          # city-centre coordinates (lat, lon)
    "mumbai": (19.0760, 72.8777), "navi mumbai": (19.0330, 73.0297), "thane": (19.2183, 72.9781),
    "pune": (18.5204, 73.8567), "bangalore": (12.9716, 77.5946), "bengaluru": (12.9716, 77.5946),
    "chennai": (13.0827, 80.2707), "hyderabad": (17.3850, 78.4867), "noida": (28.5355, 77.3910),
    "delhi": (28.6139, 77.2090), "new delhi": (28.6139, 77.2090), "gurugram": (28.4595, 77.0266),
    "gurgaon": (28.4595, 77.0266), "kolkata": (22.5726, 88.3639), "kochi": (9.9312, 76.2673),
    "mysore": (12.2958, 76.6394), "mysuru": (12.2958, 76.6394), "chandigarh": (30.7333, 76.7794),
    "ahmedabad": (23.0225, 72.5714), "jaipur": (26.9124, 75.7873), "lucknow": (26.8467, 80.9462),
    "indore": (22.7196, 75.8577), "nagpur": (21.1458, 79.0882), "coimbatore": (11.0168, 76.9558),
    "visakhapatnam": (17.6868, 83.2185), "bhubaneswar": (20.2961, 85.8245), "vadodara": (22.3072, 73.1812),
}
_OM_VARS = {"pm2_5": "PM2.5", "pm10": "PM10", "nitrogen_dioxide": "NO2", "sulphur_dioxide": "SO2",
            "carbon_monoxide": "CO", "ozone": "OZONE"}


def open_meteo_rows(payload: Any, cities: List[str], now_ist: Optional[pd.Timestamp] = None) -> List[Dict[str, Any]]:
    """Open-Meteo hourly JSON -> rows in the data.gov.in/CPCB real-time schema (one row per city x pollutant).

    CPCB averaging: PM2.5, PM10, NO2, SO2 = 24-hour mean; CO and O3 = highest 8-hour mean in the last 24 h
    (CO converted from ug/m3 to mg/m3)."""
    now_ist = now_ist if now_ist is not None else pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None)
    blocks = payload if isinstance(payload, list) else [payload]
    rows: List[Dict[str, Any]] = []
    for city, block in zip(cities, blocks):
        hourly = (block or {}).get("hourly") or {}
        times = pd.to_datetime(pd.Series(hourly.get("time", [])), errors="coerce")
        if times.empty:
            continue
        lat, lon = CITY_COORDS.get(city.lower(), (None, None))
        for var, pollutant in _OM_VARS.items():
            s = pd.Series(hourly.get(var, []), index=times, dtype="float64")
            s = s[(s.index <= now_ist)].dropna().sort_index()
            if len(s) < 18:
                continue
            last24 = s.iloc[-24:]
            if pollutant in ("CO", "OZONE"):
                avg8 = last24.rolling(8, min_periods=6).mean().dropna()
                if avg8.empty:
                    continue
                value = float(avg8.max()) / (1000.0 if pollutant == "CO" else 1.0)
                lo, hi = float(last24.min()) / (1000.0 if pollutant == "CO" else 1.0), \
                    float(last24.max()) / (1000.0 if pollutant == "CO" else 1.0)
            else:
                value, lo, hi = float(last24.mean()), float(last24.min()), float(last24.max())
            rows.append({"country": "India", "state": "", "city": city.title(),
                         "station": f"{city.title()} (Open-Meteo CAMS model grid)",
                         "last_update": last24.index.max().strftime("%d-%m-%Y %H:%M:%S"),
                         "latitude": lat, "longitude": lon, "pollutant_id": pollutant,
                         "pollutant_min": round(lo, 3), "pollutant_max": round(hi, 3),
                         "pollutant_avg": round(value, 3)})
    return rows


def fetch_open_meteo_air(cities: List[str], tracker=None, force: bool = False) -> DataResult:
    """Live (modelled) pollutant concentrations for every requested city in ONE request, no API key."""
    import requests

    t0 = time.perf_counter()
    span = tracker.span("air_quality:open_meteo", "data_acquisition", "Open-Meteo air quality") if tracker else None
    rec = span.__enter__() if span else {}
    known = [c for c in dict.fromkeys(x.strip().lower() for x in cities) if c in CITY_COORDS]
    skipped = [c for c in dict.fromkeys(x.strip().lower() for x in cities) if c not in CITY_COORDS]

    def finish(result: DataResult, failed: bool) -> DataResult:
        result.seconds = round(time.perf_counter() - t0, 3)
        rec.update({"source": result.source, "status": "failed" if failed else "success", "error": result.error})
        if span:
            span.__exit__(None, None, None)
        return result

    def provenance(frame: pd.DataFrame, kind: str, note: str, status: str) -> Dict[str, Any]:
        date_min, date_max = _date_bounds(frame["last_update"], dayfirst=True) if "last_update" in frame and len(frame) \
            else (None, None)
        return {"category": "air_quality", "source": "Open-Meteo CAMS (modelled, CPCB AQI method)", "kind": kind,
                "as_of": date_max, "date_min": date_min, "date_max": date_max, "rows": len(frame),
                "status": status, "note": note}

    if not known:
        res = DataResult("failed", "Open-Meteo", None, error="no company city has known coordinates")
        res.provenance = provenance(pd.DataFrame(), "live", res.error, "failed")
        return finish(res, True)
    cache_key = ",".join(sorted(known))
    if not force:
        cached = _cache_get("air_quality", "openmeteo|" + cache_key, OPEN_METEO_TTL_HOURS * 3600)
        if cached:
            frame = pd.DataFrame(cached)
            res = DataResult("cached", "Open-Meteo(cache)", frame)
            res.provenance = provenance(frame, "cache", f"cached Open-Meteo response (under {OPEN_METEO_TTL_HOURS} h old)", "success")
            return finish(res, False)
    try:
        params = {"latitude": ",".join(str(CITY_COORDS[c][0]) for c in known),
                  "longitude": ",".join(str(CITY_COORDS[c][1]) for c in known),
                  "hourly": ",".join(_OM_VARS), "past_days": 2, "forecast_days": 1, "timezone": "Asia/Kolkata"}
        r = None
        for attempt in range(3):
            r = requests.get(OPEN_METEO_URL, params=params, timeout=HTTP_TIMEOUT, headers={"User-Agent": USER_AGENT})
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(2.0 * (attempt + 1))
                continue
            break
        r.raise_for_status()
        rows = open_meteo_rows(r.json(), known)
        if not rows:
            raise RuntimeError("response held no usable pollutant series")
    except Exception as exc:
        note = f"Open-Meteo fetch failed ({type(exc).__name__}: {str(exc)[:120]})"
        res = DataResult("failed", "Open-Meteo", None, error=note)
        res.provenance = provenance(pd.DataFrame(), "live", note, "failed")
        return finish(res, True)
    _cache_put("air_quality", "openmeteo|" + cache_key, rows)
    frame = pd.DataFrame(rows)
    note = "modelled concentrations, not a monitoring station" + (f"; no coordinates for: {', '.join(skipped)}" if skipped else "")
    res = DataResult("success", "Open-Meteo", frame)
    res.provenance = provenance(frame, "live", note, "success")
    return finish(res, False)


def fetch_live_air(cities: List[str], tracker=None) -> DataResult:
    """Best available live air quality: CPCB station readings (data.gov.in, needs a key) first, otherwise the keyless
    Open-Meteo model. The bundled CPCB snapshot is returned only when neither live source works."""
    cpcb = fetch_cpcb_realtime(tracker)
    if cpcb.provenance.get("kind") in ("live", "cache"):
        return cpcb
    om = fetch_open_meteo_air(cities, tracker)
    if om.ok:
        why = cpcb.provenance.get("note") or "data.gov.in unavailable"
        om.provenance["note"] = f"{why}; {om.provenance.get('note', '')}".strip("; ")
        om.fallback_used = True
        _record_source(tracker, "air_quality:cpcb", om.provenance)
        return om
    cpcb.provenance["note"] = f"{cpcb.provenance.get('note', '')}; {om.error}".strip("; ")
    _record_source(tracker, "air_quality:cpcb", cpcb.provenance)
    return cpcb
