"""Configuration and path helpers for invest-edu-kg."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml


# Chat decision thresholds around 0.5: both models >= 0.55 -> Buy;
# both models <= 0.45 -> Sell; otherwise Wait.
CHAT_DECISION_MARGIN = 0.05


def _parse_bool_env(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_float_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def find_project_root() -> Path:
    """Locate repository root containing pyproject.toml and config/."""
    env_root = os.environ.get("INVEST_EDU_KG_ROOT")
    if env_root:
        return Path(env_root).resolve()
    here = Path(__file__).resolve()
    for parent in (here.parent, *here.parents):
        if (parent / "pyproject.toml").exists() and (parent / "config").exists():
            return parent
    return Path.cwd().resolve()


@dataclass(frozen=True)
class Settings:
    project_root: Path
    config_dir: Path
    data_dir: Path
    sqlite_path: Path
    cache_dir: Path
    graph_path: Path
    neo4j_export_dir: Path
    coingecko_demo_api_key: str | None
    fred_api_key: str | None
    paper_portfolio_db_path: Path | None = None
    wallet_initial_balance: float = 10000.0
    wallet_currency: str = "USD"
    llm_synthesis_enabled: bool = False
    llm_provider: str | None = None
    llm_model: str | None = None
    llm_api_key: str | None = None
    llm_api_base: str | None = None
    enable_phase2_tip_check: bool = False

    def resolved_paper_db_path(self) -> Path:
        if self.paper_portfolio_db_path is not None:
            return self.paper_portfolio_db_path
        return (self.data_dir / "sqlite" / "paper_portfolio.db").resolve()

    def ensure_data_dirs(self) -> None:
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self.resolved_paper_db_path().parent.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.graph_path.parent.mkdir(parents=True, exist_ok=True)
        self.neo4j_export_dir.mkdir(parents=True, exist_ok=True)


def load_settings(project_root: Path | None = None) -> Settings:
    root = (project_root or find_project_root()).resolve()
    data_dir = Path(os.environ.get("INVEST_EDU_KG_DATA_DIR", root / "data")).resolve()
    sqlite_path = Path(
        os.environ.get("INVEST_EDU_KG_DB_PATH", data_dir / "sqlite" / "invest_edu.db")
    ).resolve()
    paper_db_path = Path(
        os.environ.get(
            "INVEST_EDU_KG_PAPER_DB_PATH",
            data_dir / "sqlite" / "paper_portfolio.db",
        )
    ).resolve()
    graph_path = Path(
        os.environ.get("INVEST_EDU_KG_GRAPH_PATH", data_dir / "graph" / "kg.json")
    ).resolve()
    neo4j_export_dir = Path(
        os.environ.get("INVEST_EDU_KG_NEO4J_DIR", data_dir / "exports" / "neo4j")
    ).resolve()
    return Settings(
        project_root=root,
        config_dir=root / "config",
        data_dir=data_dir,
        sqlite_path=sqlite_path,
        paper_portfolio_db_path=paper_db_path,
        cache_dir=data_dir / "cache",
        graph_path=graph_path,
        neo4j_export_dir=neo4j_export_dir,
        coingecko_demo_api_key=os.environ.get("COINGECKO_DEMO_API_KEY") or None,
        fred_api_key=os.environ.get("FRED_API_KEY") or None,
        wallet_initial_balance=_parse_float_env("WALLET_INITIAL_BALANCE", 10000.0),
        wallet_currency=(os.environ.get("WALLET_CURRENCY") or "USD").strip().upper(),
        llm_synthesis_enabled=_parse_bool_env("LLM_SYNTHESIS_ENABLED", False),
        llm_provider=(os.environ.get("LLM_PROVIDER") or "").strip() or None,
        llm_model=(os.environ.get("LLM_MODEL") or "").strip() or None,
        llm_api_key=(os.environ.get("LLM_API_KEY") or "").strip() or None,
        llm_api_base=(os.environ.get("LLM_API_BASE") or "").strip() or None,
        enable_phase2_tip_check=_parse_bool_env("ENABLE_PHASE2_TIP_CHECK", False),
    )


def load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Expected mapping in {path}")
    return data


def load_pipeline_config(config_dir: Path) -> dict[str, Any]:
    return load_yaml(config_dir / "pipeline.yaml")


def load_trusted_sources(config_dir: Path) -> dict[str, Any]:
    return load_yaml(config_dir / "trusted_sources.yaml")


def load_event_categories(config_dir: Path) -> dict[str, Any]:
    return load_yaml(config_dir / "event_categories.yaml")


def load_macro_series(config_dir: Path) -> dict[str, Any]:
    return load_yaml(config_dir / "macro_series.yaml")


def load_backtest_config(config_dir: Path) -> dict[str, Any]:
    return load_yaml(config_dir / "backtest.yaml")


def load_rss_feeds(config_dir: Path) -> dict[str, Any]:
    """Load Phase 4 official RSS feed registry (config/rss_feeds.yaml)."""
    return load_yaml(config_dir / "rss_feeds.yaml")


def extract_domain(url_or_domain: str) -> str:
    """Normalise a URL or bare domain to lowercase host without leading www."""
    text = (url_or_domain or "").strip().lower()
    if "://" in text:
        host = urlparse(text).hostname or ""
    else:
        host = text.split("/")[0].split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    return host


def match_trusted_source(
    url_or_domain: str, trusted_config: dict[str, Any]
) -> tuple[int, str] | None:
    """Return (tier, matched_domain) if url_or_domain is in the allowlist, else None."""
    host = extract_domain(url_or_domain)
    if not host:
        return None
    tiers = trusted_config.get("tiers", {})
    for tier_key in sorted(tiers.keys(), key=lambda x: int(x)):
        tier_num = int(tier_key)
        for allowed in tiers[tier_key].get("domains", []):
            allowed_norm = allowed.strip().lower()
            if host == allowed_norm or host.endswith("." + allowed_norm):
                return tier_num, allowed_norm
    return None
