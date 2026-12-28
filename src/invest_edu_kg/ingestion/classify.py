"""Deterministic multi-category article classification and trusted-source filtering (Decision 6)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from invest_edu_kg.config import match_trusted_source


@dataclass(frozen=True)
class ClassificationResult:
    primary_category: str
    categories: list[str]
    matched_terms: list[str]
    terms_by_category: dict[str, list[str]]
    trust_tier: int
    matched_domain: str


def _contains_term(text_lower: str, term: str) -> bool:
    t = term.strip().lower()
    if not t:
        return False
    if len(t) <= 4 and t.isalpha():
        return re.search(rf"\b{re.escape(t)}\b", text_lower) is not None
    return t in text_lower


def classify_article(
    *,
    title: str,
    url: str,
    domain: str | None,
    trusted_config: dict[str, Any],
    categories_config: dict[str, Any],
    preferred_category: str | None = None,
) -> ClassificationResult | None:
    """Filter an article by trusted-sources allowlist and collect ALL matching categories.

    Returns None if the source is untrusted or no category matches.
    """
    trust_match = match_trusted_source(domain or url, trusted_config)
    if trust_match is None and domain:
        trust_match = match_trusted_source(url, trusted_config)
    if trust_match is None:
        return None

    trust_tier, matched_domain = trust_match
    title_lower = (title or "").lower()
    if not title_lower.strip():
        return None

    categories = categories_config.get("categories", {})
    priority = list(categories_config.get("priority_order", categories.keys()))

    matched_cats: list[str] = []
    terms_by_cat: dict[str, list[str]] = {}
    all_terms: set[str] = set()

    for cat in priority:
        spec = categories.get(cat)
        if not spec:
            continue
        excludes = spec.get("exclude_keywords") or []
        if any(_contains_term(title_lower, ex) for ex in excludes):
            continue
        includes = spec.get("include_keywords") or []
        matched = sorted({kw for kw in includes if _contains_term(title_lower, kw)})
        if matched:
            matched_cats.append(cat)
            terms_by_cat[cat] = matched
            all_terms.update(matched)

    if not matched_cats:
        return None

    return ClassificationResult(
        primary_category=matched_cats[0],
        categories=matched_cats,
        matched_terms=sorted(all_terms),
        terms_by_category=terms_by_cat,
        trust_tier=trust_tier,
        matched_domain=matched_domain,
    )
