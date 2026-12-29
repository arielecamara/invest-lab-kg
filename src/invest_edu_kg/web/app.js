/* Invest Lab — Stage 2 production Web UI. Vanilla ES6, no external dependencies.
   All market data comes from the local /api/v1 endpoints; the 10-year CPI-U series is a static official FRED file. */
(function () {
  "use strict";

  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // Allow only http:/https: URLs for clickable source links; anything else is rendered as plain text.
  function safeHttpUrl(raw) {
    if (raw === null || raw === undefined) return null;
    const value = String(raw).trim();
    if (!value) return null;
    try {
      const parsed = new URL(value, window.location.origin);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") return parsed.href;
    } catch (e) {
      return null;
    }
    return null;
  }
  function linkHtml(raw, label) {
    const safe = safeHttpUrl(raw);
    return safe ? `<a href="${esc(safe)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>` : esc(label);
  }

  /* News relevance metadata (relevance_tier A|B|C, relevance_label, why_it_matters / impact_note).
     All fields are optional: older responses without them render exactly as before. */
  function relevanceMeta(src) {
    if (!src || typeof src !== "object") return { tier: "", label: "", why: "" };
    const tier = ["A", "B", "C"].includes(String(src.relevance_tier || "").toUpperCase()) ? String(src.relevance_tier).toUpperCase() : "";
    const label = typeof src.relevance_label === "string" ? src.relevance_label.trim() : "";
    const rawWhy = (typeof src.why_it_matters === "string" && src.why_it_matters.trim()) ? src.why_it_matters : (typeof src.impact_note === "string" ? src.impact_note : "");
    return { tier, label, why: rawWhy.trim() };
  }
  function relevancePill(meta) {
    if (!meta.label) return "";
    return `<span class="rel-pill${meta.tier ? " tier-" + meta.tier.toLowerCase() : ""}">${meta.tier ? `<span class="rel-tier" aria-hidden="true">${meta.tier}</span>` : ""}${esc(meta.label)}</span>`;
  }
  // Inline pill placed next to a news title.
  function relevanceInline(src) {
    const pill = relevancePill(relevanceMeta(src));
    return pill ? ` ${pill}` : "";
  }
  // "Why it matters" note placed under a news item.
  function whyNote(src) {
    const why = relevanceMeta(src).why;
    return why ? `<p class="why-note"><span class="why-lbl">Why it matters:</span> ${esc(why)}</p>` : "";
  }
  // Full block (pill + note) for list-style citations and evidence.
  function relevanceBlock(src) {
    const meta = relevanceMeta(src);
    const pill = relevancePill(meta);
    return (pill ? `<div class="rel-row">${pill}</div>` : "") + whyNote(src);
  }

  const usd = (v, d = 2) => Number(v || 0).toLocaleString("en-US", { style: "currency", currency: "USD", minimumFractionDigits: d, maximumFractionDigits: d });
  const usd0 = (v) => usd(Math.round(v), 0);
  const pct = (v, d = 1) => (v > 0 ? "+" : v < 0 ? "\u2212" : "") + Math.abs(v).toFixed(d) + "%";
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const fmtDay = (iso) => { const [y, m, d] = String(iso).slice(0, 10).split("-"); return `${Number(d)} ${MONTHS[Number(m) - 1]} ${y}`; };
  const fmtShort = (iso) => fmtDay(iso).replace(" 2026", "");
  const fmtMon = (ym) => { const [y, m] = ym.split("-"); return `${MONTHS[Number(m) - 1]} ${y}`; };
  const fmtMonShort = (ym) => { const [y, m] = ym.split("-"); return `${MONTHS[Number(m) - 1]} '${y.slice(2)}`; };
  const NAMES = { BTC: "Bitcoin", XAU: "Gold" };
  const cleanTitle = (t) => String(t || "").replace(/U\. S\./g, "U.S.").replace(/two - week/g, "two-week").replace(/\$3, 600\/ oz/g, "$3,600/oz")
    .replace(/\s+([:;,/%])/g, "$1").replace(/(\d)\.\s+(\d)/g, "$1.$2").replace(/doesnt/g, "doesn't").replace(/\s+/g, " ").trim().replace(/:$/, "").trim();

  class ApiError extends Error {
    constructor(message, status) { super(message); this.status = status; }
  }
  async function api(path, options = {}) {
    const resp = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
    let data = null;
    try { data = await resp.json(); } catch (e) { data = null; }
    if (!resp.ok) {
      const msg = (data && data.error && data.error.message) || (data && typeof data.detail === "string" ? data.detail : null) || `Request failed (${resp.status})`;
      throw new ApiError(msg, resp.status);
    }
    return data;
  }
  function showAppError(msg) {
    const el = $("#app-error");
    el.textContent = msg;
    el.hidden = !msg;
  }

  /* ---------- Optional future endpoints (progressive enhancement) ----------
     Capabilities are read once from /openapi.json (always 200), so optional endpoints are
     only called when the backend actually exposes them: no 404 requests, no console errors. */
  const OPTIONAL = { scenarios: "/api/v1/news/scenarios", macro: null };
  let capsPromise = null;
  function capabilities() {
    if (!capsPromise) {
      capsPromise = fetch("/openapi.json").then((r) => (r.ok ? r.json() : null)).then((spec) => {
        const paths = (spec && spec.paths) || {};
        const macroPath = Object.keys(paths).find((p) => /^\/api\/v1\/macro(\/|$)/.test(p) && paths[p].get);
        return {
          scenarios: !!(paths[OPTIONAL.scenarios] && paths[OPTIONAL.scenarios].post),
          macro: macroPath || null,
          freshness: !!(paths["/api/v1/freshness"] && paths["/api/v1/freshness"].get),
          refresh: !!(paths["/api/v1/refresh"] && paths["/api/v1/refresh"].post),
        };
      }).catch(() => ({ scenarios: false, macro: null, freshness: false, refresh: false }));
    }
    return capsPromise;
  }
  // Calls an optional endpoint; returns null when missing/unavailable so callers fall back.
  async function optionalPost(path, body) {
    try {
      return await api(path, { method: "POST", body: JSON.stringify(body) });
    } catch (e) {
      return null;
    }
  }

  /* ---------- Theme (localStorage + prefers-color-scheme fallback) ---------- */
  const root = document.documentElement;
  const THEME_KEY = "invest-lab-theme";
  function setTheme(t, persist) {
    root.setAttribute("data-theme", t);
    const b = $("#theme-toggle");
    b.setAttribute("aria-pressed", t === "dark" ? "true" : "false");
    b.setAttribute("aria-label", t === "dark" ? "Switch to light mode" : "Switch to dark mode");
    $(".ico-sun", b).style.display = t === "dark" ? "block" : "none";
    $(".ico-moon", b).style.display = t === "dark" ? "none" : "block";
    if (persist) { try { localStorage.setItem(THEME_KEY, t); } catch (e) { /* storage unavailable */ } }
    redrawAll();
  }
  $("#theme-toggle").addEventListener("click", () => setTheme(root.getAttribute("data-theme") === "dark" ? "light" : "dark", true));
  if (window.matchMedia) {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = (e) => { let saved = null; try { saved = localStorage.getItem(THEME_KEY); } catch (err) { saved = null; } if (saved !== "light" && saved !== "dark") setTheme(e.matches ? "dark" : "light", false); };
    if (mq.addEventListener) mq.addEventListener("change", onChange);
  }

  /* ---------- Main tabs ---------- */
  const VIEWS = ["learn", "replay", "archive", "walk-forward", "architecture"];
  const state = { view: "learn", archiveLoaded: false, replayLoaded: false };
  function showView(v, focus) {
    state.view = v;
    VIEWS.forEach((x) => {
      const on = x === v;
      $(`#tab-${x}`).setAttribute("aria-selected", on ? "true" : "false");
      $(`#tab-${x}`).tabIndex = on ? 0 : -1;
      $(`#view-${x}`).hidden = !on;
    });
    document.body.classList.toggle("replay-active", v === "replay");
    if (v === "archive" && !state.archiveLoaded) loadArchive();
    if (v === "walk-forward") loadWalkForward(false);
    if (focus) $(`#tab-${v}`).focus();
    redrawAll();
    window.scrollTo({ top: 0 });
  }
  VIEWS.forEach((v, i) => {
    const t = $(`#tab-${v}`);
    t.addEventListener("click", () => showView(v));
    t.addEventListener("keydown", (e) => {
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
        const n = (i + (e.key === "ArrowRight" ? 1 : VIEWS.length - 1)) % VIEWS.length;
        showView(VIEWS[n], true);
        e.preventDefault();
      }
    });
  });
  $$("[data-goto]").forEach((b) => b.addEventListener("click", () => showView(b.dataset.goto)));

  /* ---------- SVG line chart ---------- */
  const cssVar = (n) => getComputedStyle(root).getPropertyValue(n).trim();
  function lineChart(el, series, opts = {}) {
    if (!el) return;
    const W = Math.max(260, Math.round(el.clientWidth || 600));
    const mobile = W < 480;
    const H = opts.height ? (mobile ? Math.min(opts.height, 210) : opts.height) : (mobile ? 220 : 280);
    const L = mobile ? 42 : 54, Rp = mobile ? 12 : 16, T = 14, B = 30;
    const xs = opts.xLabels;
    const n = xs.length;
    const ys = series.flatMap((s) => s.values.filter((v) => v !== null && v !== undefined));
    if (!n || !ys.length) { el.innerHTML = '<div class="empty">No data available for this chart.</div>'; return; }
    if (opts.refLine !== undefined) ys.push(opts.refLine);
    let y0 = Math.min(...ys), y1 = Math.max(...ys);
    const pad = (y1 - y0) * 0.1 || 1; y0 -= pad; y1 += pad;
    if (opts.yMin !== undefined) y0 = Math.min(y0, opts.yMin);
    const xOf = (i) => L + (n > 1 ? i / (n - 1) : 0.5) * (W - L - Rp);
    const yOf = (v) => T + (H - T - B) - ((v - y0) / (y1 - y0)) * (H - T - B);
    const grid = cssVar("--grid"), muted = cssVar("--muted");
    let out = "";
    for (let k = 0; k <= 4; k++) {
      const v = y0 + ((y1 - y0) * k) / 4, y = yOf(v);
      out += `<line x1="${L}" x2="${W - Rp}" y1="${y.toFixed(1)}" y2="${y.toFixed(1)}" stroke="${grid}" stroke-width="1"/>`;
      out += `<text x="${L - 6}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="11" fill="${muted}" style="font-variant-numeric:tabular-nums">${esc((opts.yFmt || ((x) => x.toFixed(0)))(v))}</text>`;
    }
    if (opts.refLine !== undefined) {
      const y = yOf(opts.refLine);
      out += `<line x1="${L}" x2="${W - Rp}" y1="${y.toFixed(1)}" y2="${y.toFixed(1)}" stroke="${muted}" stroke-dasharray="4 4" stroke-width="1"/>`;
    }
    (opts.markers || []).forEach((m) => {
      const x = xOf(m.i);
      out += `<line x1="${x.toFixed(1)}" x2="${x.toFixed(1)}" y1="${T}" y2="${H - B}" stroke="${cssVar("--accent")}" stroke-width="1.2" stroke-dasharray="3 3" opacity=".7"/>`;
    });
    series.forEach((s) => {
      let d = "", pen = false;
      s.values.forEach((v, i) => {
        if (v === null || v === undefined) { pen = false; return; }
        d += `${pen ? "L" : "M"}${xOf(i).toFixed(1)},${yOf(v).toFixed(1)} `; pen = true;
      });
      out += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="${s.width || 2.2}" stroke-linejoin="round" stroke-linecap="round"${s.dash ? ` stroke-dasharray="${s.dash}"` : ""}/>`;
      if (s.endLabel) {
        let li = s.values.length - 1; while (li >= 0 && (s.values[li] === null || s.values[li] === undefined)) li--;
        if (li >= 0) out += `<circle cx="${xOf(li).toFixed(1)}" cy="${yOf(s.values[li]).toFixed(1)}" r="3.5" fill="${s.color}"/>`;
      }
    });
    const ti = opts.xTicks || [0, Math.floor((n - 1) / 2), n - 1];
    Array.from(new Set(ti)).forEach((i, k, arr) => {
      const anchor = k === 0 ? "start" : (k === arr.length - 1 ? "end" : "middle");
      out += `<text x="${xOf(i).toFixed(1)}" y="${H - 9}" text-anchor="${anchor}" font-size="11" fill="${muted}">${esc(xs[i])}</text>`;
    });
    el.innerHTML = `<svg class="chart" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="${esc(opts.label || "Chart")}">${out}</svg>`;
  }

  /* ---------- Start & Learn ---------- */
  const STEPS = [{ short: "What is investing" }, { short: "Why invest" }, { short: "What matters" }, { short: "How it works" }, { short: "Guided practice" }];
  let step = 0;
  const visited = new Set([0]);
  const CONCEPTS = [
    ["Inflation", "Inflation is the rise in prices of goods and services over time. Higher inflation reduces what your money can buy and can influence asset prices. It is measured by the Consumer Price Index (FRED series CPIAUCSL)."],
    ["Interest rates", "Interest rates are the cost of borrowing money and the reward for saving it. Higher rates make cash and bonds relatively more attractive and can weigh on assets that pay no income. The lab stores the US federal funds rate (FRED series DFF)."],
    ["EUR/USD currency risk", "Gold and Bitcoin are priced in US dollars. For someone who spends euros, the EUR/USD exchange rate also affects returns measured in euros: a weaker dollar reduces the euro value even if the dollar price is unchanged."],
    ["Liquidity", "Liquidity is how quickly an asset can be bought or sold without moving its price much. Less liquid markets can have wider price gaps and higher costs."],
    ["Price vs. value", "Price is what the market pays right now. Value is an estimate of what an asset is worth based on its fundamentals. Price and value can differ for long periods."],
    ["Time horizon", "Your time horizon is how long you expect to keep money invested. Money needed soon is usually kept in safer, more liquid places."],
    ["Volatility", "Volatility measures how much prices swing up and down. High volatility means larger and more frequent moves in both directions, which can be stressful to sit through."],
    ["Diversification", "Diversification means spreading money across different assets so that a fall in one has a smaller effect on the whole. It reduces concentration risk but does not remove market risk."],
    ["Costs and fees", "Trading fees, fund fees, and the spread (the gap between buy and sell prices) reduce returns. Small costs compound over time, just like returns."],
    ["Taxes (general overview)", "In many countries, investment gains or income may be taxed, and rules differ by country and personal situation. This is a general overview, not tax advice."],
    ["Emotional biases", "FOMO (fear of missing out) can push people to buy after prices have already risen sharply, and panic selling can push them to sell after sharp falls. Recognising these biases helps with calmer, rule-based decisions."],
  ];
  $("#concepts").innerHTML = CONCEPTS.map((c, i) => `<details class="concept"${i === 0 ? " open" : ""}><summary><span class="n">${i + 1}</span>${esc(c[0])}<span class="chev" aria-hidden="true">&#9662;</span></summary><p>${esc(c[1])}</p></details>`).join("");

  function renderStepper() {
    $("#learning-step-selector").innerHTML = STEPS.map((s, i) => `<button type="button" class="step-btn${visited.has(i) && i !== step ? " done" : ""}" ${i === step ? 'aria-current="step"' : ""} data-step="${i}"><span class="step-num">${visited.has(i) && i !== step ? "\u2713" : i + 1}</span><span class="lbl">${esc(s.short)}</span></button>`).join("");
    $$("#learning-step-selector .step-btn").forEach((b) => b.addEventListener("click", () => goStep(Number(b.dataset.step))));
    $("#learning-prev").disabled = step === 0;
    $("#learning-next").hidden = step === STEPS.length - 1;
    $("#learning-step-counter").textContent = `Step ${step + 1} of ${STEPS.length}`;
    $("#learning-progress-bar").style.width = `${(visited.size / STEPS.length) * 100}%`;
    $("#learning-progress-label").textContent = `${visited.size} of ${STEPS.length} steps visited`;
    $$(".lesson").forEach((l, i) => { l.hidden = i !== step; });
  }
  function goStep(i) { step = Math.max(0, Math.min(STEPS.length - 1, i)); visited.add(step); renderStepper(); redrawAll(); }
  $("#learning-prev").addEventListener("click", () => goStep(step - 1));
  $("#learning-next").addEventListener("click", () => goStep(step + 1));

  let cpiData = null;
  async function loadCpi() {
    try {
      const resp = await fetch("/static/cpi_us_2016_2026.json");
      if (!resp.ok) throw new Error("CPI file unavailable");
      cpiData = await resp.json();
      const obs = cpiData.observations || [];
      const s = obs[0], e = obs[obs.length - 1];
      const basket = 1000 * e.value / s.value;
      const real = 1000 * s.value / e.value;
      $("#cpi-basket").textContent = usd0(basket);
      $("#cpi-basket-d").textContent = `cost in ${fmtMon(e.date)} of what cost $1,000 in ${fmtMon(s.date)} (${pct((e.value / s.value - 1) * 100)})`;
      $("#cpi-real").textContent = usd0(real);
      $("#cpi-real-d").textContent = `what $1,000 in ${fmtMon(e.date)} buys, in ${fmtMon(s.date)} prices`;
      $("#cpi-chart-title").textContent = `Cost of living vs. idle cash, ${fmtMon(s.date)} \u2013 ${fmtMon(e.date)}`;
      const gaps = obs.filter((o) => o.value === null).map((o) => fmtMon(o.date));
      $("#cpi-source").innerHTML = `<span>Source: US Bureau of Labor Statistics, CPI-U all items, seasonally adjusted (FRED series CPIAUCSL), ${esc(fmtMon(s.date))} = ${esc(s.value)} \u2192 ${esc(fmtMon(e.date))} = ${esc(e.value)}.</span>` +
        (gaps.length ? `<span>${esc(gaps.join(", "))} was not published (shown as a gap).</span>` : "") +
        `<span>${linkHtml(cpiData.source_url, "FRED series CPIAUCSL \u2197")}</span>`;
    } catch (err) {
      $("#cpi-chart").innerHTML = '<div class="empty">The official CPI-U data file could not be loaded.</div>';
    }
    drawCpi();
  }
  function drawCpi() {
    if (!cpiData) return;
    const c = cpiData.observations; const base = c[0].value;
    lineChart($("#cpi-chart"), [
      { values: c.map((x) => (x.value === null ? null : 1000 * x.value / base)), color: cssVar("--line-btc"), width: 2.6, endLabel: true },
      { values: c.map(() => 1000), color: cssVar("--muted"), dash: "6 4", width: 1.8 },
      { values: c.map((x) => (x.value === null ? null : 1000 * base / x.value)), color: cssVar("--line-portfolio"), width: 2.6, endLabel: true },
    ], {
      height: 250,
      xLabels: c.map((x, i) => (i === c.length - 1 ? fmtMon(x.date) : "Dec " + x.date.slice(0, 4))),
      xTicks: c.map((x, i) => i).filter((i) => (c[i].date.endsWith("-12") && i < c.length - 2) || i === c.length - 1),
      yFmt: (v) => "$" + Math.round(v).toLocaleString("en-US"), yMin: 600,
      label: "Cost of a 1,000 dollar basket of goods, cash on paper, and real purchasing power of 1,000 dollars, from official US CPI-U",
    });
  }

  /* ---------- Market data (live) ---------- */
  const M = {
    ready: false,
    days: [],                 // replay days (YYYY-MM-DD), from REPLAY_START to the latest stored close
    prices: { BTC: {}, XAU: {} },   // date -> close
    dates: { BTC: [], XAU: [] },    // sorted dates per asset
    movements: { BTC: [], XAU: [] },
    wallet: null,
    trades: [],
  };
  const REPLAY_START = "2026-12-01";
  // Same absolute daily-move thresholds as config/pipeline.yaml.
  const MOVE_THRESHOLDS = { XAU: 1.5, BTC: 5 };

  function buildReplayDays() {
    const latest = ["BTC", "XAU"].map((a) => M.dates[a][M.dates[a].length - 1]).filter(Boolean).sort();
    const end = latest[latest.length - 1];
    const days = [];
    if (end) {
      for (let d = new Date(REPLAY_START + "T00:00:00Z"); d.toISOString().slice(0, 10) <= end; d.setUTCDate(d.getUTCDate() + 1)) days.push(d.toISOString().slice(0, 10));
    }
    return days.length ? days : [REPLAY_START];
  }

  function replayDayLabel(iso) {
    const crossYear = M.days.length > 1 && M.days[0].slice(0, 4) !== M.days[M.days.length - 1].slice(0, 4);
    const [y, m, d] = String(iso).slice(0, 10).split("-");
    return Number(d) + " " + MONTHS[Number(m) - 1] + (crossYear ? " '" + y.slice(2) : "");
  }

  function replayChartTicks(width) {
    const n = M.days.length;
    if (n <= 1) return [0];
    const crossYear = M.days[0].slice(0, 4) !== M.days[n - 1].slice(0, 4);
    const count = width && width < 480 ? (crossYear ? 3 : 4) : 4;
    const ticks = [];
    for (let k = 0; k < count; k++) ticks.push(Math.round(k * (n - 1) / (count - 1)));
    return Array.from(new Set(ticks));
  }

  function indexPrices(asset, rows) {
    const map = {};
    (rows || []).forEach((r) => { map[String(r.observed_at_utc).slice(0, 10)] = Number(r.price); });
    M.prices[asset] = map;
    M.dates[asset] = Object.keys(map).sort();
  }
  async function loadMarket() {
    const [assets, btc, xau, mb, mx] = await Promise.all([
      api("/api/v1/assets"),
      api("/api/v1/assets/BTC/prices"),
      api("/api/v1/assets/XAU/prices"),
      api("/api/v1/assets/BTC/movements"),
      api("/api/v1/assets/XAU/movements"),
    ]);
    M.assets = assets.assets || [];
    indexPrices("BTC", btc.prices);
    indexPrices("XAU", xau.prices);
    M.movements.BTC = (mb.movements || []).slice().sort((a, b) => a.window_end_utc.localeCompare(b.window_end_utc));
    M.movements.XAU = (mx.movements || []).slice().sort((a, b) => a.window_end_utc.localeCompare(b.window_end_utc));
    M.days = buildReplayDays();
    M.ready = true;
  }

  // Latest stored close on or before a date (gold has no weekend closes).
  function closeOnOrBefore(asset, date) {
    const ds = M.dates[asset];
    let lo = 0, hi = ds.length - 1, best = -1;
    while (lo <= hi) { const mid = (lo + hi) >> 1; if (ds[mid] <= date) { best = mid; lo = mid + 1; } else hi = mid - 1; }
    return best < 0 ? null : { date: ds[best], price: M.prices[asset][ds[best]], carried: ds[best] !== date };
  }
  function prevClose(asset, date) {
    const cur = closeOnOrBefore(asset, date);
    if (!cur) return null;
    const ds = M.dates[asset];
    const i = ds.indexOf(cur.date);
    return i > 0 ? { date: ds[i - 1], price: M.prices[asset][ds[i - 1]] } : null;
  }
  const priceOn = (asset, dayIdx) => closeOnOrBefore(asset, M.days[dayIdx]);

  /* ---------- Replay state ---------- */
  const R = { day: 0, maxDay: 0, asset: "BTC", side: "buy", amount: 1000, panel: "summary", panelAsset: "BTC", busy: false };
  const DAY_KEY = "invest-lab-replay-day";

  function tradeDay(t) { return String(t.price_observed_at_utc).slice(0, 10); }
  // Rebuild the practice portfolio as of a replay day from the stored trade log (live API data).
  function portfolioAt(dayIdx) {
    const day = M.days[dayIdx];
    const initial = M.wallet ? Number(M.wallet.initial_balance) : 10000;
    let cash = initial;
    const qty = { BTC: 0, XAU: 0 };
    const trades = [];
    M.trades.slice().sort((a, b) => a.trade_id - b.trade_id).forEach((t) => {
      if (tradeDay(t) > day) return;
      if (t.side === "buy") { cash -= Number(t.notional); qty[t.asset_id] += Number(t.quantity); }
      else { cash += Number(t.notional); qty[t.asset_id] -= Number(t.quantity); }
      trades.push(t);
    });
    ["BTC", "XAU"].forEach((a) => { if (qty[a] < 1e-10) qty[a] = 0; });
    return { cash, qty, trades, initial };
  }
  function valueAt(dayIdx) {
    const p = portfolioAt(dayIdx);
    const hv = ["BTC", "XAU"].reduce((s, a) => { const px = priceOn(a, dayIdx); return s + (px ? p.qty[a] * px.price : 0); }, 0);
    return { ...p, holdings: hv, total: p.cash + hv };
  }
  function idxSeries(asset, upto) {
    const b = priceOn(asset, 0); const out = [];
    for (let i = 0; i < M.days.length; i++) { const px = priceOn(asset, i); out.push(i <= upto && px && b ? 100 * px.price / b.price : null); }
    return out;
  }
  function portfolioSeries(upto) {
    const out = [];
    const initial = M.wallet ? Number(M.wallet.initial_balance) : 10000;
    for (let i = 0; i < M.days.length; i++) out.push(i <= upto ? 100 * valueAt(i).total / initial : null);
    return out;
  }
  /* ---------- End of available replay data ---------- */
  function zonedParts(instant, timeZone) {
    const parts = {};
    new Intl.DateTimeFormat("en-US", {
      timeZone, year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23"
    }).formatToParts(instant).forEach((part) => { if (part.type !== "literal") parts[part.type] = Number(part.value); });
    return parts;
  }
  // 17:00 in New York on a given calendar date, accounting for daylight saving time.
  function goldCloseInstant(y, m, d) {
    const target = Date.UTC(y, m - 1, d, 17, 0, 0);
    let t = target;
    for (let i = 0; i < 2; i++) {
      const p = zonedParts(new Date(t), "America/New_York");
      const shown = Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second);
      t += target - shown;
    }
    return new Date(t);
  }
  function goldSessions(now) {
    const ny = zonedParts(now, "America/New_York");
    let previous = null, next = null, previousDay = null;
    for (let offset = -10; offset <= 10; offset++) {
      const day = new Date(Date.UTC(ny.year, ny.month - 1, ny.day + offset));
      const wd = day.getUTCDay();
      if (wd === 0 || wd === 6) continue;
      const close = goldCloseInstant(day.getUTCFullYear(), day.getUTCMonth() + 1, day.getUTCDate());
      if (close <= now) { previous = close; previousDay = day.toISOString().slice(0, 10); }
      else if (!next) next = close;
    }
    return { previous, previousDay, next };
  }
  function replayClosingText(now = new Date()) {
    const fmt = (instant) => {
      const parts = {};
      new Intl.DateTimeFormat("en-GB", {
        timeZone: "Europe/Amsterdam", hour: "2-digit", minute: "2-digit", hourCycle: "h23"
      }).formatToParts(instant).forEach((part) => { parts[part.type] = part.value; });
      const utcHour = instant.getUTCHours() * 60 + instant.getUTCMinutes();
      const diff = ((Number(parts.hour) * 60 + Number(parts.minute) - utcHour) + 1440) % 1440;
      return parts.hour + ":" + parts.minute + (diff === 120 ? " CEST" : " CET");
    };
    const btc = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() + 1));
    const gold = goldSessions(now).next;
    return "Markets close at " + fmt(gold) + " (gold, weekdays) and " + fmt(btc) + " (Bitcoin); come back after the next close.";
  }
  // Use the same completed-close status as the freshness strip; news and macro dates do not count.
  function replayUpdateStatus() {
    const f = F.data;
    if (!f) return null;
    const closes = f.price_close_status && typeof f.price_close_status === "object" ? f.price_close_status : null;
    const stale = closes ? closes.is_stale === true : f.is_stale === true;
    const newerStored = ["BTC", "XAU"].some((a) => {
      const loaded = M.dates[a][M.dates[a].length - 1] || null;
      const price = f.prices && f.prices[a];
      const stored = price && price.latest_date ? String(price.latest_date).slice(0, 10) : null;
      return !!(stored && (!loaded || stored > loaded));
    });
    return stale || newerStored;
  }
  function setReplayControl(b, enabled, note) {
    b.disabled = !enabled;
    b.setAttribute("aria-disabled", enabled ? "false" : "true");
    b.classList.toggle("btn-primary", enabled);
    b.classList.toggle("btn-secondary", !enabled);
    b.title = note;
  }
  function setReplayNote(selector, text) {
    $$(selector).forEach((el) => { if (el.textContent !== text) el.textContent = text; });
  }
  function renderReplayEnd() {
    if (!M.ready) return;
    const atEnd = R.day >= M.days.length - 1;
    const behind = replayUpdateStatus();
    let nextNote = "Next Day: move to the next stored trading day.";
    let updateNote = "Update: available on the latest stored day when a newer close is ready.";
    let closeNote = "";
    let canUpdate = false;
    if (atEnd) {
      nextNote = "Next Day: you are on the latest stored day, so there is no next day yet.";
      if (behind === true) {
        canUpdate = !!F.canRefresh && !F.busy;
        if (F.busy) updateNote = "Update: fetching new data; wait for the update to finish.";
        else if (!F.canRefresh) updateNote = "Update: data updates are not available in this view.";
        else updateNote = "Update: fetch closes that are already available.";
      } else if (behind === false) {
        updateNote = F.busy ? "Update: fetching new data; wait for the update to finish." : "Update: no completed market close is missing.";
        closeNote = "Up to date. " + replayClosingText();
      } else {
        updateNote = F.checkFailed
          ? "Update: could not check for newer closes; reload the page to try again."
          : "Update: checking whether newer closes are available.";
      }
    }
    $$(".js-next").forEach((b) => setReplayControl(b, !atEnd, nextNote));
    $$(".js-replay-update").forEach((b) => setReplayControl(b, canUpdate, updateNote));
    setReplayNote(".js-next-note", nextNote);
    setReplayNote(".js-update-note", updateNote);
    $$(".js-close-note").forEach((el) => {
      if (el.textContent !== closeNote) el.textContent = closeNote;
      el.hidden = !closeNote;
    });
    requestAnimationFrame(updateBarHeight);
  }

  $$(".js-replay-update").forEach((b) => b.addEventListener("click", () => {
    if (b.disabled || F.busy || !F.canRefresh || R.day < M.days.length - 1) return;
    // Reuse the freshness strip's confirmation; nothing is fetched until the user confirms.
    const strip = $("#freshness-strip");
    const reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    strip.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
    F.returnButton = b;
    F.openingFromReplay = true;
    if ($("#freshness-confirm").hidden) $("#freshness-btn").click();
    else $("#freshness-yes").focus({ preventScroll: true });
  }));

  function drawReplayChart() {
    if (!M.ready || !$("#replay-chart")) return;
    const caption = $("#replay-chart-caption");
    if (caption) caption.textContent = "Base 100 = " + fmtDay(M.days[0]) + " close. Showing " + fmtDay(M.days[0]) + " to " + fmtDay(M.days[M.days.length - 1]) + ". Dashed line = current replay day.";
    const ps = portfolioSeries(R.day), bs = idxSeries("BTC", R.day), xs = idxSeries("XAU", R.day);
    lineChart($("#replay-chart"), [
      { values: ps, color: cssVar("--line-portfolio"), width: 2.8, endLabel: true },
      { values: bs, color: cssVar("--line-btc"), width: 2 },
      { values: xs, color: cssVar("--line-xau"), width: 2 },
    ], { xLabels: M.days.map(replayDayLabel), xTicks: replayChartTicks($("#replay-chart").clientWidth), refLine: 100, markers: [{ i: R.day }], yFmt: (v) => v.toFixed(0), label: "Base-100 chart of the paper portfolio compared with Bitcoin and Gold from " + fmtDay(M.days[0]) + " to " + fmtDay(M.days[M.days.length - 1]) });
    $("#legend-port").textContent = ps[R.day] != null ? ps[R.day].toFixed(1) : "";
    $("#legend-btc").textContent = bs[R.day] != null ? bs[R.day].toFixed(1) : "";
    $("#legend-xau").textContent = xs[R.day] != null ? xs[R.day].toFixed(1) : "";
  }

  function coachNote() {
    const a = R.asset, px = priceOn(a, R.day), pp = px ? prevClose(a, px.date) : null;
    const chg = px && pp ? (px.price / pp.price - 1) * 100 : 0;
    const v = valueAt(R.day);
    const investedPct = v.total ? (v.holdings / v.total) * 100 : 0;
    if (R.day < R.maxDay) return { t: "Reviewing an earlier day", p: `Trades are placed on your latest replay day (${fmtShort(M.days[R.maxDay])}). Use Next Day to return there.` };
    if (R.side === "sell" && v.qty[a] <= 0) return { t: `No ${NAMES[a]} to sell`, p: `You don't hold any ${NAMES[a]} on this day. Switch to Buy, or pick the asset you own.` };
    if (!v.trades.length) return { t: "Start small", p: `All ${usd0(v.initial)} of your practice money is in cash. Try a small amount, such as 10% (${usd0(v.initial * 0.1)}), and watch how prices move.` };
    if (Math.abs(chg) >= MOVE_THRESHOLDS[a]) return { t: `Big move: ${NAMES[a]} ${pct(chg)}`, p: "Large one-day moves feel urgent. Open the Day panel to see the context. One day rarely tells the whole story." };
    if (investedPct > 80) return { t: "Mostly invested", p: `${investedPct.toFixed(0)}% of your practice money is in assets. A cash buffer lets you practise reacting to dips without selling.` };
    if (v.qty.BTC > 0 && v.qty.XAU > 0) return { t: "Two assets", p: "You hold Bitcoin and Gold. Watch on the chart whether they move together or differently: that is diversification." };
    return { t: "Note your reason", p: "Before you confirm, think about why you are making this trade. Reviewing your reasons later is a great way to learn." };
  }
  // Kept for compatibility with existing UI checks; renders the coach note for the current replay state.
  function renderLearningCoach() {
    if (!M.ready) return;
    const c = coachNote();
    $("#coach-title").textContent = c.t;
    $("#coach-text").textContent = c.p;
    $("#m-coach").innerHTML = `<b>Coach</b><span><strong>${esc(c.t)}.</strong> ${esc(c.p)}</span>`;
  }

  function renderReplay() {
    if (!M.ready) return;
    const day = M.days[R.day];
    $$(".js-day").forEach((e) => { e.textContent = fmtDay(day); });
    $$(".js-daynum").forEach((e) => { e.textContent = `Day ${R.day + 1} of ${M.days.length}`; });
    $$(".js-progress").forEach((e) => { e.style.width = `${((R.day + 1) / M.days.length) * 100}%`; });
    const v = valueAt(R.day);
    const ret = (v.total / v.initial - 1) * 100;
    $("#m-total").textContent = usd(v.total);
    $("#m-return").textContent = pct(ret, 2);
    $("#m-return").className = ret > 0 ? "pos" : ret < 0 ? "neg" : "";
    $("#m-cash").textContent = usd(v.cash);
    $("#m-hold").textContent = usd(v.holdings);
    ["BTC", "XAU"].forEach((a) => {
      const px = priceOn(a, R.day), pp = px ? prevClose(a, px.date) : null;
      const el = $(`#px-${a.toLowerCase()}`);
      const qty = v.qty[a];
      const unit = a === "XAU" ? "oz" : "BTC";
      $("#hold-" + a.toLowerCase()).textContent = qty > 0
        ? "You hold " + qty.toFixed(6) + " " + unit + " = " + (px ? usd(qty * px.price) : "\u2013")
        : "You hold 0 " + unit;
      if (!px) { el.textContent = "\u2013"; return; }
      const chg = pp ? (px.price / pp.price - 1) * 100 : 0;
      el.innerHTML = `${usd(px.price, a === "BTC" ? 0 : 2)} <span class="${chg > 0 ? "pos" : chg < 0 ? "neg" : "muted"}">${pp ? pct(chg) : ""}</span>${px.carried ? ' <span class="caption">(last close ' + esc(fmtShort(px.date)) + ")</span>" : ""}`;
    });
    $$("[data-asset]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.asset === R.asset ? "true" : "false"));
    $$("[data-side]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.side === R.side ? "true" : "false"));
    $$("[data-amount]").forEach((b) => b.setAttribute("aria-pressed", Number(b.dataset.amount) === R.amount ? "true" : "false"));
    $$(".js-amount").forEach((i) => { if (document.activeElement !== i && Number(i.value) !== R.amount) i.value = R.amount; });
    const locked = R.day < R.maxDay;
    $$(".js-confirm").forEach((b) => {
      b.textContent = `Confirm ${R.side === "buy" ? "Buy" : "Sell"}${b.classList.contains("short") ? "" : " " + usd0(R.amount) + " " + R.asset}`;
      b.disabled = locked || R.busy;
    });
    $$(".js-next").forEach((b) => { b.innerHTML = "Next Day \u2192"; });
    renderReplayEnd();
    $$(".js-prev").forEach((b) => { b.disabled = R.day <= 0; });
    renderLearningCoach();
    renderHoldings(v);
    renderTrades(v);
    drawReplayChart();
    renderDayPanel();
    renderReplayAdvice();
    requestAnimationFrame(updateBarHeight);
  }
  function updateBarHeight() {
    const bar = $("#mobile-bar");
    const h = bar && getComputedStyle(bar).display !== "none" ? bar.offsetHeight : 0;
    document.documentElement.style.setProperty("--bar-h", h + "px");
  }

  function renderHoldings(v) {
    const rows = ["BTC", "XAU"].filter((a) => v.qty[a] > 0).map((a) => {
      const px = priceOn(a, R.day).price;
      return `<tr><td><strong>${NAMES[a]} (${a})</strong></td><td class="n">${v.qty[a].toFixed(6)}</td><td class="n">${usd(px)}</td><td class="n">${usd(v.qty[a] * px)}</td></tr>`;
    });
    const total = v.total || 1;
    const parts = [["Cash", v.cash, cssVar("--muted")], ["BTC", v.qty.BTC * priceOn("BTC", R.day).price, cssVar("--line-btc")], ["Gold", v.qty.XAU * priceOn("XAU", R.day).price, cssVar("--line-xau")]];
    $("#alloc-bar").innerHTML = parts.map((p) => `<i style="width:${((p[1] / total) * 100).toFixed(2)}%;background:${p[2]}"></i>`).join("");
    $("#alloc-legend").innerHTML = parts.map((p) => `<span><i style="background:${p[2]}"></i>${p[0]} ${((p[1] / total) * 100).toFixed(1)}%</span>`).join("");
    $("#holdings-wrap").innerHTML = rows.length ? `<div class="table-wrap"><table><thead><tr><th>Asset</th><th class="n">Quantity</th><th class="n">Price that day</th><th class="n">Value</th></tr></thead><tbody>${rows.join("")}</tbody></table></div>` : '<div class="empty">No assets on this day. Your practice money is all in cash.</div>';
  }
  function renderTrades(v) {
    $("#trades-count").textContent = v.trades.length ? `${v.trades.length} trade${v.trades.length > 1 ? "s" : ""}` : "No trades yet";
    $("#trades-wrap").innerHTML = v.trades.length ? `<div class="table-wrap"><table><thead><tr><th>#</th><th>Day</th><th>Side</th><th>Asset</th><th class="n">Amount</th><th class="n">Price</th><th class="n">Quantity</th></tr></thead><tbody>${v.trades.map((t, i) => `<tr><td>${i + 1}</td><td>${esc(fmtShort(tradeDay(t)))}</td><td><span class="badge ${t.side === "buy" ? "pos" : "neg"}">${t.side === "buy" ? "Buy" : "Sell"}</span></td><td>${esc(t.asset_id)}</td><td class="n">${usd(t.notional)}</td><td class="n">${usd(t.price)}</td><td class="n">${Number(t.quantity).toFixed(6)}</td></tr>`).join("")}</tbody></table></div>` : '<div class="empty">Your trades will appear here after you confirm one.</div>';
  }

  function setStatus(msg, kind) {
    $$(".js-status").forEach((e) => { e.textContent = msg; e.className = "trade-status js-status" + (kind ? " " + kind : ""); });
    requestAnimationFrame(updateBarHeight);
  }
  async function refreshWallet() {
    const [w, t] = await Promise.all([api("/api/v1/wallet"), api("/api/v1/wallet/trades?limit=500")]);
    M.wallet = w;
    M.trades = t.trades || [];
  }
  async function confirmTrade() {
    if (R.busy || !M.ready) return;
    if (R.day < R.maxDay) { setStatus("Trades are placed on your latest replay day. Press Next Day to return there.", "err"); return; }
    const a = R.asset, amt = Number(R.amount), day = M.days[R.day];
    if (!(amt > 0)) { setStatus("Enter an amount above $0.", "err"); return; }
    const px = priceOn(a, R.day);
    // Client-side checks avoid a rejected request (and the browser's failed-request console message).
    const v = valueAt(R.day);
    if (R.side === "buy" && amt > v.cash + 0.005) { setStatus(`Not enough practice cash: this trade needs ${usd(amt)}, and you have ${usd(v.cash)}.`, "err"); return; }
    if (R.side === "sell") {
      const heldValue = px ? v.qty[a] * px.price : 0;
      if (heldValue <= 0) { setStatus(`You don't hold any ${NAMES[a]} on this day, so there is nothing to sell.`, "err"); return; }
      if (amt > heldValue + 0.005) { setStatus(`You only hold ${usd(heldValue)} of ${NAMES[a]} on this day. Enter a smaller amount.`, "err"); return; }
    }
    R.busy = true; renderReplay();
    setStatus("Placing practice trade\u2026", "");
    try {
      // Existing API schema: price_date (YYYY-MM-DD) selects the stored close on or before that day.
      const res = await api("/api/v1/wallet/trades", { method: "POST", body: JSON.stringify({ asset_id: a, side: R.side, notional_usd: amt, price_date: day }) });
      await refreshWallet();
      const t = res.trade || {};
      setStatus(`\u2713 ${R.side === "buy" ? "Bought" : "Sold"} ${usd0(t.notional ?? amt)} of ${NAMES[a]} at ${usd(t.price ?? (px && px.price))} (${fmtShort(day)}). Practice money only.`, "ok");
    } catch (err) {
      setStatus(String(err.message).replace(/simulated\s+/gi, "practice "), "err");
    } finally {
      R.busy = false; renderReplay();
    }
  }
  function saveDay() { try { localStorage.setItem(DAY_KEY, JSON.stringify({ day: R.day, maxDay: R.maxDay })); } catch (e) { /* ignore */ } }
  function nextDay() {
    if (R.day >= M.days.length - 1) return;
    R.day++; R.maxDay = Math.max(R.maxDay, R.day); saveDay();
    setStatus("", ""); R.panelAsset = R.asset; selectedNode = null;
    renderReplay();
    showPanelLoading();
  }
  function prevDay() { if (R.day > 0) { R.day--; saveDay(); setStatus("", ""); selectedNode = null; renderReplay(); } }
  $$("[data-asset]").forEach((b) => b.addEventListener("click", () => { R.asset = b.dataset.asset; R.panelAsset = R.asset; selectedNode = null; setStatus("", ""); renderReplay(); }));
  $$("[data-side]").forEach((b) => b.addEventListener("click", () => { R.side = b.dataset.side; setStatus("", ""); renderReplay(); }));
  $$("[data-amount]").forEach((b) => b.addEventListener("click", () => { R.amount = Number(b.dataset.amount); renderReplay(); }));
  $$(".js-amount").forEach((i) => i.addEventListener("input", () => {
    const v = Number(i.value);
    if (v >= 0) {
      R.amount = v;
      $$(".js-amount").forEach((o) => { if (o !== i) o.value = i.value; });
      $$("[data-amount]").forEach((b) => b.setAttribute("aria-pressed", Number(b.dataset.amount) === v ? "true" : "false"));
      $$(".js-confirm").forEach((b) => { b.textContent = `Confirm ${R.side === "buy" ? "Buy" : "Sell"}${b.classList.contains("short") ? "" : " " + usd0(R.amount) + " " + R.asset}`; });
    }
  }));
  $$(".js-confirm").forEach((b) => b.addEventListener("click", confirmTrade));
  $$(".js-next").forEach((b) => b.addEventListener("click", nextDay));
  $$(".js-prev").forEach((b) => b.addEventListener("click", prevDay));

  // Restart with inline confirmation.
  $("#reset-replay").addEventListener("click", () => {
    const box = $("#reset-confirm");
    box.hidden = !box.hidden;
    if (!box.hidden) { $("#reset-balance").value = M.wallet ? M.wallet.initial_balance : 10000; $("#reset-yes").focus(); }
  });
  $("#reset-no").addEventListener("click", () => { $("#reset-confirm").hidden = true; $("#reset-replay").focus(); });
  $("#reset-yes").addEventListener("click", async () => {
    const bal = Number($("#reset-balance").value);
    if (!(bal > 0)) { setStatus("Enter a starting balance above $0.", "err"); return; }
    try {
      await api("/api/v1/wallet/reset", { method: "POST", body: JSON.stringify({ initial_balance: bal }) });
      await refreshWallet();
      R.day = 0; R.maxDay = 0; R.panel = "summary"; saveDay();
      $("#reset-confirm").hidden = true;
      setStatus(`Replay restarted on 1 December with ${usd0(bal)} of practice money.`, "ok");
      renderReplay();
    } catch (err) {
      setStatus(err.message, "err");
    }
  });


  /* ---------- Phase 5C: 7-day narrative buildup (days -7 to -2) ----------
     narrative_buildup comes from POST /api/v1/explain (also on GET /api/v1/movements/{id}).
     Framing is strictly temporal: coverage before the move, never a cause. */
  const WINDOW_LABEL = { "24h_immediate": "24h immediate", "7d_buildup": "7d buildup" };
  function ratioText(v) {
    const n = Number(v);
    return Number.isFinite(n) ? n.toFixed(1) + "\u00d7 30d avg" : "";
  }
  function buildupArticleHtml(a) {
    const title = cleanTitle(a.title);
    const url = a.safe_url || a.url;
    const cat = typeof a.buildup_category === "string" ? a.buildup_category.replace(/_/g, " ") : "";
    return '<li class="buildup-article"><div>' + linkHtml(url, title) + relevanceInline(a) + '</div>' +
      '<div class="m">' + esc(a.publisher || "Trusted source") + " \u00b7 published " + esc(fmtUtc(a.published_at_utc)) +
      (cat ? " \u00b7 " + esc(cat.charAt(0).toUpperCase() + cat.slice(1)) : "") + "</div>" + whyNote(a) + "</li>";
  }
  function buildupBlock(nb) {
    if (!nb || typeof nb !== "object" || typeof nb.detected !== "boolean") return "";
    if (!nb.detected) {
      return '<p class="buildup-none">7-day narrative buildup: no news category was above its 30-day baseline in the days before this move (days \u22127 to \u22122).</p>';
    }
    const cats = Array.isArray(nb.elevated_categories) ? nb.elevated_categories : [];
    const badges = cats.map((c) => {
      const label = typeof c.label === "string" && c.label ? c.label : String(c.category || "").replace(/_/g, " ");
      const days = Number(c.days_elevated);
      const ratio = ratioText(c.buildup_ratio);
      return '<li class="buildup-badge"><span class="bb-label">' + esc(label) + "</span>" +
        (ratio ? ' <span class="bb-meta num">' + esc(ratio) + "</span>" : "") +
        (Number.isFinite(days) ? ' <span class="bb-meta num">' + days + (days === 1 ? " day elevated" : " days elevated") + "</span>" : "") + "</li>";
    }).join("");
    const bw = nb.buildup_window && nb.buildup_window.start_date && nb.buildup_window.end_date
      ? " (" + fmtShort(nb.buildup_window.start_date) + " \u2013 " + fmtShort(nb.buildup_window.end_date) + ")" : "";
    const arts = Array.isArray(nb.articles) ? nb.articles : [];
    const summary = typeof nb.summary === "string" ? nb.summary.trim() : "";
    const notice = typeof nb.notice === "string" ? nb.notice.trim() : "";
    let h = '<section class="buildup" aria-label="7-day narrative buildup">';
    h += '<h5 class="buildup-title">7-day narrative buildup <span class="buildup-days num">(days \u22127 to \u22122)' + esc(bw) + "</span></h5>";
    if (badges) h += '<ul class="buildup-badges" aria-label="Categories above their 30-day baseline">' + badges + "</ul>";
    if (summary) h += '<p class="buildup-summary">' + esc(summary) + "</p>";
    if (arts.length) {
      h += '<details class="buildup-articles"><summary>Show ' + arts.length + " linked buildup article" + (arts.length === 1 ? "" : "s") +
        '<span class="chev" aria-hidden="true">&#9662;</span></summary><ul class="buildup-list">' + arts.map(buildupArticleHtml).join("") + "</ul></details>";
    } else {
      h += '<p class="caption">No buildup articles are linked to this move.</p>';
    }
    if (notice) h += '<p class="caption buildup-notice">' + esc(notice) + "</p>";
    return h + "</section>";
  }
  function windowBadge(win) {
    const label = WINDOW_LABEL[win];
    if (!label) return "";
    return '<span class="win-badge ' + (win === "7d_buildup" ? "win-buildup" : "win-immediate") + '">' + label + "</span>";
  }

  /* ---------- Integrated Day Panel ---------- */
  const DAYS = () => M.days;
  const mDate = (m) => String(m.window_end_utc).slice(0, 10);
  function movementsOn(dayIdx, asset) {
    const list = asset ? M.movements[asset] : M.movements.BTC.concat(M.movements.XAU);
    return list.filter((m) => mDate(m) === M.days[dayIdx]);
  }
  function latestMovementUpTo(dayIdx, asset) {
    const list = M.movements[asset].filter((m) => mDate(m) <= M.days[dayIdx] && mDate(m) >= M.days[0]);
    return list.length ? list[list.length - 1] : null;
  }
  let selectedNode = null;
  const explainCache = new Map();
  async function explainMovement(id) {
    if (explainCache.has(id)) return explainCache.get(id);
    const p = api("/api/v1/explain", { method: "POST", body: JSON.stringify({ movement_id: id, max_events: 6 }) })
      .then((d) => ({
        news: (d.events || []).map((e) => ({ title: cleanTitle(e.title), publisher: e.publisher || "", url: e.url, published: e.published_at_utc || "", categories: e.category_labels || [], relevance_tier: e.relevance_tier, relevance_label: e.relevance_label, why_it_matters: e.why_it_matters, impact_note: e.impact_note })),
        macros: (d.macro_context || []).map((x) => ({ series: x.series_id, name: x.name, value: x.value, unit: x.unit, obs: x.observation_date, released: x.released_at_utc || "", url: (x.citation && x.citation.url) || null })),
        raw: d,
        buildup: d && d.narrative_buildup && typeof d.narrative_buildup === "object" ? d.narrative_buildup : null,
      }))
      .catch(() => ({ news: [], macros: [], raw: null, buildup: null, failed: true }));
    explainCache.set(id, p);
    return p;
  }
  const fmtUtc = (s) => String(s || "").replace("T", " ").replace("Z", " UTC");
  const macroVal = (x) => `${Number(x.value).toLocaleString("en-US", { maximumFractionDigits: 2 })}${x.unit === "percent" ? "%" : ""}`;

  $$("[data-panel]").forEach((b) => b.addEventListener("click", () => { R.panel = b.dataset.panel; renderDayPanel(); }));
  $$("[data-panelasset]").forEach((b) => b.addEventListener("click", () => { R.panelAsset = b.dataset.panelasset; selectedNode = null; scenarioKey = null; renderDayPanel(); }));

  function showPanelLoading() {
    const body = $("#panel-summary");
    $$(".panel-body").forEach((p) => { p.hidden = true; });
    body.hidden = false;
    body.innerHTML = `<p class="caption" role="status">Loading today's context\u2026</p><div class="skeleton" style="width:70%"></div><div class="skeleton"></div><div class="skeleton" style="width:85%"></div>`;
    setTimeout(() => renderDayPanel(), 450);
  }

  function dayChange(asset, dayIdx) {
    const px = priceOn(asset, dayIdx), pp = px ? prevClose(asset, px.date) : null;
    return px && pp ? (px.price / pp.price - 1) * 100 : 0;
  }

  let panelToken = 0;
  async function renderDayPanel() {
    if (!M.ready) return;
    const token = ++panelToken;
    if (R.panel !== "summary" && R.panel !== "graph") R.panel = "summary";
    $$("[data-panel]").forEach((b) => b.setAttribute("aria-selected", b.dataset.panel === R.panel ? "true" : "false"));
    $$("[data-panelasset]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.panelasset === R.panelAsset ? "true" : "false"));
    $$(".panel-body").forEach((p) => { p.hidden = p.id !== "panel-" + R.panel; });
    $("#panel-date").textContent = fmtDay(M.days[R.day]);
    renderScenarioSlot();
    const ids = new Set();
    movementsOn(R.day).forEach((m) => ids.add(m.movement_id));
    const kgm = kgForDay();
    if (kgm) ids.add(kgm.movement_id);
    await Promise.all(Array.from(ids).map(explainMovement));
    if (token !== panelToken) return;
    await renderSummary(token);
    if (token !== panelToken) return;
    await renderKG(token);
  }

  function evidenceBlock(m, ex) {
    let html = `<div class="evidence"><h4>${esc(NAMES[m.asset_id])} (${esc(m.asset_id)}) <span class="${m.return_pct > 0 ? "pos" : "neg"}">${pct(m.return_pct, 2)}</span></h4><div class="m">Close moved from ${usd(m.start_price)} to ${usd(m.end_price)}.</div>`;
    if (ex.news.length) ex.news.forEach((n) => {
      html += `<div style="margin-top:8px"><span class="badge accent">News</span> ${linkHtml(n.url, n.title)}${relevanceInline(n)}<div class="m">${esc(n.publisher)} \u00b7 published ${esc(fmtUtc(n.published))}</div>${whyNote(n)}</div>`;
    });
    else html += `<div class="m" style="margin-top:6px">${ex.failed ? "Linked context could not be loaded." : "No trusted-source news was recorded in the 24 hours before this close."}</div>`;
    html += buildupBlock(ex.buildup);
    if (ex.macros.length) {
      const seen = new Map();
      ex.macros.forEach((x) => { if (!seen.has(x.series) || seen.get(x.series).obs < x.obs) seen.set(x.series, x); });
      html += `<div class="m" style="margin-top:6px"><span class="badge">Macro</span> ${Array.from(seen.values()).map((x) => `${esc(x.series)} ${esc(macroVal(x))} (${esc(x.obs)})`).join(" \u00b7 ")}</div>`;
    }
    return html + `</div>`;
  }

  async function renderSummary(token) {
    const a = R.panelAsset, dayIdx = R.day, px = priceOn(a, dayIdx), chg = dayChange(a, dayIdx);
    const todays = movementsOn(dayIdx);
    let html = `<div class="metrics" style="grid-template-columns:repeat(2,minmax(0,1fr))"><div class="metric"><div class="k">${NAMES[a]} close</div><div class="v">${px ? usd(px.price) : "\u2013"}</div><div class="s ${chg > 0 ? "pos" : chg < 0 ? "neg" : ""}">${pct(chg, 2)} vs previous close</div></div><div class="metric"><div class="k">Notable moves today</div><div class="v">${todays.length}</div><div class="s">Gold \u2265 ${MOVE_THRESHOLDS.XAU}% \u00b7 Bitcoin \u2265 ${MOVE_THRESHOLDS.BTC}%</div></div></div>`;
    if (px && px.carried) html += `<p class="caption" style="margin-top:8px">${a === "XAU" ? "Gold" : "Bitcoin"} has no close recorded on ${fmtDay(M.days[dayIdx])}; showing the last close from ${fmtDay(px.date)}.</p>`;
    if (dayIdx === 0) html += `<div class="empty" style="margin-top:12px">Welcome to Day 1. Place a practice trade or press <strong>Next Day</strong>. Each new day opens this panel with that day's summary, a mini knowledge graph, and answers to your questions.</div>`;
    else if (!todays.length) html += `<div class="empty" style="margin-top:12px">No notable move on ${fmtDay(M.days[dayIdx])}. Prices moved less than the thresholds, so there is no linked news context for today.</div>`;
    for (const m of todays) {
      const ex = await explainMovement(m.movement_id);
      html += evidenceBlock(m, ex);
    }
    html += `<p class="caption" style="margin-top:10px">News and macro releases are linked by timing (published within 24 h before the close). Timing shows context, not proof of cause. Sources: CoinGecko (BTC), Yahoo Finance GC=F (Gold), GDELT trusted sources, FRED/ALFRED.</p>`;
    if (token === panelToken) $("#panel-summary").innerHTML = html;
  }

  function kgForDay() {
    const a = R.panelAsset;
    return movementsOn(R.day, a)[0] || latestMovementUpTo(R.day, a);
  }
  async function renderKG(token) {
    const m = kgForDay(); const box = $("#kg-box");
    if (!box) return;
    if (!m) { if ($("#kg-legend")) { $("#kg-legend").hidden = true; } box.innerHTML = `<div class="empty">No notable ${NAMES[R.panelAsset]} move yet in this replay. ${R.day >= M.days.length - 1 ? "New days will open after the next market close." : "Press Next Day to continue."}</div>`; $("#kg-detail").innerHTML = ""; $("#kg-caption").textContent = ""; return; }
    const ex = await explainMovement(m.movement_id);
    if (token !== undefined && token !== panelToken) return;
    if (R.panel === "graph" || true) drawKG(m, ex);
  }
  function drawKG(m, ex) {
    const box = $("#kg-box");
    const W = Math.max(280, Math.round(box.clientWidth || 360)), mob = W < 420;
    const items = [];
    ex.news.slice(0, 3).forEach((n, i) => items.push({ kind: "news", i, data: n, win: "24h_immediate" }));
    const nb = ex.buildup;
    const buildupArts = nb && nb.detected === true && Array.isArray(nb.articles) ? nb.articles : [];
    buildupArts.slice(0, 3).forEach((a, i) => items.push({ kind: "news", i, win: "7d_buildup", data: {
      title: cleanTitle(a.title), publisher: a.publisher || "", url: a.safe_url || a.url, published: a.published_at_utc || "",
      relevance_tier: a.relevance_tier, relevance_label: a.relevance_label, why_it_matters: a.why_it_matters, impact_note: a.impact_note,
      buildup_category: a.buildup_category, buildup_ratio: a.buildup_ratio,
    } }));
    const seen = new Map();
    ex.macros.forEach((x) => { if (!seen.has(x.series) || seen.get(x.series).obs < x.obs) seen.set(x.series, x); });
    Array.from(seen.values()).slice(0, 3).forEach((x, i) => items.push({ kind: "macro", i, data: x }));
    const rows = Math.ceil(items.length / 2);
    const rowH = 54, top = 124, H = top + Math.max(rows, 1) * rowH + 4;
    const cx = W / 2;
    const nw = Math.min(mob ? 170 : 190, W / 2 - 10);
    let svg = "";
    const text = cssVar("--text"), sec = cssVar("--text-secondary"), border = cssVar("--border-strong");
    const nodes = [];
    nodes.push({ id: "asset", x: cx - 70, y: 2, w: 140, h: 44, label: `${NAMES[m.asset_id]} (${m.asset_id})`, fill: cssVar("--warn-soft"), stroke: cssVar("--warn") });
    nodes.push({ id: "move", x: cx - 88, y: 64, w: 176, h: 46, label: `${fmtDay(mDate(m)).replace(" 2026", "")}  ${pct(m.return_pct, 2)}`, sub: "Notable move", fill: m.return_pct > 0 ? cssVar("--pos-soft") : cssVar("--neg-soft"), stroke: m.return_pct > 0 ? cssVar("--pos") : cssVar("--neg") });
    items.forEach((n, i) => {
      const row = Math.floor(i / 2), isLeft = i % 2 === 0;
      const y = top + row * rowH;
      const x = isLeft ? 2 : W - nw - 2;
      let label, sub, fill, stroke;
      const maxChars = Math.floor((nw - 12) / 6.6); // keep the truncated title inside the node with ~6 px padding
      if (n.kind === "news" && n.win === "7d_buildup") { label = n.data.title.length > maxChars ? n.data.title.slice(0, maxChars - 1) + "\u2026" : n.data.title; sub = `7d buildup \u00b7 ${n.data.publisher || ""}`; fill = cssVar("--warn-soft"); stroke = cssVar("--warn"); }
      else if (n.kind === "news") { label = n.data.title.length > maxChars ? n.data.title.slice(0, maxChars - 1) + "\u2026" : n.data.title; sub = `24h immediate \u00b7 ${n.data.publisher || ""}`; fill = cssVar("--accent-soft"); stroke = cssVar("--accent"); }
      else { label = `${n.data.series}: ${macroVal(n.data)}`; sub = `Macro \u00b7 data for ${n.data.obs}`; fill = cssVar("--surface-sunken"); stroke = border; }
      const maxSub = Math.floor(nw / 5.2);
      if (sub && sub.length > maxSub) sub = sub.slice(0, maxSub - 1) + "\u2026";
      nodes.push({ id: n.win === "7d_buildup" ? "buildup-" + n.i : `${n.kind}-${n.i}`, x, y, w: nw, h: 44, label, sub, fill, stroke, kind: n.kind, data: n.data, win: n.win || null });
    });
    svg += `<line x1="${cx}" y1="46" x2="${cx}" y2="64" stroke="${border}" stroke-width="1.5"/>`;
    const buildupStroke = cssVar("--warn");
    nodes.slice(2).forEach((nd) => {
      const sx = nd.x + nd.w / 2;
      const isBuildup = nd.win === "7d_buildup";
      svg += `<path class="kg-edge ${isBuildup ? "edge-buildup" : "edge-immediate"}" d="M${sx},${nd.y} C${sx},${nd.y - 14} ${cx},${124} ${cx},110" fill="none" stroke="${isBuildup ? buildupStroke : border}" stroke-width="${isBuildup ? 1.6 : 1.3}"${isBuildup ? ' stroke-dasharray="5 4"' : ""}/>`;
    });
    nodes.forEach((nd) => {
      svg += `<g class="node${selectedNode === nd.id ? " sel" : ""}" tabindex="0" role="button" aria-label="${esc(nd.sub ? nd.sub + ": " : "")}${esc(nd.label)}. Show explanation" data-node="${nd.id}"><rect x="${nd.x}" y="${nd.y}" width="${nd.w}" height="${nd.h}" rx="10" fill="${nd.fill}" stroke="${nd.stroke}" stroke-width="1.5"/>` +
        (nd.sub ? `<text x="${nd.x + nd.w / 2}" y="${nd.y + 17}" text-anchor="middle" font-size="10" fill="${sec}">${esc(nd.sub)}</text><text x="${nd.x + nd.w / 2}" y="${nd.y + 32}" text-anchor="middle" font-size="11.5" font-weight="650" fill="${text}">${esc(nd.label)}</text>`
                : `<text x="${nd.x + nd.w / 2}" y="${nd.y + nd.h / 2 + 4}" text-anchor="middle" font-size="12.5" font-weight="700" fill="${text}">${esc(nd.label)}</text>`) + `</g>`;
    });
    if (!items.length) svg += `<text x="${cx}" y="${top + 20}" text-anchor="middle" font-size="12" fill="${sec}">No linked news or macro releases in the 24 h window.</text>`;
    const hasImmediate = nodes.some((nd) => nd.win === "24h_immediate");
    const hasBuildup = nodes.some((nd) => nd.win === "7d_buildup");
    const legend = $("#kg-legend");
    if (legend) {
      legend.hidden = !(hasImmediate || hasBuildup);
      legend.innerHTML = (hasImmediate ? '<span><i class="kg-key key-immediate" aria-hidden="true"></i>24h immediate news (day before the close)</span>' : "") +
        (hasBuildup ? '<span><i class="kg-key key-buildup" aria-hidden="true"></i>7d buildup news (days \u22127 to \u22122)</span>' : "") +
        (buildupArts.length > 3 ? '<span class="muted num">Showing 3 of ' + buildupArts.length + " buildup articles; all are listed in Summary.</span>" : "");
    }
    box.innerHTML = `<svg class="kg" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="group" aria-label="Mini knowledge graph for ${esc(NAMES[m.asset_id])} on ${esc(fmtDay(mDate(m)))}">${svg}</svg>`;
    const isToday = mDate(m) === M.days[R.day];
    $("#kg-caption").textContent = `${isToday ? "Today's" : "Most recent"} notable ${NAMES[m.asset_id]} move: ${fmtDay(mDate(m))} (${pct(m.return_pct, 2)}). Tap a node for a plain-English explanation. Lines show timing, not cause.`;
    const pick = (id) => { selectedNode = id; $$("#kg-box .node").forEach((g) => g.classList.toggle("sel", g.dataset.node === id)); showNodeDetail(nodes.find((n) => n.id === id), m); };
    $$("#kg-box .node").forEach((g) => { g.addEventListener("click", () => pick(g.dataset.node)); g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(g.dataset.node); } }); });
    if (selectedNode && nodes.some((n) => n.id === selectedNode)) showNodeDetail(nodes.find((n) => n.id === selectedNode), m);
    else { selectedNode = null; $("#kg-detail").innerHTML = `<span class="muted">Select a node above to read what it means.</span>`; }
  }
  function showNodeDetail(nd, m) {
    if (!nd) return;
    let h = "", p = "", u = null;
    if (nd.id === "asset") { h = `${NAMES[m.asset_id]} (${m.asset_id})`; p = `${NAMES[m.asset_id]} is one of the two assets in this lab. Its daily closing price in US dollars is stored for the last 12 months.`; }
    else if (nd.id === "move") { h = `Notable move \u00b7 ${fmtDay(mDate(m))}`; p = `${NAMES[m.asset_id]} changed ${pct(m.return_pct, 2)} on ${fmtDay(mDate(m))}, from ${usd(m.start_price)} to ${usd(m.end_price)}. The lab flags Gold moves of ${MOVE_THRESHOLDS.XAU}% or more and Bitcoin moves of ${MOVE_THRESHOLDS.BTC}% or more.`; }
    else if (nd.kind === "news") { u = safeHttpUrl(nd.data.url); h = "News article"; p = `\u201c${nd.data.title}\u201d was published by ${nd.data.publisher || "a trusted source"} at ${fmtUtc(nd.data.published)}, before this close. It shows what people could read that day; it does not prove why the price moved. `; }
    else { u = safeHttpUrl(nd.data.url); h = `Macro release \u00b7 ${nd.data.series}`; p = `${nd.data.name}: ${nd.data.value} ${nd.data.unit} (data for ${nd.data.obs}), released ${fmtDay(String(nd.data.released).slice(0, 10))}. Macro figures describe the wider economy, such as interest rates, inflation, or the US dollar. `; }
    const rel = nd.kind === "news" ? relevanceBlock(nd.data) : "";
    const winBadge = nd.kind === "news" ? windowBadge(nd.win || "24h_immediate") : "";
    if (nd.kind === "news" && nd.win === "7d_buildup") {
      p = "\u201c" + nd.data.title + "\u201d was published by " + (nd.data.publisher || "a trusted source") + " at " + fmtUtc(nd.data.published) + ", in the 7-day buildup window (days \u22127 to \u22122) before this close. It belongs to a news category that ran above its 30-day baseline in those days. This shows timing only; it does not prove why the price moved. ";
    }
  $("#kg-detail").innerHTML = `<h4>${esc(h)}${winBadge ? " " + winBadge : ""}</h4><div>${esc(p)}${u ? `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">Open source \u2197</a>` : ""}</div>${rel}`;
  }

  /* ---------- Shared safe formatting for generated text ---------- */
  // Minimal safe formatting for optional LLM text: escape everything, then allow **bold** and line breaks.
  function formatLlmText(t) {
    return esc(t).replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>").replace(/\n{2,}/g, "</p><p>").replace(/\n/g, "<br>");
  }

  /* ---------- Optional news-scenario slot (POST /api/v1/news/scenarios) ---------- */
  let scenarioKey = null;
  const scenarioSlot = $("#scenario-slot");
  function renderScenarioSlot() {
    const key = `${R.panelAsset}|${M.days[R.day]}`;
    if (scenarioKey === key) return;
    scenarioKey = key;
    $("#scenario-badge").textContent = "Optional";
    $("#scenario-body").innerHTML = `<p class="caption">News scenario analysis will appear here once enabled. Open this card to check.</p>`;
    if (scenarioSlot.open) loadScenarios();
  }
  async function scenarioFallback(a, dayIdx) {
    const m = movementsOn(dayIdx, a)[0] || latestMovementUpTo(dayIdx, a);
    let html = `<p class="small"><strong>News scenario analysis will appear here once enabled.</strong></p>`;
    if (m) {
      const ex = await explainMovement(m.movement_id);
      html += `<p class="caption" style="margin-top:6px">Linked evidence for the ${mDate(m) === M.days[dayIdx] ? "" : "most recent "}notable ${esc(NAMES[a])} move on ${esc(fmtDay(mDate(m)))} (${pct(m.return_pct, 2)}):</p>`;
      if (ex.news.length) html += `<ul class="small" style="padding-left:18px;margin-top:4px">${ex.news.slice(0, 4).map((n) => `<li>${linkHtml(n.url, n.title)} <span class="caption">\u00b7 ${esc(n.publisher)}</span>${relevanceBlock(n)}</li>`).join("")}</ul>`;
      else html += `<p class="caption" style="margin-top:4px">No trusted-source news was linked to this move.</p>`;
      html += `<p class="caption" style="margin-top:6px">Timing shows context, not proof of cause.</p>`;
    }
    return html;
  }
  async function loadScenarios() {
    if (!M.ready) return;
    const a = R.panelAsset, dayIdx = R.day, day = M.days[dayIdx];
    const body = $("#scenario-body");
    body.innerHTML = `<div class="skeleton" style="width:70%"></div><div class="skeleton"></div>`;
    const caps = await capabilities();
    let res = null;
    if (caps.scenarios) {
      const m = movementsOn(dayIdx, a)[0] || null;
      res = await optionalPost(OPTIONAL.scenarios, { asset_id: a, as_of_date: day, movement_id: m ? m.movement_id : null, lookback_hours: 72, max_scenarios: 3 });
    }
    if (a !== R.panelAsset || day !== M.days[R.day]) return;
    const list = res && Array.isArray(res.scenarios) ? res.scenarios.filter((s) => s && (s.title || s.summary)) : [];
    if (!list.length) {
      $("#scenario-badge").textContent = "Not enabled yet";
      body.innerHTML = await scenarioFallback(a, dayIdx);
      return;
    }
    $("#scenario-badge").textContent = `${list.length} scenario${list.length > 1 ? "s" : ""}`;
    body.innerHTML = list.map((s) => {
      const ev = Array.isArray(s.evidence) ? s.evidence : [];
      return `<div class="scenario-card"><h4>${esc(s.title || "Scenario")}${s.likelihood ? ` <span class="badge">${esc(s.likelihood)}</span>` : ""}</h4><p class="small">${formatLlmText(s.summary || "")}</p>` +
        (ev.length ? `<ul class="caption" style="padding-left:18px;margin-top:4px">${ev.slice(0, 3).map((e) => `<li>${linkHtml(e.url, cleanTitle(e.title || e.publisher || "source"))}${e.publisher ? ` <span class="caption">\u00b7 ${esc(e.publisher)}</span>` : ""}${relevanceBlock(e)}</li>`).join("")}</ul>` : "") + `</div>`;
    }).join("") + (res.notice ? `<p class="caption" style="margin-top:6px">${esc(res.notice)}</p>` : "");
  }
  scenarioSlot.addEventListener("toggle", () => { if (scenarioSlot.open && M.ready) loadScenarios(); });

  /* ---------- Year Archive ---------- */
  const A = { month: null, asset: "XAU", cat: "central_banks_rates", bt: null, btBusy: false, monthEnds: { BTC: [], XAU: [] }, macroApi: {} };
  function monthEnds(asset) {
    const byM = new Map();
    M.dates[asset].forEach((d) => byM.set(d.slice(0, 7), { month: d.slice(0, 7), date: d, price: M.prices[asset][d] }));
    return Array.from(byM.values()).sort((x, y) => x.month.localeCompare(y.month));
  }
  function monthList() {
    const set = new Set(A.monthEnds.BTC.map((m) => m.month).concat(A.monthEnds.XAU.map((m) => m.month)));
    return Array.from(set).sort().slice(-13);
  }
  function monthReturn(asset, ym) {
    const me = A.monthEnds[asset]; const i = me.findIndex((m) => m.month === ym);
    if (i <= 0) return null;
    return (me[i].price / me[i - 1].price - 1) * 100;
  }
  function drawArchiveChart() {
    if (!state.archiveLoaded) return;
    const months = monthList();
    const series = (a) => { const b = A.monthEnds[a][0]; return months.map((ym) => { const me = A.monthEnds[a].find((m) => m.month === ym); return me && b ? (100 * me.price) / b.price : null; }); };
    lineChart($("#archive-chart"), [
      { values: series("BTC"), color: cssVar("--line-btc"), width: 2.2, endLabel: true },
      { values: series("XAU"), color: cssVar("--line-xau"), width: 2.2, endLabel: true },
    ], { xLabels: months.map((m) => fmtMon(m).replace(" 20", " '")), xTicks: [0, 3, 6, 9, months.length - 1], refLine: 100, yFmt: (v) => v.toFixed(0), label: "Month-end closes of Bitcoin and Gold indexed to 100 at the first month" });
  }
  function renderArchive() {
    const months = monthList();
    if (!A.month || !months.includes(A.month)) A.month = months[months.length - 1];
    const lastMonth = months[months.length - 1];
    const lastDay = [M.dates.BTC[M.dates.BTC.length - 1], M.dates.XAU[M.dates.XAU.length - 1]].filter(Boolean).sort().pop();
    $("#month-grid").innerHTML = months.map((ym) => {
      const rb = monthReturn("BTC", ym), rx = monthReturn("XAU", ym);
      const f = (v) => (v === null ? `<span class="muted">\u2013</span>` : `<span class="${v > 0 ? "pos" : "neg"}">${pct(v)}</span>`);
      const partial = ym === lastMonth && lastDay && !isMonthEnd(lastDay);
      return `<button type="button" class="month" data-month="${ym}" aria-pressed="${A.month === ym}" aria-label="${fmtMon(ym)}: show notable moves"><div class="m">${fmtMon(ym)}${partial ? ` (to ${Number(lastDay.slice(8))})` : ""}</div><div class="r"><span>BTC</span>${f(rb)}</div><div class="r"><span>Gold</span>${f(rx)}</div></button>`;
    }).join("");
    $$("#month-grid .month").forEach((b) => b.addEventListener("click", () => { A.month = b.dataset.month; renderArchive(); }));
    const mv = M.movements.BTC.concat(M.movements.XAU).filter((m) => mDate(m).startsWith(A.month)).sort((x, y) => mDate(x).localeCompare(mDate(y)));
    $("#month-detail").innerHTML = `<h3>${fmtMon(A.month)}: ${mv.length} big price move${mv.length === 1 ? "" : "s"}</h3><p class="caption" style="margin:4px 0 10px">Days when Gold moved ${esc(archiveThreshold("XAU", mv))}% or more, or Bitcoin ${esc(archiveThreshold("BTC", mv))}% or more.</p>` +
      (mv.length ? `<div class="table-wrap"><table><thead><tr><th>Date</th><th>Asset</th><th class="n">Change</th><th class="n">News</th><th class="n">Macro</th><th><span class="sr-only">Context</span></th></tr></thead><tbody>${mv.map((m) => `<tr><td>${esc(fmtDay(mDate(m)).replace(/ 20(\d\d)$/, " '$1"))}</td><td>${esc(m.asset_id)}</td><td class="n ${m.return_pct > 0 ? "pos" : "neg"}">${pct(m.return_pct, 2)}</td><td class="n">${Number(m.linked_articles_count || 0)}</td><td class="n">${Number(m.linked_macros_count || 0)}</td><td><button type="button" class="link-btn" data-context="${esc(m.movement_id)}" aria-expanded="false">Context</button></td></tr><tr class="ctx-row" data-for="${esc(m.movement_id)}" hidden><td colspan="6"><div class="ctx"></div></td></tr>`).join("")}</tbody></table></div>` : `<div class="empty" style="margin-top:8px">No big price moves recorded this month.</div>`);
    $$("#month-detail [data-context]").forEach((b) => b.addEventListener("click", async () => {
      const row = $(`#month-detail .ctx-row[data-for="${CSS.escape(b.dataset.context)}"]`);
      const open = row.hidden;
      row.hidden = !open; b.setAttribute("aria-expanded", open ? "true" : "false");
      if (!open) return;
      const cell = $(".ctx", row);
      cell.innerHTML = `<div class="skeleton"></div>`;
      const m = mv.find((x) => x.movement_id === b.dataset.context);
      const ex = await explainMovement(m.movement_id);
      cell.innerHTML = evidenceBlock(m, ex);
    }));
    drawArchiveChart();
  }
  function archiveThreshold(asset, moves) {
    // Prefer the threshold stored with the recorded movements, so the caption matches the data.
    const all = M.movements[asset] || [];
    const inMonth = moves.filter((m) => m.asset_id === asset);
    const latest = inMonth[inMonth.length - 1] || all[all.length - 1];
    const t = latest && latest.threshold_pct;
    return typeof t === "number" && Number.isFinite(t) ? t : MOVE_THRESHOLDS[asset];
  }
  function isMonthEnd(d) { const x = new Date(d + "T00:00:00Z"); const y = new Date(x); y.setUTCDate(y.getUTCDate() + 1); return y.getUTCMonth() !== x.getUTCMonth(); }

  /* Macro releases. Uses an optional future GET /api/v1/macro/{series_id} if advertised; otherwise
     CPI comes from the static official FRED file and DFF / DTWEXBGS are assembled from the macro
     observations linked to stored notable moves (live /api/v1/explain). */
  let macroSeries = "DFF";
  const MACRO_META = {
    DFF: { name: "Effective Federal Funds Rate (DFF)", fmt: (v) => v.toFixed(2) + "%" },
    CPIAUCSL: { name: "US CPI-U, all urban consumers (CPIAUCSL)", fmt: (v) => v.toFixed(1) },
    DTWEXBGS: { name: "Nominal Broad US Dollar Index (DTWEXBGS)", fmt: (v) => v.toFixed(1) },
  };
  let linkedMacrosPromise = null;
  function linkedMacros() {
    if (!linkedMacrosPromise) {
      const all = M.movements.BTC.concat(M.movements.XAU);
      linkedMacrosPromise = Promise.all(all.map((m) => explainMovement(m.movement_id))).then((list) => {
        const out = { DFF: new Map(), DTWEXBGS: new Map(), CPIAUCSL: new Map() };
        list.forEach((ex) => ex.macros.forEach((x) => { if (out[x.series]) out[x.series].set(x.obs, { date: x.obs, value: Number(x.value), released: String(x.released).slice(0, 10), url: x.url }); }));
        return out;
      });
    }
    return linkedMacrosPromise;
  }
  async function macroObservations(series) {
    const caps = await capabilities();
    if (caps.macro) {
      try {
        const url = caps.macro.includes("{") ? caps.macro.replace(/\{[^}]+\}/, series) : `${caps.macro}?series_id=${encodeURIComponent(series)}`;
        const d = await api(url);
        const obs = (d.observations || []).filter((o) => o.value !== null && o.value !== undefined).map((o) => ({ date: String(o.date || o.observation_date).slice(0, 10), value: Number(o.value), released: o.released_at_utc ? String(o.released_at_utc).slice(0, 10) : null }));
        if (obs.length) return { rows: obs, source: "api" };
      } catch (e) { /* fall through to local sources */ }
    }
    if (series === "CPIAUCSL" && cpiData) {
      return { rows: cpiData.observations.slice(-13).filter((o) => o.value !== null).map((o) => ({ date: o.date + "-01", value: Number(o.value) })), source: "cpi_static" };
    }
    const linked = await linkedMacros();
    const rows = Array.from((linked[series] || new Map()).values()).sort((a, b) => a.date.localeCompare(b.date));
    return { rows, source: rows.length ? "linked" : "none" };
  }
  async function renderMacro() {
    if (!state.archiveLoaded) return;
    $$("[data-macro]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.macro === macroSeries ? "true" : "false"));
    const series = macroSeries;
    const area = $("#macro-area");
    const { rows, source } = await macroObservations(series);
    if (series !== macroSeries) return;
    const meta = MACRO_META[series];
    if (!rows.length) {
      area.innerHTML = `<div class="empty">Stored ${esc(meta.name)} observations are not available through the current API. Price movements and the backtest explorer still work.</div>`;
      return;
    }
    area.innerHTML = `<div id="macro-summary" class="small" style="margin-bottom:6px"></div><div id="macro-chart"></div><div class="source" id="macro-source"></div>`;
    const byM = new Map(); rows.forEach((r) => byM.set(r.date.slice(0, 7), r));
    const ms = Array.from(byM.keys()).sort();
    lineChart($("#macro-chart"), [{ values: ms.map((m) => byM.get(m).value), color: cssVar("--line-portfolio"), width: 2.4, endLabel: true }], { xLabels: ms.map((m) => fmtMon(m).replace(" 20", " '")), xTicks: [0, Math.floor((ms.length - 1) / 2), ms.length - 1], yFmt: meta.fmt, height: 200, label: meta.name });
    const first = rows[0], last = rows[rows.length - 1];
    const label = (r) => (series === "CPIAUCSL" ? fmtMon(r.date.slice(0, 7)) : fmtDay(r.date));
    $("#macro-summary").innerHTML = `<span class="badge accent">${esc(meta.name)}</span> <span class="num">${meta.fmt(first.value)}</span> on ${esc(label(first))} \u2192 <span class="num">${meta.fmt(last.value)}</span> on ${esc(label(last))}`;
    const note = source === "linked" ? "Observations linked to stored notable moves (context windows), so some dates may be missing." : source === "cpi_static" ? "Official monthly CPI-U from FRED (CPIAUCSL)." : "Stored macro observations.";
    $("#macro-source").innerHTML = `<span>${esc(note)}</span><span>${linkHtml(`https://fred.stlouisfed.org/series/${series}`, "FRED series " + series + " \u2197")}</span>`;
  }
  $$("[data-macro]").forEach((b) => b.addEventListener("click", () => { macroSeries = b.dataset.macro; renderMacro(); }));

  async function loadBacktestConfig() {
    try {
      const cfg = await api("/api/v1/backtests/config");
      const cats = cfg.categories || [];
      $("#bt-cat").innerHTML = cats.map((c) => `<option value="${esc(c.category)}">${esc(c.label || c.category)}</option>`).join("");
      if (cfg.defaults && cfg.defaults.signal_category) A.cat = cfg.defaults.signal_category;
      if (cfg.defaults && cfg.defaults.asset_id) A.asset = cfg.defaults.asset_id;
      $("#bt-asset").value = A.asset; $("#bt-cat").value = A.cat;
    } catch (e) {
      $("#bt-cat").innerHTML = `<option value="central_banks_rates">Central Banks &amp; Interest Rates</option><option value="inflation">Inflation</option><option value="geopolitics">Geopolitical Shocks</option>`;
    }
  }
  function renderBacktest() {
    const bt = A.bt;
    if (!bt) return;
    const sig = (bt.results || []).find((r) => r.strategy === "kg_news_signal") || (bt.results || [])[0];
    const bh = (bt.results || []).find((r) => r.strategy === "buy_and_hold");
    const cell = (r) => r ? `<div class="metric"><div class="k">${esc(r.label || r.strategy)}</div><div class="v ${r.total_return_pct > 0 ? "pos" : "neg"}">${pct(r.total_return_pct, 2)}</div><div class="s">${r.n_trades} trade${r.n_trades === 1 ? "" : "s"}${r.hit_rate === null || r.hit_rate === undefined ? "" : ` \u00b7 hit rate ${Number(r.hit_rate).toFixed(1)}%`} \u00b7 max drop ${Number(r.max_drawdown_pct).toFixed(1)}%</div></div>` : "";
    $("#bt-results").innerHTML = `<div class="metrics" style="grid-template-columns:repeat(2,minmax(0,1fr))">${cell(sig)}${cell(bh)}</div>` +
      (bt.period && bt.period.start_utc ? `<p class="caption" style="margin-top:6px">Period: ${esc(fmtDay(String(bt.period.start_utc).slice(0, 10)))} \u2013 ${esc(fmtDay(String(bt.period.end_utc).slice(0, 10)))}.</p>` : "");
    const curve = (r) => (r && Array.isArray(r.equity_curve) ? r.equity_curve.map((p) => (Array.isArray(p) ? { d: String(p[0]).slice(0, 10), v: Number(p[1]) } : { d: String(p.date || p.observed_at_utc || "").slice(0, 10), v: Number(p.equity ?? p.value) })) : []);
    const sigC = curve(sig), bhC = curve(bh);
    const base = sigC.length ? sigC : bhC;
    const bhMap = new Map(bhC.map((p) => [p.d, p.v]));
    if (base.length) lineChart($("#bt-chart"), [
      { values: sigC.length ? base.map((p) => (sigC.find((x) => x.d === p.d) || {}).v ?? null) : [], color: cssVar("--line-portfolio"), width: 2.4 },
      { values: base.map((p) => (bhMap.has(p.d) ? bhMap.get(p.d) : null)), color: cssVar("--muted"), width: 2, dash: "6 4" },
    ], { xLabels: base.map((p) => fmtShort(p.d).replace(/^\d+ /, "") + " " + p.d.slice(2, 4)), xTicks: [0, Math.floor((base.length - 1) / 2), base.length - 1], yFmt: (v) => "$" + Math.round(v / 1000) + "k", height: 220, refLine: 10000, label: "Backtest equity curve compared with buy and hold" });
  }
  async function runBacktest() {
    if (A.btBusy) return;
    A.btBusy = true; $("#bt-run").disabled = true;
    $("#bt-results").innerHTML = `<p class="caption" role="status">Running backtest\u2026</p><div class="skeleton"></div>`;
    try {
      A.bt = await api("/api/v1/backtests", { method: "POST", body: JSON.stringify({ asset_id: A.asset, signal_category: A.cat, holding_days: 5, apply_transaction_cost: false }) });
      renderBacktest();
    } catch (err) {
      A.bt = null;
      $("#bt-results").innerHTML = `<div class="empty">The backtest could not be run: ${esc(err.message)}</div>`;
      $("#bt-chart").innerHTML = "";
    } finally {
      A.btBusy = false; $("#bt-run").disabled = false;
      if (btPending) { btPending = false; scheduleBacktest(); }
    }
  }
  $("#backtest-form").addEventListener("submit", (e) => { e.preventDefault(); A.asset = $("#bt-asset").value; A.cat = $("#bt-cat").value; runBacktest(); });
  // v1.3: changing the asset or category re-runs the backtest automatically (debounced). The button still works.
  let btDebounce = null;
  let btPending = false;
  function scheduleBacktest() {
    clearTimeout(btDebounce);
    btDebounce = setTimeout(() => {
      btDebounce = null;
      if (A.btBusy) { btPending = true; return; }
      runBacktest();
    }, 300);
  }
  $("#bt-asset").addEventListener("change", (e) => { A.asset = e.target.value; scheduleBacktest(); });
  $("#bt-cat").addEventListener("change", (e) => { A.cat = e.target.value; scheduleBacktest(); });

  async function loadArchive() {
    if (!M.ready) return;
    A.monthEnds.BTC = monthEnds("BTC"); A.monthEnds.XAU = monthEnds("XAU");
    state.archiveLoaded = true;
    const first = M.dates.BTC[0], last = M.dates.BTC[M.dates.BTC.length - 1];
    if (first && last) $("#archive-range").textContent = `${fmtDay(first)} \u2013 ${fmtDay(last)}: price movements, macro releases, and a backtest explorer.`;
    renderArchive();
    renderMacro();
    await loadBacktestConfig();
    runBacktest();
  }

  /* ---------- Redraw on resize / theme ---------- */
  function redrawAll() {
    drawCpi();
    if (M.ready) {
      drawReplayChart();
      if (state.view === "replay" || state.view === undefined) renderDayPanel();
      drawArchiveChart();
      if (state.archiveLoaded) { renderMacro(); renderBacktest(); }
      requestAnimationFrame(updateBarHeight);
    }
  }
  let rt;
  window.addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(() => { redrawAll(); }, 120); });


  /* ---------- Phase 5C: data freshness strip + confirmed incremental refresh ----------
     GET /api/v1/freshness is read on load. POST /api/v1/refresh is sent only after the user
     presses "Confirm update" in the inline prompt, always with {"confirm": true}. */
  const F = { data: null, busy: false, canRefresh: false };
  function freshnessDate(d) {
    const dates = [];
    const prices = d && d.prices && typeof d.prices === "object" ? d.prices : {};
    Object.keys(prices).forEach((k) => { const v = prices[k] && prices[k].latest_date; if (typeof v === "string" && /^\d{4}-\d{2}-\d{2}/.test(v)) dates.push(v.slice(0, 10)); });
    if (!dates.length && d && d.news_articles && typeof d.news_articles.latest_date === "string") dates.push(d.news_articles.latest_date.slice(0, 10));
    return dates.length ? dates.sort()[0] : null;
  }
  function renderFreshness(d) {
    const strip = $("#freshness-strip");
    if (!d || typeof d !== "object") { strip.hidden = true; return; }
    F.data = d;
    F.checkFailed = false;
    const through = freshnessDate(d);
    const kg = d.knowledge_graph && typeof d.knowledge_graph.schema_version === "string" ? d.knowledge_graph.schema_version : "";
    const parts = [];
    parts.push(through ? "Data through " + through : "Data date unavailable");
    if (kg) parts.push("KG v" + kg);
    // v1.4.1: price freshness counts only market closes that should already be stored.
    const closes = d.price_close_status && typeof d.price_close_status === "object" ? d.price_close_status : null;
    const stale = closes ? closes.is_stale === true : d.is_stale === true;
    const behindValue = closes ? closes.days_behind : d.price_days_behind;
    if (stale && behindValue !== null && behindValue !== undefined && Number.isFinite(Number(behindValue))) {
      const n = Number(behindValue);
      if (n > 0) parts.push(n + (n === 1 ? " day behind" : " days behind"));
    } else if (stale && closes) parts.push("Price data unavailable");
    else if (!stale) parts.push(closes && closes.next_close_label ? "Up to date — next close at " + closes.next_close_label : "Up to date");
    clearTimeout(F.closeTimer);
    if (closes && closes.next_close_utc) {
      const delay = Date.parse(closes.next_close_utc) - Date.parse(d.as_of_utc);
      if (Number.isFinite(delay)) {
        // Read-only recheck after the next close; never downloads new market data.
        F.closeTimer = setTimeout(() => { if (!F.busy) loadFreshness(); }, Math.min(Math.max(delay, 0) + 1000, 2147483647));
      }
    }
    $("#freshness-label").textContent = parts.join(" \u00b7 ");
    strip.classList.toggle("is-stale", stale);
    strip.classList.toggle("is-fresh", !stale);
    const btn = $("#freshness-btn");
    btn.textContent = stale ? "Update to today" : "Refresh";
    btn.hidden = !F.canRefresh;
    strip.hidden = false;
    renderReplayEnd();
  }
  async function loadFreshness() {
    const caps = await capabilities();
    if (!caps.freshness) { $("#freshness-strip").hidden = true; F.checkFailed = !F.data; renderReplayEnd(); return null; }
    F.canRefresh = !!caps.refresh;
    try {
      const d = await api("/api/v1/freshness");
      renderFreshness(d);
      return d;
    } catch (e) {
      if (!F.data) $("#freshness-strip").hidden = true;
      F.checkFailed = !F.data;
      renderReplayEnd();
      return null;
    }
  }
  function setFreshConfirm(open) {
    $("#freshness-confirm").hidden = !open;
    $("#freshness-btn").setAttribute("aria-expanded", open ? "true" : "false");
    $$(".js-replay-update").forEach((b) => b.setAttribute("aria-expanded", open ? "true" : "false"));
  }
  function showFreshBanner(kind, msg) {
    const b = $("#freshness-banner");
    b.className = "freshness-banner " + (kind === "error" ? "is-error" : "is-success");
    b.setAttribute("role", kind === "error" ? "alert" : "status");
    $("#freshness-banner-text").textContent = msg;
    b.hidden = false;
  }
  function setFreshBusy(busy) {
    F.busy = busy;
    ["#freshness-btn", "#freshness-yes", "#freshness-no"].forEach((s) => { $(s).disabled = busy; });
    const st = $("#freshness-status");
    st.hidden = !busy;
    $("#freshness-status-text").textContent = busy ? "Updating data\u2026 Fetching missing prices, news, and macro data, then rebuilding the knowledge graph." : "";
    $("#freshness-strip").setAttribute("aria-busy", busy ? "true" : "false");
    renderReplayEnd();
  }
  function countAdded(src, key) {
    const v = src && typeof src === "object" ? Number(src[key]) : NaN;
    return Number.isFinite(v) ? v : null;
  }
  function refreshSummary(body) {
    const rf = body && body.refresh && typeof body.refresh === "object" ? body.refresh : {};
    const src = rf.sources && typeof rf.sources === "object" ? rf.sources : {};
    const bits = [];
    const btc = countAdded(src.btc_prices, "rows_added") ?? countAdded(src.btc_prices && src.btc_prices.result, "rows_added");
    const news = countAdded(src.news, "articles_added");
    const macro = countAdded(src.macro, "observations_added");
    if (news !== null) bits.push(news + (news === 1 ? " news article" : " news articles") + " added");
    const after = (body && body.freshness) || rf.freshness_after || null;
    const through = after ? freshnessDate(after) : null;
    let msg = "Update finished.";
    if (through) msg += " Data now runs through " + through + ".";
    if (bits.length) msg += " " + bits.join(", ") + ".";
    if (rf.macro_skipped_no_key === true) msg += " Prices and news were updated, but the FRED macro series were skipped because no FRED API key is configured.";
    else if (macro !== null) msg += " " + macro + (macro === 1 ? " macro observation" : " macro observations") + " added.";
    if (rf.any_source_fetched === false) msg += " Every source was already up to date, so nothing new was downloaded.";
    return msg;
  }
  async function reloadAfterRefresh() {
    loadHoldingPeriods();
    explainCache.clear();
    linkedMacrosPromise = null;
    try {
      await loadMarket();
      // The range only grows; keep the user's current and furthest day so new days are walked one by one.
      if (R.day > M.days.length - 1) R.day = M.days.length - 1;
      if (R.maxDay > M.days.length - 1) R.maxDay = M.days.length - 1;
      renderReplay();
      ADV.tries = 0;
      loadAdvice();
      await refreshWallet();
      renderReplay();
      renderDayPanel();
      if (state.archiveLoaded) {
        A.monthEnds.BTC = monthEnds("BTC"); A.monthEnds.XAU = monthEnds("XAU");
        const first = M.dates.BTC[0], last = M.dates.BTC[M.dates.BTC.length - 1];
        if (first && last) $("#archive-range").textContent = `${fmtDay(first)} \u2013 ${fmtDay(last)}: price movements, macro releases, and a backtest explorer.`;
        renderArchive();
        renderMacro();
        runBacktest();
      }
    } catch (e) { /* keep the current view if a reload request fails */ }
    invalidateWalkForward();
  }
  async function confirmRefresh() {
    if (F.busy) return;
    setFreshConfirm(false);
    $("#freshness-banner").hidden = true;
    setFreshBusy(true);
    try {
      const body = await api("/api/v1/refresh", { method: "POST", body: JSON.stringify({ confirm: true }) });
      if (!body || (body.status && body.status !== "ok") || body.error) {
        const m = body && body.error && body.error.message;
        throw new ApiError(m || "The update did not complete.", 200);
      }
      await reloadAfterRefresh();
      await loadFreshness();
      showFreshBanner("success", refreshSummary(body));
    } catch (e) {
      const detail = e && e.message ? e.message : "Network error.";
      showFreshBanner("error", "The update could not be completed: " + detail + " Your existing data is unchanged. You can try again later.");
    } finally {
      setFreshBusy(false);
      const failed = $("#freshness-banner").className.indexOf("is-error") >= 0 && !$("#freshness-banner").hidden;
      if (failed) {
        F.returnButton = null;
        $("#freshness-btn").focus({ preventScroll: true });
      } else restoreFreshFocus(true);
    }
  }
  function restoreFreshFocus(finished) {
    const source = F.returnButton;
    F.returnButton = null;
    if (source) {
      let target = source;
      if (finished) {
        const scope = source.closest(".replay-daynav-desktop, #mobile-bar");
        const next = scope && scope.querySelector(".js-next");
        if (next && !next.disabled) target = next;
      }
      if (target.disabled) {
        // Keep keyboard users in place when both replay controls are disabled.
        const notes = target.closest("#mobile-bar")
          ? $(".replay-day-notes-mobile") : $(".replay-day-notes-desktop");
        if (notes) { notes.setAttribute("tabindex", "-1"); target = notes; }
      }
      if (target.getClientRects().length) {
        target.focus({ preventScroll: true });
        target.scrollIntoView({ block: "nearest" });
        return;
      }
    }
    $("#freshness-btn").focus({ preventScroll: true });
  }
  $("#freshness-btn").addEventListener("click", () => {
    if (F.busy) return;
    if (!F.openingFromReplay) F.returnButton = null;
    F.openingFromReplay = false;
    const open = $("#freshness-confirm").hidden;
    if (open) $("#freshness-banner").hidden = true;
    setFreshConfirm(open);
    if (open) $("#freshness-yes").focus({ preventScroll: true });
  });
  $("#freshness-no").addEventListener("click", () => { setFreshConfirm(false); restoreFreshFocus(false); });
  $("#freshness-confirm").addEventListener("keydown", (e) => { if (e.key === "Escape" && !F.busy) { setFreshConfirm(false); restoreFreshFocus(false); } });
  $("#freshness-yes").addEventListener("click", confirmRefresh);
  // When the user comes back after some time, re-check freshness (read-only; never refreshes data).
  async function recheckFreshnessOnReturn() {
    if (!window.__appReady || F.busy || document.hidden) return;
    await loadFreshness();
    renderReplayEnd();
  }
  document.addEventListener("visibilitychange", recheckFreshnessOnReturn);
  window.addEventListener("focus", recheckFreshnessOnReturn);

  $("#freshness-dismiss").addEventListener("click", () => { $("#freshness-banner").hidden = true; $("#freshness-btn").focus({ preventScroll: true }); });


  /* ---------- Phase 6C: Walk-Forward Lab tab ----------
     Lazy-loads GET /api/v1/walk-forward?asset=ALL on the first visit to the tab.
     Results are an educational benchmark on past data, never a trading signal. */
  const WF = { data: null, promise: null, stale: false, error: null, asset: "XAU", target: "high_volatility_7d", foldsOpen: false, token: 0 };
  const WF_ASSETS = [["XAU", "Gold \u00b7 XAU"], ["BTC", "Bitcoin \u00b7 BTC"]];
  const WF_TARGETS = [["high_volatility_7d", "7-day high volatility"], ["direction_up_7d", "7-day direction (up/down)"]];
  const WF_MODELS = [["hist_gb_shallow", "HistGradientBoosting (shallow)"], ["logistic_l2", "Logistic Regression (L2)"], ["naive_baseline", "Naive Baseline"]];
  const WF_FEATURE_LABELS = {
    ret_5d: "5-day price return",
    ret_20d: "20-day price return",
    vol_5d: "5-day volatility",
    vol_20d: "20-day volatility",
    dist_ma20: "Distance from 20-day average",
    news_count_24h: "News articles, last 24 h",
    news_count_7d: "News articles, last 7 days",
    tier12_share_7d: "Share of Tier 1/2 sources, 7 days",
    macro_CPIAUCSL_val: "US CPI level (CPIAUCSL)",
    macro_CPIAUCSL_chg: "US CPI change (CPIAUCSL)",
    macro_DFF_val: "Fed funds rate level (DFF)",
    macro_DFF_chg: "Fed funds rate change (DFF)",
    macro_DTWEXBGS_val: "US dollar index level (DTWEXBGS)",
    macro_DTWEXBGS_chg: "US dollar index change (DTWEXBGS)",
  };
  const WF_CATEGORY_LABELS = {
    central_banks_rates: "Central banks & interest rates",
    inflation: "Inflation",
    geopolitics: "Geopolitics",
    crypto_regulation: "Crypto regulation",
    etfs_institutional: "ETFs & institutional flows",
    hacks_incidents: "Hacks & market incidents",
  };
  function wfFeatureLabel(name) {
    const key = String(name || "");
    if (WF_FEATURE_LABELS[key]) return WF_FEATURE_LABELS[key];
    if (key.startsWith("buildup_ratio_")) {
      const cat = key.slice("buildup_ratio_".length);
      return "News buildup: " + (WF_CATEGORY_LABELS[cat] || cat.replace(/_/g, " "));
    }
    return key.replace(/_/g, " ");
  }
  const wfNum = (v, d = 3) => (v === null || v === undefined || !Number.isFinite(Number(v)) ? null : Number(v));
  const wfFixed = (v, d = 3) => { const n = wfNum(v); return n === null ? "N/A" : n.toFixed(d); };
  const wfPct = (v, d = 1) => { const n = wfNum(v); return n === null ? "N/A" : (n * 100).toFixed(d) + "%"; };
  const wfSigned = (v, d = 3) => { const n = wfNum(v); if (n === null) return "N/A"; return (n > 0 ? "+" : n < 0 ? "\u2212" : "\u00b1") + Math.abs(n).toFixed(d); };
  const wfSignedPct = (v, d = 1) => { const n = wfNum(v); if (n === null) return "N/A"; return (n > 0 ? "+" : n < 0 ? "\u2212" : "") + Math.abs(n).toFixed(d) + "%"; };
  const wfProb = (v) => { const n = wfNum(v); return n === null ? "N/A" : (n * 100).toFixed(1) + "%"; };

  function wfTargetInfo(key) {
    if (key === "direction_up_7d") return { positive: "Up", negative: "Not up", question: "whether the price ends the next 7 days higher than at the start", probLabel: "Probability of an up week" };
    return { positive: "High volatility", negative: "No high volatility", question: "whether any day in the next 7 days moves beyond the asset's notable-move threshold", probLabel: "Probability of high volatility" };
  }
  function wfClassLabel(target, cls) {
    const info = wfTargetInfo(target);
    if (cls === null || cls === undefined) return "N/A";
    return Number(cls) === 1 ? info.positive : info.negative;
  }

  function wfLoadingHtml() {
    return '<div class="card wf-loading" role="status"><p class="wf-loading-title"><span class="spinner" aria-hidden="true"></span> Running the walk-forward evaluation\u2026</p>' +
      '<p class="caption">The lab retrains each model for every weekly fold. The first visit can take up to a couple of minutes; later visits use the saved result.</p>' +
      '<div class="skeleton" style="width:60%"></div><div class="skeleton"></div><div class="skeleton" style="width:85%"></div></div>';
  }
  function wfErrorHtml(msg) {
    return '<div class="card wf-error" role="alert"><h2 style="font-size:1.05rem">Walk-forward results could not be loaded</h2>' +
      '<p class="small" style="margin-top:6px">' + esc(msg || "The evaluation did not complete.") + ' The other tabs are not affected.</p>' +
      '<button type="button" class="btn btn-secondary" id="wf-retry" style="margin-top:12px">Try again</button></div>';
  }

  async function loadWalkForward(force) {
    const rootEl = $("#wf-root");
    if (!rootEl) return;
    if (WF.data && !WF.stale && !force) { renderWalkForward(); return; }
    if (WF.promise && !force) { rootEl.setAttribute("aria-busy", "true"); rootEl.innerHTML = wfLoadingHtml(); try { await WF.promise; } catch (e) { /* handled below */ } if (WF.data && !WF.stale) renderWalkForward(); else if (WF.error) showWfError(); return; }
    const token = ++WF.token;
    rootEl.setAttribute("aria-busy", "true");
    rootEl.innerHTML = wfLoadingHtml();
    WF.error = null;
    WF.promise = api("/api/v1/walk-forward?asset=ALL");
    try {
      const d = await WF.promise;
      if (token !== WF.token) return;
      if (!d || typeof d !== "object" || !d.assets || typeof d.assets !== "object") throw new Error("The walk-forward response was incomplete.");
      WF.data = d;
      WF.stale = false;
      renderWalkForward();
    } catch (e) {
      if (token !== WF.token) return;
      WF.error = e && e.message ? e.message : "Network error.";
      showWfError();
    } finally {
      if (token === WF.token) { WF.promise = null; rootEl.setAttribute("aria-busy", "false"); }
    }
  }
  function showWfError() {
    const rootEl = $("#wf-root");
    rootEl.innerHTML = wfErrorHtml(WF.error);
    const b = $("#wf-retry");
    if (b) b.addEventListener("click", () => loadWalkForward(true));
  }
  function invalidateWalkForward() {
    WF.stale = true;
    WF.data = null;
    WF.promise = null;
    WF.token++;
    if (state.view === "walk-forward") loadWalkForward(true);
  }

  function wfModelMetrics(t, key) {
    const m = t && t.models && t.models[key];
    return m && typeof m === "object" ? m : {};
  }

  function wfHonestNotes(t) {
    const base = wfModelMetrics(t, "naive_baseline");
    const ml = [["hist_gb_shallow", "HistGradientBoosting (shallow)"], ["logistic_l2", "Logistic Regression (L2)"]];
    const notes = [];
    const bb = wfNum(base.brier_score);
    if (bb !== null) {
      const worse = ml.filter(([k]) => { const v = wfNum(wfModelMetrics(t, k).brier_score); return v !== null && v > bb; });
      const better = ml.filter(([k]) => { const v = wfNum(wfModelMetrics(t, k).brier_score); return v !== null && v < bb; });
      if (worse.length === ml.length) notes.push("<strong>Probability accuracy (Brier Score):</strong> the Naive Baseline scores best here (" + bb.toFixed(3) + "). Both machine-learning models have a higher, worse Brier Score, so their probability estimates were less accurate than simply using the past rate.");
      else if (better.length) notes.push("<strong>Probability accuracy (Brier Score):</strong> " + better.map((x) => x[1]).join(" and ") + " scored a lower (better) Brier Score than the Naive Baseline (" + bb.toFixed(3) + ")" + (worse.length ? ", while " + worse.map((x) => x[1]).join(" and ") + " scored worse" : "") + ".");
      else notes.push("<strong>Probability accuracy (Brier Score):</strong> the machine-learning models matched the Naive Baseline (" + bb.toFixed(3) + ").");
    }
    const ba = wfNum(base.roc_auc);
    const aucParts = ml.map(([k, label]) => { const v = wfNum(wfModelMetrics(t, k).roc_auc); return { label, v }; });
    if (ba !== null && aucParts.some((x) => x.v !== null)) {
      const higher = aucParts.filter((x) => x.v !== null && x.v > ba + 0.005);
      const lower = aucParts.filter((x) => x.v !== null && x.v < ba - 0.005);
      let s = "<strong>Ranking (ROC-AUC):</strong> ";
      if (higher.length) s += higher.map((x) => x.label + " (" + x.v.toFixed(3) + ")").join(" and ") + " ranked weeks better than the Naive Baseline (" + ba.toFixed(3) + ")";
      if (higher.length && lower.length) s += ", while ";
      if (lower.length) s += lower.map((x) => x.label + " (" + x.v.toFixed(3) + ")").join(" and ") + " ranked weeks worse than the Naive Baseline (" + ba.toFixed(3) + ")";
      if (!higher.length && !lower.length) s += "the models ranked weeks about as well as the Naive Baseline (" + ba.toFixed(3) + ")";
      s += ". A ROC-AUC near 0.5 means ranking no better than chance.";
      notes.push(s);
    } else if (aucParts.every((x) => x.v === null) && ba === null) {
      notes.push("<strong>Ranking (ROC-AUC):</strong> N/A, because every out-of-sample week had the same outcome.");
    }
    const accParts = ml.map(([k, label]) => ({ label, v: wfNum(wfModelMetrics(t, k).accuracy_lift_vs_baseline) }));
    if (accParts.some((x) => x.v !== null)) {
      notes.push("<strong>Accuracy vs baseline:</strong> " + accParts.filter((x) => x.v !== null).map((x) => x.label + " " + (x.v > 0 ? "was correct more often (" + wfSigned(x.v * 100, 1) + " percentage points)" : x.v < 0 ? "was correct less often (" + wfSigned(x.v * 100, 1) + " percentage points)" : "matched the baseline")).join("; ") + ".");
    }
    return notes;
  }

  // Raw numeric value (or "" when unavailable) for dynamic metric tooltips.
  function tipVal(m, k, tipKey) {
    if (k === "naive_baseline" && (tipKey === "brier_skill" || tipKey === "accuracy_lift")) return "";
    const field = { brier_score: "brier_score", brier_skill: "brier_skill_vs_baseline", roc_auc: "roc_auc", accuracy: "accuracy", accuracy_lift: "accuracy_lift_vs_baseline" }[tipKey];
    const n = field ? wfNum(m[field]) : null;
    return n === null ? "" : String(n);
  }

  function wfComparisonHtml(t) {
    const rows = [
      ["Brier Score", "lower is better", (m) => wfFixed(m.brier_score, 3), "brier_score", "min", "brier_score"],
      ["Brier skill vs baseline", "above 0 beats baseline", (m, k) => (k === "naive_baseline" ? "\u2014" : wfSigned(m.brier_skill_vs_baseline, 3)), null, null, "brier_skill"],
      ["ROC-AUC", "higher is better; 0.5 = chance", (m) => wfFixed(m.roc_auc, 3), "roc_auc", "max", "roc_auc"],
      ["Accuracy", "share of weeks classified correctly", (m) => wfPct(m.accuracy, 1), "accuracy", "max", "accuracy"],
      ["Accuracy lift vs baseline", "above 0 beats baseline", (m, k) => (k === "naive_baseline" ? "\u2014" : wfSigned(wfNum(m.accuracy_lift_vs_baseline) === null ? null : Number(m.accuracy_lift_vs_baseline) * 100, 1) + " pp"), null, null, "accuracy_lift"],
    ];
    const best = {};
    rows.forEach(([label, , , key, mode]) => {
      if (!key) return;
      const vals = WF_MODELS.map(([k]) => wfNum(wfModelMetrics(t, k)[key])).filter((v) => v !== null);
      if (vals.length) best[key] = mode === "min" ? Math.min(...vals) : Math.max(...vals);
    });
    let h = '<div class="wf-models">';
    WF_MODELS.forEach(([k, label]) => {
      const m = wfModelMetrics(t, k);
      h += '<article class="wf-model' + (k === "naive_baseline" ? " is-baseline" : "") + '" data-wf-model="' + k + '"><h3>' + esc(label) + (k === "naive_baseline" ? ' <span class="badge">Reference</span>' : "") + "</h3><dl>";
      rows.forEach(([rl, hint, fmt, key, , tipKey]) => {
        const raw = key ? wfNum(m[key]) : null;
        const isBest = key && raw !== null && best[key] !== undefined && Math.abs(raw - best[key]) < 1e-9;
        h += '<div class="wf-metric" data-wf-metric="' + tipKey + '"><dt>' + esc(rl) + '<span class="wf-hint">' + esc(hint) + "</span></dt><dd class=\"num\" data-wf-value=\"" + esc(tipVal(m, k, tipKey)) + "\">" + esc(fmt(m, k)) + (isBest ? ' <span class="wf-best">Best</span>' : "") + "</dd></div>";
      });
      h += "</dl></article>";
    });
    h += "</div>";
    const notes = wfHonestNotes(t);
    if (notes.length) h += '<div class="wf-notes"><h3>How to read these results</h3><ul>' + notes.map((n) => "<li>" + n + "</li>").join("") + "</ul><p class=\"caption\">Scores describe past out-of-sample weeks only. They are not a forecast and never a trading signal.</p></div>";
    return h;
  }

  function wfHoldoutHtml(t, target) {
    const ho = t.latest_7d_holdout;
    if (!ho || typeof ho !== "object") return '<div class="empty">No latest 7-day holdout is available for this selection.</div>';
    const info = wfTargetInfo(target);
    let h = '<div class="wf-holdout-head"><div><span class="k" data-tip-key="wf-origin">Out-of-sample week</span><span class="v num">' + esc(fmtDay(ho.origin_date)) + " \u2013 " + esc(fmtDay(ho.target_end_date)) + "</span></div>" +
      '<div><span class="k" data-tip-key="wf-train-size">Training rows</span><span class="v num">' + esc(ho.train_size ?? "N/A") + "</span></div>" +
      '<div><span class="k" data-tip-key="wf-actual">Actual outcome</span><span class="v">' + esc(wfClassLabel(target, ho.actual_outcome)) + "</span></div>" +
      '<div><span class="k" data-tip-key="wf-fwd-return">7-day forward return</span><span class="v num">' + esc(wfSignedPct(ho.forward_return_pct, 2)) + "</span></div>" +
      '<div><span class="k" data-tip-key="wf-max-move">Largest daily move</span><span class="v num">' + (wfNum(ho.max_abs_daily_move_pct) === null ? "N/A" : Math.abs(Number(ho.max_abs_daily_move_pct)).toFixed(2) + "%") + "</span></div></div>";
    h += '<div class="wf-holdout-models">';
    WF_MODELS.forEach(([k, label]) => {
      const p = ho.predictions && ho.predictions[k] ? ho.predictions[k] : {};
      const correct = p.predicted_class !== undefined && p.predicted_class !== null && ho.actual_outcome !== undefined && ho.actual_outcome !== null ? Number(p.predicted_class) === Number(ho.actual_outcome) : null;
      h += '<div class="wf-holdout-model" data-wf-model="' + k + '"><h4>' + esc(label) + '</h4><div class="wf-prob num">' + esc(wfProb(p.probability)) + '</div><div class="caption">' + esc(info.probLabel) + '</div>' +
        '<div class="wf-est">Estimate: <strong>' + esc(wfClassLabel(target, p.predicted_class)) + "</strong>" +
        (correct === null ? "" : ' <span class="badge ' + (correct ? "pos" : "neg") + '">' + (correct ? "Matched outcome" : "Did not match") + "</span>") + "</div></div>";
    });
    h += "</div>";
    h += '<p class="caption" style="margin-top:10px">Class estimates use a 0.5 probability threshold. One week is a single example, so it says little on its own; the comparison above uses all out-of-sample weeks.</p>';
    return h;
  }

  function wfFeaturesHtml(t, target) {
    const list = Array.isArray(t.feature_importance) ? t.feature_importance.slice() : [];
    if (!list.length) return '<div class="empty">No feature weights are available for this selection.</div>';
    list.sort((a, b) => Math.abs(Number(b.abs_weight ?? b.weight) || 0) - Math.abs(Number(a.abs_weight ?? a.weight) || 0));
    const top = list.slice(0, 10);
    const maxAbs = Math.max(...top.map((f) => Math.abs(Number(f.weight) || 0)), 1e-9);
    const info = wfTargetInfo(target);
    let h = '<p class="small wf-feat-intro">Weights from Logistic Regression (L2), fitted on the training window of the latest fold. Bars to the right (positive) mean a higher feature value pushed the model toward <strong>' + esc(info.positive.toLowerCase()) + '</strong>; bars to the left (negative) pushed it toward <strong>' + esc(info.negative.toLowerCase()) + '</strong>. Weights show association inside the model, not cause.</p>';
    h += '<div class="fw-legend" aria-hidden="true"><span><i class="fw-key fw-key-neg"></i>Negative weight</span><span><i class="fw-key fw-key-pos"></i>Positive weight</span></div>';
    h += '<ol class="fw-list" aria-label="Top ' + top.length + ' feature weights">';
    top.forEach((f) => {
      const w = Number(f.weight) || 0;
      const width = (Math.abs(w) / maxAbs) * 50;
      const dir = w > 0 ? "positive" : w < 0 ? "negative" : "zero";
      h += '<li class="fw-row" data-feature="' + esc(f.feature) + '" data-weight="' + esc(String(w)) + '" data-target="' + esc(target) + '"><span class="fw-label">' + esc(wfFeatureLabel(f.feature)) + '</span>' +
        '<span class="fw-track" aria-hidden="true"><span class="fw-bar fw-' + dir + '" style="width:' + width.toFixed(2) + '%"></span></span>' +
        '<span class="fw-val num ' + (w > 0 ? "fw-pos-text" : w < 0 ? "fw-neg-text" : "") + '">' + esc(wfSigned(w, 3)) + '<span class="sr-only"> (' + dir + ")</span></span></li>";
    });
    h += "</ol>";
    return h;
  }

  function wfFoldsHtml(t, target) {
    const folds = Array.isArray(t.folds) ? t.folds : [];
    if (!folds.length) return "";
    let h = '<details class="drawer wf-folds" id="wf-folds"' + (WF.foldsOpen ? " open" : "") + '><summary>Weekly out-of-sample folds <span class="badge num">' + folds.length + ' weeks</span><span class="chev" aria-hidden="true">&#9662;</span></summary>';
    h += '<div class="wf-folds-body"><div class="table-wrap" tabindex="0" role="region" aria-label="Weekly folds table, scroll horizontally for more columns"><table class="wf-table"><thead><tr><th scope="col">Week</th><th scope="col">Forecast to</th><th scope="col" class="n">Training rows</th><th scope="col">Actual outcome</th>';
    WF_MODELS.forEach(([, label]) => { h += '<th scope="col" class="n">' + esc(label) + "</th>"; });
    h += '<th scope="col" class="n">7-day return</th></tr></thead><tbody>';
    folds.forEach((f) => {
      h += '<tr><td class="num">' + esc(fmtDay(f.origin_date).replace(/ 20(\d\d)$/, " '$1")) + '</td><td class="num">' + esc(fmtDay(f.target_end_date).replace(/ 20(\d\d)$/, " '$1")) + '</td><td class="n">' + esc(f.train_size ?? "N/A") + "</td><td>" + esc(wfClassLabel(target, f.actual)) + "</td>";
      WF_MODELS.forEach(([k]) => {
        const p = f.predictions && f.predictions[k] ? f.predictions[k] : {};
        h += '<td class="n" title="' + esc(wfClassLabel(target, p.predicted_class)) + '">' + esc(wfProb(p.probability)) + "</td>";
      });
      h += '<td class="n">' + esc(wfSignedPct(f.forward_return_pct, 2)) + "</td></tr>";
    });
    h += '</tbody></table></div><p class="caption" style="margin-top:8px">Each cell shows the model\'s estimated probability for the positive outcome (' + esc(wfTargetInfo(target).positive.toLowerCase()) + '). Every fold trains only on earlier data, with a 7-day embargo before the forecast week.</p></div></details>';
    return h;
  }

  function renderWalkForward() {
    const rootEl = $("#wf-root");
    const d = WF.data;
    if (!rootEl || !d) return;
    const assets = d.assets || {};
    if (!assets[WF.asset]) WF.asset = assets.XAU ? "XAU" : (Object.keys(assets)[0] || "XAU");
    const a = assets[WF.asset];
    const targets = a && a.targets ? a.targets : {};
    if (!targets[WF.target]) WF.target = Object.keys(targets)[0] || "high_volatility_7d";
    const t = targets[WF.target];
    const foldCounts = [];
    Object.keys(assets).forEach((k) => { const ts = assets[k] && assets[k].targets ? assets[k].targets : {}; Object.keys(ts).forEach((tk) => { const n = Number(ts[tk] && ts[tk].n_folds); if (Number.isFinite(n)) foldCounts.push(n); }); });
    const foldChip = !foldCounts.length ? "" : (Math.min(...foldCounts) === Math.max(...foldCounts) ? Math.min(...foldCounts) + " out-of-sample folds" : Math.min(...foldCounts) + "\u2013" + Math.max(...foldCounts) + " out-of-sample folds");
    const meth = d.methodology && typeof d.methodology === "object" ? d.methodology : {};
    let h = '<div class="card wf-banner"><p class="wf-disclaimer">' + esc(typeof d.educational_disclaimer === "string" ? d.educational_disclaimer : "Educational benchmark only. Results describe past data and are never a trading signal.") + "</p>" +
      '<ul class="wf-chips" aria-label="Methodology">' +
      '<li class="badge accent">Expanding-window weekly</li>' +
      '<li class="badge accent">7-day embargo</li>' +
      (foldChip ? '<li class="badge accent num">' + esc(foldChip) + "</li>" : "") +
      '<li class="badge accent">Zero future leakage</li></ul>' +
      (meth.embargo ? '<p class="caption wf-embargo">Embargo: ' + esc(meth.embargo) + ".</p>" : "") + "</div>";
    h += '<div class="wf-controls">' +
      '<div class="seg" role="group" aria-label="Asset">' + WF_ASSETS.filter(([k]) => assets[k]).map(([k, label]) => '<button type="button" class="chip" data-wf-asset="' + k + '" aria-pressed="' + (WF.asset === k) + '">' + esc(label) + "</button>").join("") + "</div>" +
      '<div class="seg" role="group" aria-label="Target">' + WF_TARGETS.filter(([k]) => targets[k] || Object.keys(assets).some((ak) => assets[ak].targets && assets[ak].targets[k])).map(([k, label]) => '<button type="button" class="chip" data-wf-target="' + k + '" aria-pressed="' + (WF.target === k) + '">' + esc(label) + "</button>").join("") + "</div>" +
      "</div>";
    if (!t) {
      rootEl.innerHTML = h + '<div class="empty">No walk-forward results are available for this selection.</div>';
    } else {
      const targetLabel = (WF_TARGETS.find(([k]) => k === WF.target) || [WF.target, WF.target])[1];
      const assetLabel = NAMES[WF.asset] || WF.asset;
      h += '<p class="small wf-def"><strong>' + esc(assetLabel) + " \u00b7 " + esc(targetLabel) + ":</strong> " + esc(t.definition || "") + ' <span class="num">(' + esc(t.n_folds ?? "") + " weekly folds; positive outcome in " + esc(wfPct(t.positive_rate, 1)) + " of weeks)</span></p>";
      h += '<section class="card wf-section" aria-labelledby="wf-compare-title"><div class="card-head"><h2 id="wf-compare-title" class="wf-h2">Model comparison</h2><span class="caption num">' + esc(t.n_folds ?? "") + " out-of-sample weeks</span></div>" + wfComparisonHtml(t) + "</section>";
      h += '<section class="card wf-section" aria-labelledby="wf-holdout-title"><div class="card-head"><h2 id="wf-holdout-title" class="wf-h2">Latest 7-day holdout</h2><span class="caption">Most recent out-of-sample week</span></div>' + wfHoldoutHtml(t, WF.target) + "</section>";
      h += '<section class="card wf-section" aria-labelledby="wf-features-title"><div class="card-head"><h2 id="wf-features-title" class="wf-h2">Feature weights \u00b7 top 10</h2><span class="caption">Logistic Regression (L2)</span></div>' + wfFeaturesHtml(t, WF.target) + "</section>";
      h += wfFoldsHtml(t, WF.target);
    }
    rootEl.innerHTML = h;
    $$("[data-wf-asset]", rootEl).forEach((b) => b.addEventListener("click", () => { WF.asset = b.dataset.wfAsset; renderWalkForward(); const nb = $('[data-wf-asset="' + WF.asset + '"]', rootEl); if (nb) nb.focus({ preventScroll: true }); }));
    $$("[data-wf-target]", rootEl).forEach((b) => b.addEventListener("click", () => { WF.target = b.dataset.wfTarget; renderWalkForward(); const nb = $('[data-wf-target="' + WF.target + '"]', rootEl); if (nb) nb.focus({ preventScroll: true }); }));
    const det = $("#wf-folds", rootEl);
    if (det) det.addEventListener("toggle", () => { WF.foldsOpen = det.open; });
  }

  /* ---------- Boot ---------- */
  /* ---------- v1.3: daily agent advice (Buy / Sell / Wait) ---------- */
  const ADV = { days: null, status: "idle", tries: 0, stale: false, token: 0, timer: null };
  const ADVICE_CLASS = { Buy: "advice-buy", Sell: "advice-sell", Wait: "advice-wait" };
  const ADVICE_NAMES = { BTC: "Bitcoin", XAU: "Gold" };

  function adviceBadgeHtml(asset, day) {
    if (!ADV.days) return `<span class="muted">${ADV.status === "computing" ? "preparing\u2026" : "\u2013"}</span>`;
    const entry = ADV.days[day] && ADV.days[day][asset];
    if (ADV.stale) {
      const close = closeOnOrBefore(asset, day);
      // Do not show an earlier day's advice as if it belonged to a newly added close.
      if (close && (!entry || entry.origin_date < close.date)) return '<span class="muted">preparing'+String.fromCharCode(0x2026)+'</span>';
    }
    if (!entry) return `<span class="muted" title="Not enough earlier data to train the models on this day">\u2013</span>`;
    const label = `${ADVICE_NAMES[asset]} agent advice on ${fmtDay(day)}: ${entry.advice}`;
    return `<span class="advice-badge ${ADVICE_CLASS[entry.advice] || "advice-wait"}">${esc(entry.advice)}</span>` +
      `<button type="button" class="tip-btn advice-tip" data-advice-reason="${esc(entry.reason)}" data-advice-label="${esc(label)}" aria-label="Why ${esc(label)}">?</button>`;
  }

  function renderReplayAdvice() {
    if (!M.ready || !M.days.length) return;
    const day = M.days[R.day];
    const b = $("#replay-advice-btc"), x = $("#replay-advice-xau");
    if (b) b.innerHTML = adviceBadgeHtml("BTC", day);
    if (x) x.innerHTML = adviceBadgeHtml("XAU", day);
  }

  async function loadAdvice() {
    if (!M.ready) return;
    if (ADV.timer) { clearTimeout(ADV.timer); ADV.timer = null; }
    const token = ++ADV.token;
    ADV.status = "loading";
    try {
      const all = M.dates.BTC.concat(M.dates.XAU).sort();
      let d;
      if (!all.length) d = await api("/api/v1/advice/daily");
      else {
        const first = all[0], last = all[all.length - 1];
        const dayMs = 86400000;
        // Split long ranges to respect the API's request limit.
        const startDay = (Date.parse(last) - Date.parse(first)) / dayMs > 1500 && first < REPLAY_START && last >= REPLAY_START ? REPLAY_START : first;
        let cursor = Date.parse(startDay);
        const endMs = Date.parse(last);
        do {
          const chunkEnd = Math.min(endMs, cursor + 1500 * dayMs);
          const q = "?start=" + new Date(cursor).toISOString().slice(0, 10) + "&end=" + new Date(chunkEnd).toISOString().slice(0, 10);
          const part = await api("/api/v1/advice/daily" + q);
          if (!d) d = { ...part, days: { ...(part.days || {}) } };
          else {
            d.days = { ...d.days, ...(part.days || {}) };
            d.stale = d.stale || part.stale;
            if (part.status === "computing") d.status = "computing";
          }
          cursor = chunkEnd + dayMs;
          if (d.status === "computing" || token !== ADV.token) break;
        } while (cursor <= endMs);
      }
      if (token !== ADV.token) return;
      if (d.status === "computing") {
        ADV.status = "computing"; ADV.days = null; ADV.stale = false;
      } else {
        ADV.status = "ready"; ADV.days = d.days || {}; ADV.stale = !!d.stale;
      }
      if ((d.status === "computing" || d.stale) && ADV.tries < 120) {
        ADV.tries++;
        ADV.timer = setTimeout(() => { ADV.timer = null; loadAdvice(); }, ADV.tries <= 12 ? 5000 : 15000);
      }
    } catch (e) {
      if (token !== ADV.token) return;
      ADV.status = "error"; ADV.days = null; ADV.stale = false;
    }
    renderReplayAdvice();
  }

  /* ---------- v1.3.1: Start & Learn holding periods ---------- */
  const HP = { data: null, view: null, token: 0 };
  function hpReturn(v) {
    if (v === null || v === undefined || !Number.isFinite(Number(v))) return "\u2013";
    const n = Number(v);
    const text = Math.abs(n).toFixed(n !== 0 && Math.abs(n) < 0.1 ? 2 : 1);
    if (Number(text) === 0) return "0.0%";
    return (n > 0 ? "+" : "\u2212") + text + "%";
  }
  function hpAssetHtml(a) {
    const periods = a.periods || [];
    const tip = (key, text) => `<span class="hp-tip" data-hp-tip="${key}">${text}</span>`;
    const head = periods.map((p) => `<th scope="col" class="n">${esc(p.label)}${p.days === 30 || p.days === 365 ? `<span class="hp-sub">${p.days} days</span>` : ""}</th>`).join("");
    const ret = (v) => {
      const text = hpReturn(v);
      const cls = text.startsWith("+") ? "pos" : text.startsWith("\u2212") ? "neg" : "";
      return `<td class="n ${cls}">${text}</td>`;
    };
    const row = (label, render) => `<tr><th scope="row">${label}</th>${periods.map(render).join("")}</tr>`;
    const range = a.start_date && a.end_date ? `${esc(fmtDay(a.start_date))} &ndash; ${esc(fmtDay(a.end_date))}` : "No price history";
    return `<div class="hp-asset hp-${esc(String(a.asset_id).toLowerCase())}" data-hp-asset="${esc(a.asset_id)}">
      <h3>${esc(a.name)} <span class="caption">${esc(a.asset_id)}</span></h3>
      <p class="caption hp-range">${range}</p>
      <div class="hp-cards">
        <div class="hp-card-help" role="group" aria-label="Explanation of terms">
          ${tip("holding-gain", "Gain")}
          ${tip("holding-median", "Median return")}
          ${tip("holding-extremes", "Worst return")}
          ${tip("holding-best", "Best return")}
          ${tip("holding-windows", "Periods")}
        </div>${periods.map((p) => {
          const value = (v) => {
            const text = hpReturn(v);
            const cls = text.startsWith("+") ? "pos" : text.startsWith("\u2212") ? "neg" : "";
            return `<dd class="${cls}">${text}</dd>`;
          };
          return `<div class="hp-period">
            <div class="hp-period-head"><h4>${esc(p.label)}${p.days === 30 || p.days === 365 ? ` <span class="caption">(${p.days} days)</span>` : ""}</h4><span class="caption">${Number(p.windows).toLocaleString("en-US")} periods</span></div>
            <div class="hp-period-gain"><span>Ended with a gain</span><strong>${p.windows ? Number(p.gain_share_pct).toFixed(1) + "%" : "&ndash;"}</strong></div>
            <span class="hp-bar" aria-hidden="true"><i style="width:${Math.max(0, Math.min(100, Number(p.gain_share_pct || 0))).toFixed(1)}%"></i></span>
            <dl><div><dt>Worst return</dt>${value(p.worst_return_pct)}</div><div><dt>Median return</dt>${value(p.median_return_pct)}</div><div><dt>Best return</dt>${value(p.best_return_pct)}</div></dl>
          </div>`;
        }).join("")}
      </div>
      <div class="hp-table-wrap">
        <table class="hp-table">
          <caption class="sr-only">${esc(a.name)} results by holding period</caption>
          <thead><tr><td></td>${head}</tr></thead>
          <tbody>
            ${row(tip("holding-gain", "Ended with a gain"), (p) => p.windows ? `<td class="n"><strong>${Number(p.gain_share_pct).toFixed(1)}%</strong><span class="hp-bar" aria-hidden="true"><i style="width:${Math.max(0, Math.min(100, Number(p.gain_share_pct))).toFixed(1)}%"></i></span></td>` : '<td class="n">&ndash;</td>')}
            ${row(tip("holding-median", "Median return"), (p) => ret(p.median_return_pct))}
            ${row(tip("holding-extremes", "Worst return"), (p) => ret(p.worst_return_pct))}
            ${row(tip("holding-best", "Best return"), (p) => ret(p.best_return_pct))}
            ${row(tip("holding-windows", "Number of periods"), (p) => `<td class="n">${Number(p.windows).toLocaleString("en-US")}</td>`)}
          </tbody>
        </table>
      </div>
      <div class="hp-takeaway">${(a.takeaways || []).map((s) => `<p>${esc(s)}</p>`).join("")}</div>
    </div>`;
  }
  function hpSummaryHtml(d) {
    const columns = [[1, "1 day"], [30, "1 month"], [365, "1 year"]];
    let html = '<table class="hp-summary-table"><caption class="sr-only">Percentage of past holding periods that ended with a gain</caption><thead><tr><td></td>';
    columns.forEach(([, label]) => { html += '<th scope="col">' + label + '</th>'; });
    html += '</tr></thead><tbody>';
    [["BTC", "Bitcoin"], ["XAU", "Gold"]].forEach(([id, name]) => {
      const a = d.assets && d.assets[id];
      const periods = (a && a.periods) || [];
      html += '<tr data-hp-summary="' + id + '"><th scope="row">' + name + '</th>';
      columns.forEach(([days]) => {
        const p = periods.find((x) => Number(x.days) === days);
        const ok = p && p.windows && p.gain_share_pct !== null && p.gain_share_pct !== undefined && Number.isFinite(Number(p.gain_share_pct));
        html += '<td>' + (ok ? Number(p.gain_share_pct).toFixed(1) + '%' : '&ndash;') + '</td>';
      });
      html += '</tr>';
    });
    return html + '</tbody></table>';
  }
  function renderHoldingPeriods() {
    const rootEl = $("#holding-periods-content");
    if (!rootEl || !HP.data) return;
    const d = HP.data;
    if (!HP.view) HP.view = window.matchMedia && window.matchMedia("(max-width: 760px)").matches ? "BTC" : "both";
    const summary = $("#holding-periods-summary");
    if (summary) summary.innerHTML = hpSummaryHtml(d);
    const assets = ["BTC", "XAU"].map((k) => d.assets && d.assets[k]).filter(Boolean);
    const shown = assets.filter((a) => HP.view === "both" || HP.view === a.asset_id);
    $$("[data-hp-view]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.hpView === HP.view)));
    const sources = assets.map((a) => {
      const list = (a.sources || []).map((s) => `${linkHtml(s.url, s.name)} (${Number(s.count).toLocaleString("en-US")} daily prices)`).join(" and ");
      return list ? `<span><strong>${esc(a.name)}:</strong> ${list}</span>` : "";
    }).join("");
    rootEl.innerHTML = `<div class="hp-grid${shown.length === 1 ? " single" : ""}">${shown.map(hpAssetHtml).join("")}</div>
      <p class="small secondary hp-method"><strong>How these numbers are calculated.</strong> ${esc(d.method)}</p>
      <p class="caption hp-sources">Sources of daily closing prices: ${sources}</p>`;
  }
  async function loadHoldingPeriods() {
    const rootEl = $("#holding-periods-content");
    if (!rootEl) return;
    const token = ++HP.token;
    try {
      const d = await api("/api/v1/learn/holding-periods");
      if (token !== HP.token) return;
      HP.data = d;
      renderHoldingPeriods();
    } catch (e) {
      if (token !== HP.token) return;
      rootEl.innerHTML = "";
      const summary = $("#holding-periods-summary") || rootEl;
      summary.innerHTML = '<div class="empty"><p>The holding-period comparison could not be loaded.</p><button type="button" class="btn btn-secondary" id="hp-retry">Try again</button></div>';
      HP.data = null;
      $("#hp-retry").addEventListener("click", loadHoldingPeriods);
    }
  }
  $$("[data-hp-view]").forEach((b) => b.addEventListener("click", () => {
    HP.view = b.dataset.hpView;
    renderHoldingPeriods();
  }));
  /* ---------- end holding periods ---------- */

  async function boot() {
    setTheme(root.getAttribute("data-theme") === "dark" ? "dark" : "light", false);
    renderStepper();
    const params = new URLSearchParams(location.search);
    capabilities();
    loadCpi();
    loadHoldingPeriods();
    try {
      await loadMarket();
      await refreshWallet();
    } catch (err) {
      showAppError("Market data could not be loaded. Check that the local server is running, then reload the page.");
      return;
    }
    // Restore the replay day (never beyond the last day). Trades placed later are revealed by the day reached.
    try {
      const saved = JSON.parse(localStorage.getItem(DAY_KEY) || "null");
      if (saved && Number.isInteger(saved.day)) { R.day = Math.max(0, Math.min(M.days.length - 1, saved.day)); R.maxDay = Math.max(R.day, Math.min(M.days.length - 1, Number(saved.maxDay) || 0)); }
    } catch (e) { /* ignore */ }
    const tradeDays = M.trades.map(tradeDay).filter((d) => d >= M.days[0]);
    tradeDays.forEach((d) => { const i = M.days.findIndex((x) => x >= d); if (i >= 0) R.maxDay = Math.max(R.maxDay, i); });
    if (params.get("day")) { R.day = Math.max(0, Math.min(M.days.length - 1, Number(params.get("day")) - 1)); R.maxDay = Math.max(R.maxDay, R.day); }
    if (params.get("asset") === "XAU") { R.asset = "XAU"; R.panelAsset = "XAU"; }
    renderReplay();
    loadAdvice();
    showView(VIEWS.includes(params.get("tab")) ? params.get("tab") : "learn");
    loadFreshness();
    if (params.get("step")) goStep(Number(params.get("step")) - 1);
    if (params.get("panel")) { R.panel = params.get("panel"); renderDayPanel(); }
    window.__appReady = true;
  }
  boot();
})();
