"""Gerenciador/Explorador de Flashcards (estilo 'Explorar' do Anki) e diálogo de edição."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import icons
from ..theme import DARK, Palette, create_mono_font
from .scheduler import (
    MINUTES_PER_DAY,
    STATE_LEARNING,
    STATE_NEW,
    STATE_RELEARNING,
    ensure_utc,
    format_interval,
)
from .store import Card, Deck, FlashcardStore, FlashcardStoreError


def summarize_one_line(text: str, max_chars: int = 80) -> str:
    """Compacta texto multilinha em 1 linha limpa para exibição na tabela."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[: max(1, max_chars - 1)].rstrip() + "…"


def format_next_review(card: Card, *, now: datetime | None = None) -> str:
    """Formata a coluna 'Próxima revisão' com base no estado SM-2 e vencimento do card."""
    if card.state == STATE_NEW:
        return "Novo"
    ref = ensure_utc(now)
    delta_secs = (card.due_at - ref).total_seconds()
    if delta_secs <= 0:
        return "Agora"
    delta_days = delta_secs / (MINUTES_PER_DAY * 60.0)
    if delta_days < 30.0:
        return f"Em {format_interval(delta_days)}"
    return card.due_at.astimezone().strftime("%d/%m/%Y")


def _dialog_parent(widget: QWidget) -> QWidget:
    """Retorna a janela top-level (MainWindow) como parent para `xdg_toplevel.set_parent` no Wayland."""
    top = widget.window()
    return top if top is not None else widget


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
        top_parent = _dialog_parent(parent) if parent is not None else None
        super().__init__(top_parent, Qt.WindowType.Dialog)
        self.setWindowModality(Qt.WindowModality.WindowModal)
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

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
            return
        super().keyPressEvent(event)

    def values(self) -> tuple[int, str, str, str]:
        deck_id = int(self.deck_combo.currentData())
        return (
            deck_id,
            self.front_edit.toPlainText().strip(),
            self.back_edit.toPlainText().strip(),
            self.tags_edit.text().strip(),
        )


class CardBrowserWidget(QWidget):
    """Visão 'Gerenciar cards' com filtro por baralho, busca em tempo real e ações por linha."""

    backRequested = Signal()
    cardsChanged = Signal()

    def __init__(
        self,
        store: FlashcardStore,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("FlashcardsDecksPage")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.store = store
        self._palette: Palette | None = None
        self._selected_deck_id: int | None = None
        self._cards: list[Card] = []
        self._now: datetime | None = None

        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 20, 28, 24)
        layout.setSpacing(14)

        # Barra superior: Voltar + Filtro por baralho + Busca em tempo real + Novo card
        top = QHBoxLayout()
        top.setSpacing(10)

        self.back_btn = QPushButton("Voltar aos baralhos", self)
        self.back_btn.setObjectName("FlashcardsSecondaryBtn")
        self.back_btn.setIconSize(QSize(14, 14))
        self.back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_btn.setToolTip("Voltar para a lista de baralhos  (Esc)")
        self.back_btn.clicked.connect(self.backRequested.emit)

        self.deck_filter_combo = QComboBox(self)
        self.deck_filter_combo.setMinimumWidth(170)
        self.deck_filter_combo.currentIndexChanged.connect(self._on_deck_filter_changed)

        self.search_input = QLineEdit(self)
        self.search_input.setObjectName("SidebarSearch")
        self.search_input.setPlaceholderText("Buscar em frente, verso ou tags…")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._reload_cards)

        self.count_label = QLabel("0 cards", self)
        self.count_label.setObjectName("PanelBadge")

        self.new_card_btn = QPushButton("Novo card", self)
        self.new_card_btn.setObjectName("FlashcardsPrimaryBtn")
        self.new_card_btn.setIconSize(QSize(14, 14))
        self.new_card_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_card_btn.clicked.connect(self.prompt_new_card)

        top.addWidget(self.back_btn)
        top.addWidget(self.deck_filter_combo)
        top.addWidget(self.search_input, 1)
        top.addWidget(self.count_label)
        top.addWidget(self.new_card_btn)
        layout.addLayout(top)

        # Card da tabela
        self.table_card = QFrame(self)
        self.table_card.setObjectName("FlashcardsDeckCard")
        card_layout = QVBoxLayout(self.table_card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        self.cards_table = QTableWidget(0, 6, self.table_card)
        self.cards_table.setObjectName("FlashcardsDeckTable")
        self.cards_table.setHorizontalHeaderLabels(
            ["Frente", "Verso", "Baralho", "Tags", "Próxima revisão", "Ações"]
        )
        self.cards_table.verticalHeader().setVisible(False)
        self.cards_table.setShowGrid(False)
        self.cards_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.cards_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.cards_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.cards_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cards_table.cellDoubleClicked.connect(self._on_row_double_clicked)

        header = self.cards_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.cards_table.setColumnWidth(5, 112)

        self.empty_label = QLabel(
            "Nenhum card encontrado para o filtro atual.",
            self.table_card,
        )
        self.empty_label.setObjectName("EmptyListLabel")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setMinimumHeight(180)
        self.empty_label.hide()

        card_layout.addWidget(self.cards_table, 1)
        card_layout.addWidget(self.empty_label, 1)
        layout.addWidget(self.table_card, 1)

    # ------------------------------------------------------------------ #
    # API pública                                                        #
    # ------------------------------------------------------------------ #

    @property
    def selected_deck_id(self) -> int | None:
        return self._selected_deck_id

    @property
    def visible_cards(self) -> list[Card]:
        return list(self._cards)

    def apply_theme(self, p: Palette) -> None:
        self._palette = p
        self.back_btn.setIcon(icons.icon("chevron_left", p.muted))
        self.new_card_btn.setIcon(icons.icon("plus", p.input_bg))
        self._reload_cards()

    def open_for_deck(self, deck_id: int | None = None, *, clear_search: bool = True) -> None:
        """Abre o navegador filtrado por um baralho específico (ou todos se `None`)."""
        self._selected_deck_id = deck_id
        if clear_search:
            self.search_input.blockSignals(True)
            self.search_input.clear()
            self.search_input.blockSignals(False)
        self.refresh()

    def refresh(self) -> None:
        """Recarrega o dropdown de baralhos e a tabela de cards."""
        decks = self.store.list_decks(now=self._now)
        self.new_card_btn.setEnabled(self.store.workspace is not None and bool(decks))

        self.deck_filter_combo.blockSignals(True)
        self.deck_filter_combo.clear()
        self.deck_filter_combo.addItem("Todos os baralhos", None)
        chosen_idx = 0
        for idx, deck in enumerate(decks, start=1):
            self.deck_filter_combo.addItem(f"{deck.name} ({deck.total_count})", deck.id)
            if self._selected_deck_id is not None and deck.id == self._selected_deck_id:
                chosen_idx = idx
        if chosen_idx == 0:
            self._selected_deck_id = None
        self.deck_filter_combo.setCurrentIndex(chosen_idx)
        self.deck_filter_combo.blockSignals(False)

        self._reload_cards()

    def _on_deck_filter_changed(self, _index: int) -> None:
        data = self.deck_filter_combo.currentData()
        self._selected_deck_id = int(data) if data is not None else None
        self._reload_cards()

    def _reload_cards(self) -> None:
        query = self.search_input.text()
        self._cards = self.store.list_cards(
            deck_id=self._selected_deck_id,
            search_query=query,
        )
        n = len(self._cards)
        self.count_label.setText("1 card" if n == 1 else f"{n} cards")
        self._populate_table()

    def _populate_table(self) -> None:
        self.cards_table.setRowCount(0)
        if not self._cards:
            self.cards_table.hide()
            self.empty_label.show()
            return

        self.empty_label.hide()
        self.cards_table.show()

        is_dark = self._palette is not None and self._palette.name == DARK
        col_new = QColor("#6fa0d1" if is_dark else "#3f6f9f")
        col_learn = QColor("#d99a4e" if is_dark else "#c07a2c")
        col_rev = QColor("#63ab8f" if is_dark else "#3f846b")
        col_muted = QColor(self._palette.muted if self._palette else "#8f8e8a")
        mono_font = create_mono_font(pixel_size=11)

        for row_idx, card in enumerate(self._cards):
            self.cards_table.insertRow(row_idx)
            self.cards_table.setRowHeight(row_idx, 42)

            front_item = QTableWidgetItem(summarize_one_line(card.front))
            front_item.setData(Qt.ItemDataRole.UserRole, card.id)
            front_item.setToolTip(card.front)
            self.cards_table.setItem(row_idx, 0, front_item)

            back_item = QTableWidgetItem(summarize_one_line(card.back))
            back_item.setToolTip(card.back)
            back_item.setForeground(col_muted)
            self.cards_table.setItem(row_idx, 1, back_item)

            deck_item = QTableWidgetItem(card.deck_name)
            self.cards_table.setItem(row_idx, 2, deck_item)

            tags_item = QTableWidgetItem(card.tags or "—")
            tags_item.setFont(mono_font)
            tags_item.setForeground(col_muted)
            self.cards_table.setItem(row_idx, 3, tags_item)

            due_text = format_next_review(card, now=self._now)
            due_item = QTableWidgetItem(due_text)
            due_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            due_item.setFont(mono_font)
            if card.state == STATE_NEW:
                due_item.setForeground(col_new)
            elif card.state in (STATE_LEARNING, STATE_RELEARNING):
                due_item.setForeground(col_learn)
            else:
                due_item.setForeground(col_rev)
            self.cards_table.setItem(row_idx, 4, due_item)

            # Coluna Ações: Editar, Resetar progresso, Excluir
            actions_w = QWidget(self.cards_table)
            actions_w.setObjectName("FlashcardsActionsCell")
            act_layout = QHBoxLayout(actions_w)
            act_layout.setContentsMargins(6, 4, 6, 4)
            act_layout.setSpacing(4)

            edit_btn = QToolButton(actions_w)
            edit_btn.setIcon(icons.icon("pencil", col_muted.name()))
            edit_btn.setIconSize(QSize(13, 13))
            edit_btn.setFixedSize(26, 26)
            edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            edit_btn.setToolTip("Editar card")
            edit_btn.clicked.connect(lambda _=False, cid=card.id: self.edit_card(cid))

            reset_btn = QToolButton(actions_w)
            reset_btn.setIcon(icons.icon("rotate_ccw", col_muted.name()))
            reset_btn.setIconSize(QSize(13, 13))
            reset_btn.setFixedSize(26, 26)
            reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            reset_btn.setToolTip("Resetar progresso (voltar para Novo)")
            reset_btn.clicked.connect(lambda _=False, cid=card.id: self.reset_card(cid))

            del_btn = QToolButton(actions_w)
            del_btn.setIcon(icons.icon("trash", col_muted.name()))
            del_btn.setIconSize(QSize(13, 13))
            del_btn.setFixedSize(26, 26)
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setToolTip("Excluir card")
            del_btn.clicked.connect(lambda _=False, cid=card.id: self.delete_card(cid))

            act_layout.addWidget(edit_btn)
            act_layout.addWidget(reset_btn)
            act_layout.addWidget(del_btn)
            act_layout.addStretch(1)
            self.cards_table.setCellWidget(row_idx, 5, actions_w)

    def _on_row_double_clicked(self, row: int, _col: int) -> None:
        item = self.cards_table.item(row, 0)
        if item is not None:
            self.edit_card(int(item.data(Qt.ItemDataRole.UserRole)))

    # ------------------------------------------------------------------ #
    # Ações sobre cards                                                  #
    # ------------------------------------------------------------------ #

    def prompt_new_card(self) -> Card | None:
        decks = self.store.list_decks(now=self._now)
        top = _dialog_parent(self)
        if not decks:
            QMessageBox.information(
                top, "Flashcards", "Crie um baralho antes de adicionar um novo card."
            )
            return None
        dlg = CardEditorDialog(decks, selected_deck_id=self._selected_deck_id, parent=top)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        deck_id, front, back, tags = dlg.values()
        try:
            card = self.store.create_card(deck_id, front, back, tags, now=self._now)
        except FlashcardStoreError as exc:
            QMessageBox.warning(top, "Flashcards", str(exc))
            return None
        self.refresh()
        self.cardsChanged.emit()
        return card

    def edit_card(self, card_id: int) -> Card | None:
        card = self.store.get_card(card_id)
        if card is None:
            return None
        top = _dialog_parent(self)
        decks = self.store.list_decks(now=self._now)
        dlg = CardEditorDialog(decks, card=card, parent=top)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        deck_id, front, back, tags = dlg.values()
        try:
            updated = self.store.update_card(
                card_id,
                deck_id=deck_id,
                front=front,
                back=back,
                tags=tags,
                now=self._now,
            )
        except FlashcardStoreError as exc:
            QMessageBox.warning(top, "Flashcards", str(exc))
            return None
        self.refresh()
        self.cardsChanged.emit()
        return updated

    def reset_card(self, card_id: int) -> Card | None:
        try:
            updated = self.store.reset_card_progress(card_id, now=self._now)
        except FlashcardStoreError as exc:
            QMessageBox.warning(_dialog_parent(self), "Flashcards", str(exc))
            return None
        self.refresh()
        self.cardsChanged.emit()
        return updated

    def delete_card(self, card_id: int, *, confirm: bool = True) -> bool:
        card = self.store.get_card(card_id)
        if card is None:
            return False
        if confirm:
            preview = summarize_one_line(card.front, max_chars=60)
            res = QMessageBox.question(
                _dialog_parent(self),
                "Excluir card",
                f'Deseja excluir permanentemente o card "{preview}"?',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if res != QMessageBox.StandardButton.Yes:
                return False
        self.store.delete_card(card_id)
        self.refresh()
        self.cardsChanged.emit()
        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.backRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)
