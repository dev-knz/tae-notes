"""Persistência SQLite de baralhos e flashcards em `<workspace>/.tae-notes/flashcards.db`."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .scheduler import (
    DEFAULT_EASE_FACTOR,
    STATE_LEARNING,
    STATE_NEW,
    STATE_RELEARNING,
    STATE_REVIEW,
    Rating,
    ScheduleState,
    ensure_utc,
    schedule_card,
)

METADATA_DIR_NAME = ".tae-notes"
DB_FILENAME = "flashcards.db"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS decks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deck_id INTEGER NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
    front TEXT NOT NULL,
    back TEXT NOT NULL,
    tags TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'new',
    step INTEGER NOT NULL DEFAULT 0,
    ease_factor REAL NOT NULL DEFAULT 2.5,
    interval REAL NOT NULL DEFAULT 0.0,
    repetitions INTEGER NOT NULL DEFAULT 0,
    lapses INTEGER NOT NULL DEFAULT 0,
    due_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cards_deck_state_due
    ON cards (deck_id, state, due_at);
"""


class FlashcardStoreError(ValueError):
    """Erro de validação ou operação no armazenamento de flashcards."""


def _to_iso(dt: datetime) -> str:
    return ensure_utc(dt).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def _from_iso(raw: str) -> datetime:
    parsed = datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _normalize_tags(tags: str) -> str:
    parts = [part.strip() for part in tags.replace(";", ",").split(",")]
    cleaned: list[str] = []
    seen: set[str] = set()
    for part in parts:
        if not part:
            continue
        low = part.lower()
        if low not in seen:
            seen.add(low)
            cleaned.append(part)
    return ", ".join(cleaned)


@dataclass(frozen=True)
class Deck:
    """Baralho de flashcards com contadores de revisão."""

    id: int
    name: str
    created_at: datetime
    new_count: int = 0
    learning_count: int = 0
    review_count: int = 0
    total_count: int = 0

    @property
    def due_total(self) -> int:
        return self.new_count + self.learning_count + self.review_count


@dataclass(frozen=True)
class Card:
    """Cartão individual de flashcard persistido no SQLite."""

    id: int
    deck_id: int
    front: str
    back: str
    tags: str
    state: str
    step: int
    ease_factor: float
    interval: float
    repetitions: int
    lapses: int
    due_at: datetime
    created_at: datetime
    updated_at: datetime
    deck_name: str = ""

    @property
    def due_date(self) -> datetime:
        """Alias para a data/hora do próximo vencimento."""
        return self.due_at

    @property
    def status_label(self) -> str:
        """Estado legível em português: 'novo', 'aprendendo' ou 'revisao'."""
        if self.state == STATE_NEW:
            return "novo"
        if self.state in (STATE_LEARNING, STATE_RELEARNING):
            return "aprendendo"
        return "revisao"

    def to_schedule_state(self) -> ScheduleState:
        return ScheduleState(
            state=self.state,
            step=self.step,
            ease_factor=self.ease_factor,
            interval=self.interval,
            repetitions=self.repetitions,
            lapses=self.lapses,
            due_at=self.due_at,
        )


class FlashcardStore:
    """Gerencia o banco SQLite de baralhos e cartões vinculado ao workspace atual."""

    def __init__(self, workspace: Path | None = None) -> None:
        self._workspace: Path | None = None
        self._db_path: Path | None = None
        self._conn: sqlite3.Connection | None = None
        if workspace is not None:
            self.set_workspace(workspace)

    @property
    def workspace(self) -> Path | None:
        return self._workspace

    @property
    def db_path(self) -> Path | None:
        return self._db_path

    def close(self) -> None:
        """Fecha a conexão SQLite atual de forma segura (evita lock de arquivo no Windows)."""
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None

    def set_workspace(self, workspace: Path | None) -> None:
        """Troca o workspace ativo fechando o banco anterior e abrindo `<workspace>/.tae-notes/flashcards.db`."""
        self.close()
        if workspace is None:
            self._workspace = None
            self._db_path = None
            return

        resolved = Path(workspace).expanduser().resolve()
        meta_dir = resolved / METADATA_DIR_NAME
        meta_dir.mkdir(parents=True, exist_ok=True)
        db_file = meta_dir / DB_FILENAME

        conn = sqlite3.connect(str(db_file))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(_SCHEMA_SQL)
        conn.commit()

        self._workspace = resolved
        self._db_path = db_file
        self._conn = conn

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise FlashcardStoreError("Nenhum workspace aberto para armazenar flashcards.")
        return self._conn

    @staticmethod
    def _row_to_card(row: sqlite3.Row) -> Card:
        keys = row.keys()
        return Card(
            id=int(row["id"]),
            deck_id=int(row["deck_id"]),
            front=str(row["front"]),
            back=str(row["back"]),
            tags=str(row["tags"] or ""),
            state=str(row["state"]),
            step=int(row["step"]),
            ease_factor=float(row["ease_factor"]),
            interval=float(row["interval"]),
            repetitions=int(row["repetitions"]),
            lapses=int(row["lapses"]),
            due_at=_from_iso(str(row["due_at"])),
            created_at=_from_iso(str(row["created_at"])),
            updated_at=_from_iso(str(row["updated_at"])),
            deck_name=str(row["deck_name"]) if "deck_name" in keys and row["deck_name"] is not None else "",
        )

    # ------------------------------------------------------------------ #
    # CRUD de Baralhos                                                   #
    # ------------------------------------------------------------------ #

    def create_deck(self, name: str, *, now: datetime | None = None) -> Deck:
        conn = self._require_conn()
        cleaned = name.strip()
        if not cleaned:
            raise FlashcardStoreError("O nome do baralho não pode ficar vazio.")
        stamp = _to_iso(ensure_utc(now))
        try:
            cur = conn.execute(
                "INSERT INTO decks (name, created_at) VALUES (?, ?)",
                (cleaned, stamp),
            )
            conn.commit()
        except sqlite3.IntegrityError as exc:
            raise FlashcardStoreError(f'Já existe um baralho chamado "{cleaned}".') from exc
        deck = self.get_deck(int(cur.lastrowid), now=now)
        assert deck is not None
        return deck

    def rename_deck(self, deck_id: int, new_name: str, *, now: datetime | None = None) -> Deck:
        conn = self._require_conn()
        cleaned = new_name.strip()
        if not cleaned:
            raise FlashcardStoreError("O nome do baralho não pode ficar vazio.")
        try:
            cur = conn.execute(
                "UPDATE decks SET name = ? WHERE id = ?",
                (cleaned, int(deck_id)),
            )
            conn.commit()
        except sqlite3.IntegrityError as exc:
            raise FlashcardStoreError(f'Já existe um baralho chamado "{cleaned}".') from exc
        if cur.rowcount == 0:
            raise FlashcardStoreError("Baralho não encontrado.")
        deck = self.get_deck(int(deck_id), now=now)
        assert deck is not None
        return deck

    def delete_deck(self, deck_id: int) -> None:
        conn = self._require_conn()
        conn.execute("DELETE FROM decks WHERE id = ?", (int(deck_id),))
        conn.commit()

    def list_decks(self, *, now: datetime | None = None) -> list[Deck]:
        if self._conn is None:
            return []
        now_iso = _to_iso(ensure_utc(now))
        rows = self._conn.execute(
            """
            SELECT
                d.id,
                d.name,
                d.created_at,
                COALESCE(SUM(CASE WHEN c.state = ? THEN 1 ELSE 0 END), 0) AS new_count,
                COALESCE(SUM(CASE WHEN c.state IN (?, ?) THEN 1 ELSE 0 END), 0) AS learning_count,
                COALESCE(SUM(CASE WHEN c.state = ? AND c.due_at <= ? THEN 1 ELSE 0 END), 0) AS review_count,
                COUNT(c.id) AS total_count
            FROM decks d
            LEFT JOIN cards c ON c.deck_id = d.id
            GROUP BY d.id
            ORDER BY d.name COLLATE NOCASE ASC, d.id ASC
            """,
            (STATE_NEW, STATE_LEARNING, STATE_RELEARNING, STATE_REVIEW, now_iso),
        ).fetchall()
        return [
            Deck(
                id=int(r["id"]),
                name=str(r["name"]),
                created_at=_from_iso(str(r["created_at"])),
                new_count=int(r["new_count"]),
                learning_count=int(r["learning_count"]),
                review_count=int(r["review_count"]),
                total_count=int(r["total_count"]),
            )
            for r in rows
        ]

    def get_deck(self, deck_id: int, *, now: datetime | None = None) -> Deck | None:
        if self._conn is None:
            return None
        now_iso = _to_iso(ensure_utc(now))
        r = self._conn.execute(
            """
            SELECT
                d.id,
                d.name,
                d.created_at,
                COALESCE(SUM(CASE WHEN c.state = ? THEN 1 ELSE 0 END), 0) AS new_count,
                COALESCE(SUM(CASE WHEN c.state IN (?, ?) THEN 1 ELSE 0 END), 0) AS learning_count,
                COALESCE(SUM(CASE WHEN c.state = ? AND c.due_at <= ? THEN 1 ELSE 0 END), 0) AS review_count,
                COUNT(c.id) AS total_count
            FROM decks d
            LEFT JOIN cards c ON c.deck_id = d.id
            WHERE d.id = ?
            GROUP BY d.id
            """,
            (STATE_NEW, STATE_LEARNING, STATE_RELEARNING, STATE_REVIEW, now_iso, int(deck_id)),
        ).fetchone()
        if r is None:
            return None
        return Deck(
            id=int(r["id"]),
            name=str(r["name"]),
            created_at=_from_iso(str(r["created_at"])),
            new_count=int(r["new_count"]),
            learning_count=int(r["learning_count"]),
            review_count=int(r["review_count"]),
            total_count=int(r["total_count"]),
        )

    # ------------------------------------------------------------------ #
    # CRUD de Cartões e Fila de Revisão                                  #
    # ------------------------------------------------------------------ #

    def create_card(
        self,
        deck_id: int,
        front: str,
        back: str,
        tags: str = "",
        *,
        now: datetime | None = None,
    ) -> Card:
        conn = self._require_conn()
        f = front.strip()
        b = back.strip()
        if not f:
            raise FlashcardStoreError("A frente do card não pode ficar vazia.")
        if not b:
            raise FlashcardStoreError("O verso do card não pode ficar vazio.")
        stamp = _to_iso(ensure_utc(now))
        norm_tags = _normalize_tags(tags)
        try:
            cur = conn.execute(
                """
                INSERT INTO cards (
                    deck_id, front, back, tags, state, step,
                    ease_factor, interval, repetitions, lapses,
                    due_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 0, ?, 0.0, 0, 0, ?, ?, ?)
                """,
                (
                    int(deck_id),
                    f,
                    b,
                    norm_tags,
                    STATE_NEW,
                    DEFAULT_EASE_FACTOR,
                    stamp,
                    stamp,
                    stamp,
                ),
            )
            conn.commit()
        except sqlite3.IntegrityError as exc:
            raise FlashcardStoreError("Baralho informado não existe.") from exc
        card = self.get_card(int(cur.lastrowid))
        assert card is not None
        return card

    def update_card(
        self,
        card_id: int,
        deck_id: int | None = None,
        front: str | None = None,
        back: str | None = None,
        tags: str | None = None,
        *,
        now: datetime | None = None,
    ) -> Card:
        conn = self._require_conn()
        existing = self.get_card(card_id)
        if existing is None:
            raise FlashcardStoreError("Card não encontrado.")

        new_front = existing.front if front is None else front.strip()
        new_back = existing.back if back is None else back.strip()
        if not new_front:
            raise FlashcardStoreError("A frente do card não pode ficar vazia.")
        if not new_back:
            raise FlashcardStoreError("O verso do card não pode ficar vazio.")
        new_tags = existing.tags if tags is None else _normalize_tags(tags)
        new_deck_id = existing.deck_id if deck_id is None else int(deck_id)
        stamp = _to_iso(ensure_utc(now))

        try:
            conn.execute(
                """
                UPDATE cards
                SET deck_id = ?, front = ?, back = ?, tags = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_deck_id, new_front, new_back, new_tags, stamp, int(card_id)),
            )
            conn.commit()
        except sqlite3.IntegrityError as exc:
            raise FlashcardStoreError("Baralho de destino não existe.") from exc
        updated = self.get_card(card_id)
        assert updated is not None
        return updated

    def reset_card_progress(self, card_id: int, *, now: datetime | None = None) -> Card:
        """Reseta o progresso SM-2 do card (estado novo, ease 2.5, intervalo 0)."""
        conn = self._require_conn()
        existing = self.get_card(card_id)
        if existing is None:
            raise FlashcardStoreError("Card não encontrado.")
        stamp = _to_iso(ensure_utc(now))
        conn.execute(
            """
            UPDATE cards
            SET state = ?, step = 0, ease_factor = ?, interval = 0.0,
                repetitions = 0, lapses = 0, due_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (STATE_NEW, DEFAULT_EASE_FACTOR, stamp, stamp, int(card_id)),
        )
        conn.commit()
        updated = self.get_card(card_id)
        assert updated is not None
        return updated

    def delete_card(self, card_id: int) -> None:
        conn = self._require_conn()
        conn.execute("DELETE FROM cards WHERE id = ?", (int(card_id),))
        conn.commit()

    def get_card(self, card_id: int) -> Card | None:
        if self._conn is None:
            return None
        row = self._conn.execute(
            """
            SELECT c.*, d.name AS deck_name
            FROM cards c
            JOIN decks d ON d.id = c.deck_id
            WHERE c.id = ?
            """,
            (int(card_id),),
        ).fetchone()
        return self._row_to_card(row) if row is not None else None

    def list_cards(
        self,
        deck_id: int | None = None,
        search_query: str = "",
    ) -> list[Card]:
        """Lista cartões (com `deck_name`, estado e vencimento), filtrando por baralho e texto."""
        if self._conn is None:
            return []
        if deck_id is None:
            rows = self._conn.execute(
                """
                SELECT c.*, d.name AS deck_name
                FROM cards c
                JOIN decks d ON d.id = c.deck_id
                ORDER BY c.id ASC
                """
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT c.*, d.name AS deck_name
                FROM cards c
                JOIN decks d ON d.id = c.deck_id
                WHERE c.deck_id = ?
                ORDER BY c.id ASC
                """,
                (int(deck_id),),
            ).fetchall()
        cards = [self._row_to_card(r) for r in rows]
        needle = search_query.strip().casefold()
        if not needle:
            return cards
        return [
            card
            for card in cards
            if (
                needle in card.front.casefold()
                or needle in card.back.casefold()
                or needle in card.tags.casefold()
            )
        ]

    def get_due_cards(
        self,
        deck_id: int,
        *,
        now: datetime | None = None,
        learn_ahead_minutes: int = 0,
    ) -> list[Card]:
        """Retorna os cartões pendentes de estudo ordenados por prioridade (aprendendo -> revisão -> novos)."""
        if self._conn is None:
            return []
        ref = ensure_utc(now)
        now_iso = _to_iso(ref)
        learn_cutoff = _to_iso(ref + timedelta(minutes=max(0, int(learn_ahead_minutes))))
        rows = self._conn.execute(
            """
            SELECT c.*, d.name AS deck_name
            FROM cards c
            JOIN decks d ON d.id = c.deck_id
            WHERE c.deck_id = ?
              AND (
                    (c.state IN (?, ?) AND c.due_at <= ?)
                 OR (c.state = ? AND c.due_at <= ?)
                 OR c.state = ?
              )
            ORDER BY
                CASE
                    WHEN c.state IN (?, ?) THEN 0
                    WHEN c.state = ? THEN 1
                    ELSE 2
                END ASC,
                c.due_at ASC,
                c.id ASC
            """,
            (
                int(deck_id),
                STATE_LEARNING,
                STATE_RELEARNING,
                learn_cutoff,
                STATE_REVIEW,
                now_iso,
                STATE_NEW,
                STATE_LEARNING,
                STATE_RELEARNING,
                STATE_REVIEW,
            ),
        ).fetchall()
        return [self._row_to_card(r) for r in rows]

    def review_card(
        self,
        card_id: int,
        rating: Rating | int,
        *,
        now: datetime | None = None,
    ) -> Card:
        """Aplica o agendador SM-2 ao cartão e persiste o novo estado no SQLite."""
        conn = self._require_conn()
        card = self.get_card(card_id)
        if card is None:
            raise FlashcardStoreError("Card não encontrado.")

        ref = ensure_utc(now)
        next_state = schedule_card(card.to_schedule_state(), rating, now=ref)
        due_iso = _to_iso(next_state.due_at or ref)
        now_iso = _to_iso(ref)

        conn.execute(
            """
            UPDATE cards
            SET state = ?, step = ?, ease_factor = ?, interval = ?,
                repetitions = ?, lapses = ?, due_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                next_state.state,
                next_state.step,
                next_state.ease_factor,
                next_state.interval,
                next_state.repetitions,
                next_state.lapses,
                due_iso,
                now_iso,
                int(card_id),
            ),
        )
        conn.commit()
        updated = self.get_card(card_id)
        assert updated is not None
        return updated
