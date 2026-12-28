"""Phase 2 optional plugin protocol (disabled by default via feature flags)."""

from __future__ import annotations

from typing import Any, Protocol

from fastapi import APIRouter


class Plugin(Protocol):
    name: str
    flag: str

    def router(self) -> APIRouter: ...

    def ui_tab(self) -> dict[str, Any]: ...


def load_enabled_plugins(enable_tip_check: bool = False) -> list[Plugin]:
    """Return enabled plugins. In Phase 2 MVP preview, Check a Tip stays disabled by default."""
    if not enable_tip_check:
        return []
    return []
