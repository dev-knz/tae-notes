"""Interface da aba Flashcards (Tela de Baralhos + Tela de Estudo SM-2)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import icons
from ..theme import DARK, Palette, create_mono_font
from .scheduler import RATING_LABELS, Rating, preview_intervals
from .store import Card, Deck, FlashcardStore, FlashcardStoreError

STUDY_LEARN_AHEAD_MINUTES = 20

_RATE_BTN_OBJECT_NAMES: dict[Rating, str] = {
    Rating.AGAIN: "FlashcardsRateAgain",
    Rating.HARD: "FlashcardsRateHard",
    Rating.GOOD: "FlashcardsRateGood",
    Rating.EASY: "FlashcardsRateEasy",
}


class CardEditorDialog(QDialog):
    """Diálogo minimalista para criar ou editar um flashcard (Baralho, Frente, Verso e Tags)."""

    def __init__(
        self,
        decks: list[Deck],
        *,
        selected_deck_id: int | None = None,
        card: Card | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Editar card" if card is not None else "Novo card")
        self.setMinimumSize(460, 380)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        deck_lbl = QLabel("Baralho", self)
        deck_lbl.setObjectName("PanelTitle")
        self.deck_combo = QComboBox(self)
        target_deck_id = card.deck_id if card is not None else selected_deck_id
        selected_idx = 0
        for idx, deck in enumerate(decks):
            self.deck_combo.addItem(deck.name, deck.id)
            if target_deck_id is not None and deck.id == target_deck_id:
                selected_idx = idx
        if decks:
            self.deck_combo.setCurrentIndex(selected_idx)
        layout.addWidget(deck_lbl)
        layout.addWidget(self.deck_combo)

        front_lbl = QLabel("Frente (pergunta)", self)
        front_lbl.setObjectName("PanelTitle")
        self.front_edit = QPlainTextEdit(self)
        self.front_edit.setObjectName("FlashcardsEditorField")
        self.front_edit.setPlaceholderText("Digite a pergunta ou conceito…")
        self.front_edit.setMinimumHeight(86)
        if card is not None:
            self.front_edit.setPlainText(card.front)
        layout.addWidget(front_lbl)
        layout.addWidget(self.front_edit, 1)

        back_lbl = QLabel("Verso (resposta)", self)
        back_lbl.setObjectName("PanelTitle")
        self.back_edit = QPlainTextEdit(self)
        self.back_edit.setObjectName("FlashcardsEditorField")
        self.back_edit.setPlaceholderText("Digite a resposta…")
        self.back_edit.setMinimumHeight(96)
        if card is not None:
            self.back_edit.setPlainText(card.back)
        layout.addWidget(back_lbl)
        layout.addWidget(self.back_edit, 1)

        tags_lbl = QLabel("Tags (opcional, separadas por vírgula)", self)
        tags_lbl.setObjectName("PanelTitle")
        self.tags_edit = QLineEdit(self)
        self.tags_edit.setObjectName("SidebarSearch")
        self.tags_edit.setPlaceholderText("ex.: revisão, prova, capítulo 2")
        if card is not None:
            self.tags_edit.setText(card.tags)
        layout.addWidget(tags_lbl)
        layout.addWidget(self.tags_edit)

        self.error_label = QLabel("", self)
        self.error_label.setObjectName("CalcErrorLabel")
        self.error_label.hide()
        layout.addWidget(self.error_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        self.cancel_btn = QPushButton("Cancelar", self)
        self.cancel_btn.setObjectName("FlashcardsSecondaryBtn")
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.clicked.connect(self.reject)

        self.save_btn = QPushButton("Salvar card" if card is not None else "Adicionar card", self)
        self.save_btn.setObjectName("FlashcardsPrimaryBtn")
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.clicked.connect(self._on_accept)

        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.save_btn)
        layout.addLayout(btn_row)

        self.front_edit.setFocus()

    def _on_accept(self) -> None:
        if self.deck_combo.count() == 0:
            self.error_label.setText("Crie um baralho antes de adicionar um card.")
            self.error_label.show()
            return
        if not self.front_edit.toPlainText().strip():
            self.error_label.setText("A frente do card não pode ficar vazia.")
            self.error_label.show()
            self.front_edit.setFocus()
            return
        if not self.back_edit.toPlainText().strip():
            self.error_label.setText("O verso do card não pode ficar vazio.")
            self.error_label.show()
            self.back_edit.setFocus()
            return
        self.accept()

    def values(self) -> tuple[int, str, str, str]:
        deck_id = int(self.deck_combo.currentData())
        return (
            deck_id,
            self.front_edit.toPlainText().strip(),
            self.back_edit.toPlainText().strip(),
            self.tags_edit.text().strip(),
        )


class FlashcardsWidget(QWidget):
    """Aba principal de Flashcards com visão de Baralhos e modo de Estudo SM-2."""

    studyFinished = Signal(int)  # deck_id

    def __init__(
        self,
        workspace: Path | None = None,
        store: FlashcardStore | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("FlashcardsView")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self.store = store if store is not None else FlashcardStore(workspace)
        self._palette: Palette | None = None
        self._decks: list[Deck] = []
        self._active_deck_id: int | None = None
        self._current_card: Card | None = None
        self._answer_revealed: bool = False
        self._study_now: datetime | None = None  # opcional para testes determinísticos

        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------ #
    # Construção da interface                                            #
    # ------------------------------------------------------------------ #

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self.stack = QStackedWidget(self)
        self.decks_page = self._build_decks_page()
        self.study_page = self._build_study_page()
        self.stack.addWidget(self.decks_page)
        self.stack.addWidget(self.study_page)
        root_layout.addWidget(self.stack, 1)

    def _build_decks_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("FlashcardsDecksPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 22, 28, 24)
        layout.setSpacing(16)

        # Cabeçalho
        hdr = QHBoxLayout()
        hdr.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)

        self.title_label = QLabel("Flashcards", page)
        self.title_label.setObjectName("FlashcardsTitle")
        self.subtitle_label = QLabel("Repetição espaçada SM-2 · 100% offline", page)
        self.subtitle_label.setObjectName("FlashcardsSubtitle")
        title_col.addWidget(self.title_label)
        title_col.addWidget(self.subtitle_label)

        self.new_deck_btn = QPushButton("Novo baralho", page)
        self.new_deck_btn.setObjectName("FlashcardsSecondaryBtn")
        self.new_deck_btn.setIconSize(QSize(14, 14))
        self.new_deck_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_deck_btn.clicked.connect(self.prompt_new_deck)

        self.new_card_btn = QPushButton("Novo card", page)
        self.new_card_btn.setObjectName("FlashcardsPrimaryBtn")
        self.new_card_btn.setIconSize(QSize(14, 14))
        self.new_card_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_card_btn.clicked.connect(lambda: self.prompt_new_card())

        hdr.addLayout(title_col, 1)
        hdr.addWidget(self.new_deck_btn)
        hdr.addWidget(self.new_card_btn)
        layout.addLayout(hdr)

        # Card principal com tabela de baralhos
        self.deck_card = QFrame(page)
        self.deck_card.setObjectName("FlashcardsDeckCard")
        card_layout = QVBoxLayout(self.deck_card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        self.deck_table = QTableWidget(0, 6, self.deck_card)
        self.deck_table.setObjectName("FlashcardsDeckTable")
        self.deck_table.setHorizontalHeaderLabels(
            ["Baralho", "Novos", "Aprender", "Revisar", "Total", "Ações"]
        )
        self.deck_table.verticalHeader().setVisible(False)
        self.deck_table.setShowGrid(False)
        self.deck_table.setAlternatingRowColors(False)
        self.deck_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.deck_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.deck_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.deck_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.deck_table.cellDoubleClicked.connect(self._on_deck_row_double_clicked)

        header = self.deck_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3, 4):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.deck_table.setColumnWidth(5, 168)

        self.empty_decks_label = QLabel(
            "Nenhum baralho criado ainda.\nClique em “Novo baralho” para começar seus estudos.",
            self.deck_card,
        )
        self.empty_decks_label.setObjectName("EmptyListLabel")
        self.empty_decks_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_decks_label.setMinimumHeight(180)
        self.empty_decks_label.hide()

        card_layout.addWidget(self.deck_table, 1)
        card_layout.addWidget(self.empty_decks_label, 1)
        layout.addWidget(self.deck_card, 1)

        return page

    def _build_study_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("FlashcardsStudyPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 20, 28, 24)
        layout.setSpacing(16)

        # Barra superior do estudo
        top = QHBoxLayout()
        top.setSpacing(10)

        self.back_btn = QPushButton("Baralhos", page)
        self.back_btn.setObjectName("FlashcardsSecondaryBtn")
        self.back_btn.setIconSize(QSize(14, 14))
        self.back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_btn.setToolTip("Voltar para lista de baralhos  (Esc)")
        self.back_btn.clicked.connect(self.show_decks)

        self.study_deck_label = QLabel("", page)
        self.study_deck_label.setObjectName("FlashcardsTitle")

        self.study_new_label = QLabel("Novos: 0", page)
        self.study_new_label.setObjectName("FlashcardsCountNew")
        self.study_learn_label = QLabel("Aprender: 0", page)
        self.study_learn_label.setObjectName("FlashcardsCountLearn")
        self.study_review_label = QLabel("Revisar: 0", page)
        self.study_review_label.setObjectName("FlashcardsCountReview")

        self.edit_card_btn = QToolButton(page)
        self.edit_card_btn.setIconSize(QSize(15, 15))
        self.edit_card_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.edit_card_btn.setToolTip("Editar card atual")
        self.edit_card_btn.clicked.connect(self.prompt_edit_current_card)

        self.delete_card_btn = QToolButton(page)
        self.delete_card_btn.setIconSize(QSize(15, 15))
        self.delete_card_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.delete_card_btn.setToolTip("Excluir card atual")
        self.delete_card_btn.clicked.connect(self.delete_current_card)

        top.addWidget(self.back_btn)
        top.addWidget(self.study_deck_label, 1)
        top.addWidget(self.study_new_label)
        top.addWidget(self.study_learn_label)
        top.addWidget(self.study_review_label)
        top.addWidget(self.edit_card_btn)
        top.addWidget(self.delete_card_btn)
        layout.addLayout(top)

        # Área central do cartão
        center_row = QHBoxLayout()
        center_row.addStretch(1)

        self.study_card_frame = QFrame(page)
        self.study_card_frame.setObjectName("FlashcardsStudyCard")
        self.study_card_frame.setMinimumWidth(420)
        self.study_card_frame.setMaximumWidth(720)
        self.study_card_frame.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )

        card_scroll = QScrollArea(self.study_card_frame)
        card_scroll.setFrameShape(QFrame.Shape.NoFrame)
        card_scroll.setWidgetResizable(True)
        card_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        card_scroll.setStyleSheet("background: transparent;")

        card_inner = QWidget()
        card_inner.setStyleSheet("background: transparent;")
        inner_layout = QVBoxLayout(card_inner)
        inner_layout.setContentsMargins(28, 24, 28, 24)
        inner_layout.setSpacing(12)

        self.card_tags_label = QLabel("", card_inner)
        self.card_tags_label.setObjectName("FlashcardsTagBadge")
        self.card_tags_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.card_tags_label.hide()

        self.front_face_label = QLabel("FRENTE", card_inner)
        self.front_face_label.setObjectName("FlashcardsCardFaceLabel")

        self.front_label = QLabel("", card_inner)
        self.front_label.setObjectName("FlashcardsCardPrompt")
        self.front_label.setWordWrap(True)
        self.front_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.front_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.answer_divider = QFrame(card_inner)
        self.answer_divider.setObjectName("SidebarDivider")

        self.back_face_label = QLabel("VERSO", card_inner)
        self.back_face_label.setObjectName("FlashcardsCardFaceLabel")

        self.back_label = QLabel("", card_inner)
        self.back_label.setObjectName("FlashcardsCardAnswer")
        self.back_label.setWordWrap(True)
        self.back_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.back_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.done_label = QLabel("", card_inner)
        self.done_label.setObjectName("FlashcardsCardPrompt")
        self.done_label.setWordWrap(True)
        self.done_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.done_label.hide()

        inner_layout.addWidget(self.card_tags_label, 0, Qt.AlignmentFlag.AlignLeft)
        inner_layout.addWidget(self.front_face_label)
        inner_layout.addWidget(self.front_label)
        inner_layout.addSpacing(6)
        inner_layout.addWidget(self.answer_divider)
        inner_layout.addWidget(self.back_face_label)
        inner_layout.addWidget(self.back_label)
        inner_layout.addWidget(self.done_label, 1)
        inner_layout.addStretch(1)

        card_scroll.setWidget(card_inner)
        frame_layout = QVBoxLayout(self.study_card_frame)
        frame_layout.setContentsMargins(0, 0, 0, 0)
        frame_layout.addWidget(card_scroll)

        center_row.addWidget(self.study_card_frame, 4)
        center_row.addStretch(1)
        layout.addLayout(center_row, 1)

        # Área inferior de ações (Mostrar resposta / 4 botões de avaliação / Concluído)
        self.action_stack = QStackedWidget(page)
        self.action_stack.setFixedHeight(64)

        # Estado 0: Mostrar resposta
        show_page = QWidget()
        show_layout = QHBoxLayout(show_page)
        show_layout.setContentsMargins(0, 6, 0, 0)
        show_layout.addStretch(1)
        self.show_answer_btn = QPushButton("Mostrar resposta  (Espaço)", show_page)
        self.show_answer_btn.setObjectName("FlashcardsPrimaryBtn")
        self.show_answer_btn.setMinimumWidth(220)
        self.show_answer_btn.setMinimumHeight(42)
        self.show_answer_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.show_answer_btn.clicked.connect(self.reveal_answer)
        show_layout.addWidget(self.show_answer_btn)
        show_layout.addStretch(1)
        self.action_stack.addWidget(show_page)

        # Estado 1: 4 níveis de resposta SM-2 (1..4)
        rate_page = QWidget()
        rate_layout = QHBoxLayout(rate_page)
        rate_layout.setContentsMargins(0, 4, 0, 0)
        rate_layout.setSpacing(10)
        rate_layout.addStretch(1)

        self.rate_buttons: dict[Rating, QPushButton] = {}
        for rating in Rating:
            btn = QPushButton(f"{int(rating)} · {RATING_LABELS[rating]}", rate_page)
            btn.setObjectName(_RATE_BTN_OBJECT_NAMES[rating])
            btn.setMinimumHeight(52)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(f"{RATING_LABELS[rating]}  (atalho {int(rating)})")
            btn.clicked.connect(lambda _=False, r=rating: self.rate_current_card(r))
            self.rate_buttons[rating] = btn
            rate_layout.addWidget(btn)

        rate_layout.addStretch(1)
        self.action_stack.addWidget(rate_page)

        # Estado 2: Sessão concluída
        done_page = QWidget()
        done_layout = QHBoxLayout(done_page)
        done_layout.setContentsMargins(0, 6, 0, 0)
        done_layout.setSpacing(10)
        done_layout.addStretch(1)

        self.done_back_btn = QPushButton("Voltar aos baralhos", done_page)
        self.done_back_btn.setObjectName("FlashcardsSecondaryBtn")
        self.done_back_btn.setMinimumHeight(38)
        self.done_back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.done_back_btn.clicked.connect(self.show_decks)

        self.done_add_card_btn = QPushButton("Novo card neste baralho", done_page)
        self.done_add_card_btn.setObjectName("FlashcardsPrimaryBtn")
        self.done_add_card_btn.setMinimumHeight(38)
        self.done_add_card_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.done_add_card_btn.clicked.connect(
            lambda: self.prompt_new_card(deck_id=self._active_deck_id)
        )

        done_layout.addWidget(self.done_back_btn)
        done_layout.addWidget(self.done_add_card_btn)
        done_layout.addStretch(1)
        self.action_stack.addWidget(done_page)

        layout.addWidget(self.action_stack)
        return page

    # ------------------------------------------------------------------ #
    # Estado público e ciclo de vida                                     #
    # ------------------------------------------------------------------ #

    @property
    def active_deck_id(self) -> int | None:
        return self._active_deck_id

    @property
    def current_card(self) -> Card | None:
        return self._current_card

    @property
    def is_answer_revealed(self) -> bool:
        return self._answer_revealed

    @property
    def is_studying(self) -> bool:
        return self.stack.currentWidget() is self.study_page

    def set_workspace(self, workspace: Path | None) -> None:
        """Alterna o banco SQLite para o workspace atual e retorna à visão de baralhos."""
        self.store.set_workspace(workspace)
        self._active_deck_id = None
        self._current_card = None
        self._answer_revealed = False
        self.stack.setCurrentWidget(self.decks_page)
        self.refresh()

    def cleanup(self) -> None:
        """Fecha recursos SQLite no encerramento da janela."""
        self.store.close()

    def apply_theme(self, p: Palette) -> None:
        self._palette = p
        self.new_deck_btn.setIcon(icons.icon("plus", p.muted))
        self.new_card_btn.setIcon(icons.icon("plus", p.input_bg))
        self.back_btn.setIcon(icons.icon("chevron_left", p.muted))
        self.edit_card_btn.setIcon(icons.icon("pencil", p.muted))
        self.delete_card_btn.setIcon(icons.icon("trash", p.muted))
        self.refresh()

    def show_decks(self) -> None:
        self._active_deck_id = None
        self._current_card = None
        self._answer_revealed = False
        self.stack.setCurrentWidget(self.decks_page)
        self.refresh()

    def refresh(self, *, now: datetime | None = None) -> None:
        """Atualiza a tabela de baralhos ou a sessão de estudo ativa."""
        ref = now if now is not None else self._study_now
        self._decks = self.store.list_decks(now=ref)
        self._populate_deck_table()
        if self.is_studying and self._active_deck_id is not None:
            self._load_next_card(now=ref)

    # ------------------------------------------------------------------ #
    # Tabela de baralhos                                                 #
    # ------------------------------------------------------------------ #

    def _populate_deck_table(self) -> None:
        has_workspace = self.store.workspace is not None
        self.new_deck_btn.setEnabled(has_workspace)
        self.new_card_btn.setEnabled(has_workspace and bool(self._decks))

        self.deck_table.setRowCount(0)
        if not self._decks:
            self.deck_table.hide()
            self.empty_decks_label.show()
            return

        self.empty_decks_label.hide()
        self.deck_table.show()

        is_dark = self._palette is not None and self._palette.name == DARK
        col_new = QColor("#6fa0d1" if is_dark else "#3f6f9f")
        col_learn = QColor("#d99a4e" if is_dark else "#c07a2c")
        col_rev = QColor("#63ab8f" if is_dark else "#3f846b")
        col_muted = QColor(self._palette.muted if self._palette else "#8f8e8a")
        mono_font = create_mono_font(pixel_size=12)

        for row_idx, deck in enumerate(self._decks):
            self.deck_table.insertRow(row_idx)
            self.deck_table.setRowHeight(row_idx, 44)

            name_item = QTableWidgetItem(deck.name)
            name_item.setData(Qt.ItemDataRole.UserRole, deck.id)
            self.deck_table.setItem(row_idx, 0, name_item)

            counts = (
                (1, deck.new_count, col_new),
                (2, deck.learning_count, col_learn),
                (3, deck.review_count, col_rev),
                (4, deck.total_count, col_muted),
            )
            for col_idx, value, fg in counts:
                item = QTableWidgetItem(str(value))
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                item.setFont(mono_font)
                item.setForeground(fg if value > 0 else col_muted)
                self.deck_table.setItem(row_idx, col_idx, item)

            # Ações da linha: Estudar + Renomear + Excluir
            actions_widget = QWidget(self.deck_table)
            actions_widget.setStyleSheet("background: transparent;")
            act_layout = QHBoxLayout(actions_widget)
            act_layout.setContentsMargins(6, 4, 6, 4)
            act_layout.setSpacing(4)

            study_btn = QPushButton("Estudar", actions_widget)
            study_btn.setObjectName(
                "FlashcardsPrimaryBtn" if deck.due_total > 0 else "FlashcardsSecondaryBtn"
            )
            study_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            study_btn.setFixedHeight(28)
            study_btn.clicked.connect(lambda _=False, did=deck.id: self.start_study(did))

            rename_btn = QToolButton(actions_widget)
            rename_btn.setIcon(icons.icon("pencil", col_muted.name()))
            rename_btn.setIconSize(QSize(13, 13))
            rename_btn.setFixedSize(26, 26)
            rename_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            rename_btn.setToolTip("Renomear baralho")
            rename_btn.clicked.connect(lambda _=False, did=deck.id: self.prompt_rename_deck(did))

            del_btn = QToolButton(actions_widget)
            del_btn.setIcon(icons.icon("trash", col_muted.name()))
            del_btn.setIconSize(QSize(13, 13))
            del_btn.setFixedSize(26, 26)
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setToolTip("Excluir baralho")
            del_btn.clicked.connect(lambda _=False, did=deck.id: self.confirm_delete_deck(did))

            act_layout.addWidget(study_btn, 1)
            act_layout.addWidget(rename_btn)
            act_layout.addWidget(del_btn)
            self.deck_table.setCellWidget(row_idx, 5, actions_widget)

    def _on_deck_row_double_clicked(self, row: int, _col: int) -> None:
        item = self.deck_table.item(row, 0)
        if item is not None:
            deck_id = int(item.data(Qt.ItemDataRole.UserRole))
            self.start_study(deck_id)

    # ------------------------------------------------------------------ #
    # CRUD interativo (Baralhos e Cards)                                 #
    # ------------------------------------------------------------------ #

    def prompt_new_deck(self) -> Deck | None:
        if self.store.workspace is None:
            return None
        name, ok = QInputDialog.getText(self, "Novo baralho", "Nome do baralho:")
        if not ok or not name.strip():
            return None
        try:
            deck = self.store.create_deck(name)
        except FlashcardStoreError as exc:
            QMessageBox.warning(self, "Flashcards", str(exc))
            return None
        self.refresh()
        return deck

    def prompt_rename_deck(self, deck_id: int) -> None:
        deck = self.store.get_deck(deck_id)
        if deck is None:
            return
        new_name, ok = QInputDialog.getText(
            self, "Renomear baralho", "Novo nome do baralho:", text=deck.name
        )
        if not ok or not new_name.strip() or new_name.strip() == deck.name:
            return
        try:
            self.store.rename_deck(deck_id, new_name)
        except FlashcardStoreError as exc:
            QMessageBox.warning(self, "Flashcards", str(exc))
            return
        self.refresh()

    def confirm_delete_deck(self, deck_id: int) -> None:
        deck = self.store.get_deck(deck_id)
        if deck is None:
            return
        res = QMessageBox.question(
            self,
            "Excluir baralho",
            f'Excluir o baralho "{deck.name}" e todos os seus {deck.total_count} card(s)?',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if res != QMessageBox.StandardButton.Yes:
            return
        self.store.delete_deck(deck_id)
        if self._active_deck_id == deck_id:
            self.show_decks()
        else:
            self.refresh()

    def prompt_new_card(self, *, deck_id: int | None = None) -> Card | None:
        if self.store.workspace is None:
            return None
        decks = self.store.list_decks()
        if not decks:
            QMessageBox.information(
                self, "Flashcards", "Crie um baralho antes de adicionar um novo card."
            )
            return None
        dlg = CardEditorDialog(decks, selected_deck_id=deck_id or self._active_deck_id, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        chosen_deck_id, front, back, tags = dlg.values()
        try:
            card = self.store.create_card(chosen_deck_id, front, back, tags)
        except FlashcardStoreError as exc:
            QMessageBox.warning(self, "Flashcards", str(exc))
            return None
        self.refresh()
        return card

    def prompt_edit_current_card(self) -> None:
        if self._current_card is None:
            return
        decks = self.store.list_decks()
        dlg = CardEditorDialog(decks, card=self._current_card, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        chosen_deck_id, front, back, tags = dlg.values()
        try:
            self._current_card = self.store.update_card(
                self._current_card.id,
                deck_id=chosen_deck_id,
                front=front,
                back=back,
                tags=tags,
            )
        except FlashcardStoreError as exc:
            QMessageBox.warning(self, "Flashcards", str(exc))
            return
        self._render_study_card()

    def delete_current_card(self) -> None:
        if self._current_card is None:
            return
        res = QMessageBox.question(
            self,
            "Excluir card",
            "Deseja excluir permanentemente este flashcard?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if res != QMessageBox.StandardButton.Yes:
            return
        self.store.delete_card(self._current_card.id)
        self._load_next_card()

    # ------------------------------------------------------------------ #
    # Sessão de Estudo SM-2                                              #
    # ------------------------------------------------------------------ #

    def start_study(self, deck_id: int, *, now: datetime | None = None) -> None:
        deck = self.store.get_deck(deck_id, now=now or self._study_now)
        if deck is None:
            return
        self._active_deck_id = deck_id
        self.stack.setCurrentWidget(self.study_page)
        self._load_next_card(now=now or self._study_now)
        self.setFocus()

    def _load_next_card(self, *, now: datetime | None = None) -> None:
        if self._active_deck_id is None:
            return
        ref = now if now is not None else self._study_now
        deck = self.store.get_deck(self._active_deck_id, now=ref)
        if deck is None:
            self.show_decks()
            return

        self.study_deck_label.setText(deck.name)
        self.study_new_label.setText(f"Novos: {deck.new_count}")
        self.study_learn_label.setText(f"Aprender: {deck.learning_count}")
        self.study_review_label.setText(f"Revisar: {deck.review_count}")

        # Busca cartões vencidos agora; se não houver, inclui aprendendo dentro da janela learn-ahead
        due = self.store.get_due_cards(self._active_deck_id, now=ref, learn_ahead_minutes=0)
        if not due:
            due = self.store.get_due_cards(
                self._active_deck_id,
                now=ref,
                learn_ahead_minutes=STUDY_LEARN_AHEAD_MINUTES,
            )

        self._answer_revealed = False
        if not due:
            self._current_card = None
            self._render_study_done(deck)
            self.studyFinished.emit(deck.id)
            return

        self._current_card = due[0]
        self._render_study_card(now=ref)

    def _render_study_card(self, *, now: datetime | None = None) -> None:
        card = self._current_card
        if card is None:
            return
        ref = now if now is not None else self._study_now

        self.done_label.hide()
        self.front_face_label.show()
        self.front_label.show()
        self.front_label.setText(card.front)

        if card.tags:
            self.card_tags_label.setText(card.tags)
            self.card_tags_label.show()
        else:
            self.card_tags_label.hide()

        self.back_label.setText(card.back)
        self.answer_divider.setVisible(self._answer_revealed)
        self.back_face_label.setVisible(self._answer_revealed)
        self.back_label.setVisible(self._answer_revealed)

        self.edit_card_btn.setEnabled(True)
        self.delete_card_btn.setEnabled(True)

        previews = preview_intervals(card.to_schedule_state(), now=ref)
        for rating, btn in self.rate_buttons.items():
            btn.setText(f"{int(rating)} · {RATING_LABELS[rating]}\n{previews[rating]}")

        self.action_stack.setCurrentIndex(1 if self._answer_revealed else 0)

    def _render_study_done(self, deck: Deck) -> None:
        self.card_tags_label.hide()
        self.front_face_label.hide()
        self.front_label.hide()
        self.answer_divider.hide()
        self.back_face_label.hide()
        self.back_label.hide()
        self.edit_card_btn.setEnabled(False)
        self.delete_card_btn.setEnabled(False)

        if deck.total_count == 0:
            self.done_label.setText(
                f'O baralho "{deck.name}" ainda não tem cartões.\n'
                "Adicione um novo card para iniciar o estudo."
            )
        else:
            self.done_label.setText(
                f'Sessão concluída em "{deck.name}"!\n'
                "Nenhum cartão pendente para revisar agora."
            )
        self.done_label.show()
        self.action_stack.setCurrentIndex(2)

    def reveal_answer(self) -> None:
        if not self.is_studying or self._current_card is None or self._answer_revealed:
            return
        self._answer_revealed = True
        self._render_study_card()

    def rate_current_card(self, rating: Rating | int, *, now: datetime | None = None) -> None:
        if not self.is_studying or self._current_card is None or not self._answer_revealed:
            return
        ref = now if now is not None else self._study_now
        self.store.review_card(self._current_card.id, rating, now=ref)
        self._load_next_card(now=ref)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self.is_studying:
            key = event.key()
            if key == Qt.Key.Key_Escape:
                self.show_decks()
                event.accept()
                return
            if self._current_card is not None:
                if not self._answer_revealed and key in (
                    Qt.Key.Key_Space,
                    Qt.Key.Key_Return,
                    Qt.Key.Key_Enter,
                ):
                    self.reveal_answer()
                    event.accept()
                    return
                if self._answer_revealed:
                    key_map = {
                        Qt.Key.Key_1: Rating.AGAIN,
                        Qt.Key.Key_2: Rating.HARD,
                        Qt.Key.Key_3: Rating.GOOD,
                        Qt.Key.Key_4: Rating.EASY,
                    }
                    if key in key_map:
                        self.rate_current_card(key_map[key])
                        event.accept()
                        return
        super().keyPressEvent(event)
