/* Invest Lab v1.1 - accessible plain-language tooltips.
   Works on desktop hover, keyboard focus, and touch/tap. Only one tooltip is open at a time.
   Tooltip text is always written with textContent (never HTML injection).
   Pure interpretation helpers are exported for Node so tests can check them without a browser. */
(function (root) {
  "use strict";

  var EDU_NOTE = "Educational benchmark on past data only: not investment advice and not a guaranteed prediction.";

  var MODEL_LABELS = {
    logistic_l2: "Logistic Regression (L2)",
    hist_gb_shallow: "HistGradientBoosting (shallow)",
    naive_baseline: "Naive Baseline"
  };

  var TARGET_INFO = {
    high_volatility_7d: {
      label: "7-day high volatility",
      positive: "high volatility",
      text: "Asks whether any single day in the next 7 days moves beyond the asset's notable-move threshold (1.5% for Gold, 5% for Bitcoin). It is about the size of moves, not their direction."
    },
    direction_up_7d: {
      label: "7-day direction (up/down)",
      positive: "an up week",
      text: "Asks whether the closing price at the end of the next 7 days is higher than the close on the forecast day. It is about direction, not the size of moves."
    }
  };

  /* ---------- number helpers ---------- */
  function toNum(v) {
    if (v === null || v === undefined || v === "") return null;
    if (typeof v === "string") {
      var s = v.trim().replace(/\u2212/g, "-").replace(/Best/g, "").trim();
      if (!s || /^n\/?a$/i.test(s) || s === "\u2014" || s === "-") return null;
      var pct = /%$/.test(s);
      s = s.replace("%", "").replace(/^\+/, "").replace(/pp$/, "").trim();
      var n = Number(s);
      if (!Number.isFinite(n)) return null;
      return pct ? n / 100 : n;
    }
    var x = Number(v);
    return Number.isFinite(x) ? x : null;
  }
  function fmt3(n) { return n === null ? "N/A" : n.toFixed(3); }
  function fmtPct(n) { return n === null ? "N/A" : (n * 100).toFixed(1) + "%"; }
  function fmtSigned(n, d) {
    if (n === null) return "N/A";
    return (n > 0 ? "+" : n < 0 ? "\u2212" : "\u00b1") + Math.abs(n).toFixed(d === undefined ? 3 : d);
  }

  /* ---------- ROC-AUC ---------- */
  function aucBand(v) {
    var n = toNum(v);
    if (n === null) return "unavailable";
    if (n >= 0.70) return "strong";
    if (n >= 0.60) return "moderate";
    if (n >= 0.53) return "weak";
    return "chance";
  }
  var AUC_WHAT = "ROC-AUC measures how well a model ranks weeks: pick one week where the outcome happened and one where it did not, and AUC is the chance the model gave the higher probability to the week where it happened. 0.5 is coin-flip ranking and 1.0 is perfect ranking.";
  function interpretAuc(v, opts) {
    opts = opts || {};
    var n = toNum(v);
    var band = aucBand(n);
    var reading;
    if (band === "unavailable") {
      reading = "N/A here: ROC-AUC cannot be calculated when every out-of-sample week had the same outcome, or when a model gave every week the same probability (as a constant baseline can).";
    } else if (band === "strong") {
      reading = fmt3(n) + " shows strong separation: the model ranked weeks with the outcome well above weeks without it.";
    } else if (band === "moderate") {
      reading = fmt3(n) + " shows a moderate signal: the ranking is clearly better than chance, but far from reliable.";
    } else if (band === "weak") {
      reading = fmt3(n) + " shows a weak signal: only slightly better than chance.";
    } else {
      reading = fmt3(n) + " is near coin-flip: no reliable signal in how the model ranked weeks.";
    }
    if (n !== null && n < 0.5) reading += " A value below 0.5 means the ranking was reversed more often than not.";
    var base = toNum(opts.baseline);
    if (n !== null && base !== null && opts.model && opts.model !== "naive_baseline") {
      var cmp = compareHigher(n, base);
      reading += " The Naive Baseline scored " + fmt3(base) + ", so this model " + cmp + " the baseline on ranking.";
    }
    return { band: band, text: AUC_WHAT + " " + reading };
  }

  /* ---------- baseline comparisons ---------- */
  function compareHigher(value, baseline) {
    if (value === null || baseline === null) return "cannot be compared with";
    var d = value - baseline;
    if (Math.abs(d) < 0.0005) return "matches";
    return d > 0 ? "beats" : "trails";
  }
  function compareLower(value, baseline) {
    if (value === null || baseline === null) return "cannot be compared with";
    var d = value - baseline;
    if (Math.abs(d) < 0.0005) return "matches";
    return d < 0 ? "beats" : "trails";
  }
  function improvementText(cmp, isBaseline) {
    if (isBaseline) return "The baseline is the reference point that the other models are judged against.";
    if (cmp === "beats") return "It beats the baseline, but a past edge can disappear in other periods and still needs improvement checks on new data.";
    if (cmp === "matches") return "It only matches the baseline, so it adds nothing beyond the simple reference and needs improvement.";
    if (cmp === "trails") return "It trails the baseline, so it needs improvement.";
    return "A comparison with the baseline is not available for this value.";
  }

  var ACC_WHAT = "Accuracy is the share of out-of-sample weeks where the model's yes/no estimate (using a 0.5 probability cut-off) matched what actually happened.";
  function interpretAccuracy(v, baseline, model) {
    var n = toNum(v), b = toNum(baseline);
    var isBase = model === "naive_baseline";
    if (n === null) return { verdict: "unavailable", text: ACC_WHAT + " N/A here: no accuracy was reported for this model." };
    var text = ACC_WHAT + " This model was correct in " + fmtPct(n) + " of weeks.";
    var verdict;
    if (isBase) {
      verdict = "reference";
      text += " This is the Naive Baseline itself. " + improvementText("", true);
    } else {
      verdict = compareHigher(n, b);
      if (b !== null) text += " The Naive Baseline was correct in " + fmtPct(b) + " of weeks, so this model " + verdict + " the baseline. ";
      text += improvementText(verdict, false);
    }
    return { verdict: verdict, text: text };
  }

  var BRIER_WHAT = "The Brier Score measures how accurate probability estimates are: the average squared gap between the predicted probability and the actual outcome (1 or 0). Lower is better; 0 is perfect.";
  function interpretBrier(v, baseline, model) {
    var n = toNum(v), b = toNum(baseline);
    var isBase = model === "naive_baseline";
    if (n === null) return { verdict: "unavailable", text: BRIER_WHAT + " N/A here: no Brier Score was reported for this model." };
    var text = BRIER_WHAT + " This model scored " + fmt3(n) + ".";
    var verdict;
    if (isBase) {
      verdict = "reference";
      text += " This is the Naive Baseline itself. " + improvementText("", true);
    } else {
      verdict = compareLower(n, b);
      if (b !== null) text += " The Naive Baseline scored " + fmt3(b) + ", so this model " + verdict + " the baseline (lower is better). ";
      text += improvementText(verdict, false);
    }
    return { verdict: verdict, text: text };
  }

  var SKILL_WHAT = "Brier Skill compares a model's Brier Score with the Naive Baseline: 1 minus (model Brier / baseline Brier). Above 0 means better probability estimates than the baseline, 0 means the same, and below 0 means worse.";
  function interpretSkill(v, model) {
    if (model === "naive_baseline") return { verdict: "reference", text: SKILL_WHAT + " The Naive Baseline is the reference, so its skill is 0 by definition." };
    var n = toNum(v);
    if (n === null) return { verdict: "unavailable", text: SKILL_WHAT + " N/A here: no skill value was reported." };
    var verdict = Math.abs(n) < 0.0005 ? "matches" : n > 0 ? "beats" : "trails";
    return { verdict: verdict, text: SKILL_WHAT + " This model scored " + fmtSigned(n) + ", so it " + verdict + " the baseline. " + improvementText(verdict, false) };
  }

  var LIFT_WHAT = "Accuracy lift is the model's accuracy minus the Naive Baseline's accuracy, in percentage points. Above 0 means the model classified more weeks correctly than the baseline.";
  function interpretLift(v, model) {
    if (model === "naive_baseline") return { verdict: "reference", text: LIFT_WHAT + " The Naive Baseline is the reference, so its lift is 0 by definition." };
    var n = toNum(v);
    if (n === null) return { verdict: "unavailable", text: LIFT_WHAT + " N/A here: no lift value was reported." };
    var verdict = Math.abs(n) < 0.0005 ? "matches" : n > 0 ? "beats" : "trails";
    return { verdict: verdict, text: LIFT_WHAT + " This model scored " + fmtSigned(n * 100, 1) + " pp, so it " + verdict + " the baseline. " + improvementText(verdict, false) };
  }

  /* ---------- feature weights ---------- */
  var CATEGORY_LABELS = {
    central_banks_rates: "central banks and interest rates",
    inflation: "inflation",
    geopolitics: "geopolitical shocks",
    crypto_regulation: "crypto regulation",
    etfs_institutional: "ETFs and institutional flows",
    hacks_incidents: "hacks and market incidents"
  };
  var FEATURE_DEFS = {
    ret_5d: "The asset's price change over the last 5 daily closes (today's close divided by the close 5 observations earlier, minus 1). Positive means the price rose over that stretch.",
    ret_20d: "The asset's price change over the last 20 daily closes, about one trading month. Positive means the price rose over that stretch.",
    vol_5d: "How much the daily price swings varied over the last 5 days (standard deviation of daily returns). Higher means choppier recent prices.",
    vol_20d: "How much the daily price swings varied over the last 20 days (standard deviation of daily returns). Higher means choppier prices over about a month.",
    dist_ma20: "How far today's close sits above or below its average close over the last 20 observations. Positive means the price is above its recent average.",
    news_count_24h: "How many trusted-source news articles relevant to this asset were published in the 24 hours up to the end of the day (UTC).",
    news_count_7d: "How many trusted-source news articles relevant to this asset were published in the 7 days up to the end of the day (UTC).",
    tier12_share_7d: "The share of those last-7-day relevant articles that came from the most trusted sources (Tier 1 or Tier 2). It is 0 when there were no articles.",
    macro_CPIAUCSL_val: "The latest US consumer price index level (CPIAUCSL) that had been published by the end of the day, using the point-in-time vintage known then.",
    macro_CPIAUCSL_chg: "The change in the US consumer price index (CPIAUCSL) from the previous published reading to the latest one known by the end of the day.",
    macro_DFF_val: "The latest effective federal funds interest rate (DFF) known by the end of the day, using the point-in-time vintage.",
    macro_DFF_chg: "The change in the effective federal funds rate (DFF) from the previous reading to the latest one known by the end of the day.",
    macro_DTWEXBGS_val: "The latest broad US dollar index level (DTWEXBGS) known by the end of the day, using the point-in-time vintage.",
    macro_DTWEXBGS_chg: "The change in the broad US dollar index (DTWEXBGS) from the previous reading to the latest one known by the end of the day."
  };
  function humanizeFeature(name) {
    var words = String(name || "").replace(/_/g, " ").trim();
    if (!words) return "Unnamed feature";
    return words.charAt(0).toUpperCase() + words.slice(1);
  }
  function featureLabel(name) {
    var key = String(name || "");
    var labels = {
      ret_5d: "5-day price return", ret_20d: "20-day price return", vol_5d: "5-day volatility", vol_20d: "20-day volatility",
      dist_ma20: "Distance from 20-day average", news_count_24h: "News articles, last 24 h", news_count_7d: "News articles, last 7 days",
      tier12_share_7d: "Share of Tier 1/2 sources, 7 days", macro_CPIAUCSL_val: "US CPI level", macro_CPIAUCSL_chg: "US CPI change",
      macro_DFF_val: "Fed funds rate level", macro_DFF_chg: "Fed funds rate change", macro_DTWEXBGS_val: "US dollar index level", macro_DTWEXBGS_chg: "US dollar index change"
    };
    if (labels[key]) return labels[key];
    if (key.indexOf("buildup_ratio_") === 0) {
      var c = key.slice("buildup_ratio_".length);
      return "News buildup: " + (CATEGORY_LABELS[c] || c.replace(/_/g, " "));
    }
    return humanizeFeature(key);
  }
  function featureDefinition(name) {
    var key = String(name || "");
    if (FEATURE_DEFS[key]) return FEATURE_DEFS[key];
    if (key.indexOf("buildup_ratio_") === 0) {
      var c = key.slice("buildup_ratio_".length);
      var label = CATEGORY_LABELS[c] || c.replace(/_/g, " ");
      return "How busy news about " + label + " was over the last 7 days compared with its daily average over the 30 days before that. A value of 2 means about twice the usual daily coverage.";
    }
    if (key.indexOf("macro_") === 0) return humanizeFeature(key) + ": a macro-economic input taken from the latest value known at the end of the day.";
    if (key.indexOf("news_") === 0) return humanizeFeature(key) + ": a news-coverage input counted only from articles published before the day's cut-off.";
    return humanizeFeature(key) + ": an input the model used, measured only with information available at the end of the forecast day.";
  }
  function weightMagnitude(w, maxAbs) {
    var a = Math.abs(w);
    if (a < 0.0005) return "none";
    if (maxAbs && maxAbs > 0) {
      var rel = a / maxAbs;
      if (rel >= 0.66) return "strong";
      if (rel >= 0.33) return "moderate";
      return "small";
    }
    if (a >= 0.5) return "strong";
    if (a >= 0.2) return "moderate";
    return "small";
  }
  function interpretWeight(feature, weight, opts) {
    opts = opts || {};
    var w = toNum(weight);
    var target = TARGET_INFO[opts.target] || TARGET_INFO.high_volatility_7d;
    var def = featureDefinition(feature);
    if (w === null) return { direction: "unavailable", magnitude: "unavailable", text: def + " No weight was reported for this feature." };
    var mag = weightMagnitude(w, toNum(opts.maxAbs));
    var dir = w > 0.0005 || (w > 0 && mag !== "none") ? "positive" : (w < 0 ? "negative" : "zero");
    if (mag === "none") dir = "zero";
    var meaning;
    if (dir === "zero") {
      meaning = "The weight " + fmtSigned(w) + " is about zero, so this feature was associated with almost no change in the model's estimated probability of " + target.positive + ".";
    } else {
      meaning = "The weight " + fmtSigned(w) + " is a " + mag + " " + dir + " association: in this fitted model, higher values of this feature were associated with a " +
        (dir === "positive" ? "higher" : "lower") + " estimated probability of " + target.positive +
        ". Magnitude is judged relative to the largest weight shown. This describes an association inside the model, not a cause.";
    }
    return { direction: dir, magnitude: mag, text: def + " " + meaning };
  }

  /* ---------- static tooltip copy ---------- */
  var STATIC_TIPS = {
    "holding-rolling": { title: "Rolling period", text: "We imagine buying on the first day and selling after a set time, then repeat this starting on the next day, and the next, and so on. Because these periods start close together, they share many of the same days." },
    "holding-gain": { title: "Ended with a gain", text: "The share of periods in which the price at the end was higher than at the start. Periods that ended at the same or a lower price are not counted as gains." },
    "holding-median": { title: "Median return", text: "The middle result when all results are sorted from worst to best. Half of the periods did better and half did worse. Return is how much the price changed, as a percentage: +10% means $100 became $110, and \u221210% means $100 became $90." },
    "holding-extremes": { title: "Worst return", text: "The lowest result of all the periods, comparing the price at the start with the price at the end. The price may have dropped even further at some point in between." },
    "holding-best": { title: "Best return", text: "The highest result of all the periods, comparing the price at the start with the price at the end." },
    "holding-windows": { title: "Number of periods", text: "How many starting days were tested for this length of time. Recent days are left out when not enough time has passed since then to complete the period." },
    "learn-header": { title: "Start & Learn", text: "A five-step path for beginners: what investing is, why people invest, what matters, how it works, and guided practice with the Market Replay." },
    "cpi-basket": { title: "Same basket of goods", text: "What the same basket of everyday goods and services costs at the end of the 10-year period, compared with $1,000 at the start. It uses official US CPI-U inflation data (FRED series CPIAUCSL)." },
    "cpi-idle": { title: "Cash kept idle, on paper", text: "Cash left uninvested still shows $1,000 on paper after 10 years. The number does not change, but what it can buy does." },
    "cpi-real": { title: "Cash idle, real value", text: "What the idle $1,000 can actually buy at the end of the period, measured in starting-period prices. It falls when prices rise faster than cash grows." },
    "replay-header": { title: "Market Replay", text: "Step day by day through real daily closing prices with practice money. Place practice trades, then open the Day panel to see the context behind notable moves." },
    "wallet-portfolio": { title: "Portfolio value", text: "Your simulated practice balance: cash plus the current value of practice holdings, priced at that replay day's real closing prices. No real money is involved." },
    "wallet-cash": { title: "Cash", text: "Practice money that you have not invested yet and can still use to buy Bitcoin or Gold. The Holdings amount below it is the combined value of everything you have bought. Buying moves practice cash into holdings; selling moves it back." },
    "wallet-btc": { title: "Bitcoin (BTC)", text: "The large number is the final market price of one Bitcoin in US dollars on the selected replay day, from CoinGecko, followed by its change since the previous day. The You hold line shows how much Bitcoin you have in your practice portfolio on that day and what that amount is worth at this price." },
    "wallet-gold": { title: "Gold (XAU)", text: "The large number is the final market price of one troy ounce (oz) of Gold in US dollars on the selected replay day (Yahoo Finance GC=F), followed by its change since the previous day. A troy ounce is the unit used to weigh gold; it is about 31.1 grams. On weekends and holidays the last close is carried forward. The You hold line shows how much Gold you have in your practice portfolio on that day and what that amount is worth at this price." },
    "replay-base100": { title: "Base-100 chart", text: "Each line starts at 100 on 1 December 2026, so you can compare percentage growth of your practice portfolio, Bitcoin, and Gold on the same scale. 110 means 10% above the start." },
    "day-panel": { title: "Day panel", text: "Context for the current replay day, in two views. Summary lists notable moves with trusted-source news from the 24 hours before the close and nearby macro releases. Mini-Graph draws the move's links to news and macro releases by time and topic (temporal and contextual links). To ask a question, use the chat button at the bottom right." },
    "day-summary": { title: "Summary", text: "The day's closing price and notable moves, with trusted-source news published in the 24 hours before the close and nearby macro releases. Links show timing and context." },
    "day-graph": { title: "Mini-Graph", text: "A small knowledge graph for the latest notable move. Lines connect the move to news and macro releases by time and topic (temporal and contextual links). Select a node to read its details." },
    "day-buildup": { title: "7-day narrative buildup", text: "Looks at days -7 to -2 before a move and flags news categories whose coverage was clearly above their own 30-day average. It describes the news climate before the move, as context rather than a cause." },
    "archive-header": { title: "Year Archive", text: "Twelve months of price history: notable movements, macro releases, and a backtest explorer for a simple news-based rule." },
    "archive-base100": { title: "Month-end prices, base 100", text: "Bitcoin and Gold month-end closing prices rescaled to start at 100, so their percentage growth over the year can be compared directly." },
    "archive-months": { title: "Monthly change", text: "Pick a month to see how Bitcoin and Gold moved and which notable moves, news, and macro releases were recorded that month." },
    "archive-macro": { title: "Macro releases", text: "Official US macro series from FRED/ALFRED: the federal funds rate (DFF), consumer prices (CPIAUCSL), and the broad US dollar index (DTWEXBGS), shown as they were published at the time." },
    "archive-backtest": { title: "Backtest explorer", text: "Replays a simple rule on past data: buy at the next close after news in a chosen category and hold 5 trading days, compared with buy and hold. Past results do not predict future results." },
    "arch-header": { title: "Architecture", text: "The end-to-end pipeline: official data sources, batched ingestion into an anti-leakage SQLite store, a temporal knowledge graph, an explainable GraphRAG layer, and this web interface. Every step uses only information available at the time." },
    "wf-header": { title: "Walk-Forward Lab", text: "Tests simple models week by week: each week the model learns only from earlier data, then forecasts the next 7 days. Scores show how it did on past weeks it had not seen. " + EDU_NOTE },
    "wf-compare": { title: "Model comparison", text: "Compares two machine-learning models with a Naive Baseline across all out-of-sample weeks. Select any ? next to a metric or value for a plain-language reading of that number. " + EDU_NOTE },
    "wf-holdout": { title: "Latest 7-day holdout", text: "The most recent completed forecast week. Each model was trained only on earlier data, and its probability estimate is shown next to what actually happened. One week is a single example. " + EDU_NOTE },
    "wf-features": { title: "Feature weights", text: "The 10 inputs with the largest weights in Logistic Regression (L2), fitted on the training window of the latest fold. Weights show which inputs were associated with the model's estimates, not what drives price moves." },
    "wf-folds": { title: "Weekly out-of-sample folds", text: "One row per forecast week: the forecast day, the end of the 7-day window, how many training rows were available, the actual outcome, and each model's probability. Every fold trains only on earlier data, with a 7-day embargo." },
    "wf-origin": { title: "Out-of-sample week", text: "The forecast day (origin date) and the end of the 7-day window being forecast. The models never saw this week's outcome while training." },
    "wf-train-size": { title: "Training rows", text: "How many earlier daily rows the models learned from for this week. The window expands over time, and rows whose 7-day outcome was not yet known are left out (7-day embargo)." },
    "wf-actual": { title: "Actual outcome", text: "What really happened in the 7 days after the forecast day, judged from stored prices after the week ended." },
    "wf-fwd-return": { title: "7-day forward return", text: "The percentage price change from the forecast day's close to the close at the end of the 7-day window." },
    "wf-max-move": { title: "Largest daily move", text: "The biggest single-day percentage move (up or down) inside the 7-day window. The high-volatility target is 1 when this reaches the asset's threshold." },
    "wf-holdout-prob": { title: "Probability estimate", text: "The probability this model gave to the positive outcome before the week happened. At 0.5 or above, the class estimate is the positive outcome. " + EDU_NOTE },
    "wf-folds-count": { title: "Folds", text: "A fold is one forecast week. The models are retrained for each fold using only earlier data, then scored on that unseen week. More folds give a steadier picture of past performance." }
  };

  var METRIC_HEADERS = {
    brier_score: { title: "Brier Score", text: BRIER_WHAT + " Compare each model with the Naive Baseline in the same row." },
    brier_skill: { title: "Brier Skill", text: SKILL_WHAT },
    roc_auc: { title: "ROC-AUC", text: AUC_WHAT },
    accuracy: { title: "Accuracy", text: ACC_WHAT + " A model that always guesses the most common outcome can score high accuracy, so compare with the Naive Baseline." },
    accuracy_lift: { title: "Accuracy lift vs baseline", text: LIFT_WHAT }
  };
  var MODEL_TIPS = {
    logistic_l2: "A simple, transparent model that combines the input features with learned weights (L2 regularisation keeps weights from growing too large). Its weights are shown in the Feature weights section.",
    hist_gb_shallow: "A gradient-boosted tree model limited to shallow trees (depth 2). It can capture simple non-linear patterns, but its reasoning is harder to read than logistic regression.",
    naive_baseline: "The reference model: it ignores all features and always predicts the share of positive outcomes seen in the training data. A machine-learning model is only useful if it beats this simple reference."
  };

  var api = {
    EDU_NOTE: EDU_NOTE,
    STATIC_TIPS: STATIC_TIPS,
    METRIC_HEADERS: METRIC_HEADERS,
    MODEL_TIPS: MODEL_TIPS,
    TARGET_INFO: TARGET_INFO,
    FEATURE_DEFS: FEATURE_DEFS,
    toNum: toNum,
    aucBand: aucBand,
    interpretAuc: interpretAuc,
    interpretAccuracy: interpretAccuracy,
    interpretBrier: interpretBrier,
    interpretSkill: interpretSkill,
    interpretLift: interpretLift,
    featureDefinition: featureDefinition,
    featureLabel: featureLabel,
    humanizeFeature: humanizeFeature,
    interpretWeight: interpretWeight,
    weightMagnitude: weightMagnitude
  };

  if (typeof module === "object" && module.exports) module.exports = api;
  if (typeof document === "undefined") return;
  root.InvestLabTooltips = api;

  /* ======================= DOM behaviour ======================= */
  var tipEl = null, titleEl = null, bodyEl = null;
  var current = null;      // trigger button
  var pinned = false;      // opened by tap, click, or keyboard
  var hovering = false;
  var closeTimer = null;
  var uid = 0;

  function ensureTip() {
    if (tipEl) return;
    tipEl = document.createElement("div");
    tipEl.className = "tip-pop";
    tipEl.id = "tip-pop";
    tipEl.setAttribute("role", "tooltip");
    tipEl.hidden = true;
    titleEl = document.createElement("strong");
    titleEl.className = "tip-pop-title";
    bodyEl = document.createElement("span");
    bodyEl.className = "tip-pop-body";
    tipEl.appendChild(titleEl);
    tipEl.appendChild(bodyEl);
    tipEl.addEventListener("pointerenter", function (e) { if (e.pointerType === "mouse") { hovering = true; cancelClose(); } });
    tipEl.addEventListener("pointerleave", function (e) { if (e.pointerType === "mouse") { hovering = false; scheduleClose(); } });
    document.body.appendChild(tipEl);
  }

  function makeButton(label) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "tip-btn";
    b.textContent = "?";
    b.setAttribute("aria-label", "About " + label);
    b.setAttribute("aria-expanded", "false");
    b.setAttribute("aria-describedby", "tip-pop");
    return b;
  }

  function place() {
    if (!current || !tipEl || tipEl.hidden) return;
    var pad = 8, gap = 8;
    var vw = document.documentElement.clientWidth || window.innerWidth;
    var vh = window.innerHeight;
    tipEl.style.maxWidth = Math.min(340, vw - 2 * pad) + "px";
    tipEl.style.maxHeight = (vh - 2 * pad) + "px";
    var r = current.getBoundingClientRect();
    var tw = tipEl.offsetWidth, th = tipEl.offsetHeight;
    var left = r.left + r.width / 2 - tw / 2;
    left = Math.max(pad, Math.min(left, vw - tw - pad));
    var below = r.bottom + gap, above = r.top - gap - th;
    var top, side;
    if (below + th <= vh - pad) { top = below; side = "bottom"; }
    else if (above >= pad) { top = above; side = "top"; }
    else if (vh - r.bottom >= r.top) { top = Math.max(pad, Math.min(below, vh - th - pad)); side = "bottom"; }
    else { top = Math.max(pad, above); side = "top"; }
    top = Math.max(pad, Math.min(top, vh - th - pad));
    tipEl.style.left = Math.round(left) + "px";
    tipEl.style.top = Math.round(top) + "px";
    tipEl.setAttribute("data-side", side);
  }

  function open(btn, pin) {
    ensureTip();
    cancelClose();
    if (current && current !== btn) close();
    var content = btn.__tipContent ? btn.__tipContent() : { title: "", text: "" };
    titleEl.textContent = content.title || "";
    titleEl.hidden = !content.title;
    bodyEl.textContent = content.text || "";
    tipEl.hidden = false;
    current = btn;
    if (pin) pinned = true;
    btn.setAttribute("aria-expanded", "true");
    place();
  }

  function close() {
    cancelClose();
    if (current) current.setAttribute("aria-expanded", "false");
    current = null;
    pinned = false;
    hovering = false;
    if (tipEl) tipEl.hidden = true;
  }

  function cancelClose() { if (closeTimer) { clearTimeout(closeTimer); closeTimer = null; } }
  function scheduleClose() {
    cancelClose();
    closeTimer = setTimeout(function () {
      closeTimer = null;
      if (!pinned && !hovering) close();
    }, 180);
  }

  function wire(btn, contentFn) {
    btn.__tipContent = contentFn;
    btn.addEventListener("pointerenter", function (e) {
      if (e.pointerType !== "mouse") return;
      hovering = true;
      if (current === btn) { cancelClose(); return; }
      if (pinned) return;
      open(btn, false);
    });
    btn.addEventListener("pointerleave", function (e) {
      if (e.pointerType !== "mouse") return;
      hovering = false;
      if (current === btn) scheduleClose();
    });
    btn.addEventListener("focus", function () {
      var fv = true;
      try { fv = btn.matches(":focus-visible"); } catch (e) { fv = true; }
      if (fv) open(btn, true);
    });
    btn.addEventListener("blur", function () {
      if (current === btn && pinned) close();
    });
    btn.addEventListener("click", function (e) {
      e.preventDefault();
      e.stopPropagation();
      if (current === btn && pinned) { close(); return; }
      open(btn, true);
    });
    // Keep a tap on the trigger from toggling a parent <details> or <summary>.
    btn.addEventListener("pointerdown", function (e) { e.stopPropagation(); });
  }

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && current) {
      var btn = current;
      close();
      if (document.activeElement !== btn && btn.isConnected) btn.focus({ preventScroll: true });
    }
  });
  document.addEventListener("pointerdown", function (e) {
    if (!current) return;
    if (current.contains(e.target) || (tipEl && tipEl.contains(e.target))) return;
    close();
  }, true);
  window.addEventListener("resize", function () { if (current) place(); });
  window.addEventListener("scroll", function () {
    if (!current) return;
    if (!current.isConnected) { close(); return; }
    var r = current.getBoundingClientRect();
    if (r.bottom < 0 || r.top > window.innerHeight) { close(); return; }
    place();
  }, true);

  /* ---------- content resolvers ---------- */
  function modelKeyOf(el) {
    var card = el.closest("[data-wf-model]");
    return card ? card.getAttribute("data-wf-model") : null;
  }
  function baselineValue(metric) {
    var dd = document.querySelector('#wf-root .wf-model[data-wf-model="naive_baseline"] .wf-metric[data-wf-metric="' + metric + '"] dd');
    return dd ? dd.getAttribute("data-wf-value") : null;
  }
  function withNote(c) { return { title: c.title, text: c.text + " " + EDU_NOTE }; }

  function metricValueContent(dd) {
    var row = dd.closest(".wf-metric");
    var metric = row ? row.getAttribute("data-wf-metric") : "";
    var model = modelKeyOf(dd);
    var modelName = MODEL_LABELS[model] || "This model";
    var v = dd.getAttribute("data-wf-value");
    var res, title;
    if (metric === "roc_auc") { res = interpretAuc(v, { baseline: baselineValue("roc_auc"), model: model }); title = "ROC-AUC"; }
    else if (metric === "accuracy") { res = interpretAccuracy(v, baselineValue("accuracy"), model); title = "Accuracy"; }
    else if (metric === "brier_score") { res = interpretBrier(v, baselineValue("brier_score"), model); title = "Brier Score"; }
    else if (metric === "brier_skill") { res = interpretSkill(v, model); title = "Brier Skill"; }
    else if (metric === "accuracy_lift") { res = interpretLift(v, model); title = "Accuracy lift vs baseline"; }
    else { res = { text: "No explanation is available for this value." }; title = "Metric"; }
    return withNote({ title: modelName + " \u00b7 " + title, text: res.text });
  }

  function featureContent(row) {
    var name = row.getAttribute("data-feature") || "";
    var rows = Array.prototype.slice.call(row.parentElement ? row.parentElement.querySelectorAll(".fw-row[data-weight]") : []);
    var maxAbs = 0;
    rows.forEach(function (r) { var w = toNum(r.getAttribute("data-weight")); if (w !== null) maxAbs = Math.max(maxAbs, Math.abs(w)); });
    var target = row.getAttribute("data-target") || "high_volatility_7d";
    var res = interpretWeight(name, row.getAttribute("data-weight"), { maxAbs: maxAbs, target: target });
    return { title: featureLabel(name), text: res.text + " " + EDU_NOTE };
  }

  /* ---------- decoration ---------- */
  var STATIC_SELECTORS = [
    ["#view-learn .page-head h1", "learn-header"],
    ["#cpi-stats .stat:nth-child(1) .k", "cpi-basket"],
    ["#cpi-stats .stat:nth-child(2) .k", "cpi-idle"],
    ["#cpi-stats .stat:nth-child(3) .k", "cpi-real"],
    ["#view-replay .page-head h1", "replay-header"],
    ["#view-replay .replay-main .metrics .metric:nth-child(1) .k", "wallet-portfolio"],
    ["#view-replay .replay-main .metrics .metric:nth-child(2) .k", "wallet-cash"],
    ["#view-replay .replay-main .metrics .metric:nth-child(3) .k", "wallet-btc"],
    ["#view-replay .replay-main .metrics .metric:nth-child(4) .k", "wallet-gold"],
    ["#view-replay .replay-main .card-head h3", "replay-base100"],
    ["#day-panel .card-head h2", "day-panel"],
    ["#view-archive .page-head h1", "archive-header"],
    ["#archive-chart-title", "archive-base100"],
    ["#view-archive .card-head h3", "archive-months", null, "Monthly change"],
    ["#view-archive .card-head h3", "archive-macro", null, "Macro releases"],
    ["#view-archive .card-head h3", "archive-backtest", null, "Backtest explorer"],
    ["#view-architecture .page-head h1", "arch-header"],
    ["#view-walk-forward .page-head h1", "wf-header"]
  ];

  function attach(host, key, contentFn, label, where) {
    if (!host) return;
    var marker = "tip-" + key;
    var parent = where === "after" ? host.parentElement : host;
    if (!parent) return;
    var existing = where === "after" ? (host.nextElementSibling && host.nextElementSibling.classList.contains(marker) ? host.nextElementSibling : null) : host.querySelector(":scope > ." + marker);
    if (existing) return;
    var b = makeButton(label);
    b.classList.add(marker);
    b.setAttribute("data-tip", key);
    wire(b, contentFn);
    if (where === "after") host.insertAdjacentElement("afterend", b);
    else {
      // Keep the trigger beside the label text when the host has a block hint line.
      var hint = host.querySelector(":scope > .wf-hint");
      if (hint) host.insertBefore(b, hint);
      else host.appendChild(b);
    }
  }

  function staticDecorate() {
    STATIC_SELECTORS.forEach(function (s) {
      var nodes = document.querySelectorAll(s[0]);
      for (var i = 0; i < nodes.length; i++) {
        var el = nodes[i];
        if (s[3] && el.textContent.indexOf(s[3]) !== 0) continue;
        var tip = STATIC_TIPS[s[1]];
        if (!tip) continue;
        attach(el, s[1], (function (t) { return function () { return t; }; })(tip), tip.title, s[2]);
      }
    });
  }

  function dynamicDecorate() {
    document.querySelectorAll("#view-learn .lesson #holding-periods #holding-periods-more [data-hp-tip]").forEach(function (el) {
      var key = el.getAttribute("data-hp-tip");
      var tip = STATIC_TIPS[key];
      if (tip) attach(el, key, function () { return tip; }, tip.title);
    });
    // v1.3: daily agent advice badges carry their own one-sentence reason.
    document.querySelectorAll("button.advice-tip[data-advice-reason]").forEach(function (btn) {
      if (btn.__tipContent) return;
      wire(btn, function () {
        return { title: btn.getAttribute("data-advice-label") || "Agent advice", text: btn.getAttribute("data-advice-reason") || "" };
      });
    });
    // 7-day narrative buildup (rendered dynamically in Summary and Mini-Graph details).
    document.querySelectorAll(".buildup-title, .buildup-none").forEach(function (el) {
      attach(el, "day-buildup", function () { return STATIC_TIPS["day-buildup"]; }, STATIC_TIPS["day-buildup"].title);
    });
    var wf = document.getElementById("wf-root");
    if (!wf) return;
    wf.querySelectorAll("[data-wf-target]").forEach(function (chip) {
      var k = chip.getAttribute("data-wf-target");
      var info = TARGET_INFO[k];
      if (!info) return;
      attach(chip, "target-" + k, function () { return withNote({ title: info.label, text: info.text }); }, info.label, "after");
    });
    [["#wf-compare-title", "wf-compare"], ["#wf-holdout-title", "wf-holdout"], ["#wf-features-title", "wf-features"]].forEach(function (p) {
      var el = wf.querySelector(p[0]);
      if (el) attach(el, p[1], function () { return STATIC_TIPS[p[1]]; }, STATIC_TIPS[p[1]].title);
    });
    var folds = wf.querySelector("#wf-folds > summary");
    if (folds) attach(folds, "wf-folds", function () { return STATIC_TIPS["wf-folds"]; }, STATIC_TIPS["wf-folds"].title);
    var cap = wf.querySelector("#wf-compare-title + .caption");
    if (cap) attach(cap, "wf-folds-count", function () { return STATIC_TIPS["wf-folds-count"]; }, "Folds");
    wf.querySelectorAll(".wf-model[data-wf-model] > h3, .wf-holdout-model[data-wf-model] > h4").forEach(function (h) {
      var k = modelKeyOf(h);
      if (!MODEL_TIPS[k]) return;
      attach(h, "model-" + k, function () { return withNote({ title: MODEL_LABELS[k], text: MODEL_TIPS[k] }); }, MODEL_LABELS[k]);
    });
    wf.querySelectorAll(".wf-metric[data-wf-metric]").forEach(function (row) {
      var m = row.getAttribute("data-wf-metric");
      var dt = row.querySelector("dt"), dd = row.querySelector("dd");
      var head = METRIC_HEADERS[m];
      if (dt && head) attach(dt, "metric-" + m, function () { return withNote(head); }, head.title);
      if (dd && head) {
        var model = MODEL_LABELS[modelKeyOf(dd)] || "model";
        attach(dd, "value-" + m, function () { return metricValueContent(dd); }, head.title + " for " + model);
      }
    });
    wf.querySelectorAll(".wf-holdout-head [data-tip-key]").forEach(function (el) {
      var key = el.getAttribute("data-tip-key");
      if (STATIC_TIPS[key]) attach(el, key, function () { return STATIC_TIPS[key]; }, STATIC_TIPS[key].title);
    });
    wf.querySelectorAll(".wf-holdout-model .wf-prob").forEach(function (el) {
      attach(el, "wf-holdout-prob", function () { return STATIC_TIPS["wf-holdout-prob"]; }, "probability estimate");
    });
    wf.querySelectorAll(".fw-row[data-feature]").forEach(function (row) {
      var label = row.querySelector(".fw-label");
      if (label) attach(label, "feature", function () { return featureContent(row); }, featureLabel(row.getAttribute("data-feature")));
    });
  }

  var scheduled = false;
  function decorateAll() {
    scheduled = false;
    if (current && !current.isConnected) close();
    staticDecorate();
    dynamicDecorate();
  }
  function schedule() {
    if (scheduled) return;
    scheduled = true;
    (window.requestAnimationFrame || window.setTimeout)(decorateAll);
  }

  function start() {
    ensureTip();
    decorateAll();
    new MutationObserver(schedule).observe(document.body, { childList: true, subtree: true });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})(typeof globalThis !== "undefined" ? globalThis : this);
