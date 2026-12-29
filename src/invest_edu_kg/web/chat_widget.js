/* Invest Lab v1.2 - global floating Ask chat widget.
   Opens from a fixed bottom-right button on every tab and asks the existing
   POST /api/v1/ask endpoint. Answers are historical, source-cited educational
   context, never investment advice or a guaranteed prediction.
   All API text is written with textContent and safe DOM nodes (no HTML injection).
   The conversation lives in memory only and is kept while the page stays open. */
(function () {
  "use strict";

  var ENDPOINT = "/api/v1/ask";
  var ASSETS = { BTC: "Bitcoin", XAU: "Gold" };
  var SUGGEST = ["Should I buy or sell?", "What happened today?", "Why do prices move so much?"];
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var ISO_RE = /^\d{4}-\d{2}-\d{2}$/;

  var fab = document.getElementById("chat-fab");
  var drawer = document.getElementById("chat-drawer");
  if (!fab || !drawer) return;

  var closeBtn = document.getElementById("chat-close");
  var thread = document.getElementById("chat-thread");
  var form = document.getElementById("chat-form");
  var input = document.getElementById("chat-input");
  var sendBtn = document.getElementById("chat-send");
  var suggestBox = document.getElementById("chat-suggest");
  var dateEl = document.getElementById("chat-date");
  var dateSourceEl = document.getElementById("chat-date-source");
  var assetButtons = Array.prototype.slice.call(drawer.querySelectorAll("[data-chat-asset]"));

  var state = {
    open: false,
    asset: "BTC",
    assetTouched: false,
    replayDate: null,
    latestDate: null,
    busy: false,
    history: [] // in-memory conversation: { role: "user" | "assistant", ... }
  };

  /* ---------- Small DOM helpers ---------- */
  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  // Allow only http:/https: links; anything else is shown as plain text.
  function safeHttpUrl(raw) {
    if (raw === null || raw === undefined) return null;
    var value = String(raw).trim();
    if (!value) return null;
    try {
      var parsed = new URL(value, window.location.origin);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") return parsed.href;
    } catch (e) {
      return null;
    }
    return null;
  }

  function fmtDay(iso) {
    if (!iso || !ISO_RE.test(iso)) return "";
    var p = iso.split("-");
    return Number(p[2]) + " " + MONTHS[Number(p[1]) - 1] + " " + p[0];
  }

  // The Day panel shows the replay day as "10 Dec 2026"; turn it back into YYYY-MM-DD.
  function parsePanelDate(text) {
    var m = /^\s*(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})\s*$/.exec(String(text || ""));
    if (!m) return null;
    var mi = MONTHS.indexOf(m[2]);
    if (mi < 0) return null;
    var dd = (Number(m[1]) < 10 ? "0" : "") + Number(m[1]);
    var mm = (mi + 1 < 10 ? "0" : "") + (mi + 1);
    var iso = m[3] + "-" + mm + "-" + dd;
    return ISO_RE.test(iso) ? iso : null;
  }

  /* ---------- Reference date ---------- */
  function referenceDate() {
    return state.replayDate || state.latestDate || null;
  }

  function renderDate() {
    var d = referenceDate();
    if (!dateEl) return;
    dateEl.textContent = d ? fmtDay(d) : "Not available yet";
    if (dateSourceEl) {
      dateSourceEl.textContent = state.replayDate ? "Replay day" : (state.latestDate ? "Latest stored day" : "");
    }
  }

  function syncReplayDate() {
    var panelDate = document.getElementById("panel-date");
    var iso = panelDate ? parsePanelDate(panelDate.textContent) : null;
    if (iso !== state.replayDate) {
      state.replayDate = iso;
      renderDate();
    }
  }

  function watchReplayDate() {
    var panelDate = document.getElementById("panel-date");
    if (panelDate && window.MutationObserver) {
      new MutationObserver(syncReplayDate).observe(panelDate, { childList: true, characterData: true, subtree: true });
    }
    syncReplayDate();
  }

  function loadLatestDate() {
    if (!window.fetch) return;
    fetch("/api/v1/assets", { headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        var list = data && Array.isArray(data.assets) ? data.assets : [];
        var dates = [];
        list.forEach(function (a) {
          var v = a && (a.latest_price_at_utc || (a.coverage && a.coverage.last_utc));
          if (typeof v === "string" && ISO_RE.test(v.slice(0, 10))) dates.push(v.slice(0, 10));
        });
        if (dates.length) {
          dates.sort();
          state.latestDate = dates[dates.length - 1];
          renderDate();
        }
      })
      .catch(function () { /* the replay day is still used when available */ });
  }

  /* ---------- Asset selector ---------- */
  function panelAsset() {
    var pressed = document.querySelector('[data-panelasset][aria-pressed="true"]');
    var v = pressed && pressed.getAttribute("data-panelasset");
    return v && ASSETS[v] ? v : null;
  }

  function setAsset(asset, touched) {
    if (!ASSETS[asset]) return;
    state.asset = asset;
    if (touched) state.assetTouched = true;
    assetButtons.forEach(function (b) {
      b.setAttribute("aria-pressed", b.getAttribute("data-chat-asset") === asset ? "true" : "false");
    });
  }

  /* ---------- Open / close ---------- */
  function openDrawer() {
    if (state.open) return;
    state.open = true;
    if (!state.assetTouched) {
      var pa = panelAsset();
      if (pa) setAsset(pa, false);
    }
    syncReplayDate();
    drawer.hidden = false;
    fab.setAttribute("aria-expanded", "true");
    fab.setAttribute("aria-label", "Close Invest Lab Ask chat");
    window.setTimeout(function () { input.focus({ preventScroll: true }); }, 0);
  }

  function closeDrawer(returnFocus) {
    if (!state.open) return;
    state.open = false;
    drawer.hidden = true;
    fab.setAttribute("aria-expanded", "false");
    fab.setAttribute("aria-label", "Open Invest Lab Ask chat");
    if (returnFocus !== false) fab.focus({ preventScroll: true });
  }

  /* ---------- Rendering the conversation ---------- */
  function renderEmpty() {
    var box = el("div", "chat-empty");
    box.appendChild(el("p", null, "Ask about Bitcoin or Gold on the reference date. Answers use only data stored up to that day and cite their sources."));
    return box;
  }

  // Minimal safe formatting: plain text, with **bold** turned into <strong> via DOM nodes.
  function appendFormatted(parent, text) {
    var parts = String(text).split(/\*\*([^*]+)\*\*/g);
    parts.forEach(function (part, i) {
      if (!part) return;
      if (i % 2 === 1) parent.appendChild(el("strong", null, part));
      else parent.appendChild(document.createTextNode(part));
    });
  }

  function renderAnswerText(container, text) {
    String(text).split(/\n{2,}/).forEach(function (para) {
      var p = el("p", "chat-answer-p");
      para.split("\n").forEach(function (line, i) {
        if (i > 0) p.appendChild(document.createElement("br"));
        appendFormatted(p, line);
      });
      container.appendChild(p);
    });
  }

  function relevanceOf(src) {
    if (!src || typeof src !== "object") return { tier: "", label: "", why: "" };
    var t = String(src.relevance_tier || "").toUpperCase();
    var tier = ["A", "B", "C"].indexOf(t) >= 0 ? t : "";
    var label = typeof src.relevance_label === "string" ? src.relevance_label.trim() : "";
    var why = (typeof src.why_it_matters === "string" && src.why_it_matters.trim()) ? src.why_it_matters.trim()
      : (typeof src.impact_note === "string" ? src.impact_note.trim() : "");
    return { tier: tier, label: label, why: why };
  }

  function renderCitations(container, cites) {
    if (!cites.length) return;
    var wrap = el("div", "cite-list chat-cites");
    wrap.appendChild(el("div", "cite-head", "Sources"));
    var ul = document.createElement("ul");
    cites.forEach(function (c) {
      if (!c || typeof c !== "object") return;
      var li = document.createElement("li");
      var label = String(c.title || c.publisher || "Source").replace(/U\. S\./g, "U.S.");
      var href = safeHttpUrl(c.url);
      var titleNode;
      if (href) {
        titleNode = el("a", null, label);
        titleNode.href = href;
        titleNode.target = "_blank";
        titleNode.rel = "noopener noreferrer";
      } else {
        titleNode = el("span", "chat-cite-title", label);
      }
      li.appendChild(titleNode);
      if (c.publisher && c.title && String(c.title).indexOf(String(c.publisher)) < 0) li.appendChild(el("span", "caption", " \u00b7 " + String(c.publisher)));
      var rel = relevanceOf(c);
      if (rel.label) {
        var row = el("div", "rel-row");
        var pill = el("span", "rel-pill" + (rel.tier ? " tier-" + rel.tier.toLowerCase() : ""));
        if (rel.tier) pill.appendChild(el("span", "rel-tier", rel.tier)).setAttribute("aria-hidden", "true");
        pill.appendChild(document.createTextNode(rel.label));
        row.appendChild(pill);
        li.appendChild(row);
      }
      if (rel.why) {
        var note = el("p", "why-note");
        note.appendChild(el("span", "why-lbl", "Why it matters:"));
        note.appendChild(document.createTextNode(" " + rel.why));
        li.appendChild(note);
      }
      ul.appendChild(li);
    });
    wrap.appendChild(ul);
    container.appendChild(wrap);
  }

  // Optional structured sections, rendered only when the API returns them.
  function renderHistoricalOutcomes(container, outcomes) {
    var items = [];
    if (Array.isArray(outcomes)) {
      outcomes.forEach(function (o) {
        if (typeof o === "string") items.push(o);
        else if (o && typeof o === "object") {
          var label = o.label || o.name || o.description || "";
          var value = o.value !== undefined ? o.value : (o.summary || "");
          var line = [label, value].filter(function (x) { return x !== "" && x !== null && x !== undefined; }).join(": ");
          if (line) items.push(line);
        }
      });
    } else if (typeof outcomes === "string" && outcomes.trim()) {
      items.push(outcomes.trim());
    }
    if (!items.length) return;
    var box = el("div", "chat-outcomes");
    box.appendChild(el("div", "cite-head", "Historical outcomes (past frequencies, not a guarantee)"));
    var ul = document.createElement("ul");
    items.forEach(function (t) { ul.appendChild(el("li", null, t)); });
    box.appendChild(ul);
    container.appendChild(box);
  }

  function renderDirectAnswer(container, msg) {
    var res = msg.response;
    var badgeClass = { Buy: "direct-buy", Sell: "direct-sell", Wait: "direct-wait" };
    var box = el("div", "direct-answer");
    if (typeof res.decision === "string" && Object.prototype.hasOwnProperty.call(badgeClass, res.decision)) {
      var row = el("div");
      row.appendChild(el("span", "direct-decision " + badgeClass[res.decision], res.decision));
      box.appendChild(row);
      if (res.model_reading && ISO_RE.test(String(res.model_reading.origin_date || ""))) {
        box.appendChild(el("div", "direct-context", (ASSETS[res.asset_id] || ASSETS[msg.asset]) + " · Model reading " + fmtDay(res.model_reading.origin_date)));
      }
    }
    box.appendChild(el("p", "direct-summary", res.summary));
    var sources = Array.isArray(res.sources) ? res.sources : [];
    if (sources.length) {
      var wrap = el("div", "direct-sources");
      wrap.appendChild(el("div", "direct-sources-head", "Sources"));
      var ul = document.createElement("ul");
      sources.forEach(function (c) {
        if (!c || typeof c !== "object") return;
        var li = document.createElement("li");
        var label = String(c.title || c.publisher || "Source").replace(/U\. S\./g, "U.S.");
        var href = safeHttpUrl(c.url);
        if (href) {
          var link = el("a", null, label);
          link.href = href;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          li.appendChild(link);
        } else {
          li.appendChild(el("span", null, label));
        }
        if (c.date && ISO_RE.test(String(c.date))) {
          var note = el("span", "caption", " · ");
          var time = el("time", null, fmtDay(c.date));
          time.setAttribute("datetime", c.date);
          note.appendChild(time);
          li.appendChild(note);
        }
        ul.appendChild(li);
      });
      wrap.appendChild(ul);
      box.appendChild(wrap);
    }
    var more = document.createElement("details");
    more.className = "direct-more";
    more.open = !!msg.expanded;
    var toggle = document.createElement("summary");
    toggle.appendChild(el("span", "direct-show", "Show more"));
    toggle.appendChild(el("span", "direct-hide", "Show less"));
    more.appendChild(toggle);
    var details = el("div", "direct-details");
    renderAnswerText(details, typeof res.details === "string" ? res.details : msg.text);
    renderHistoricalOutcomes(details, msg.outcomes);
    var evidence = (msg.citations || []).filter(function (c) {
      var rel = relevanceOf(c);
      return rel.label || rel.why;
    });
    if (evidence.length) {
      var evidenceBox = el("div", "cite-list chat-cites");
      renderCitations(evidenceBox, evidence);
      var head = evidenceBox.querySelector(".cite-head");
      if (head) head.textContent = "News context";
      details.appendChild(evidenceBox.firstChild);
    }
    more.appendChild(details);
    more.addEventListener("toggle", function () { msg.expanded = more.open; });
    box.appendChild(more);
    container.appendChild(box);
  }

  function contextLine(msg) {
    return (ASSETS[msg.asset] || msg.asset) + " \u00b7 " + (msg.date ? fmtDay(msg.date) : "no reference date");
  }

  function renderMessage(msg) {
    if (msg.role === "user") {
      var q = el("div", "chat-msg chat-msg-user");
      q.appendChild(el("span", "sr-only", "You asked: "));
      q.appendChild(el("p", null, msg.text));
      q.appendChild(el("p", "chat-meta", contextLine(msg)));
      return q;
    }
    var a = el("div", "chat-msg chat-msg-bot" + (msg.kind === "error" ? " chat-msg-error" : ""));
    a.appendChild(el("span", "sr-only", "Invest Lab answer: "));
    if (msg.kind === "loading") {
      var st = el("p", "chat-loading");
      st.setAttribute("role", "status");
      st.appendChild(el("span", "spinner", "")).setAttribute("aria-hidden", "true");
      st.appendChild(document.createTextNode("Looking up stored prices, news and context\u2026"));
      a.appendChild(st);
      return a;
    }
    if (msg.kind === "error") {
      var err = el("p", "chat-error-text", msg.text);
      err.setAttribute("role", "alert");
      a.appendChild(err);
      return a;
    }
    if (msg.response) {
      renderDirectAnswer(a, msg);
    } else {
      renderAnswerText(a, msg.text);
      renderHistoricalOutcomes(a, msg.outcomes);
      renderCitations(a, msg.citations || []);
    }
    a.appendChild(el("p", "chat-meta", contextLine(msg)));
    return a;
  }

  function renderThread() {
    while (thread.firstChild) thread.removeChild(thread.firstChild);
    if (!state.history.length) {
      thread.appendChild(renderEmpty());
      return;
    }
    state.history.forEach(function (m) { thread.appendChild(renderMessage(m)); });
    // Show the start of the latest exchange (the newest question) rather than the tail of a long answer.
    var users = thread.querySelectorAll(".chat-msg-user");
    var lastUser = users.length ? users[users.length - 1] : null;
    if (lastUser && !state.busy) thread.scrollTop += lastUser.getBoundingClientRect().top - thread.getBoundingClientRect().top - 4;
    else thread.scrollTop = thread.scrollHeight;
  }

  /* ---------- Asking ---------- */
  function setBusy(busy) {
    state.busy = busy;
    sendBtn.disabled = busy;
    input.setAttribute("aria-busy", busy ? "true" : "false");
    Array.prototype.forEach.call(suggestBox.querySelectorAll("button"), function (b) { b.disabled = busy; });
  }

  function errorText(status) {
    if (status === 422) return "That question could not be processed. Try rephrasing it, or pick one of the suggested questions.";
    if (status === 404 || status === 405) return "The Ask service is not available on this server right now.";
    return "The answer could not be loaded. Check that the local server is running, then try again.";
  }

  function ask(question) {
    var q = String(question || "").trim().slice(0, 1000);
    if (!q || state.busy) return;
    var date = referenceDate();
    var asset = state.asset;
    if (!date) {
      state.history.push({ role: "user", text: q, asset: asset, date: null });
      state.history.push({ role: "assistant", kind: "error", text: "No reference date is available yet. Wait for the market data to load, then try again." });
      renderThread();
      return;
    }
    state.history.push({ role: "user", text: q, asset: asset, date: date });
    var loading = { role: "assistant", kind: "loading" };
    state.history.push(loading);
    setBusy(true);
    renderThread();

    function finish(msg) {
      var i = state.history.indexOf(loading);
      if (i >= 0) state.history.splice(i, 1, msg);
      else state.history.push(msg);
      setBusy(false);
      renderThread();
    }

    fetch(ENDPOINT, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ question: q, asset_id: asset, as_of_date: date })
    })
      .then(function (res) {
        if (!res.ok) { finish({ role: "assistant", kind: "error", text: errorText(res.status) }); return null; }
        return res.json();
      })
      .then(function (res) {
        if (res === null) return;
        if (!res || typeof res !== "object" || res.status === "unavailable" || typeof res.answer !== "string" || !res.answer.trim()) {
          finish({ role: "assistant", kind: "error", text: "No grounded answer is available for this question and date. Try another suggested question or another day." });
          return;
        }
        var cites = Array.isArray(res.citations) ? res.citations : (Array.isArray(res.sources) ? res.sources : []);
        finish({
          role: "assistant",
          kind: "answer",
          text: res.answer.trim(),
          response: typeof res.summary === "string" && res.summary.trim() ? res : null,
          citations: cites,
          outcomes: res.historical_outcomes,
          asset: ASSETS[res.asset_id] ? res.asset_id : asset,
          date: typeof res.as_of_date === "string" && ISO_RE.test(res.as_of_date) ? res.as_of_date : date
        });
      })
      .catch(function () {
        finish({ role: "assistant", kind: "error", text: errorText(0) });
      });
  }

  /* ---------- Wiring ---------- */
  SUGGEST.forEach(function (q) {
    var b = el("button", "chip chat-chip", q);
    b.type = "button";
    b.addEventListener("click", function () { ask(q); });
    suggestBox.appendChild(b);
  });

  assetButtons.forEach(function (b) {
    b.addEventListener("click", function () { setAsset(b.getAttribute("data-chat-asset"), true); });
  });

  fab.addEventListener("click", function () {
    if (state.open) closeDrawer(true);
    else openDrawer();
  });
  closeBtn.addEventListener("click", function () { closeDrawer(true); });

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var v = input.value.trim();
    if (!v || state.busy) return;
    input.value = "";
    ask(v);
    input.focus({ preventScroll: true });
  });

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && state.open) {
      e.stopPropagation();
      closeDrawer(true);
    }
  });

  setAsset(state.asset, false);
  renderThread();
  renderDate();
  watchReplayDate();
  loadLatestDate();
})();
