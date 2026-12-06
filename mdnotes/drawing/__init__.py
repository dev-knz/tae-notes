"""Subpacote modularizado do canvas vetorial e da visualização de desenho (`.taedraw`)."""

from __future__ import annotations

from .tiles import (
    PATTERN_SPACING,
    _PATTERN_TILE_CACHE,
    clear_pattern_tile_cache,
    pattern_tile_pixmap,
)

__all__ = [
    "PATTERN_SPACING",
    "_PATTERN_TILE_CACHE",
    "clear_pattern_tile_cache",
    "pattern_tile_pixmap",
]
