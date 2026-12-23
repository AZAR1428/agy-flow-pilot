#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Flow Pilot backend package: modular telemetry engine, transport, views, and SSE/peer services."""

from __future__ import annotations

from pathlib import Path

from .tunables import TUNABLES, Tunables

DEFAULT_APP_VERSION = "4.1.3"


def read_app_version() -> str:
    """Read single-source version from repo root VERSION with safe fallback."""
    try:
        repo_root = Path(__file__).resolve().parent.parent.parent.parent
        ver_path = repo_root / "VERSION"
        if ver_path.is_file():
            raw = ver_path.read_text(encoding="utf-8").strip()
            if raw:
                return raw
    except OSError:
        pass
    return DEFAULT_APP_VERSION


__all__ = ["DEFAULT_APP_VERSION", "TUNABLES", "Tunables", "read_app_version"]
