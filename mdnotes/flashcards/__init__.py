"""Pacote de Flashcards com repetição espaçada (SM-2) e persistência SQLite local."""

from __future__ import annotations

from .browser import (
    CardBrowserWidget,
    format_next_review,
    summarize_one_line,
)
from .formatting import (
    has_card_formatting,
    render_card_html,
    strip_card_formatting,
)
from .overlay import FlashcardModalOverlay
from .scheduler import (
    CARD_STATES,
    DEFAULT_EASE_FACTOR,
    EASY_INTERVAL_DAYS,
    GRADUATING_INTERVAL_DAYS,
    LEARNING_STEPS_MINUTES,
    MIN_EASE_FACTOR,
    RATING_LABELS,
    RELEARNING_STEPS_MINUTES,
    STATE_LEARNING,
    STATE_NEW,
    STATE_RELEARNING,
    STATE_REVIEW,
    Rating,
    ScheduleState,
    format_interval,
    preview_intervals,
    schedule_card,
)
from .store import (
    DB_FILENAME,
    MEDIA_DIR_NAME,
    METADATA_DIR_NAME,
    SUPPORTED_IMAGE_EXTENSIONS,
    Card,
    Deck,
    DeckReviewSummary,
    FlashcardStore,
    FlashcardStoreError,
)
from .widget import FlashcardsWidget

__all__ = [
    "CARD_STATES",
    "DB_FILENAME",
    "DEFAULT_EASE_FACTOR",
    "EASY_INTERVAL_DAYS",
    "GRADUATING_INTERVAL_DAYS",
    "LEARNING_STEPS_MINUTES",
    "MEDIA_DIR_NAME",
    "METADATA_DIR_NAME",
    "MIN_EASE_FACTOR",
    "RATING_LABELS",
    "RELEARNING_STEPS_MINUTES",
    "STATE_LEARNING",
    "STATE_NEW",
    "STATE_RELEARNING",
    "STATE_REVIEW",
    "SUPPORTED_IMAGE_EXTENSIONS",
    "Card",
    "CardBrowserWidget",
    "Deck",
    "DeckReviewSummary",
    "FlashcardModalOverlay",
    "FlashcardStore",
    "FlashcardStoreError",
    "FlashcardsWidget",
    "Rating",
    "ScheduleState",
    "format_interval",
    "format_next_review",
    "has_card_formatting",
    "preview_intervals",
    "render_card_html",
    "schedule_card",
    "strip_card_formatting",
    "summarize_one_line",
]
