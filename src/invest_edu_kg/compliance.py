"""Mandatory educational compliance and attribution notices."""

from __future__ import annotations

EDUCATIONAL_DISCLAIMER = (
    "Educational simulation only (EU MiFID II / MAR / AFM educational boundary). "
    "All balances and trades are 100% fictional with zero real-money execution, "
    "zero personalized investment advice, and zero guaranteed predictions. "
    "Links between news, macro releases, and price movements show timing and context, not proven cause."
)

BACKTEST_DISCLAIMER = (
    "Experimental historical analysis on a small 12-month sample. "
    "Past patterns do not guarantee future results, and no strategy shown here is investment advice. "
    + EDUCATIONAL_DISCLAIMER
)

FRED_ATTRIBUTION_TEXT = (
    "This product uses the FRED® API but is not endorsed or certified by the "
    "Federal Reserve Bank of St. Louis."
)

FRED_TERMS_URL = "https://fred.stlouisfed.org/docs/api/terms_of_use.html"


def compliance_payload() -> dict[str, str]:
    return {
        "educational_disclaimer": EDUCATIONAL_DISCLAIMER,
        "backtest_disclaimer": BACKTEST_DISCLAIMER,
        "fred_attribution_text": FRED_ATTRIBUTION_TEXT,
        "fred_terms_url": FRED_TERMS_URL,
    }
