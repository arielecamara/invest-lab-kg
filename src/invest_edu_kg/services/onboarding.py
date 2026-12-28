"""Five-step learning path, plain-English glossary, and educational boundary content."""

from __future__ import annotations

from typing import Any

from invest_edu_kg.compliance import (
    EDUCATIONAL_DISCLAIMER,
    FRED_ATTRIBUTION_TEXT,
    FRED_TERMS_URL,
)


def get_onboarding_payload() -> dict[str, Any]:
    """Return Tab 1 (Start & Learn) 5-step learning path, glossary, and boundary."""
    return {
        "steps": [
            {
                "step_id": "step_1_what_is_investing",
                "order": 1,
                "title": "1. What Is Investing?",
                "summary": "Investing, saving, and speculating are different activities with different goals, time horizons, and risks.",
                "body": (
                    "Investing means committing money to an asset today in the expectation that it may grow in value "
                    "or generate income over time, while accepting that its price can fall as well as rise. "
                    "When you invest, you typically become the owner of something: for example, a quantity of gold, "
                    "units of a fund, or units of a digital asset such as Bitcoin."
                ),
                "points": [
                    {
                        "heading": "Investing vs. saving",
                        "text": (
                            "Saving usually means keeping money in cash or a deposit account for short-term needs and "
                            "emergencies. It is generally low risk and easy to access, but inflation can slowly reduce "
                            "what that cash can buy. Investing accepts price fluctuations in exchange for the possibility "
                            "of longer-term growth."
                        ),
                    },
                    {
                        "heading": "Investing vs. speculating",
                        "text": (
                            "Speculating means trying to profit from short-term price swings, often with frequent trading "
                            "or leverage. It relies heavily on timing and tends to carry a higher chance of large losses."
                        ),
                    },
                    {
                        "heading": "Asset ownership",
                        "text": (
                            "Owning an asset means you benefit if its value rises, but you also bear the loss if its value "
                            "falls. Ownership does not guarantee any return."
                        ),
                    },
                    {
                        "heading": "Time and risk",
                        "text": (
                            "Longer holding periods give prices more time to recover from falls, but they do not remove "
                            "risk. Every investment involves uncertainty, and past performance never guarantees future results."
                        ),
                    },
                ],
                "action_tab": None,
                "action_label": None,
            },
            {
                "step_id": "step_2_why_invest",
                "order": 2,
                "title": "2. Why Invest?",
                "summary": "Inflation erodes purchasing power; compounding can work over long periods, but returns are never guaranteed.",
                "body": (
                    "Many people invest because money kept in cash can lose purchasing power over time when prices of "
                    "goods and services rise (inflation). Investing is one way people try to preserve or grow purchasing "
                    "power over the long term, accepting risk in return."
                ),
                "points": [
                    {
                        "heading": "Inflation and purchasing power",
                        "text": (
                            "If prices rise by 3% in a year, the same amount of cash buys about 3% fewer goods and services. "
                            "Purchasing power is what your money can actually buy, not just the number on the account."
                        ),
                    },
                    {
                        "heading": "Compounding",
                        "text": (
                            "Compounding means that gains (or losses) are calculated on earlier gains (or losses) as well as "
                            "on the original amount. Over long periods this effect can be large in either direction."
                        ),
                    },
                ],
                "example": {
                    "label": "Hypothetical mathematical illustration only — not a forecast, promise, or guarantee.",
                    "text": (
                        "Suppose $1,000 grew at a constant 5% per year. After one year it would be $1,050.00; after two "
                        "years $1,102.50 (5% of $1,050, not of $1,000); and after ten years about $1,628.89. "
                        "If prices rose 3% per year over the same ten years, $1,000 of cash would buy only about "
                        "$744 worth of today's goods. Real investment returns are not constant, can be negative, "
                        "and costs and taxes would reduce results."
                    ),
                },
                "action_tab": None,
                "action_label": None,
            },
            {
                "step_id": "step_3_what_matters",
                "order": 3,
                "title": "3. What Matters When Investing?",
                "summary": "Macro conditions, liquidity, valuation, horizon, risk, diversification, costs, taxes, and behaviour all matter.",
                "body": (
                    "No single factor explains how an investment behaves. The topics below are the main ideas beginners "
                    "meet, including the macroeconomic series stored in this lab's Knowledge Graph."
                ),
                "points": [
                    {
                        "heading": "Inflation (CPIAUCSL)",
                        "text": (
                            "The Consumer Price Index for All Urban Consumers (FRED series CPIAUCSL) measures how consumer "
                            "prices change over time. Higher inflation reduces purchasing power and can influence asset prices."
                        ),
                    },
                    {
                        "heading": "Interest rates (DFF)",
                        "text": (
                            "The Effective Federal Funds Rate (FRED series DFF) reflects short-term US interest rates. "
                            "Higher rates make cash and bonds relatively more attractive and can weigh on assets that pay no income."
                        ),
                    },
                    {
                        "heading": "USD strength (DTWEXBGS) and EUR/USD currency risk",
                        "text": (
                            "The Nominal Broad US Dollar Index (FRED series DTWEXBGS) tracks the US dollar against a basket "
                            "of currencies. Gold and Bitcoin are priced in US dollars, so for euro-based investors the EUR/USD "
                            "exchange rate also affects returns measured in euros: a weaker dollar reduces the euro value of a "
                            "dollar-priced asset even if its dollar price is unchanged. EUR/USD and ECB data are a planned "
                            "future extension of this lab and are not included in the current dataset."
                        ),
                    },
                    {
                        "heading": "Liquidity",
                        "text": (
                            "Liquidity describes how quickly an asset can be bought or sold without moving its price much. "
                            "Less liquid markets can have wider price gaps and higher costs."
                        ),
                    },
                    {
                        "heading": "Price vs. value",
                        "text": (
                            "Price is what the market currently pays. Value is an estimate of what an asset is worth based on "
                            "fundamentals. Price and value can differ for long periods."
                        ),
                    },
                    {
                        "heading": "Time horizon",
                        "text": (
                            "Time horizon is how long you expect to keep money invested. Money needed soon is usually kept "
                            "in safer, more liquid places."
                        ),
                    },
                    {
                        "heading": "Risk and volatility",
                        "text": (
                            "Risk includes the possibility of losing money. Volatility measures how much prices swing up and "
                            "down; high volatility means larger and more frequent moves in both directions."
                        ),
                    },
                    {
                        "heading": "Diversification",
                        "text": (
                            "Diversification means spreading money across different assets so that a fall in one has a smaller "
                            "effect on the whole. It reduces concentration risk but does not eliminate market risk."
                        ),
                    },
                    {
                        "heading": "Costs, fees, and spread",
                        "text": (
                            "Trading fees, fund fees, and the spread (the gap between buy and sell prices) reduce returns. "
                            "Small costs compound over time, just like returns."
                        ),
                    },
                    {
                        "heading": "Taxes (general overview, not tax advice)",
                        "text": (
                            "In many countries, investment gains or income may be taxed, and rules differ by country and "
                            "personal situation. This is a general overview only and not tax advice; consult official sources "
                            "or a qualified tax professional for your situation."
                        ),
                    },
                    {
                        "heading": "Emotional biases (FOMO and panic selling)",
                        "text": (
                            "FOMO (fear of missing out) can push people to buy after prices have already risen sharply, and "
                            "panic selling can push them to sell after sharp falls. Recognising these biases helps you make "
                            "calmer, rule-based decisions."
                        ),
                    },
                ],
                "action_tab": "explorer",
                "action_label": "See macro releases in the GraphRAG Explorer",
            },
            {
                "step_id": "step_4_how_investing_works",
                "order": 4,
                "title": "4. How Investing Works",
                "summary": "Compare Gold (XAU) and Bitcoin (BTC), read price moves, and study news and macro context without confusing correlation with causation.",
                "body": (
                    "This lab uses two contrasting assets: Gold (XAU), a traditional commodity often watched during inflation "
                    "or geopolitical stress, and Bitcoin (BTC), a high-volatility digital asset sensitive to regulation, "
                    "fund flows, and market incidents."
                ),
                "points": [
                    {
                        "heading": "Gold (XAU) vs. Bitcoin (BTC)",
                        "text": (
                            "Gold has a long history and has historically shown lower daily volatility. Bitcoin trades around "
                            "the clock and has historically shown much larger daily swings. In this lab a notable move is a "
                            "daily change of at least 1.5% for Gold or 5.0% for Bitcoin."
                        ),
                    },
                    {
                        "heading": "Reading price moves",
                        "text": (
                            "A daily return compares one closing price with the previous one. Indexed charts (starting at 100) "
                            "make it easier to compare the relative growth and swings of two assets with very different prices."
                        ),
                    },
                    {
                        "heading": "News and macro context in the Knowledge Graph",
                        "text": (
                            "For each notable PriceMovement, the Knowledge Graph links trusted-source NewsArticles and "
                            "ALFRED-vintaged MacroObservations that were published or released before the move ended. Read these "
                            "critically: check the source, the publication time, and whether several explanations are possible."
                        ),
                    },
                    {
                        "heading": "Correlation is not causation",
                        "text": (
                            "An article or macro release that appears shortly before a price move is associated with it in time. "
                            "That timing does not prove that it caused the move; other events or chance may explain it."
                        ),
                    },
                ],
                "action_tab": "explorer",
                "action_label": "Open GraphRAG Explorer",
            },
            {
                "step_id": "step_5_guided_practice",
                "order": 5,
                "title": "5. Guided Practice",
                "summary": "Put the ideas into practice with a fictional balance in the Paper Portfolio.",
                "body": (
                    "You have covered what investing is, why people invest, what matters when investing, and how to read "
                    "price moves and context critically. Now practise with fictional money: choose a simulated starting "
                    "balance, place simulated BUY and SELL trades in Gold (XAU) and Bitcoin (BTC), and watch how the "
                    "Learning Coach explains concepts such as average entry price, concentration, and cash buffers. "
                    "Afterwards, try the 'Why Did It Move?' and 'Test an Idea' tabs."
                ),
                "points": [
                    {
                        "heading": "Suggested practice",
                        "text": (
                            "Start with the default simulated balance, make a small simulated buy, compare the asset's "
                            "price history, and notice how the Learning Coach text changes after each simulated trade."
                        ),
                    },
                ],
                "action_tab": "portfolio",
                "action_label": "Start Guided Practice in Paper Portfolio",
            },
        ],
        "learning_path": {
            "title": "5-Step Learning Path",
            "total_steps": 5,
            "interactive": True,
            "navigation": ["step_selector", "previous", "next"],
        },
        "glossary": [
            {
                "term": "Simulated Balance",
                "definition": (
                    "Fictional money in your local paper portfolio. It lets you practice sizing positions "
                    "and tracking gains or losses against real historical market prices with zero real-money risk."
                ),
            },
            {
                "term": "Knowledge Graph",
                "definition": (
                    "A structured network of connected entities—Assets, PriceMovements, NewsArticles, "
                    "MacroObservations, and Sources—where each edge records an explicit, inspectable relationship."
                ),
            },
            {
                "term": "Anti-Leakage",
                "definition": (
                    "A strict point-in-time rule ensuring the app never uses information from the future. "
                    "News links require published_at_utc <= movement end, macro releases use their release "
                    "timestamp, and backtests execute signals strictly on the next trading day (D+1)."
                ),
            },
            {
                "term": "Deterministic",
                "definition": (
                    "Given the same database and parameters, the retrieval, ranking, explanation templates, "
                    "and backtest math always produce the exact same output—no hidden randomness or invented facts."
                ),
            },
            {
                "term": "ALFRED Macro Vintage",
                "definition": (
                    "ArchivaL Federal Reserve Economic Data vintage timestamps (realtime_start and realtime_end) "
                    "showing the exact historical version of an economic indicator (such as CPI or Fed Funds Rate) "
                    "that was actually available at a given point in time, before later revisions."
                ),
            },
        ],
        "educational_boundary": {
            "what_this_app_does": [
                "Provides a 100% educational sandbox with fictional money and real historical daily prices for Gold (XAU) and Bitcoin (BTC).",
                "Links notable price movements to dated, trusted-source news articles and FRED/ALFRED macroeconomic releases with clickable citations.",
                "Demonstrates transparent, deterministic GraphRAG explanations and strict anti-leakage walk-forward backtesting.",
                "Clearly distinguishes temporal association (timing and context) from proven cause and effect.",
            ],
            "what_this_app_never_does": [
                "Never executes real-money trades, connects to brokers, or handles deposits or payments.",
                "Never gives personalized investment advice, buy/sell recommendations, or suitability profiling.",
                "Never claims guaranteed predictions or presents small-sample backtests as future performance.",
                "Never invents unsourced explanations or hides missing data when no news was recorded in a window.",
            ],
        },
        "disclaimer": EDUCATIONAL_DISCLAIMER,
        "fred_attribution": {
            "text": FRED_ATTRIBUTION_TEXT,
            "url": FRED_TERMS_URL,
        },
    }
