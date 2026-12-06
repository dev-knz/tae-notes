"""Camada de retrocompatibilidade para `mdnotes.drawing.view`, `commands`, `minimap` e `popovers`.

A implementação modularizada reside no subpacote `mdnotes/drawing/`.
"""

from __future__ import annotations

from . import storage
from .drawing.commands import (
    _ImageChangeCommand,
    _ImageTransformCommand,
    _PageInsertCommand,
    _PageRemoveCommand,
    _StrokeChangeCommand,
    _StrokeColorCommand,
    _StrokeGeometryCommand,
)
from .drawing.minimap import InfiniteMinimap
from .drawing.popovers import (
    BACKGROUND_LABELS,
    PageStylePopover,
    _ColorSlotButton,
    _color_wheel_icon,
    _pen_dropdown_icon,
    _swatch_icon,
    _theme_paper_swatch_icon,
    _widget_contains_global,
    _width_icon,
)
from .drawing.view import (
    AUTOSAVE_DEBOUNCE_MS,
    COLOR_LABELS,
    COLOR_PALETTE_KEY,
    DEFAULT_PAPER_COLOR_KEY,
    PEN_SETTINGS_KEY,
    STROKES_CLIPBOARD_MIME,
    DrawingView,
    _AsyncSaveWorker,
    _DrawingSaveSnapshot,
    _SaveRevisionTracker,
    _SaveWorkerSignals,
)

__all__ = [
    "AUTOSAVE_DEBOUNCE_MS",
    "BACKGROUND_LABELS",
    "COLOR_LABELS",
    "COLOR_PALETTE_KEY",
    "DEFAULT_PAPER_COLOR_KEY",
    "PEN_SETTINGS_KEY",
    "STROKES_CLIPBOARD_MIME",
    "DrawingView",
    "InfiniteMinimap",
    "PageStylePopover",
    "_AsyncSaveWorker",
    "_ColorSlotButton",
    "_DrawingSaveSnapshot",
    "_ImageChangeCommand",
    "_ImageTransformCommand",
    "_PageInsertCommand",
    "_PageRemoveCommand",
    "_SaveRevisionTracker",
    "_SaveWorkerSignals",
    "_StrokeChangeCommand",
    "_StrokeColorCommand",
    "_StrokeGeometryCommand",
    "_color_wheel_icon",
    "_pen_dropdown_icon",
    "_swatch_icon",
    "_theme_paper_swatch_icon",
    "_widget_contains_global",
    "_width_icon",
    "storage",
]
