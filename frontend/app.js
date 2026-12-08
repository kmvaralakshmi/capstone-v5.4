/* ESG Intelligence System - single-page app (vanilla JS, no build step). */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const API = "";
const PAGES = [
  ["analyze", "Analyze Company", "🔎"], ["dashboard", "Dashboard", "📊"], ["performance", "ESG Performance", "🌱"], ["years", "Year-over-Year", "📅"],
  ["market", "Market Analysis", "📈"], ["news", "News Intelligence", "📰"], ["env", "Environmental Risk", "🌫️"],
  ["greenwashing", "Greenwashing Detection", "🕵️"], ["agents", "Agent Activity", "🤖"], ["telemetry", "Run Telemetry", "🧪"],
  ["sources", "Sources & Evidence", "📚"], ["validation", "Validation & Research", "🔬"], ["cohort", "Cohort Ranking", "🏆"]];
const PROFILES = ["offline", "dynamic_llm", "dynamic_no_llm"];     // the three run types; each keeps its own results
const isDyn = () => S.mode !== "offline";
const PROFILE_LABEL = { offline: "Offline", dynamic_llm: "Dynamic with LLM", dynamic_no_llm: "Dynamic without LLM" };
const MODE_HIDDEN = { offline: ["validation", "agents"], dynamic_llm: [], dynamic_no_llm: ["agents"] };   // Validation: live feeds only; Agent Activity: LLM run only      // Validation needs live feeds, so it exists only in Dynamic mode
const PAGE_CAPABILITY = {
  dashboard: "dashboard", performance: "performance", market: "market", news: "news",
  env: "environment", greenwashing: "greenwashing", agents: "agents", timing: "timing",
  sources: "sources", validation: "validation", cohort: "cohort"
};
const S = { section: localStorage.getItem("esg_section") === "comparison" ? "comparison" : "analysis", compareScope: "single", compareKey: "", comparePair: "dynamic_llm_vs_dynamic_no_llm", teleScope: localStorage.getItem("esg_tele_scope") || "single", teleRun: "", teleCompany: "", page: "analyze", report: null, job: null, timer: null, batchTimer: null,
  mode: (m => m === "dynamic" ? "dynamic_llm" : (PROFILES.includes(m) ? m : "offline"))(localStorage.getItem("esg_mode")), health: null,
  capabilities: null, coverageCompany: "",
  coverageVariant: localStorage.getItem("esg_coverage_variant") ||
    (localStorage.getItem("esg_mode") === "offline" ? "offline" : "dynamic_no_llm") };
const q = () => "mode=" + S.mode;
const MODE_INFO = {
  offline: { title: "OFFLINE", how: "No internet and no LLM. Only the datasets and BRSR/XBRL filings bundled with the project are used, so every result is deterministic and reproducible. Fast (seconds to a couple of minutes).",
             banner: "OFFLINE mode — only bundled datasets and deterministic code are used." },
  dynamic_llm: { title: "DYNAMIC WITH LLM", how: "Live news, live CPCB air quality and live prices are fetched when available; every source is labelled live, cached or bundled-fallback. The LLM judges selected items and writes the explanation (slower).",
             banner: "" },
  dynamic_no_llm: { title: "DYNAMIC WITHOUT LLM", how: "Live news, live CPCB air quality and live prices are fetched when available, but no LLM is used: every judgement and explanation comes from deterministic rules (fast).",
             banner: "" } };

const esc = v => String(v ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const num = (v, d = 1) => (v === null || v === undefined || v === "" || isNaN(v)) ? "—" : Number(v).toFixed(d);
const badge = (t, k) => `<span class="badge b-${k}">${esc(t)}</span>`;
const riskBadge = r => badge(r || "n/a", { Low: "good", Medium: "warn", High: "bad" }[r] || "blue");
const llmUsageLabel = u => {
  if (!u) return "";
  const v = u.verdicts || {}, n = u.narrations || {};
  return `LLM verdicts ${v.llm || 0}/${v.total || 0}, LLM narrations ${n.llm || 0}/${n.total || 0}, fallbacks ${v.rule_fallback || 0}`;
};
const bar = (v, max = 100) => `<div class="bar"><i style="width:${Math.max(0, Math.min(100, (v / max) * 100))}%"></i></div>`;
const cite = t => {
  const safe = esc(t)
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/^- (.+)$/gm, "<li>$1</li>")
    .replace(/\[([A-Z]\d+)\]/g, '<span class="cite">[$1]</span>');
  return safe.replace(/(?:<li>.*<\/li>\n?)+/g, m => `<ul>${m}</ul>`);
};
async function get(u) { const r = await fetch(API + u); if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText); return r.json(); }
async function post(u, b) { const r = await fetch(API + u, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(b || {}) }); if (!r.ok) throw new Error(await r.text()); return r.json(); }

function nav() {
  if (S.section === "comparison") { $("#ctxTitle").innerHTML = `<h2>Comparison</h2><p class="muted">Offline · Dynamic with LLM · Dynamic without LLM, side by side (single companies and batches are kept apart)</p>`; return; }
  if (!pageAvailable(S.page)) S.page = S.capabilities && S.capabilities.dashboard ? "dashboard" : "analyze";
  $("#nav").innerHTML = PAGES.filter(([k]) => pageAvailable(k))
    .map(([k, t, ic]) => `<a href="#${k}" class="${S.page === k ? "on" : ""}"><span class="ic">${ic}</span>${t}</a>`).join("");
  const r = S.report;
  $("#ctxTitle").innerHTML = r ? `<h2>${esc(r.scores.Company_Name)} <small class="muted">${esc(r.company)}</small></h2><p class="muted">FY 2024-25 · ${isDyn() ? badge(PROFILE_LABEL[S.mode].toUpperCase(), "live") : badge("OFFLINE", "off")}</p>${runBanner(r)}`
    : `<h2>${esc(PAGES.find(p => p[0] === S.page)[1])}</h2><p class="muted">BRSR · XBRL · Market · News · Air quality · Agents</p>`;
  $$("#ctxTitle [data-latest]").forEach(a => a.onclick = e => { e.preventDefault(); openCompany(r.company); });
  $$("#ctxTitle [data-runs]").forEach(a => a.onclick = e => { e.preventDefault(); location.hash = "#dashboard"; setTimeout(() => $("#runsCard")?.scrollIntoView({ behavior: "smooth" }), 150); });
  closeMenu();
}
const endOf = (st, sec, fin) => { if (st && sec != null && !isNaN(sec)) { const d = new Date(new Date(st.replace(" ", "T")).getTime() + sec * 1000), z = n => String(n).padStart(2, "0"); return `${d.getFullYear()}-${z(d.getMonth() + 1)}-${z(d.getDate())}T${z(d.getHours())}:${z(d.getMinutes())}:${z(d.getSeconds())}`; } return String(fin || "").slice(0, 19); };
const fmtTime = iso => iso ? String(iso).replace("T", " ").slice(0, 16) : "unknown time";
const fmtDate = iso => iso ? String(iso).slice(0, 10) : "—";
const fmtClock = iso => iso && String(iso).length >= 16 ? String(iso).slice(11, 16) : "—";
const fmtDur = sec => { if (sec == null || sec === "" || isNaN(sec)) return "—"; const t = Math.round(sec), h = Math.floor(t / 3600), m = Math.floor(t % 3600 / 60), x = t % 60; return h ? `${h}h ${m}m` : m ? `${m}m ${x}s` : `${x}s`; };
const SRC_BADGE = { dashboard: ["Dashboard", "blue"], cli_single: ["Single (CLI)", "warn"], batch: ["Batch", "good"] };
function runBanner(r) {
  const info = r.result_info;
  if (!info || !info.shown) return "";
  const what = x => `${x.label} · ${fmtTime(x.finished)}`;
  const more = "";
  if (info.is_latest)
    return `<div class="note" style="border-left:4px solid var(--good);background:var(--card2)">✔ <b>Latest result</b> — ${esc(what(info.shown))} · ${more}</div>`;
  return `<div class="note" style="border-left:4px solid var(--warn);background:rgba(245,158,11,.14)">⚠ <b>OLD RUN</b> — you are viewing ${esc(what(info.shown))}. Newer: ${esc(what(info.latest))}. <a href="#" class="lnk" data-latest="1">Show latest</a> · ${more}</div>`;
}
function runsTable(results, code, shownRun) {
  if (!results || !results.length) return `<p class="muted">No finished ${S.mode} runs for ${esc(code)}.</p>`;
  return `<table class="runs"><tr><th></th><th>Source</th><th>Date</th><th>Start – end</th><th>Duration</th><th>Data / LLM</th><th></th></tr>${results.map((x, i) => {
    const sb = SRC_BADGE[x.source] || [x.source, "blue"];
    const tag = i === 0 ? badge("LATEST", "good") : badge("previous", "blue");
    return `<tr><td>${tag}${x.run === shownRun || (shownRun === "batch" && x.run === "batch") ? " " + badge("viewing", "warn") : ""}</td><td>${badge(sb[0], sb[1])}</td><td>${esc(fmtDate(x.finished))}</td><td>${esc(fmtClock(x.started))} – ${esc(fmtClock(x.finished))}</td><td><b>${esc(fmtDur(x.seconds))}</b></td><td class="muted">${x.live_data ? "live data" : "bundled data"} · ${x.llm_used ? "LLM" : "no LLM"}</td><td class="actions"><button class="small primary" data-open="${esc(x.run)}" data-code="${esc(code)}">Open</button><button class="small danger" data-delrun="${esc(x.run)}" data-code="${esc(code)}">Delete</button></td></tr>`;
  }).join("")}</table>
  <p class="muted" style="margin-top:8px">When you open a company the newest finished run is always shown. Runs that did not finish completely are never listed — they are terminated and removed automatically.</p>`;
}
function wireRunButtons(root, code) {
  $$("[data-open]", root).forEach(b => b.onclick = () => openCompany(b.dataset.code || code, b.dataset.open));
  $$("[data-delrun]", root).forEach(b => b.onclick = async () => {
    const run = b.dataset.delrun, batch = run === "batch";
    if (!confirm(batch ? "Delete the whole cohort batch? This removes the ranking for ALL companies in this mode." : `Delete run ${run}?`)) return;
    const res = await fetch(`/api/runs/${S.mode}/${encodeURIComponent(run)}${batch ? "?force=true" : ""}`, { method: "DELETE" });
    if (!res.ok) return alert((await res.json().catch(() => ({}))).detail || "Could not delete");
    S.report = null;
    if (S.page === "analyze") return pAnalyze();
    try { await openCompany(b.dataset.code || code); } catch (e) { render(); }
  });
}
function pageAvailable(page) {
  if ((MODE_HIDDEN[S.mode] || []).includes(page)) return false;
  const capability = PAGE_CAPABILITY[page];
  return !capability || !S.capabilities || S.capabilities[capability] !== false;
}
function closeMenu() { document.body.classList.remove("navopen"); }
$("#menuBtn").onclick = () => document.body.classList.toggle("navopen");
$("#scrim").onclick = closeMenu;
$("#themeBtn").onclick = () => { const cur = document.documentElement.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"); const nx = cur === "dark" ? "light" : "dark"; document.documentElement.dataset.theme = nx; localStorage.setItem("esg_theme", nx); };
if (localStorage.getItem("esg_theme")) document.documentElement.dataset.theme = localStorage.getItem("esg_theme");
function paintRail() {
  document.body.dataset.section = S.section;
  $("#rail").innerHTML = [["analysis", "Overall Analysis", "📊"], ["comparison", "Comparison", "⚖️"]].map(([k, t, ic]) => `<button data-sec="${k}" class="${S.section === k ? "on" : ""}"><span>${ic}</span>${t}</button>`).join("");
  $$("#rail button").forEach(b => b.onclick = () => { S.section = b.dataset.sec; localStorage.setItem("esg_section", S.section); paintRail(); if (S.section === "comparison") render(); else route(); });
}
function paintMode() {
  paintRail();
  document.body.dataset.mode = S.mode;
  $("#brandSub").textContent = { offline: "Offline · bundled datasets only", dynamic_llm: "Dynamic · live data + LLM", dynamic_no_llm: "Dynamic · live data, no LLM" }[S.mode];
  document.querySelector('meta[name="theme-color"]').content = { offline: "#b45309", dynamic_llm: "#047857", dynamic_no_llm: "#1d4ed8" }[S.mode];
  document.querySelectorAll("#modeSwitch button").forEach(b => b.classList.toggle("on", b.dataset.m === S.mode));
  const h = S.health;
  $("#llmInfo").textContent = S.mode === "offline" ? "LLM: not used in offline mode" : S.mode === "dynamic_no_llm" ? "LLM: off for this run type" : "LLM: " + (h ? h.llm : "…");
  $("#ctxInfo").textContent = "Run type: " + MODE_INFO[S.mode].title;
}
function setMode(m) {
  if (m === S.mode) return;
  S.mode = m; localStorage.setItem("esg_mode", m);
  S.report = null; S.capabilities = null; S.job = null; clearTimeout(S.timer); clearTimeout(S.batchTimer);
  paintMode(); loadCodes(); nav(); render();
}
function sourceKindLabel(kind) {
  return ({ live: "live", cache: "cached", bundled: "bundled", static: "bundled" })[kind] || "unavailable";
}
function sourceDate(records) {
  const dates = records.map(x => x.as_of || x.date_max).filter(Boolean).sort();
  return dates.length ? dates[dates.length - 1] : "";
}
function sourceBannerLabel(category, records) {
  const matching = records.filter(x => x.category === category);
  if (!matching.length) return `${category.replace("_", " ")} not recorded`;
  const counts = {};
  matching.forEach(x => { counts[x.kind] = (counts[x.kind] || 0) + 1; });
  const kinds = Object.keys(counts);
  const kindText = matching.every(x => x.status === "failed") ? "failed"
    : kinds.length === 1 ? sourceKindLabel(kinds[0])
      : `mixed (${kinds.map(k => `${sourceKindLabel(k)} ${counts[k]}`).join(", ")})`;
  const date = sourceDate(matching);
  const notes = matching.map(x => x.note || "").join(" ").toLowerCase();
  if (category === "prices") {
    const vendor = matching.some(x => String(x.source).toLowerCase().includes("yfinance")) ? "Yahoo" : "bundled source";
    if (matching.some(x => x.kind === "bundled") && /yfinance|yahoo/.test(notes))
      return "prices bundled (Yahoo failed)";
    const ageDays = date ? (Date.now() - new Date(date).getTime()) / 86400000 : 0;
    if (kindText !== "bundled" && vendor === "Yahoo" && ageDays > 30)
      return `prices ${kindText} (Yahoo, window capped at ${date} to match the offline data; MARKET_ALIGN_TO_OFFLINE=0 for latest)`;
    return `prices ${kindText} (${vendor}${date ? `, as of ${date}` : ""})`;
  }
  if (category === "news") {
    const providers = [...new Set(matching.filter(x => x.status !== "failed" && x.kind !== "bundled" && x.kind !== "static")
      .map(x => x.source).filter(Boolean))];
    if (matching.some(x => x.kind === "bundled") && notes.includes("returned no articles"))
      return "news bundled corpus (live providers returned no articles)";
    if (matching.some(x => x.kind === "bundled") && notes.includes("failed"))
      return "news bundled corpus (live providers failed)";
    if (matching.some(x => x.kind === "bundled") || matching.every(x => x.kind === "static" || x.kind === "bundled"))
      return `news bundled corpus${notes.includes("offline mode") ? " (offline mode, no network)" : ""}${date ? ` (as of ${date})` : ""}`;
    const failedQueries = matching.filter(x => x.kind === "live" && x.status === "failed").length;
    const label = providers.join(" + ") || "live";
    if (failedQueries) return `news ${kindText} (${label}; ${failedQueries} failed queries)`;
    return `news ${kindText} (${label}${date ? `, as of ${date}` : ""})`;
  }
  if (category === "air_quality") {
    const live = matching.find(x => (x.kind === "live" || x.kind === "cache") && x.status !== "failed");
    const cpcbDown = /data\.gov\.in (fetch )?failed|returned no rows|api_key not set/.test(notes);
    const source = live ? `${live.source}${cpcbDown ? "; data.gov.in unavailable" : ""}`
      : notes.includes("offline mode") ? "bundled CPCB snapshot, offline mode (no network)"
      : notes.includes("data_gov_in_api_key not set") ? "no API key; CPCB snapshot" : "live feeds failed; CPCB snapshot";
    return `air quality ${kindText} (${source}${date ? `, as of ${date}` : ""})`;
  }
  return `${category.replace("_", " ")} ${kindText}`;
}
function modeBannerText(mode, records, llmMode) {
  const sources = Array.isArray(records) ? records : [];
  const labels = ["prices", "news", "air_quality"].map(k => sourceBannerLabel(k, sources));
  if (mode === "offline") return `OFFLINE: ${labels.join(" | ")} | LLM off`;
  const liveSucceeded = sources.some(x => x.kind === "live" && x.status !== "failed" && Number(x.rows) > 0);
  const liveFailed = sources.some(x => x.kind === "live" && x.status === "failed");
  if (liveFailed && !liveSucceeded) labels.push("no live feeds succeeded");
  labels.push(`LLM ${llmMode ? "on" : "off"}`);
  return `${(MODE_INFO[mode] || { title: "DYNAMIC" }).title}: ${labels.join(" | ")}`;
}
function banner() {
  const records = S.report ? S.report.data_sources : (S.health?.modes?.[S.mode]?.data_sources || []);
  const llmMode = S.report ? S.report.llm_mode : Boolean(S.health?.modes?.[S.mode]?.llm_mode);
  return `<div class="modebar ${S.mode}">${esc(modeBannerText(S.mode, records, llmMode))}</div>`;
}
async function loadCodes() {
  const mode = S.mode;
  try {
    const c = await get(`/api/cohort?mode=${mode}`);
    if (mode !== S.mode) return;
    const oldPage = S.page;
    S.capabilities = c.capabilities || null;
    $("#codes").innerHTML = c.companies.map(r => `<option value="${esc(r.Company_Code)}">${esc(r.Company_Name)}</option>`).join("");
    nav();
    if (oldPage !== S.page) render();
  }
  catch (e) { $("#codes").innerHTML = ""; }
}
function route() { S.page = (location.hash || "#analyze").slice(1); if (S.page === "coverage" || S.page === "timing") S.page = "telemetry"; if (!PAGES.find(p => p[0] === S.page) || (MODE_HIDDEN[S.mode] || []).includes(S.page)) S.page = "analyze"; nav(); render(); }
function enhanceTables() {
  $$("#view table").forEach(t => {
    const rows = [...t.querySelectorAll("tr")], head = rows.find(r => r.querySelector("th"));
    if (!head || t.classList.contains("rt")) return;
    const labels = [...head.children].map(c => c.textContent.trim());
    head.classList.add("hd");
    rows.forEach(r => { if (r !== head) [...r.children].forEach((c, i) => { if (c.tagName === "TD" && labels[i]) c.dataset.label = labels[i]; }); });
    t.classList.add("rt");
  });
}
window.addEventListener("hashchange", route);

async function openCompany(code, run) {
  try {
    S.report = run ? await get(`/api/report?${q()}&run=${encodeURIComponent(run)}&company=${encodeURIComponent(code)}`) : await get(`/api/company/${encodeURIComponent(code)}?${q()}`);
    S.capabilities = S.report.capabilities || S.capabilities;
    location.hash = "#dashboard"; route();
  }
  catch (e) { alert(`${code} has no ${S.mode.toUpperCase()}-mode results yet.\nRun "Analyze" in ${S.mode} mode (or the ${S.mode} batch) first.\n\n(${e.message})`); }
}
$("#quickBtn").onclick = () => $("#quick").value && openCompany($("#quick").value.trim().toUpperCase());

/* ------------------------------------------------------------ pages ----- */
const need = () => `<div class="card empty">No company loaded yet. <a class="lnk" href="#analyze">Analyze a company</a> or pick one from <a class="lnk" href="#cohort">Cohort Ranking</a>.</div>`;

async function pAnalyze() {
  const rr = await get(`/api/runs?${q()}`);
  const dyn = isDyn();
  const runs = rr.runs.map(r => ({ run: r.run, source: r.source || "cli_single", started: String(r.started || "").slice(0, 19), finished: endOf(String(r.started || "").slice(0, 19), r.total_seconds, r.finished), seconds: r.total_seconds, live_data: r.live_data, llm_used: r.llm_used, code: (r.companies || ["?"])[0] }));
  const byCo = {};
  runs.forEach(x => (byCo[x.code] = byCo[x.code] || []).push(x));
  const groups = Object.entries(byCo).map(([code, rs]) => ({ code, runs: rs })).sort((a, b) => String(b.runs[0].finished).localeCompare(String(a.runs[0].finished)));
  $("#view").innerHTML = `
  <div class="card hero"><h3>Analyze a company — ${MODE_INFO[S.mode].title} mode</h3>
    <p class="muted">${MODE_INFO[S.mode].how}</p>
    <p class="muted">Enter a company name or NSE symbol. The agents find the BRSR/XBRL filings, extract and audit the metrics, score, check consistency and explain the result.</p>
    <div class="row" style="margin-top:12px"><input id="co" style="min-width:min(100%,280px);flex:1" placeholder="Infosys / INFY / HDFCBANK">
    <input id="hq" placeholder="HQ city (only for a company outside the cohort)">
    <button class="primary" id="go">Analyze (${S.mode})</button></div></div>
  <div id="prog"></div>
  <div class="card" style="margin-top:16px"><h3>${PROFILE_LABEL[S.mode]} · single-company analyses <small class="muted">(finished runs, grouped by company; click a company to see its runs)</small></h3>
    ${groups.length ? groups.map(g => `<details class="coGroup"${S.openCo === g.code ? " open" : ""} data-co="${esc(g.code)}"><summary><b>${esc(g.code)}</b> <span class="muted">· ${g.runs.length} run${g.runs.length === 1 ? "" : "s"} · latest ${esc(fmtDate(g.runs[0].finished))} ${esc(fmtClock(g.runs[0].finished))}</span></summary>
      <table class="runs"><tr><th>Source</th><th>Date</th><th>Start – end</th><th>Duration</th><th>Data / LLM</th><th></th></tr>${g.runs.map(x => { const sb = SRC_BADGE[x.source] || [x.source, "blue"];
        return `<tr><td>${badge(sb[0], sb[1])}</td><td>${esc(fmtDate(x.finished))}</td><td>${esc(fmtClock(x.started))} – ${esc(fmtClock(x.finished))}</td><td><b>${esc(fmtDur(x.seconds))}</b></td><td class="muted">${x.live_data ? "live data" : "bundled data"} · ${x.llm_used ? "LLM" : "no LLM"}</td><td class="actions"><button class="small primary" data-open="${esc(x.run)}" data-code="${esc(x.code)}">Open</button><button class="small danger" data-delrun="${esc(x.run)}" data-code="${esc(x.code)}">Delete</button></td></tr>`; }).join("")}</table></details>`).join("") : `<p class="muted">No finished ${PROFILE_LABEL[S.mode]} analyses yet.</p>`}
    ${rr.hidden_unfinished_or_failed ? `<p class="muted">${rr.hidden_unfinished_or_failed} unfinished or failed run(s) are hidden. <a class="lnk" id="clean">Terminate and remove them</a></p>` : ""}</div>`;
  wireRunButtons($("#view"));
  $$("details.coGroup").forEach(d => d.addEventListener("toggle", () => { if (d.open) S.openCo = d.dataset.co; }));
  const cl = $("#clean"); if (cl) cl.onclick = async () => { await post(`/api/runs/cleanup?${q()}`); pAnalyze(); };
  $("#go").onclick = async () => {
    const company = $("#co").value.trim(); if (!company) return;
    $("#go").disabled = true;
    try { const j = await post("/api/analyze", { company, hq_city: $("#hq").value, mode: S.mode }); S.job = j.job_id; poll(); }
    catch (e) { alert(e.message); $("#go").disabled = false; }
  };
  if (S.job) poll();
}
const AGENTS = [["agent0", "Filing discovery"], ["agent1", "BRSR/XBRL extraction"], ["agent2", "Environmental context"], ["agent3", "News sentiment"], ["agent4", "Market performance"], ["agent5", "Consistency / greenwashing"], ["agent6", "ESG scoring"], ["agent7", "Explanation"]];
function poll() {
  clearTimeout(S.timer);
  get(`/api/jobs/${S.job}`).then(j => {
    if (j.mode !== S.mode) return;
    const done = {}; (j.agents_finished || []).forEach(l => { const m = l.match(/\[(agent\d)\] (\w+)/); if (m) done[m[1]] = m[2]; });
    (j.progress?.agents || []).forEach(a => { done[a.id] = a.status; });
    const spans = (j.metrics && j.metrics.spans) || [];
    const dur = id => { const s = spans.find(x => x.source === id && x.kind === "agent"); return s ? num(s.duration, 2) + " s" : ""; };
    const el = $("#prog"); if (!el) return;
    el.innerHTML = `<div class="card" style="margin-top:14px"><h3>Analyzing ${esc(j.company)} (${esc(j.mode)} mode) — ${esc(j.status)}</h3>
      ${AGENTS.map(([id, t]) => { const st = done[id]; const cls = st === "completed" || st === "skipped" ? "ok" : st === "failed" || st === "stalled" || st === "max_steps" ? "bad" : st === "running" ? "run" : (j.status === "running" ? "run" : ""); return `<div class="step"><span class="dot ${cls}"></span><b>${t}</b><span class="muted">${st || (j.status === "running" ? "waiting / running" : "")}</span><span style="margin-left:auto">${dur(id)}</span></div>`; }).join("")}
      <details open><summary>Live log</summary><div class="log">${esc((j.log_tail || []).join("\n"))}</div></details>
      ${j.status === "completed" ? `<p><button class="primary" id="openRes">Open results</button></p>` : ""}
      ${j.status === "running" ? `<p><button class="danger" id="cancelJob">Cancel and remove this run</button></p>` : ""}
      ${["failed", "cancelled"].includes(j.status) ? `<div class="warnbox">${j.status === "cancelled" ? "The run was terminated" : "The run failed"} and was removed, so it will not appear in the dashboard. ${esc(j.error || "")}</div>` : ""}</div>`;
    const cj = $("#cancelJob"); if (cj) cj.onclick = async () => { if (confirm("Stop this run and discard it?")) { await post(`/api/jobs/${S.job}/cancel`); poll(); } };
    if (j.status === "running") S.timer = setTimeout(poll, 1500);
    else { $("#go") && ($("#go").disabled = false); const b = $("#openRes"); if (b) b.onclick = async () => { const rep = await get(`/api/report?mode=${j.mode}&run=${encodeURIComponent(j.run)}`); S.report = rep; location.hash = "#dashboard"; route(); }; }
  }).catch(() => { });
}

function ring(v) {
  const r = 58, c = 2 * Math.PI * r, p = v == null ? 0 : v / 100, col = v == null ? "var(--line)" : v >= 70 ? "var(--good)" : v >= 50 ? "var(--warn)" : "var(--bad)";
  return `<svg class="ring" viewBox="0 0 150 150"><circle cx="75" cy="75" r="${r}" fill="none" stroke="var(--line)" stroke-width="14"/><circle cx="75" cy="75" r="${r}" fill="none" stroke="${col}" stroke-width="14" stroke-linecap="round" stroke-dasharray="${c * p} ${c}" transform="rotate(-90 75 75)"/><text x="75" y="82" text-anchor="middle" font-size="28" font-weight="700">${v == null ? "—" : num(v, 1)}</text><text x="75" y="102" text-anchor="middle" font-size="11" fill="var(--muted)">/ 100</text></svg>`;
}
function pDashboard() {
  const r = S.report; if (!r) return $("#view").innerHTML = need();
  const s = r.scores, ex = (r.explanation || [])[0] || {};
  const pil = [["Environmental", s.Environmental_Score], ["Social", s.Social_Score], ["Governance", s.Governance_Score]];
  $("#view").innerHTML = `
  <div class="grid g2"><div class="card hero"><div class="row">${ring(s.Master_ESG_Score)}<div>
    <div class="kpi">${s.Master_ESG_Score == null ? "Score withheld" : num(s.Master_ESG_Score, 1)}<small> master ESG</small></div>
    <p>${riskBadge(s.Risk_Level)} ${badge("evidence: " + s.Quality_Gate_Status, s.Quality_Gate_Status === "Pass" ? "good" : "warn")} ${s.Rank ? badge("rank " + s.Rank + " of " + ((r.cohort_rank || {}).of || "?"), "blue") : ((r.cohort_rank || {}).rank ? badge("batch rank " + r.cohort_rank.rank + "/" + r.cohort_rank.of, "blue") : badge("rank n/a (single run)", "blue"))}</p>
    <p class="muted">${s.Usable_Metrics}/${s.Scored_Metrics_Total ?? 16} scored metrics trusted</p></div></div></div>
  <div class="card"><h3>Pillars</h3>${pil.map(([n, v]) => `<div class="pillar-${n}" style="margin:14px 0"><div class="row" style="justify-content:space-between"><b><span class="pdot pd-${n}"></span>${n}</b><span>${v == null ? "no reliable BRSR evidence" : num(v, 1)}</span></div>${bar(v || 0)}</div>`).join("")}</div></div>
  ${liveCard(s)}
  <div class="card" style="margin-top:14px"><h3>Why this score? ${ex.Narrative_Source ? badge(ex.Narrative_Source, String(ex.Narrative_Source).startsWith("llm") ? "good" : "blue") : ""} ${ex.Grounding_Check ? badge("grounding: " + ex.Grounding_Check, ex.Grounding_Check === "pass" ? "good" : "warn") : ""}</h3>
    <div class="expl">${cite(ex.Score_Explanation || "No explanation available.")}</div>
    ${ex.LLM_Note ? `<p class="muted">${esc(ex.LLM_Note)}</p>` : ""}
    ${ex.Recommendations ? `<h3 style="margin-top:14px">Suggested actions</h3><ul>${ex.Recommendations.split(" | ").map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
    <p class="muted">Bracketed IDs (e.g. [M1]) point to rows in <a class="lnk" href="#sources">Sources &amp; Evidence</a>.</p></div>`;
}
function renderMetricCoverage(data, selectedCode) {
  const rows = data.summary || [];
  const selected = rows.find(row => row.Company_Code === selectedCode) || rows[0];
  if (!selected) return $("#view").innerHTML = `<div class="card empty">No company metric counts are available for this run.</div>`;
  S.coverageCompany = selected.Company_Code;
  const expected = Number(selected.Expected_ESG_Metrics) || 0;
  const totalExpected = rows.reduce((sum, row) => sum + (Number(row.Expected_ESG_Metrics) || 0), 0);
  const totalFound = rows.reduce((sum, row) => sum + (Number(row.Found_Usable_Metrics) || 0), 0);
  const totalMissing = rows.reduce((sum, row) => sum + (Number(row.Not_Found_Metrics) || 0), 0);
  const totalQuarantined = rows.reduce((sum, row) => sum + (Number(row.Quarantined_Metrics) || 0), 0);
  const chartRows = [...rows].sort((a, b) =>
    (Number(b.Not_Found_Metrics) + Number(b.Quarantined_Metrics)) -
    (Number(a.Not_Found_Metrics) + Number(a.Quarantined_Metrics)) ||
    String(a.Company_Code).localeCompare(String(b.Company_Code)));
  const chartHeight = Math.max(100, chartRows.length * 32 + 8);
  const labelWidth = 112, barWidth = 440, countX = labelWidth + barWidth + 14;
  const chart = `<svg class="coverage-svg" viewBox="0 0 ${countX + 90} ${chartHeight}" role="img" aria-label="Usable, missing and quarantined metrics by company">
    ${chartRows.map((row, i) => {
      const y = i * 32 + 4, n = Number(row.Expected_ESG_Metrics) || 1;
      const found = Number(row.Found_Usable_Metrics) || 0, missing = Number(row.Not_Found_Metrics) || 0;
      const quarantined = Number(row.Quarantined_Metrics) || 0;
      const foundWidth = barWidth * found / n, missingWidth = barWidth * missing / n;
      const quarantinedWidth = barWidth * quarantined / n;
      const code = esc(row.Company_Code);
      return `<g class="coverage-chart-row${row.Company_Code === selected.Company_Code ? " selected" : ""}" data-coverage-company="${code}" tabindex="0" role="button" aria-label="${code}: ${found} usable, ${missing} missing, ${quarantined} quarantined">
        <rect class="coverage-row-bg" x="0" y="${y}" width="${countX + 86}" height="28" rx="6"/>
        <text class="coverage-company-label" x="8" y="${y + 19}">${code}</text>
        <rect class="coverage-found" x="${labelWidth}" y="${y + 5}" width="${foundWidth}" height="18" rx="4"><title>${found} usable</title></rect>
        <rect class="coverage-missing" x="${labelWidth + foundWidth}" y="${y + 5}" width="${missingWidth}" height="18"><title>${missing} missing</title></rect>
        <rect class="coverage-quarantined" x="${labelWidth + foundWidth + missingWidth}" y="${y + 5}" width="${quarantinedWidth}" height="18" rx="4"><title>${quarantined} quarantined</title></rect>
        <text class="coverage-count-label" x="${countX}" y="${y + 19}">${found} / ${n}</text>
      </g>`;
    }).join("")}
  </svg>`;
  const selectedDetails = (data.details || []).filter(row => row.Company_Code === selected.Company_Code);
  const labels = { FOUND_USABLE: ["Found / usable", "good"], MISSING: ["Missing", "warn"], QUARANTINED: ["Quarantined", "bad"] };
  const selectedFound = Number(selected.Found_Usable_Metrics) || 0;
  const selectedMissing = Number(selected.Not_Found_Metrics) || 0;
  const selectedQuarantined = Number(selected.Quarantined_Metrics) || 0;
  const variantLabel = { offline: "Offline", dynamic_llm: "Dynamic with LLM", dynamic_no_llm: "Dynamic without LLM" };
  $("#view").innerHTML = `
  <div class="card hero"><div class="row" style="justify-content:space-between;align-items:flex-start"><div><h3>🧮 ESG Metric Coverage</h3>
    <p>Latest completed ${esc(variantLabel[data.variant] || data.variant)} run · run ${esc(data.run_id)} · ${esc(fmtTime(data.generated))}</p></div>
    <label>Run type <select id="coverageVariant">${coverageVariantOptions()}</select></label></div>
    <p class="muted">Found means usable for scoring. Quarantined metrics are kept separate from missing metrics.</p>
  </div>
  <div class="grid g4" style="margin-top:16px">
    <div class="card"><span class="muted">Companies</span><div class="kpi">${rows.length}</div></div>
    <div class="card"><span class="muted">Expected metric slots</span><div class="kpi">${totalExpected.toLocaleString()}</div></div>
    <div class="card"><span class="muted">Found / usable</span><div class="kpi">${totalFound.toLocaleString()}</div></div>
    <div class="card"><span class="muted">Missing / quarantined</span><div class="kpi">${totalMissing.toLocaleString()} <small>missing</small></div><p class="muted">${totalQuarantined.toLocaleString()} quarantined</p></div>
  </div>
  <div class="card" style="margin-top:16px"><div class="row" style="justify-content:space-between"><h3>Company coverage</h3><div class="coverage-legend">
    <span><i class="coverage-found"></i>Usable</span><span><i class="coverage-missing"></i>Missing</span><span><i class="coverage-quarantined"></i>Quarantined</span>
  </div></div><p class="muted">Each bar is scaled to that company’s expected ${expected} ESG metrics. Select a row to inspect the metric list.</p>
    <div class="coverage-chart-wrap">${chart}</div></div>
  <div class="card" style="margin-top:16px"><div class="row" style="justify-content:space-between;align-items:flex-end"><div><h3>Metric-level detail</h3><p class="muted">Choose a company to see the status of every expected ESG metric.</p></div>
    <label>Company <select id="coverageCompany">${rows.map(row => `<option value="${esc(row.Company_Code)}"${row.Company_Code === selected.Company_Code ? " selected" : ""}>${esc(row.Company_Code)} · ${esc(row.Company_Name)}</option>`).join("")}</select></label></div>
    <div class="kv"><div><small>Usable</small><b>${selectedFound} / ${expected}</b></div><div><small>Missing</small><b>${selectedMissing}</b></div><div><small>Quarantined</small><b>${selectedQuarantined}</b></div><div><small>Quality gate</small><b>${esc(selected.Quality_Gate_Status)}</b></div></div>
    <div class="coverage-detail-wrap"><table><tr><th>Pillar</th><th>Metric</th><th>Availability</th><th>Audit status</th></tr>${selectedDetails.map(row => {
      const [label, kind] = labels[row.Availability_Status] || [row.Availability_Status, "blue"];
      return `<tr><td>${esc(row.Pillar)}</td><td>${esc(row.Metric_Name)}</td><td>${badge(label, kind)}</td><td>${row.Audit_Status ? badge(row.Audit_Status, row.Audit_Status === "VALID" ? "good" : "blue") : "—"}</td></tr>`;
    }).join("")}</table></div></div>`;

  $("#coverageVariant").onchange = event => {
    S.coverageVariant = event.target.value;
    localStorage.setItem("esg_coverage_variant", S.coverageVariant);
    pCoverage();
  };
  $("#coverageCompany").onchange = event => renderMetricCoverage(data, event.target.value);
  $$("#view [data-coverage-company]").forEach(row => {
    const select = () => renderMetricCoverage(data, row.dataset.coverageCompany);
    row.onclick = select;
    row.onkeydown = event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); select(); } };
  });
}
function coverageVariantOptions() {
  const variants = [
    ["offline", "Offline"],
    ["dynamic_llm", "Dynamic with LLM"],
    ["dynamic_no_llm", "Dynamic without LLM"]
  ];
  return variants.map(([value, label]) =>
    `<option value="${value}"${value === S.coverageVariant ? " selected" : ""}>${label}</option>`
  ).join("");
}
async function pCoverage() {
  const data = await get(`/api/metric-coverage?variant=${encodeURIComponent(S.coverageVariant)}`);
  if (!data.available) {
    $("#view").innerHTML = `<div class="card empty"><label>Run type <select id="coverageVariant">${coverageVariantOptions()}</select></label>
      <p>No metric coverage report is available for ${esc(S.coverageVariant)} yet. Complete a scoring run of this type to create one.</p></div>`;
    $("#coverageVariant").onchange = event => {
      S.coverageVariant = event.target.value;
      localStorage.setItem("esg_coverage_variant", S.coverageVariant);
      pCoverage();
    };
    return;
  }
  const selected = (data.summary || []).some(row => row.Company_Code === S.coverageCompany)
    ? S.coverageCompany : ((data.summary || [])[0] || {}).Company_Code;
  renderMetricCoverage(data, selected);
}
function pPerformance() {
  const r = S.report; if (!r) return $("#view").innerHTML = need();
  const tr = Object.fromEntries((r.trends || []).filter(t => t.Comparable !== false && t.Comparable !== "False").map(t => [t.Metric_Name, t]));
  const chg = t => { if (t.Change_Value == null || t.Change_Value === "") return num(t.Change_Pct, 1) + " %"; const v = Number(t.Change_Value), sg = v > 0 ? "+" : ""; return t.Change_Mode === "pp" ? sg + num(v, 2) + " pp" : t.Change_Mode === "abs" ? sg + num(v, 3) + (t.Unit ? " " + t.Unit : "") : sg + num(v, 1) + " %"; };
  const arrow = m => { const t = tr[m]; if (!t) return ""; const w = t.Direction === "improved" ? ["▲ better", "good"] : t.Direction === "worsened" ? ["▼ worse", "bad"] : ["→ flat", "muted"]; return `<span style="color:var(--${w[1]})">${w[0]}</span><div class="muted">${chg(t)}${t.Base_Small === true || t.Base_Small === "True" ? " · tiny base" : ""}</div>`; };
  const attrOf = m => (r.attributes || {})[m.Metric_Name] || "Other";
  const metricRow = m => `<tr><td>${esc(m.Metric_Name)}</td><td>${num(m.Value, 2)} <span class="muted">${esc(m.Unit)}</span></td><td>${num(m.Score_0_10 * 10, 0)}${bar(m.Score_0_10 * 10)}</td><td>${arrow(m.Metric_Name)}</td><td class="muted">${esc(m.Source)} · conf ${num(m.Confidence, 2)}<br>anchors ${esc(m.Anchor_0)} → ${esc(m.Anchor_10)}</td></tr>`;
  const block = (p, title) => {
    const rows = (r.metrics || []).filter(m => m.Pillar === p).sort((a, b) => attrOf(a).localeCompare(attrOf(b)) || b.Score_0_10 - a.Score_0_10);
    let last = null;
    const body = rows.map(m => { const a = attrOf(m); const head = a !== last ? `<tr class="grp"><td colspan="5"><b>${esc(a)}</b></td></tr>` : ""; last = a; return head + metricRow(m); }).join("");
    return `<div class="card pillar-${p}"><h3><span class="pdot pd-${p}"></span>${title} <small class="muted">${rows.length} metrics</small></h3>${rows.length ? `<table><tr><th>Metric</th><th>Value</th><th>Score</th><th>YoY</th><th>Source</th></tr>${body}</table>` : `<p class="muted">No trusted BRSR evidence for this pillar yet (see Sources &amp; Evidence for what was quarantined).</p>`}</div>`; };
  const byAttr = {}; (r.metrics || []).forEach(m => { (byAttr[attrOf(m)] = byAttr[attrOf(m)] || []).push(m.Score_0_10 * 10); });
  const attrCard = `<div class="card" style="margin-bottom:16px"><h3>🧭 Score by SEBI BRSR Core attribute <small class="muted">${(r.metrics || []).length} scored metrics in total</small></h3><div class="grid g3">${Object.entries(byAttr).sort((a, b) => a[0].localeCompare(b[0])).map(([a, v]) => { const avg = v.reduce((x, y) => x + y, 0) / v.length; return `<div class="stat"><small class="muted">${esc(a)}</small><b>${num(avg, 0)}<small class="muted"> / 100 · ${v.length} metric${v.length === 1 ? "" : "s"}</small></b>${bar(avg)}</div>`; }).join("")}</div></div>`;
  $("#view").innerHTML = `${attrCard}<div class="grid">${block("Environmental", "Environmental")}${block("Social", "Social")}${block("Governance", "Governance")}</div>
  <div class="card" style="margin-top:14px"><h3>Year-over-year trends (from prior-year values in the same XBRL)</h3>${(r.trends || []).length ? `<table><tr><th>Metric</th><th>Prior</th><th>Current</th><th>Change</th><th></th></tr>${r.trends.map(t => `<tr><td>${esc(t.Metric_Name)}</td><td>${num(t.Prior, 2)}</td><td>${num(t.Current, 2)}</td><td>${chg(t)}${t.Base_Small === true || t.Base_Small === "True" ? ' <span class="muted">(tiny base: judged by absolute change)</span>' : ""}</td><td>${(t.Comparable === false || t.Comparable === "False") ? badge("not comparable", "warn") : badge(t.Direction, t.Direction === "improved" ? "good" : t.Direction === "worsened" ? "bad" : "blue")}</td></tr>`).join("")}</table>` : `<p class="muted">No prior-year XBRL values available.</p>`}</div>`;
}
function pMarket() {
  const r = S.report; if (!r) return $("#view").innerHTML = need();
  const m = (r.market || [])[0];
  if (!m || m.Coverage !== "price_data") return $("#view").innerHTML = `<div class="card empty">${S.mode === "offline" ? "The bundled offline price file has no history for this company (it covers only some companies). Switch to <b>Dynamic</b> mode to request live prices; available fallback sources are labeled in Sources &amp; Evidence." : "The live price fetch returned nothing for this company. " + esc(m && m.Error || "")}</div>`;
  const items = [["1M", m.Return_1M_Pct], ["3M", m.Return_3M_Pct], ["6M", m.Return_6M_Pct], ["1Y", m.Return_1Y_Pct], ["3Y", m.Return_3Y_Pct], ["FY24-25", m.FY_Return_Pct]];
  const mx = Math.max(20, ...items.map(x => Math.abs(x[1] || 0)));
  const dbar = (v, max) => { const w = Math.min(50, Math.abs(v || 0) / max * 50), pos = (v || 0) >= 0; return `<div class="dbar"><i style="left:${pos ? 50 : 50 - w}%;width:${w}%;background:var(--${pos ? "good" : "bad"})"></i></div>`; };
  $("#view").innerHTML = `<div class="grid g4">${items.map(([k, v]) => `<div class="card"><span class="muted">${k} return</span><div class="kpi" style="color:var(--${v >= 0 ? "good" : "bad"})">${num(v, 1)}%</div></div>`).join("")}
  <div class="card"><span class="muted">Volatility</span><div class="kpi">${num(m.Volatility_Pct, 1)}%</div></div><div class="card"><span class="muted">Max drawdown</span><div class="kpi">${num(m.Max_Drawdown_Pct, 1)}%</div></div>
  <div class="card"><span class="muted">Market score (vs cohort)</span><div class="kpi">${num(m.Stock_Performance_Score, 1)}<small>/10</small></div></div></div>
  <div class="card" style="margin-top:14px"><h3>Return profile</h3>${items.map(([k, v]) => `<div class="row"><span style="width:60px">${k}</span><div style="flex:1">${dbar(v, mx)}</div><span style="width:70px;text-align:right">${num(v, 1)}%</span></div>`).join("")}
  <p class="muted">Source: ${esc(m.Data_Source)} · window end ${esc(m.Window_End)} · ${m.Data_Points} data points · ${m.Window_Policy === "capped_to_offline_history" ? "window aligned to offline history" : "latest available window"}. ESG-vs-market relationships are statistical associations, not causation (see Validation &amp; Research).</p></div>`;
}
function pNews() {
  const r = S.report; if (!r) return $("#view").innerHTML = need();
  const n = (r.news_summary || [])[0] || {}, arts = r.news_articles || [];
  if (!arts.length && !(n.General_Articles > 0)) return $("#view").innerHTML = `<div class="card empty">${S.mode === "offline" ? "No ESG news for this company in the bundled offline corpus. Switch to <b>Dynamic</b> mode to request GDELT news; a bundled corpus is used if GDELT fails." : "No ESG-relevant article survived the filters (or GDELT was unreachable)."}</div>`;
  const pos = arts.filter(a => a.Sentiment_Class === "Positive").length, neg = arts.filter(a => a.Sentiment_Class === "Negative").length, neu = arts.length - pos - neg, t = Math.max(arts.length, 1);
  $("#view").innerHTML = `<div class="grid g4"><div class="card"><span class="muted">ESG articles</span><div class="kpi">${n.Articles ?? 0}</div></div>
   <div class="card"><span class="muted">Positive / Neutral / Negative</span><div class="kpi" style="font-size:20px">${Math.round(100 * pos / t)}% · ${Math.round(100 * neu / t)}% · ${Math.round(100 * neg / t)}%</div></div>
   <div class="card"><span class="muted">E / S / G events</span><div class="kpi" style="font-size:20px">${n.Environmental_Events ?? 0} / ${n.Social_Events ?? 0} / ${n.Governance_Events ?? 0}</div></div>
   <div class="card"><span class="muted">Reliability</span><div class="kpi">${num(n.Sentiment_Reliability, 2)}</div><span class="muted">${esc(n.Corpus_Source || "")}</span></div></div>
  <div class="card" style="margin-top:14px"><h3>Articles</h3>${arts.length ? `<table><tr><th>Date</th><th>Headline</th><th>Category</th><th>Sentiment</th></tr>${arts.map(a => `<tr><td>${esc(String(a.Article_Date || "").slice(0, 10))}</td><td>${a.URL ? `<a class="lnk" href="${esc(a.URL)}" target="_blank" rel="noopener">${esc(a.Article_Title)}</a>` : esc(a.Article_Title)}<div class="muted">${esc(a.Domain || "")}</div></td><td>${esc(a.ESG_Category || "")}</td><td>${badge(a.Sentiment_Class, a.Sentiment_Class === "Positive" ? "good" : a.Sentiment_Class === "Negative" ? "bad" : "blue")} ${num(a.Sentiment_Score, 2)}</td></tr>`).join("")}</table>` : `<p class="muted">No ESG-relevant articles retained.</p>`}
   <p class="muted">Scores use sentence-level sentiment shrunk toward neutral by sample size; small samples are not trusted.</p></div>`;
}
function pEnv() {
  const r = S.report; if (!r) return $("#view").innerHTML = need();
  const a = r.air || [];
  const hasLive = a.some(x => x.Live_AQI != null && x.Live_AQI !== "");
  const liveCell = x => !hasLive ? "" : `<td>${x.Live_AQI != null && x.Live_AQI !== "" ? `${num(x.Live_AQI, 0)} <span class="muted">${esc(x.Live_Risk_Level || "")}</span><br><span class="muted">${esc(x.Live_AQI_Source || "")}${x.Live_AQI_AsOf ? " · " + esc(x.Live_AQI_AsOf) : ""}</span>` : "—"}</td>`;
  $("#view").innerHTML = `<div class="card"><h3>Operating locations — air-quality context</h3>${a.length ? `<table><tr><th>Location</th><th>Type</th><th>Avg AQI</th>${hasLive ? "<th>Live AQI</th>" : ""}<th>Category</th><th>Evidence</th><th>Confidence</th></tr>${a.map(x => `<tr><td>${esc(x.City)}${x.Area ? " · " + esc(x.Area) : ""}</td><td>${esc(x.Location_Type)}</td><td>${num(x.Avg_AQI, 0)}</td>${liveCell(x)}<td>${esc(x.Risk_Level || "unresolved")}</td><td class="muted">${esc(x.Match_Method)}${x.Matched_City ? " → " + esc(x.Matched_City) : ""}<br>${esc(x.AQI_Source || "")}</td><td>${num(x.Evidence_Confidence, 2)}</td></tr>`).join("")}</table>` : `<p class="muted">No locations.</p>`}
  <div class="warnbox">Air quality reflects the whole location (traffic, industry, weather). It is shown as <b>context</b> for the company's environmental performance, never as proof of it.</div></div>`;
}
function pGreen() {
  const r = S.report; if (!r) return $("#view").innerHTML = need();
  const c = (r.consistency || [])[0] || {}, claims = r.claims || [], sig = r.signals || [];
  const vb = v => badge(String(v).replace(/_/g, " "), v === "consistent" ? "good" : v === "insufficient_evidence" ? "warn" : "bad");
  const claimCount = c.Claims_Investigated ?? claims.length;
  const ids = text => String(text || "").split(",").map(x => x.trim()).filter(Boolean);
  const evidenceList = x => String(x.Evidence || "").split(" || ").filter(Boolean).map(item => {
    const match = item.match(/^(E\d+)\s+\[([^\]]+)\]\s*(.*)$/);
    if (!match) return `<li>${esc(item)}</li>`;
    const [, id, kind, text] = match, ruleCites = ids(x.Cited_Evidence).includes(id);
    const llmCites = ids(x.LLM_Cited_Evidence).includes(id);
    const citedBy = [ruleCites ? "rule" : "", llmCites ? "LLM" : ""].filter(Boolean).join(" + ");
    return `<li>${badge(id, ruleCites || llmCites ? "blue" : "warn")} <span class="muted">${esc(kind)}${citedBy ? ` · cited by ${esc(citedBy)}` : " · not cited"}</span><br>${esc(text)}</li>`;
  }).join("");
  $("#view").innerHTML = `<div class="card"><div class="row"><div class="kpi">${esc(c.Risk_Level || "n/a")}<small> consistency risk</small></div>${c.Trust_Score != null ? badge(`trust ${num(c.Trust_Score, 1)}/10 on ${claimCount} claim${Number(claimCount) === 1 ? "" : "s"}`, "blue") : ""}</div>
  <p class="muted">Trust is reduced only when a claim has the verdict potential inconsistency. Confidence and rationale are informational and do not change the score.</p>
  <p class="muted">Signals indicate potential inconsistencies between disclosures and independent evidence. They are not accusations.</p></div>
  <div class="card" style="margin-top:14px"><h3>Claim → evidence → verdict</h3>${claims.length ? `<table><tr><th>Claim</th><th>Rule verdict</th><th>LLM verdict</th><th>Agreement</th><th>Evidence list (citations highlighted)</th></tr>${claims.map(x => {
    const hasLlm = x.LLM_Verdict != null && x.LLM_Verdict !== "";
    return `<tr><td>${esc(x.Claim)}<div class="muted">${esc(x.Claim_Type)}</div></td>
      <td>${vb(x.Verdict)}<div class="muted">confidence ${num(x.Confidence, 2)} · cites ${esc(x.Cited_Evidence || "none")}</div><div class="muted">${esc(x.Rationale || "")}</div></td>
      <td>${hasLlm ? `${vb(x.LLM_Verdict)}<div class="muted">confidence ${num(x.LLM_Confidence, 2)} · cites ${esc(x.LLM_Cited_Evidence || "none")}</div><div class="muted">${esc(x.LLM_Rationale || "")}</div>` : `<span class="muted">not evaluated</span>`}</td>
      <td>${!hasLlm || x.Verdict_Agreement == null ? "—" : badge(x.Verdict_Agreement ? "agree" : "disagree", x.Verdict_Agreement ? "good" : "warn")}</td>
      <td class="muted"><ul>${evidenceList(x)}</ul>${esc(x.Caveat || "")}</td></tr>`;
  }).join("")}</table>` : `<p class="muted">No claims to test (no comparable prior-year improvements or achievement statements found).</p>`}</div>
  <div class="card" style="margin-top:14px"><h3>Signals</h3>${c.Signal_Detail ? `<ul>${String(c.Signal_Detail).split(" | ").map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : `<p class="muted">No inconsistency signals.</p>`}</div>`;
}
function pAgents() {
  const r = S.report; if (!r) return $("#view").innerHTML = need();
  const ag = r.agents || {};
  const llmUsage = llmUsageLabel((r.run_metrics || {}).llm_usage);
  $("#view").innerHTML = `${llmUsage ? `<p class="muted">${esc(llmUsage)}</p>` : ""}
  <div class="card"><b>Decision legend:</b> policy = the agent's fixed rule chose the step; LLM = the language model proposed the step and code checked it; guardrail = code rejected an invalid LLM choice (unknown tool, wrong order, company outside the run, repeated failure, or early finish) and used the agent's own step.</div>
  <div class="grid g2">${Object.entries(ag).map(([id, a]) => `<div class="card"><h3>${esc(a.name)}</h3>
    <p>${badge(a.status, a.status === "completed" ? "good" : "bad")} ${num(a.seconds, 2)} s · ${a.steps} steps · planner ${esc(a.planner_mode || (a.llm ? "on" : "off"))}</p>
    <p class="muted">${esc(a.summary)}</p><p>Decisions: ${Object.entries(a.decisions || {}).map(([k, v]) => `${k}: ${v}`).join(" · ")}</p>
    <p class="muted">LLM planning: ${a.llm_planning_decisions || 0} accepted decisions / ${a.llm_planning_calls || 0} calls · judgements: ${a.llm_judgements || 0} · budget: ${esc(a.budget_reason || "none")} · planning ${num(a.llm_planning_seconds, 2)} s / judging ${num(a.llm_judging_seconds, 2)} s</p>
    ${(a.findings || []).slice(0, 3).map(f => `<div class="warnbox">${esc(f.message)}</div>`).join("")}
    ${(a.guardrail_rejections || []).map(g => `<div class="warnbox"><b>Rejected proposal at step ${g.step}:</b> ${esc(g.proposal?.tool || "unknown")} ${esc(JSON.stringify(g.proposal?.args || {}))}<br>${esc(g.reason)}</div>`).join("")}
    <details><summary>Decision trace (last ${(a.history || []).length})</summary><table>${(a.history || []).map(h => `<tr><td>${h.step}</td><td><b>${esc(h.tool)}</b> <span class="muted">${esc(JSON.stringify(h.args)).slice(0, 80)}</span><br><span class="muted">[${esc(h.source)}] ${esc(String(h.observation).slice(0, 160))}</span></td></tr>`).join("")}</table></details></div>`).join("") || `<div class="card empty">No agent traces in this run.</div>`}</div>`;
}
function parallelGainLabel(wall, sum) {
  const wallSeconds = Number(wall), sumSeconds = Number(sum);
  if (!Number.isFinite(wallSeconds) || !Number.isFinite(sumSeconds)) return "—";
  const gain = Math.max(0, sumSeconds - wallSeconds);
  return gain < 0.05 ? "sequential" : `${num(gain, 2)} s`;
}
function timingBreakdown(summary) {
  const stages = Object.entries(summary.stages || {});
  const endToEnd = Number(summary.total_seconds || 0);
  const stageWallTotal = stages.reduce((total, [, value]) => total + Number(value.stage_wall_seconds || 0), 0);
  return { stages, endToEnd, stageWallTotal, overhead: endToEnd - stageWallTotal };
}
function pTiming() {
  const r = S.report; if (!r) return $("#view").innerHTML = need();
  const m = r.run_metrics; if (!m) return $("#view").innerHTML = `<div class="card empty">No timing data for this run.</div>`;
  const s = m.summary, spans = m.spans || [];
  const { stages, endToEnd, overhead } = timingBreakdown(s);
  $("#view").innerHTML = `<div class="grid g4"><div class="card" title="Total wait time from run start to completion."><span class="muted">End-to-end</span><div class="kpi">${num(endToEnd, 2)} s</div><div class="muted">Total wait time from run start to completion.</div></div>
  <div class="card" title="Slowest agent in the longest stage."><span class="muted">Bottleneck</span><div class="kpi" style="font-size:16px">${s.bottleneck ? esc(s.bottleneck.name) + "<br>" + num(s.bottleneck.seconds, 2) + " s" : "—"}</div><div class="muted">Slowest agent in the longest stage.</div></div>
  <div class="card" title="A requested live source failed and a substitute was used; static data chosen in offline mode is not counted."><span class="muted">Fallbacks used</span><div class="kpi">${(s.fallbacks_used || []).length}</div><div class="muted">A requested live source failed and a substitute was used; offline static sources are not counted.</div></div>
  <div class="card" title="An external fetch failed, whether or not a fallback was available."><span class="muted">Failures</span><div class="kpi">${(s.failures || []).length}</div><div class="muted">An external fetch failed, whether or not a fallback was available.</div></div></div>
  <div class="card" style="margin-top:14px"><h3>Stages (wall-clock vs total work)</h3><table><tr><th>Stage</th><th>Wall</th><th>Sum of parts</th><th>Parallel gain</th></tr>${stages.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${num(v.stage_wall_seconds, 2)} s</td><td>${num(v.sum_seconds, 2)} s</td><td>${parallelGainLabel(v.stage_wall_seconds, v.sum_seconds)}</td></tr>`).join("")}<tr><th>Overhead (startup, scheduling, writing files)</th><td>${num(overhead, 2)} s</td><td>—</td><td>—</td></tr><tr><th>End-to-end</th><th>${num(endToEnd, 2)} s</th><td>—</td><td>—</td></tr></table></div>
  <div class="card" style="margin-top:14px"><h3>Every step</h3><table><tr><th>Step</th><th>Source</th><th>Status</th><th>Seconds</th><th>Fallback</th></tr>${spans.map(x => {
    const help = [x.error ? `Failure: ${x.error}` : "", x.fallback_used ? `Fallback used: ${x.source}` : ""].filter(Boolean).join(" · ");
    return `<tr title="${esc(help)}"><td>${esc(x.name)}</td><td>${esc(x.source)}</td><td>${badge(x.status, x.status === "success" ? "good" : "bad")}</td><td>${num(x.duration, 2)}</td><td>${x.fallback_used ? "yes" : ""}</td></tr>`;
  }).join("")}</table></div>`;
}
const FEED_NAME = {
  news: { live: "Live news", cache: "Cached news", other: "Bundled news corpus (fallback)" },
  air_quality: { live: "Live CPCB air quality", cache: "Cached air quality", other: "Bundled CPCB snapshot (fallback)" },
  prices: { live: "Live prices", cache: "Cached prices", other: "Bundled price dataset" }
};
function feedName(x) {
  const k = x.kind === "live" ? "live" : x.kind === "cache" ? "cache" : "other";
  let n = (FEED_NAME[x.category] || {})[k] || (x.category || "source");
  if (x.category === "air_quality" && k !== "other" && /open-?meteo/i.test(x.source || "")) n = n.replace("CPCB air quality", "air quality (Open-Meteo model)");
  return n;
}
function uniqueFeeds(records) {
  const m = new Map();
  records.filter(x => x.category && (x.rows == null || x.rows > 0 || x.kind === "live" || x.status === "failed")).forEach(x => {
    const key = [x.category, x.source, x.kind].join("|"); if (!m.has(key)) m.set(key, x);
  });
  return [...m.values()];
}
function filingsUsed(r) {
  const rows = r.brsr || [], by = {};
  rows.forEach(x => { const src = String(x.Final_Source || ""); const k = src.startsWith("XBRL") ? "XBRL" : "BRSR PDF"; (by[k] = by[k] || { n: 0, pages: new Set() }).n++; if (x.PDF_Page) by[k].pages.add(x.PDF_Page); if (x.Source_Page) by["BRSR PDF"] && by["BRSR PDF"].pages.add(x.Source_Page); });
  const f = r.filings && Object.values(r.filings.companies || {})[0];
  return `<div class="card" style="margin-top:16px"><h3>📄 Filing documents used</h3><table><tr><th>Document</th><th>Used for</th><th>Detail</th></tr>
    <tr><td><b>BRSR XBRL</b> (SEBI filing)</td><td>${by.XBRL ? by.XBRL.n : 0} metrics read directly</td><td class="muted">${f && f.valid ? (f.valid.xbrl ? "validated ✓" : "not validated ✗") : "financial year " + esc((rows[0] || {}).Financial_Year || "")}</td></tr>
    <tr><td><b>BRSR PDF</b> (annual report)</td><td>${by["BRSR PDF"] ? by["BRSR PDF"].n : 0} metrics read from the PDF · cross-check of the XBRL values</td><td class="muted">${f && f.valid ? (f.valid.pdf ? "validated ✓" : "not validated ✗") : ""}${by["BRSR PDF"] && by["BRSR PDF"].pages.size ? " · pages " + [...by["BRSR PDF"].pages].slice(0, 8).join(", ") : ""}</td></tr></table></div>`;
}
function liveCard(s) {
  if (!isDyn()) return "";
  const used = String(s.Live_Signals_Used || "").split(",").map(x => x.trim()).filter(Boolean);
  const name = { news: ["📰", "Live news sentiment", s.Context_News_Score_10], air_quality: ["🌫️", "Live air quality", s.Context_Env_AQI_Score_10], market: ["📈", "Stock performance", s.Context_Market_Score_10] };
  if (s.Base_ESG_Score == null) return "";
  const adj = Number(s.Live_Adjustment || 0);
  const rows = Object.entries(name).map(([k, [ic, t, v]]) => `<tr><td>${ic} <b>${t}</b></td><td>${v == null ? "—" : num(v, 1) + " / 10"}</td><td>${used.includes(k) ? badge("in the score", "good") : badge("not available — not used", "warn")}</td></tr>`).join("");
  return `<div class="card" style="margin-top:14px"><h3>🌐 Live signals in the score <small class="muted">(dynamic mode only)</small></h3>
    <div class="kv"><div><small>BRSR-only score</small><b>${num(s.Base_ESG_Score, 1)}</b></div><div><small>Live signals score</small><b>${s.Live_Signals_Score == null ? "—" : num(s.Live_Signals_Score, 1)}</b></div><div><small>Weight of live signals</small><b>${num((s.Live_Weight_Used || 0) * 100, 1)}%</b></div><div><small>Adjustment</small><b style="color:${adj >= 0 ? "var(--good)" : "var(--bad)"}">${adj >= 0 ? "+" : ""}${num(adj, 2)}</b></div><div><small>Final master score</small><b>${num(s.Master_ESG_Score, 1)}</b></div></div>
    <table><tr><th>Signal</th><th>Value</th><th>Status</th></tr>${rows}</table>
    <p class="muted" style="margin-top:8px">${esc(s.Score_Basis || "")}. A missing signal is never defaulted. Validation compares the BRSR-only score with these signals, so those checks are not circular.</p></div>`;
}
function pSources() {
  const r = S.report; if (!r) return $("#view").innerHTML = need();
  const ev = r.evidence_package || {}, dyn = isDyn();
  const feeds = uniqueFeeds(r.data_sources || []);
  const range = x => x.as_of || (x.date_min || x.date_max ? `${x.date_min || "?"} – ${x.date_max || "?"}` : "—");
  const m = (r.market || [])[0] || {}, ns = (r.news_summary || [])[0] || {};
  let top;
  if (!dyn) {
    const airSrc = [...new Set((r.air || []).map(a => a.AQI_Source).filter(Boolean))];
    const sets = [
      ["📈 Price history dataset", "Market returns, volatility, drawdown", m.Data_Source || "bundled price fixture", m.Data_Points != null ? `${m.Data_Points} price points up to ${m.Window_End || "?"}` : ""],
      ["📰 Bundled ESG news corpus", "News sentiment (offline snapshot)", "bundled news corpus", `${ns.Articles != null ? ns.Articles : 0} ESG-relevant articles for this company`],
      ...airSrc.map(a => ["🌫️ " + a, "Air-quality context for office locations", "CPCB dataset in the project", `${(r.air || []).filter(x => x.AQI_Source === a).length} location(s)`])];
    top = `<div class="card hero"><h3>🗂️ Datasets used — bundled, no internet</h3><p class="muted">Offline mode reads only these files from the project folder. Nothing was fetched from the network.</p></div>
      <div class="card" style="margin-top:16px"><table><tr><th>Dataset</th><th>Used for</th><th>File / source</th><th>This company</th></tr>${sets.map(x => `<tr><td><b>${esc(x[0])}</b></td><td>${esc(x[1])}</td><td class="muted">${esc(x[2])}</td><td>${esc(x[3])}</td></tr>`).join("")}</table></div>`;
  } else {
    const card = (icon, cat) => {
      const x = feeds.filter(f => f.category === cat).sort((a, b) => (a.kind === "live" ? 0 : 1) - (b.kind === "live" ? 0 : 1))[0];
      if (!x) return `<div class="card"><h3>${icon} ${cat}</h3><p class="muted">No record for this feed.</p></div>`;
      const ok = x.kind === "live" || x.kind === "cache";
      return `<div class="card"><h3>${icon} ${esc(feedName(x))}</h3><p>${badge(ok ? (x.kind === "live" ? "LIVE" : "CACHED") : "FALLBACK", ok ? (x.kind === "live" ? "live" : "blue") : "warn")} ${x.status === "failed" ? badge("fetch failed", "bad") : ""}</p>
        <div class="kv"><div><small>Provider</small><b style="font-size:14px">${esc(x.source || "—")}</b></div><div><small>As of / range</small><b style="font-size:14px">${esc(range(x))}</b></div><div><small>Rows</small><b>${x.rows ?? "—"}</b></div></div>
        ${x.note ? `<p class="muted">${esc(x.note)}</p>` : ""}</div>`;
    };
    top = `<div class="card hero"><h3>🌐 Live feeds used in this run</h3><p class="muted">Each feed shows whether it was fetched live, served from cache, or replaced by a bundled fallback.</p></div>
      <div class="grid g3" style="margin-top:16px">${card("📰", "news")}${card("🌫️", "air_quality")}${card("📈", "prices")}</div>`;
  }
  const dataTable = dyn && feeds.length ? `<div class="card" style="margin-top:16px"><h3>All feeds and fallbacks</h3><table><tr><th>Feed</th><th>Provider</th><th>Kind</th><th>Date / range</th><th>Rows</th><th>Note</th></tr>${feeds.map(x => `<tr><td><b>${esc(feedName(x))}</b></td><td>${esc(x.source || "—")}</td><td>${badge(sourceKindLabel(x.kind), x.kind === "live" ? "good" : x.kind === "cache" ? "blue" : "warn")}</td><td>${esc(range(x))}</td><td>${x.rows ?? "—"}</td><td class="muted">${esc(x.note || "")}</td></tr>`).join("")}</table></div>` : "";
  $("#view").innerHTML = top + dataTable + filingsUsed(r) + `
  <div class="card" style="margin-top:16px"><h3>🔬 BRSR metrics — provenance</h3><table><tr><th>Metric</th><th>Value</th><th>Unit</th><th>Source</th><th>Status</th><th>Confidence</th><th>Audit note</th></tr>${(r.brsr || []).map(x => `<tr><td>${esc(x.Metric_Name)}</td><td>${x.Metric_Value == null ? "—" : num(x.Metric_Value, 2)}</td><td>${esc(x.Unit)}</td><td class="muted">${esc(x.Final_Source)}</td><td>${badge(x.Validation_Status, x.Validation_Status === "VALID" ? "good" : "warn")}</td><td>${num(x.Confidence_Score, 2)}</td><td class="muted">${esc(x.Audit_Note || "")}</td></tr>`).join("")}</table></div>
  <div class="card" style="margin-top:16px"><h3>Evidence package given to the Explanation Agent</h3><details><summary>show JSON</summary><div class="log">${esc(JSON.stringify(ev, null, 1))}</div></details></div>`;
}
const pretty = k => String(k).replace(/_/g, " ").replace(/\b(pct|pearson|spearman)\b/gi, m => m.toUpperCase()).replace(/\s+/g, " ").trim();
const fmtVal = x => typeof x === "number" ? num(x, 3) : (x === null || x === undefined || x === "" ? "—" : esc(x));
function vtable(rows) {
  if (!rows || !rows.length) return "";
  const keys = Object.keys(rows[0]), main = keys.slice(0, 4), more = keys.slice(4);
  return `<table><tr>${main.map(k => `<th>${esc(pretty(k))}</th>`).join("")}</tr>${rows.map(r => `<tr>${main.map(k => `<td>${fmtVal(r[k])}</td>`).join("")}</tr>`).join("")}</table>
    ${more.length ? `<details><summary>${more.length} more column(s)</summary>${rows.map(r => `<div style="margin-top:8px"><b>${fmtVal(r[keys[0]])}</b><div class="kv">${more.map(k => `<div><small>${esc(pretty(k))}</small><b style="font-size:14px">${fmtVal(r[k])}</b></div>`).join("")}</div></div>`).join("")}</details>` : ""}`;
}
async function pValidation() {
  if (!isDyn()) { location.hash = "#analyze"; return; }
  const v = await get(`/api/validation?${q()}`), a = (v.summary || {}).analyses || {};
  if (!v.summary) return $("#view").innerHTML = `<div class="card empty">No dynamic batch has been run yet, so there is nothing to validate.<br>Run <code>python run_agents.py --mode dynamic</code> (or Cohort Ranking → Run dynamic batch).</div>`;
  const names = { nse_top200: ["🏛️", "Our ESG vs NSE Top 200"], nse_cfa: ["📑", "Our BRSR metrics vs NSE/CFA research"], esg_stock: ["📈", "ESG ↔ Stock returns"], esg_news: ["📰", "ESG ↔ News sentiment"], esg_air: ["🌫️", "ESG ↔ Air quality (context)"], sensitivity: ["🎛️", "Score sensitivity to anchors and weights"] };
  const files = { nse_top200: "validation_nse_top200.csv", nse_cfa: "validation_nse_cfa.csv", esg_stock: "validation_esg_stock.csv", esg_news: "validation_esg_news.csv", esg_air: "validation_esg_air.csv", sensitivity: null };
  const present = n => v.benchmark_files_present[n] ? badge("present", "good") : badge("missing", "warn");
  $("#view").innerHTML = `<div class="card hero"><h3>🧪 Validation &amp; Research</h3><p>${esc((v.summary || {}).caveat || "All relationships are statistical associations, not causal claims.")}</p></div>
  <div class="val-grid" style="margin-top:16px">${Object.entries(names).map(([k, [ic, t]]) => { const x = a[k] || {}, reading = ((v.summary || {}).interpretations || {})[k];
    return `<div class="card"><h3>${ic} ${t}</h3><p>${badge(x.status || "not run", x.status === "ok" ? "good" : "warn")}</p>
      ${x.how ? `<p class="muted">${esc(x.how)}</p>` : ""}${x.reading ? `<p>${esc(x.reading)}</p>` : ""}
      ${reading ? `<p><b>Reading (${esc(reading.source)}):</b> ${esc(reading.text)}</p>` : ""}${x.caveat ? `<p class="muted">${esc(x.caveat)}</p>` : ""}
      ${k === "sensitivity" && x.status === "ok" ? `<div class="kv"><div><small>Trials</small><b>${x.trials}</b></div><div><small>Spearman median</small><b>${num(x.spearman_vs_baseline_median, 3)}</b></div><div><small>5th percentile</small><b>${num(x.spearman_vs_baseline_p5, 3)}</b></div><div><small>Mean rank shift</small><b>${num(x.mean_abs_rank_shift_median, 2)}</b></div><div><small>Band unchanged</small><b>${num(x.risk_band_unchanged_median, 2)}</b></div></div>` : vtable(v.tables[files[k]])}</div>`; }).join("")}</div>
  <div class="card" style="margin-top:16px"><h3>Benchmark files</h3><div class="chips"><span class="chip">nse_top200_sector.csv ${present("nse_top200_sector.csv")}</span><span class="chip">nse_top200_companies.csv ${present("nse_top200_companies.csv")}</span><span class="chip">nse_cfa_reference.csv ${present("nse_cfa_reference.csv")}</span></div><p class="muted" style="margin-top:8px">Built by <code>python tools/build_benchmarks.py --top200-pdf &lt;report&gt;.pdf</code> (see docs/VALIDATION.md); the NSE report publishes sector statistics, not per-company scores.</p></div>`;
}
async function batchClick() {                                  // start a cohort batch for the current run type
  const mode = S.mode, box = $("#batchStatus");
  try {
    const j = await post(`/api/batch/run?mode=${mode}`, {});
    const tick = async () => {
      if (mode !== S.mode) return;
      const st = await get(`/api/jobs/${j.job_id}`);
      box.innerHTML = `<div class="card"><b>Batch ${esc(st.status)}</b>${st.progress ? " · " + st.progress.percent + "%" : ""}<br><small class="muted">${esc(((st.log || []).slice(-1)[0]) || "")}</small></div>`;
      if (st.status === "running") S.batchTimer = setTimeout(tick, 4000); else if (st.status === "completed") pCohort();
    };
    tick();
  } catch (e) { alert(e.message); }
}
async function pCohort() {
  const batch = await get(`/api/cohort?${q()}`), rows = batch.companies || [];
  const llmUsage = llmUsageLabel(batch.llm_usage);
  const agreementNote = `<div class="warnbox">Offline and Dynamic results are separate and are compared only for matched companies. Dynamic market returns use the matching ticker's offline snapshot end date when available; run <code>python tools/evaluate_mode_agreement.py</code> after both batches to check score and market-window agreement.</div>`;
  if (!rows.length) return $("#view").innerHTML = `<div id="batchStatus"></div>${agreementNote}<div class="card empty">No ${PROFILE_LABEL[S.mode]} batch results yet.<br><button class="primary" id="runBatch" style="margin-top:10px">Run ${PROFILE_LABEL[S.mode]} batch now</button><p class="muted">Or in a terminal: <code>python run_agents.py --mode ${S.mode === "offline" ? "offline" : "dynamic" + (S.mode === "dynamic_no_llm" ? " --no-llm" : "")}</code>${isDyn() ? " (slow: live data for every company)" : ""}</p>${llmUsage ? `<p class="muted">${esc(llmUsage)}</p>` : ""}</div>`, $("#runBatch").onclick = batchClick;
  $("#view").innerHTML = `<div id="batchStatus"></div>${agreementNote}${llmUsage ? `<p class="muted">${esc(llmUsage)}</p>` : ""}<div class="card"><div class="row" style="justify-content:space-between"><h3>${PROFILE_LABEL[S.mode]} batch results (${rows.length} companies)</h3><button id="runBatch">Re-run this batch</button></div>
  <table><tr><th>Rank</th><th>Company</th><th>Master</th>${isDyn() ? "<th>BRSR-only</th><th>Live adj.</th>" : ""}<th>E</th><th>S</th><th>G</th><th>Risk</th><th>Evidence</th></tr>${rows.map(r => `<tr><td>${r.Rank ?? "—"}</td><td><a class="lnk" data-c="${esc(r.Company_Code)}">${esc(r.Company_Name)}</a></td><td><b>${num(r.Master_ESG_Score, 1)}</b></td>${S.mode === "dynamic" ? `<td>${num(r.Base_ESG_Score, 1)}</td><td>${r.Live_Adjustment == null ? "—" : (r.Live_Adjustment >= 0 ? "+" : "") + num(r.Live_Adjustment, 2)}</td>` : ""}<td>${num(r.Environmental_Score, 0)}</td><td>${num(r.Social_Score, 0)}</td><td>${num(r.Governance_Score, 0)}</td><td>${riskBadge(r.Risk_Level)}</td><td>${esc(r.Quality_Gate_Status)}</td></tr>`).join("")}</table></div>`;
  document.querySelectorAll("a[data-c]").forEach(a => a.onclick = () => openCompany(a.dataset.c, "batch"));
  $("#runBatch").onclick = batchClick;
  $("#codes").innerHTML = rows.map(r => `<option value="${esc(r.Company_Code)}">${esc(r.Company_Name)}</option>`).join("");
}
const sgn = (x, nd = 2) => x == null ? "—" : (x >= 0 ? "+" : "") + Number(x).toFixed(nd);
function teleExtras(m) {
  const res = m.results || {}, reg = m.regression, rs = m.repeat_stats, ds = m.data_sources || [], cl = res.claims || {}, ct = res.company_times;
  const card = (title, body) => `<div class="card" style="margin-top:16px"><h3>${title}</h3>${body}</div>`;
  let h = "";
  if (m.kind === "pipeline") {
    h += card(`Reproducibility`, `<p class="muted">Result fingerprint <code>${esc((m.fingerprint || "—").slice(0, 24))}${m.fingerprint ? "…" : ""}</code> (scores + metric values + claim verdicts; same fingerprint = identical results) ·
      <a class="lnk" href="/api/telemetry/export?profile=${S.mode}&run=${encodeURIComponent(m.run_id)}">Export metrics + charts (zip)</a></p>
      ${rs ? `<div class="kv"><div><small>Identical runs</small><b>${rs.runs}</b></div><div><small>Mean time</small><b>${teleSecs(rs.mean_seconds)}</b></div><div><small>Std dev</small><b>${teleSecs(rs.std_seconds)}</b></div><div><small>Min / max</small><b>${teleSecs(rs.min_seconds)} / ${teleSecs(rs.max_seconds)}</b></div></div>` : `<p class="muted">No identical earlier runs yet, so no repeat statistics.</p>`}`);
    if (reg) h += card(`Compared with the previous run <small class="muted">${esc(reg.previous_run)}</small> ${badge(reg.status === "ok" ? "no regression" : "attention", reg.status === "ok" ? "good" : "warn")}`,
      `<div class="kv"><div><small>Final score Δ</small><b>${sgn(reg.master_delta)}</b></div><div><small>Coverage Δ (pp)</small><b>${sgn(reg.coverage_delta_pp, 1)}</b></div><div><small>Time ratio</small><b>${reg.time_ratio ?? "—"}×</b></div></div>
       ${(reg.flags || []).map(f => `<div class="flagbox">${esc(f)}</div>`).join("")}`);
    if (ds.length) h += card(`Data sources <small class="muted">live, cached or fallback, per feed</small>`,
      `<table><tr><th>Category</th><th>Source</th><th>Kind</th><th>Status</th><th>As of</th><th>Rows</th></tr>${ds.map(d => `<tr><td>${esc(d.category || "")}</td><td>${esc(d.source || "")}</td><td>${badge(d.kind || "—", /live/i.test(d.kind || "") ? "good" : /fallback|bundled/i.test(d.kind || "") ? "warn" : "blue")}</td><td>${esc(d.status || "")}</td><td>${esc(d.as_of || "")}</td><td>${d.rows ?? ""}</td></tr>`).join("")}</table>`);
    if ((cl.table || []).length) h += card(`${cl.llm_judged ? "Claim verdicts: rule vs LLM" : "Claim verdicts (rule-based)"} <small class="muted">${esc(cl.table_note || "")}${cl.disagreements != null ? " · " + cl.disagreements + " disagreement(s)" : ""}</small>`,
      `<table><tr><th>Company</th><th>Claim</th><th>Verdict</th><th>LLM verdict</th><th>Agree</th><th>Source</th></tr>${cl.table.map(c => `<tr><td>${esc(c.Company_Code || "")}</td><td title="${esc(c.Claim_ID || "")}">${esc(c.Claim || c.Claim_ID || "")}</td><td>${esc(c.Verdict || "")}</td><td>${esc(c.LLM_Verdict || "—")}</td><td>${c.LLM_Verdict ? badge(String(c.Verdict_Agreement).toLowerCase() === "true" ? "agree" : "differ", String(c.Verdict_Agreement).toLowerCase() === "true" ? "good" : "warn") : "—"}</td><td>${esc(c.Judgement_Source || "")}</td></tr>`).join("")}</table>`);
    if (ct) h += card(`Slowest companies <small class="muted">${esc(ct.stage)} · mean ${teleSecs(ct.mean_seconds)} · max ${teleSecs(ct.max_seconds)}</small>`,
      `<table><tr><th>Company</th><th>Time</th></tr>${ct.slowest.map(x => `<tr><td>${esc(x.company)}</td><td>${teleSecs(x.seconds)}</td></tr>`).join("")}</table>`);
  }
  return h;
}
const PAIR_TABS = [["dynamic_llm_vs_dynamic_no_llm", "Dynamic: with vs without LLM"], ["offline_vs_dynamic_no_llm", "Offline vs Dynamic without LLM"],
  ["offline_vs_dynamic_llm", "Offline vs Dynamic with LLM"], ["all_three", "All three"]];
async function pCompare() {
  const idx = await get("/api/compare/index");
  const keys = idx[S.compareScope] || [];
  if (!keys.includes(S.compareKey)) S.compareKey = keys[0] || "";
  const head = `<div class="card"><div class="row" style="justify-content:space-between"><div class="modeSwitch" id="cmpScope">${[["single", "Single companies"], ["batch", "Batch (cohort)"]].map(([k, l]) => `<button data-v="${k}" class="${S.compareScope === k ? "on" : ""}">${l}</button>`).join("")}</div>
    ${keys.length ? `<label>${S.compareScope === "single" ? "Company" : "Batch"} <select id="cmpKey">${keys.map(k => `<option${k === S.compareKey ? " selected" : ""}>${esc(k)}</option>`).join("")}</select></label>` : ""}</div>
    <div class="modeSwitch" id="cmpPair" style="margin-top:12px;flex-wrap:wrap">${PAIR_TABS.map(([k, l]) => `<button data-v="${k}" class="${S.comparePair === k ? "on" : ""}">${l}</button>`).join("")}</div></div>`;
  const bind = () => {
    $$("#cmpScope button").forEach(b => b.onclick = () => { S.compareScope = b.dataset.v; S.compareKey = ""; pCompare(); });
    $$("#cmpPair button").forEach(b => b.onclick = () => { S.comparePair = b.dataset.v; pCompare(); });
    const sel = $("#cmpKey"); if (sel) sel.onchange = e => { S.compareKey = e.target.value; pCompare(); };
  };
  if (!keys.length) { $("#view").innerHTML = head + `<div class="card empty" style="margin-top:16px">No ${S.compareScope === "single" ? "single-company" : "batch"} comparison yet. Comparisons appear automatically once the same ${S.compareScope === "single" ? "company" : "batch"} has finished in two or more run types
    (Offline, Dynamic with LLM, Dynamic without LLM).</div>`; return bind(); }
  const d = await get(`/api/compare?scope=${S.compareScope}&key=${encodeURIComponent(S.compareKey)}`);
  const info = (d.comparisons || {})[S.comparePair] || {};
  const lat = d.latest_runs || {};
  let body;
  if (info.status !== "ok") body = `<div class="card empty" style="margin-top:16px">${esc(info.reason || "Not available yet")}<br><small class="muted">Latest runs: ${Object.entries(lat).map(([p, r]) => `${PROFILE_LABEL[p]}: ${r ? esc(r) : "none"}`).join(" · ")}</small></div>`;
  else {
    const png = S.comparePair === "all_three" ? "comparison_all_three.png" : "comparison_delta.png";
    const url = n => `/api/compare/file?scope=${S.compareScope}&key=${encodeURIComponent(S.compareKey)}&pair=${S.comparePair}&name=${n}`;
    let tables = "";
    const mt = info.metrics;
    if (mt) {
      const f = (x, nd = 2) => x == null ? "—" : Number(x).toFixed(nd);
      tables = `<div class="grid g2" style="margin-top:16px"><div class="card"><h3>Score deltas</h3><table><tr><th>Metric</th><th>${esc(mt.labels.a)}</th><th>${esc(mt.labels.b)}</th><th>Δ</th></tr>${Object.entries(mt.scores).map(([k, x]) => `<tr><td>${esc(k)}</td><td>${f(x.a)}</td><td>${f(x.b)}</td><td><b>${sgn(x.delta, 3)}</b></td></tr>`).join("")}</table></div>
        <div class="card"><h3>Latency per agent</h3><table><tr><th>Agent</th><th>${esc(mt.labels.a)}</th><th>${esc(mt.labels.b)}</th><th>Δ</th></tr>${Object.entries(mt.agents).map(([k, x]) => `<tr><td>${esc(k)}</td><td>${teleSecs(x.a)}</td><td>${teleSecs(x.b)}</td><td><b>${x.delta_pct == null ? "—" : sgn(x.delta_pct, 0) + "%"}</b></td></tr>`).join("")}</table></div></div>`;
    }
    body = `<div class="card" style="margin-top:16px"><a href="${url(png)}" target="_blank"><img src="${url(png)}" style="width:100%;height:auto;background:#fff;border-radius:8px" alt="comparison"></a>
      <p class="muted"><a class="lnk" href="${url(png)}" target="_blank">PNG</a> · <a class="lnk" href="${url(png.replace(".png", ".svg"))}" target="_blank">SVG</a></p></div>${tables}`;
  }
  $("#view").innerHTML = head + body;
  bind();
}
async function fetchYears() {
  const r = S.report;
  if (!r || !r.run) return null;
  return get(`/api/years?mode=${S.mode}&run=${encodeURIComponent(r.run)}&company=${encodeURIComponent(r.company)}`);
}
async function addYearBadge() {                          // dashboard keeps the latest year as the headline; this is a summary badge only
  try {
    const y = await fetchYears(), m = y && y.master;
    if (!m || m.Master_3Y_Weighted == null) return;
    const yoy = m.YoY_Change, up = yoy > 0;
    const html = `<div class="card" style="margin:12px 0"><div class="row" style="gap:18px;align-items:center;flex-wrap:wrap">
      <div><small class="muted">3-year weighted master score (recency 50/30/20)</small><div class="kpi" style="font-size:28px">${num(m.Master_3Y_Weighted, 1)}</div></div>
      <div><small class="muted">Year-over-year (${esc(m.Latest_Year || "")} vs ${esc(m.Compared_With || "—")})</small><div class="kpi" style="font-size:22px;color:var(--${yoy == null ? "muted" : up ? "good" : "bad"})">${yoy == null ? "—" : (up ? "▲ +" : "▼ ") + num(yoy, 2)} <small>pts</small></div></div>
      <div class="muted" style="max-width:420px">Years used: ${esc(m.Years_Used)} · weights ${esc(m.Weights_Used)}${m.Missing_Years ? " · missing: " + esc(m.Missing_Years) : ""}<br>BRSR-metric basis, so it differs from the headline score above (which also includes consistency trust${isDyn() ? " and live signals" : ""}).
      <a class="lnk" href="#years">Year-over-Year detail</a></div></div></div>`;
    const hero = document.querySelector("#view .hero");
    (hero ? (hero.closest(".grid") || hero) : $("#view")).insertAdjacentHTML(hero ? "afterend" : "afterbegin", html);
  } catch (e) { /* optional */ }
}
async function pYears() {
  const r = S.report; if (!r) return $("#view").innerHTML = need();
  const y = await fetchYears();
  if (!y || !(y.year_scores || []).length) return $("#view").innerHTML = `<div class="card empty">No multi-year data for ${esc(r.company)} in this run. Re-run it so Agent 1 writes <code>brsr_history.csv</code>.</div>`;
  const m = y.master || {}, fys = y.year_scores.map(x => x.Financial_Year);
  const pct = (a, b) => a == null || b == null || Number(b) === 0 ? "" : ` <small class="muted">(${(100 * (a - b) / Math.abs(b) >= 0 ? "+" : "") + (100 * (a - b) / Math.abs(b)).toFixed(0)}%)</small>`;
  const sc = v => v == null ? "—" : `${num(v, 1)}${bar(v)}`;
  const scoreRows = y.year_scores.map(x => `<tr><td><b>${esc(x.Financial_Year)}</b>${x.Year_Index === 0 ? " " + badge("headline year", "good") : ""}</td><td>${x.Status === "available" ? badge("available", "good") : badge(x.Status, "warn")}</td><td class="muted">${esc(x.Basis || x.Note || "")}</td>
    <td>${sc(x.BRSR_Score)}</td><td>${sc(x.Environmental_Score)}</td><td>${sc(x.Social_Score)}</td><td>${sc(x.Governance_Score)}</td><td>${x.Usable_Metrics ?? 0}</td><td>${esc(x.Quality_Gate || "")}</td></tr>`).join("");
  const by = {}; y.history.filter(x => x.Metric_Name).forEach(x => (by[x.Metric_Name] = by[x.Metric_Name] || {})[x.Financial_Year] = x);
  const cell = x => x && x.Metric_Value != null ? `${Number(x.Metric_Value).toPrecision(4)}${/PRIOR/.test(x.Source || "") ? " <small class='muted'>(prior col.)</small>" : ""}` : "—";
  const metricRows = Object.entries(by).sort().map(([n, v]) => { const a = v[fys[0]], b = v[fys[1]]; const d = a && b && a.Metric_Value != null && b.Metric_Value != null ? a.Metric_Value - b.Metric_Value : null;
    return `<tr><td>${esc(n)}</td>${fys.map(f => `<td>${cell(v[f])}</td>`).join("")}<td>${d == null ? "—" : (d >= 0 ? "+" : "") + Number(d).toPrecision(3)}${d == null ? "" : pct(a.Metric_Value, b.Metric_Value)}</td></tr>`; }).join("");
  const invRows = (y.inventory || []).map(x => `<tr><td>${esc(x.Financial_Year)}</td><td>${x.XBRL ? "✓" : "✗"}</td><td>${x.PDF ? "✓" : "✗"}</td><td>${x.Status === "available" ? badge("available", "good") : badge("not available", "warn")}</td></tr>`).join("");
  $("#view").innerHTML = `<div class="card"><h3>${esc(r.company)} · Year-over-Year <small class="muted">${fys.join(" · ")}</small></h3>
    <div class="row" style="gap:18px;flex-wrap:wrap"><div><small class="muted">3-year weighted master</small><div class="kpi">${m.Master_3Y_Weighted == null ? "—" : num(m.Master_3Y_Weighted, 1)}</div></div>
    <div><small class="muted">YoY (${esc(m.Latest_Year || "")} vs ${esc(m.Compared_With || "—")})</small><div class="kpi">${m.YoY_Change == null ? "—" : (m.YoY_Change >= 0 ? "+" : "") + num(m.YoY_Change, 2)}<small> pts</small></div></div>
    <div class="muted" style="max-width:520px">Weights used: ${esc(m.Weights_Used || "—")}${m.Missing_Years ? "<br>Missing: " + esc(m.Missing_Years) + " (not counted as zero; the other years are re-normalised)" : ""}${m.Comparability_Note ? "<br>⚠ " + esc(m.Comparability_Note) : ""}</div></div></div>
  <div class="card" style="margin-top:16px"><h3>Scores per financial year <small class="muted">same scoring function for every year; consistency trust and live signals exist for the latest report only, so these are BRSR-metric scores. The Dashboard headline (${num(m.Headline_Master, 1)}) is unchanged.</small></h3>
    <table><tr><th>Year</th><th>Status</th><th>Basis</th><th>Overall</th><th>Environmental</th><th>Social</th><th>Governance</th><th>Metrics</th><th>Gate</th></tr>${scoreRows}</table></div>
  <div class="card" style="margin-top:16px"><h3>BRSR metrics by year <small class="muted">Δ = ${esc(fys[0])} minus ${esc(fys[1] || "")}</small></h3><div style="overflow:auto;max-height:560px"><table><tr><th>Metric</th>${fys.map(f => `<th>${esc(f)}</th>`).join("")}<th>Δ</th></tr>${metricRows}</table></div></div>
  <div class="card" style="margin-top:16px"><h3>Filings on disk</h3><table><tr><th>Year</th><th>XBRL</th><th>PDF</th><th>Status</th></tr>${invRows}</table></div>`;
}
async function addHistoryCard() {                       // 3-year BRSR history under ESG Performance (single-company runs)
  const r = S.report;
  if (!r || !r.run) return;
  try {
    const h = (await get(`/api/history?mode=${S.mode}&run=${encodeURIComponent(r.run)}&company=${encodeURIComponent(r.company)}`)).brsr_history.filter(x => x.Metric_Name);
    if (!h.length) return;
    const fys = [...new Set(h.map(x => x.Financial_Year))].sort().reverse();
    const by = {}; h.forEach(x => (by[x.Metric_Name] = by[x.Metric_Name] || {})[x.Financial_Year] = x);
    const rows = Object.entries(by).filter(([, y]) => Object.keys(y).length > 1).slice(0, 30);
    const v = x => x && x.Metric_Value != null ? Number(x.Metric_Value).toPrecision(4) : "—";
    $("#view").insertAdjacentHTML("beforeend", `<div class="card" style="margin-top:16px"><h3>Multi-year history <small class="muted">latest ${fys.length} financial years; the score uses ${esc(fys[0])} only</small></h3>
      <table><tr><th>Metric</th>${fys.map(f => `<th>${esc(f)}</th>`).join("")}</tr>${rows.map(([n, y]) => `<tr><td>${esc(n)}</td>${fys.map(f => `<td>${v(y[f])}${y[f] && /PRIOR/.test(y[f].Source || "") ? " <small class='muted'>(prior col.)</small>" : ""}</td>`).join("")}</tr>`).join("")}</table></div>`);
  } catch (e) { /* history is optional */ }
}
/* ---- Run Telemetry: [ With LLM | Without LLM | Compare Both ] inside the current Offline / Dynamic view ---- */
const teleSegs = () => [["single", "Single-company runs"], ["batch", "Batch runs"]].concat(isDyn() ? [["compare", "LLM ablation"]] : []);
const TELE_CHARTS = [["01_test_coverage", "Test coverage"], ["02_execution_latency", "Execution latency"], ["03_agent_contributions", "Agent contributions"],
  ["04_model_explainability", "Model explainability"], ["05_system_overview_dashboard", "System overview"], ["06_llm_ablation_delta", "LLM ablation delta"], ["07_metric_coverage", "Metric coverage"]];
const teleFile = (variant, run, name) => variant === "compare"
  ? `/api/telemetry/file?variant=compare&run=${encodeURIComponent(run)}&name=${name}`
  : `/api/telemetry/file?profile=${S.mode}&run=${encodeURIComponent(run)}&name=${name}`;
const teleSecs = v => v == null ? "—" : (v < 1 ? Math.round(v * 1000) + " ms" : v < 120 ? Number(v).toFixed(2) + " s" : (v / 60).toFixed(1) + " min");
function teleSeg() {
  return `<div class="row" style="justify-content:space-between"><div class="modeSwitch" id="teleSeg">${teleSegs().map(([k, l]) => `<button data-v="${k}" class="${S.teleScope === k ? "on" : ""}">${l}</button>`).join("")}</div>
    <span class="muted">${PROFILE_LABEL[S.mode]} · only this run type is shown</span></div>`;
}
function teleBind() {
  $$("#teleSeg button").forEach(b => b.onclick = () => { S.teleScope = b.dataset.v; S.teleRun = ""; localStorage.setItem("esg_tele_scope", S.teleScope); pTelemetry(); });
}
function teleChartGrid(variant, run, names, metrics) {
  const have = new Set(names);
  return `<div class="grid g2">${TELE_CHARTS.filter(([k]) => have.has(k + ".png")).map(([k, l]) => `<div class="card"><h3>${l}</h3>
    <a href="${teleFile(variant, run, k + ".png")}" target="_blank"><img src="${teleFile(variant, run, k + ".png")}" alt="${l}" style="width:100%;height:auto;background:#fff;border-radius:8px"></a>
    <p class="muted"><a class="lnk" href="${teleFile(variant, run, k + ".png")}" target="_blank">PNG</a> · <a class="lnk" href="${teleFile(variant, run, k + ".svg")}" target="_blank">SVG</a></p></div>`).join("")}</div>`;
}
async function pTelemetry() {
  if (S.teleScope === "compare" && !isDyn()) S.teleScope = "single";
  if (S.teleScope === "compare") return pTelemetryCompare();
  const v = S.mode;
  const list = await get(`/api/telemetry/runs?profile=${S.mode}&scope=${S.teleScope}`);
  const head = teleSeg();
  if (!list.runs.length) {
    $("#view").innerHTML = `<div class="card">${head}<p class="muted" style="margin-top:14px">No ${PROFILE_LABEL[S.mode]} ${S.teleScope === "batch" ? "batch" : "single-company"} runs recorded yet.<br>
      Run <code>python run_agents.py ${S.teleScope === "batch" ? "" : "--company TCS "}${S.mode === "offline" ? "--mode offline" : "--mode dynamic" + (S.mode === "dynamic_no_llm" ? " --no-llm" : " --llm")}</code>; telemetry is written automatically.</p></div>`;
    return teleBind();
  }
  if (!list.runs.some(r => r.run_id === S.teleRun)) S.teleRun = (list.runs.find(r => r.kind === "pipeline") || list.runs[0]).run_id;
  const m = await get(`/api/telemetry/run?profile=${S.mode}&run=${encodeURIComponent(S.teleRun)}`);
  const sc = (m.results || {}).scores || {}, llm = (m.calls || {}).llm || {}, http = (m.calls || {}).http || {}, t = m.tests;
  const kpi = (l, val) => `<div class="card"><div class="muted">${l}</div><div class="kpi">${val}</div></div>`;
  const agentRows = Object.entries(m.agents || {}).map(([k, a]) => `<tr><td>${esc(a.label || k)}</td><td>${badge(a.status, a.status === "completed" ? "good" : "warn")}</td><td>${teleSecs(a.seconds)}</td><td>${a.llm_judgements ?? 0} / ${a.llm_planning_calls ?? 0}</td></tr>`).join("");
  const testRows = t ? Object.entries(t.modules || {}).map(([k, x]) => `<tr><td>${esc(k)}</td><td>${x.passed}/${x.total}</td><td>${x.failed + x.errors}</td><td>${x.skipped}</td><td>${x.edge_case_passed}/${x.edge_case_tests}</td><td>${teleSecs(x.seconds)}</td></tr>`).join("") : "";
  const ab = m.ablation, mc = (m.results || {}).metric_coverage;
  const pct = x => x == null ? "—" : Math.round(100 * x) + "%";
  const covRows = mc ? Object.entries(mc.by_pillar).map(([p, x]) => `<tr><td>${esc(p)}</td><td>${num(x.found, 1)} / ${x.expected}</td><td>${num(x.quarantined, 1)}</td><td>${num(x.not_found, 1)}</td><td><b>${pct(x.coverage)}</b>${bar(100 * x.coverage)}</td></tr>`).join("") : "";
  const covLists = mc && mc.metrics ? ["quarantined", "not_found"].map(k => mc.metrics[k].length ? `<p class="muted"><b>${k === "not_found" ? "Not found" : "Quarantined"}:</b> ${mc.metrics[k].map(esc).join(" · ")}</p>` : "").join("") : "";
  $("#view").innerHTML = `<div class="card">${head}
    <div class="row" style="margin-top:14px"><label>Run <select id="teleRun">${list.runs.map(r => `<option value="${esc(r.run_id)}"${r.run_id === S.teleRun ? " selected" : ""}>${esc(r.run_id)} · ${esc(r.kind)}${r.trigger && r.trigger !== "cli" ? " (" + esc(r.trigger) + ")" : ""} · ${esc(fmtTime(r.timestamp))}</option>`).join("")}</select></label>
    ${badge(m.status, m.status === "completed" ? "good" : "bad")} ${m.llm_enabled && !m.llm_effective && m.kind === "pipeline" ? badge("LLM requested, 0 calls made", "warn") : ""}</div></div>
    <div class="grid g4" style="margin-top:16px">${kpi("Wall time", teleSecs((m.timing || {}).run_seconds ?? (m.timing || {}).total_seconds))}${kpi("Peak memory", ((m.resources || {}).peak_rss_mb ?? "—") + " <small>MB</small>")}
      ${t ? kpi("Tests passed", `${t.passed}/${t.total}`) : kpi("Final ESG", num(sc.master, 1))}${kpi("LLM / HTTP calls", `${llm.calls ?? 0} / ${http.requests ?? 0}`)}</div>
    ${ab && ab.status !== "ok" ? `<p class="muted">Ablation: ${esc(ab.reason || ab.status)}</p>` : ""}
    ${teleExtras(m)}
    ${mc ? `<div class="card" style="margin-top:16px"><h3>Metric coverage <small class="muted">${num(mc.found_usable, 1)} of ${mc.expected} expected metrics usable (${pct(mc.coverage)})${mc.companies > 1 ? " · mean of " + mc.companies + " companies" : ""}</small></h3>
      <table><tr><th>Pillar</th><th>Found &amp; usable</th><th>Quarantined</th><th>Not found</th><th>Coverage</th></tr>${covRows}</table>${covLists}
      ${mc.by_year ? `<h4 style="margin:14px 0 6px">By financial year (latest 3 years)</h4><table><tr><th>FY</th><th>Companies with data</th><th>Values</th><th>Coverage vs expected</th></tr>${Object.entries(mc.by_year).map(([fy, y]) => `<tr><td><b>${esc(fy)}</b></td><td>${y.companies_with_data}</td><td>${y.values}</td><td>${pct(y.coverage)}</td></tr>`).join("")}</table>` : ""}</div>` : ""}
    ${agentRows ? `<div class="card" style="margin-top:16px"><h3>Stages</h3><table><tr><th>Agent</th><th>Status</th><th>Time</th><th>LLM judgements / planning calls</th></tr>${agentRows}</table></div>` : ""}
    ${testRows ? `<div class="card" style="margin-top:16px"><h3>Tests per module</h3><table><tr><th>Module</th><th>Passed</th><th>Failed/errors</th><th>Skipped</th><th>Edge-case (heuristic)</th><th>Time</th></tr>${testRows}</table></div>` : ""}
    <div style="margin-top:16px">${teleChartGrid(v, S.teleRun, (m.artifacts || {}).charts || [], m)}</div>
    <p class="muted">Raw metrics: <a class="lnk" href="/api/telemetry/run?profile=${S.mode}&run=${encodeURIComponent(S.teleRun)}" target="_blank">run_metrics.json</a></p>`;
  teleBind();
  $("#teleRun").onchange = e => { S.teleRun = e.target.value; pTelemetry(); };
}
async function pTelemetryCompare() {
  const idx = await get(`/api/telemetry/compare?mode=dynamic`);
  const head = teleSeg();
  if (!idx.companies.length) {
    $("#view").innerHTML = `<div class="card">${head}<p class="muted" style="margin-top:14px">No ablation yet. Run the same company once as <b>Dynamic with LLM</b> and once as <b>Dynamic without LLM</b>;
      the comparison appears automatically after the second run.</p></div>`;
    return teleBind();
  }
  if (!idx.companies.includes(S.teleCompany)) S.teleCompany = idx.companies[0];
  const d = (await get(`/api/telemetry/compare?mode=dynamic&company=${encodeURIComponent(S.teleCompany)}`)).ablation;
  const f = (x, nd = 2) => x == null ? "—" : Number(x).toFixed(nd);
  const sg = x => x == null ? "—" : (x >= 0 ? "+" : "") + Number(x).toFixed(3);
  const scoreRows = Object.entries(d.scores).map(([k, x]) => `<tr><td>${esc(k)}</td><td>${f(x.with_llm)}</td><td>${f(x.without_llm)}</td><td><b>${sg(x.delta)}</b></td></tr>`).join("");
  const agentRows = Object.entries(d.agents).map(([k, x]) => `<tr><td>${esc(k)}</td><td>${teleSecs(x.with_llm)}</td><td>${teleSecs(x.without_llm)}</td><td><b>${x.delta_pct == null ? "—" : (x.delta_pct >= 0 ? "+" : "") + x.delta_pct + "%"}</b></td></tr>`).join("");
  $("#view").innerHTML = `<div class="card">${head}<div class="row" style="margin-top:14px"><label>Company <select id="teleCo">${idx.companies.map(c => `<option${c === S.teleCompany ? " selected" : ""}>${esc(c)}</option>`).join("")}</select></label>
    <span class="muted">With LLM: ${esc(d.runs.llm)} · Without LLM: ${esc(d.runs.no_llm)} · ${d.llm_calls} LLM calls (${teleSecs(d.timing.llm_seconds)})</span></div></div>
    <div class="card" style="margin-top:16px"><a href="${teleFile("compare", S.teleCompany, "06_llm_ablation_delta.png")}" target="_blank"><img src="${teleFile("compare", S.teleCompany, "06_llm_ablation_delta.png")}" style="width:100%;height:auto;background:#fff;border-radius:8px" alt="LLM ablation delta"></a>
      <p class="muted"><a class="lnk" href="${teleFile("compare", S.teleCompany, "06_llm_ablation_delta.svg")}" target="_blank">SVG</a></p></div>
    <div class="grid g2" style="margin-top:16px"><div class="card"><h3>Score deltas</h3><table><tr><th>Metric</th><th>With</th><th>Without</th><th>Δ</th></tr>${scoreRows}</table></div>
    <div class="card"><h3>Latency per agent</h3><table><tr><th>Agent</th><th>With</th><th>Without</th><th>Δ</th></tr>${agentRows}</table></div></div>`;
  teleBind();
  $("#teleCo").onchange = e => { S.teleCompany = e.target.value; pTelemetryCompare(); };
}
function render() {
  if (S.section === "comparison") { nav(); return pCompare().catch(e => { $("#view").innerHTML = `<div class="card empty">Error: ${esc(e.message)}</div>`; }); }
  const f = { analyze: pAnalyze, dashboard: pDashboard, coverage: pCoverage, performance: pPerformance, years: pYears, market: pMarket, news: pNews, env: pEnv, greenwashing: pGreen, agents: pAgents, timing: pTiming, telemetry: pTelemetry, sources: pSources, validation: pValidation, cohort: pCohort }[S.page];
  Promise.resolve(f()).catch(e => { $("#view").innerHTML = `<div class="card empty">Error: ${esc(e.message)}</div>`; })
    .finally(() => { $("#view").insertAdjacentHTML("afterbegin", banner()); enhanceTables(); if (S.page === "performance") addHistoryCard(); if (S.page === "dashboard") addYearBadge(); });
}
document.querySelectorAll("#modeSwitch button").forEach(b => b.onclick = () => setMode(b.dataset.m));
get("/api/health").then(h => { S.health = h; paintMode(); }).catch(() => { });
paintMode(); loadCodes();
route();
