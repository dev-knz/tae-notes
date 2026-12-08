"""Overlay modal embutido na janela (in-window) para a aba Flashcards.

Substitui `QDialog`, `QInputDialog` e `QMessageBox` por um `QWidget` filho
posicionado sobre a janela principal com backdrop semitransparente, evitando
problemas de empilhamento/foco em compositores Wayland (ex.: Niri).
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import icons
from ..theme import Palette
from .store import Card, Deck


def _resolve_host(owner: QWidget) -> QWidget:
    top = owner.window()
    return top if top is not None else owner


class _AdaptiveStackedWidget(QStackedWidget):
    """QStackedWidget cujo sizeHint acompanha apenas a página ativa, sem herdar altura de páginas ocultas."""

    def sizeHint(self) -> QSize:
        cur = self.currentWidget()
        return cur.sizeHint() if cur is not None else super().sizeHint()

    def minimumSizeHint(self) -> QSize:
        cur = self.currentWidget()
        return cur.minimumSizeHint() if cur is not None else super().minimumSizeHint()


class FlashcardModalOverlay(QWidget):
    """Overlay modal in-window reutilizável (editor de card, prompt de texto, confirmação e aviso)."""

    closed = Signal()

    _PAGE_CARD = 0
    _PAGE_TEXT = 1
    _PAGE_CONFIRM = 2

    def __init__(self, owner: QWidget) -> None:
        host = _resolve_host(owner)
        super().__init__(host)
        self.setObjectName("FlashcardsModalOverlay")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

        self._owner = owner
        self._host: QWidget = host
        self._palette: Palette | None = None
        self._previous_focus: QWidget | None = None

        self._card_submit_cb: Callable[[int, str, str, str], str | None] | None = None
        self._text_submit_cb: Callable[[str], str | None] | None = None
        self._confirm_cb: Callable[[], None] | None = None
        self._cancel_cb: Callable[[], None] | None = None

        self._build_ui()
        self._host.installEventFilter(self)
        self.hide()

    # ------------------------------------------------------------------ #
    # Construção do painel central                                       #
    # ------------------------------------------------------------------ #

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)
        outer.addStretch(1)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch(1)

        self.panel = QFrame(self)
        self.panel.setObjectName("FlashcardsModalPanel")
        self.panel.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        panel_layout = QVBoxLayout(self.panel)
        panel_layout.setContentsMargins(20, 16, 20, 18)
        panel_layout.setSpacing(12)

        # Cabeçalho comum (título + botão fechar)
        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(8)

        self.title_label = QLabel("", self.panel)
        self.title_label.setObjectName("FlashcardsModalTitle")

        self.close_btn = QToolButton(self.panel)
        self.close_btn.setIconSize(QSize(15, 15))
        self.close_btn.setFixedSize(26, 26)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setToolTip("Fechar  (Esc)")
        self.close_btn.clicked.connect(self.dismiss)

        hdr.addWidget(self.title_label, 1)
        hdr.addWidget(self.close_btn)
        panel_layout.addLayout(hdr)

        self.pages = _AdaptiveStackedWidget(self.panel)
        self.pages.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.pages.addWidget(self._build_card_page())
        self.pages.addWidget(self._build_text_page())
        self.pages.addWidget(self._build_confirm_page())
        panel_layout.addWidget(self.pages)

        row.addWidget(self.panel)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(1)

    def _build_card_page(self) -> QWidget:
        page = QWidget(self.panel)
        page.setObjectName("FlashcardsCardInner")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        deck_lbl = QLabel("Baralho", page)
        deck_lbl.setObjectName("PanelTitle")
        self.deck_combo = QComboBox(page)
        self.deck_combo.installEventFilter(self)
        layout.addWidget(deck_lbl)
        layout.addWidget(self.deck_combo)

        front_lbl = QLabel("Frente (pergunta)", page)
        front_lbl.setObjectName("PanelTitle")
        self.front_edit = QPlainTextEdit(page)
        self.front_edit.setObjectName("FlashcardsEditorField")
        self.front_edit.setPlaceholderText("Digite a pergunta ou conceito…")
        self.front_edit.setMinimumHeight(86)
        self.front_edit.setMaximumHeight(160)
        self.front_edit.installEventFilter(self)
        layout.addWidget(front_lbl)
        layout.addWidget(self.front_edit)

        back_lbl = QLabel("Verso (resposta)", page)
        back_lbl.setObjectName("PanelTitle")
        self.back_edit = QPlainTextEdit(page)
        self.back_edit.setObjectName("FlashcardsEditorField")
        self.back_edit.setPlaceholderText("Digite a resposta…")
        self.back_edit.setMinimumHeight(96)
        self.back_edit.setMaximumHeight(180)
        self.back_edit.installEventFilter(self)
        layout.addWidget(back_lbl)
        layout.addWidget(self.back_edit)

        tags_lbl = QLabel("Tags (opcional, separadas por vírgula)", page)
        tags_lbl.setObjectName("PanelTitle")
        self.tags_edit = QLineEdit(page)
        self.tags_edit.setObjectName("SidebarSearch")
        self.tags_edit.setPlaceholderText("ex.: revisão, prova, capítulo 2")
        self.tags_edit.installEventFilter(self)
        layout.addWidget(tags_lbl)
        layout.addWidget(self.tags_edit)

        self.card_error_label = QLabel("", page)
        self.card_error_label.setObjectName("FlashcardsModalError")
        self.card_error_label.setWordWrap(True)
        self.card_error_label.hide()
        layout.addWidget(self.card_error_label)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 6, 0, 0)
        btn_row.setSpacing(8)

        hint = QLabel("Ctrl+Enter para salvar · Esc para cancelar", page)
        hint.setObjectName("FlashcardsSubtitle")

        self.card_cancel_btn = QPushButton("Cancelar", page)
        self.card_cancel_btn.setObjectName("FlashcardsSecondaryBtn")
        self.card_cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.card_cancel_btn.clicked.connect(self.dismiss)

        self.card_save_btn = QPushButton("Salvar card", page)
        self.card_save_btn.setObjectName("FlashcardsPrimaryBtn")
        self.card_save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.card_save_btn.clicked.connect(self.submit_card)

        btn_row.addWidget(hint, 1)
        btn_row.addWidget(self.card_cancel_btn)
        btn_row.addWidget(self.card_save_btn)
        layout.addLayout(btn_row)
        return page

    def _build_text_page(self) -> QWidget:
        page = QWidget(self.panel)
        page.setObjectName("FlashcardsCardInner")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.text_prompt_label = QLabel("", page)
        self.text_prompt_label.setObjectName("PanelTitle")
        layout.addWidget(self.text_prompt_label)

        self.text_input = QLineEdit(page)
        self.text_input.setObjectName("SidebarSearch")
        self.text_input.installEventFilter(self)
        self.text_input.returnPressed.connect(self.submit_text)
        layout.addWidget(self.text_input)

        self.text_error_label = QLabel("", page)
        self.text_error_label.setObjectName("FlashcardsModalError")
        self.text_error_label.setWordWrap(True)
        self.text_error_label.hide()
        layout.addWidget(self.text_error_label)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 8, 0, 0)
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        self.text_cancel_btn = QPushButton("Cancelar", page)
        self.text_cancel_btn.setObjectName("FlashcardsSecondaryBtn")
        self.text_cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.text_cancel_btn.clicked.connect(self.dismiss)

        self.text_save_btn = QPushButton("Salvar", page)
        self.text_save_btn.setObjectName("FlashcardsPrimaryBtn")
        self.text_save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.text_save_btn.clicked.connect(self.submit_text)

        btn_row.addWidget(self.text_cancel_btn)
        btn_row.addWidget(self.text_save_btn)
        layout.addLayout(btn_row)
        return page

    def _build_confirm_page(self) -> QWidget:
        page = QWidget(self.panel)
        page.setObjectName("FlashcardsCardInner")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        self.confirm_message_label = QLabel("", page)
        self.confirm_message_label.setObjectName("FlashcardsCardAnswer")
        self.confirm_message_label.setWordWrap(True)
        layout.addWidget(self.confirm_message_label)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 6, 0, 0)
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        self.confirm_cancel_btn = QPushButton("Cancelar", page)
        self.confirm_cancel_btn.setObjectName("FlashcardsSecondaryBtn")
        self.confirm_cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.confirm_cancel_btn.clicked.connect(self.dismiss)

        self.confirm_ok_btn = QPushButton("Confirmar", page)
        self.confirm_ok_btn.setObjectName("FlashcardsPrimaryBtn")
        self.confirm_ok_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.confirm_ok_btn.clicked.connect(self.submit_confirm)

        btn_row.addWidget(self.confirm_cancel_btn)
        btn_row.addWidget(self.confirm_ok_btn)
        layout.addLayout(btn_row)
        return page

    # ------------------------------------------------------------------ #
    # Sincronização com janela host e tema                               #
    # ------------------------------------------------------------------ #

    def _sync_host(self) -> None:
        new_host = _resolve_host(self._owner)
        if new_host is not self._host:
            try:
                self._host.removeEventFilter(self)
            except RuntimeError:
                pass
            self._host = new_host
            self.setParent(new_host)
            self._host.installEventFilter(self)
        self.setGeometry(self._host.rect())

    def apply_theme(self, p: Palette) -> None:
        self._palette = p
        self.close_btn.setIcon(icons.icon("close", p.muted))
        self.update()

    def cleanup(self) -> None:
        try:
            self._host.removeEventFilter(self)
        except RuntimeError:
            pass
        self._clear_callbacks()
        self.hide()

    def _clear_callbacks(self) -> None:
        self._card_submit_cb = None
        self._text_submit_cb = None
        self._confirm_cb = None
        self._cancel_cb = None

    def _open_page(self, page_index: int, title: str, focus_widget: QWidget) -> None:
        self._previous_focus = QApplication.focusWidget()
        self._sync_host()
        self.title_label.setText(title)

        for idx in range(self.pages.count()):
            page = self.pages.widget(idx)
            if idx == page_index:
                page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            else:
                page.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)

        self.pages.setCurrentIndex(page_index)
        self._update_panel_dimensions(page_index)
        self.show()
        self.raise_()
        focus_widget.setFocus()

    def _update_panel_dimensions(self, page_index: int) -> None:
        avail_w = max(320, self._host.width() - 48)
        if page_index == self._PAGE_CARD:
            target_w = min(520, avail_w)
            self.panel.setFixedWidth(target_w)
            self.panel.setMinimumHeight(0)
            self.panel.setMaximumHeight(max(480, self._host.height() - 48))
        else:
            target_w = min(420, avail_w)
            self.panel.setFixedWidth(target_w)
            self.panel.setMinimumHeight(0)
            self.panel.setMaximumHeight(16777215)
        self.pages.updateGeometry()
        self.panel.updateGeometry()
        self.panel.adjustSize()
        if self.layout() is not None:
            self.layout().activate()

    def _finish_close(self, *, cancelled: bool) -> None:
        cancel_cb = self._cancel_cb if cancelled else None
        self._clear_callbacks()
        self.hide()
        prev = self._previous_focus
        self._previous_focus = None
        if prev is not None and prev is not self and not prev.isHidden():
            try:
                prev.setFocus()
            except RuntimeError:
                pass
        if cancel_cb is not None:
            cancel_cb()
        self.closed.emit()

    @property
    def is_open(self) -> bool:
        return not self.isHidden()

    def dismiss(self) -> None:
        """Fecha e cancela o modal atual sem travar a UI."""
        if not self.is_open:
            return
        self._finish_close(cancelled=True)

    # ------------------------------------------------------------------ #
    # APIs de abertura                                                   #
    # ------------------------------------------------------------------ #

    def open_card_editor(
        self,
        decks: list[Deck],
        *,
        selected_deck_id: int | None = None,
        card: Card | None = None,
        on_submit: Callable[[int, str, str, str], str | None],
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        self._clear_callbacks()
        self._card_submit_cb = on_submit
        self._cancel_cb = on_cancel

        self.deck_combo.clear()
        target_deck_id = card.deck_id if card is not None else selected_deck_id
        selected_idx = 0
        for idx, deck in enumerate(decks):
            self.deck_combo.addItem(deck.name, deck.id)
            if target_deck_id is not None and deck.id == target_deck_id:
                selected_idx = idx
        if decks:
            self.deck_combo.setCurrentIndex(selected_idx)

        self.front_edit.setPlainText(card.front if card is not None else "")
        self.back_edit.setPlainText(card.back if card is not None else "")
        self.tags_edit.setText(card.tags if card is not None else "")
        self.card_error_label.hide()
        self.card_save_btn.setText("Salvar card" if card is not None else "Adicionar card")

        title = "Editar card" if card is not None else "Novo card"
        self._open_page(self._PAGE_CARD, title, self.front_edit)

    def open_text_prompt(
        self,
        title: str,
        label: str,
        *,
        text: str = "",
        placeholder: str = "",
        confirm_label: str = "Salvar",
        on_submit: Callable[[str], str | None],
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        self._clear_callbacks()
        self._text_submit_cb = on_submit
        self._cancel_cb = on_cancel

        self.text_prompt_label.setText(label)
        self.text_input.setPlaceholderText(placeholder)
        self.text_input.setText(text)
        self.text_input.selectAll()
        self.text_error_label.hide()
        self.text_save_btn.setText(confirm_label)

        self._open_page(self._PAGE_TEXT, title, self.text_input)

    def open_confirm(
        self,
        title: str,
        message: str,
        *,
        confirm_label: str = "Confirmar",
        danger: bool = False,
        on_confirm: Callable[[], None],
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        self._clear_callbacks()
        self._confirm_cb = on_confirm
        self._cancel_cb = on_cancel

        self.confirm_message_label.setText(message)
        self.confirm_cancel_btn.show()
        self.confirm_ok_btn.setText(confirm_label)
        self.confirm_ok_btn.setObjectName(
            "FlashcardsDangerBtn" if danger else "FlashcardsPrimaryBtn"
        )
        st = self.confirm_ok_btn.style()
        if st is not None:
            st.unpolish(self.confirm_ok_btn)
            st.polish(self.confirm_ok_btn)

        self._open_page(self._PAGE_CONFIRM, title, self.confirm_ok_btn)

    def open_notice(
        self,
        title: str,
        message: str,
        *,
        button_label: str = "Entendi",
        on_close: Callable[[], None] | None = None,
    ) -> None:
        self._clear_callbacks()
        self._confirm_cb = on_close
        self._cancel_cb = on_close

        self.confirm_message_label.setText(message)
        self.confirm_cancel_btn.hide()
        self.confirm_ok_btn.setText(button_label)
        self.confirm_ok_btn.setObjectName("FlashcardsPrimaryBtn")
        st = self.confirm_ok_btn.style()
        if st is not None:
            st.unpolish(self.confirm_ok_btn)
            st.polish(self.confirm_ok_btn)

        self._open_page(self._PAGE_CONFIRM, title, self.confirm_ok_btn)

    # ------------------------------------------------------------------ #
    # Submissão e validação                                              #
    # ------------------------------------------------------------------ #

    def submit_card(self) -> bool:
        if self.deck_combo.count() == 0:
            self.card_error_label.setText("Crie um baralho antes de adicionar um card.")
            self.card_error_label.show()
            return False
        front = self.front_edit.toPlainText().strip()
        back = self.back_edit.toPlainText().strip()
        if not front:
            self.card_error_label.setText("A frente do card não pode ficar vazia.")
            self.card_error_label.show()
            self.front_edit.setFocus()
            return False
        if not back:
            self.card_error_label.setText("O verso do card não pode ficar vazio.")
            self.card_error_label.show()
            self.back_edit.setFocus()
            return False

        deck_id = int(self.deck_combo.currentData())
        tags = self.tags_edit.text().strip()
        if self._card_submit_cb is not None:
            error = self._card_submit_cb(deck_id, front, back, tags)
            if error:
                self.card_error_label.setText(error)
                self.card_error_label.show()
                return False
        self._finish_close(cancelled=False)
        return True

    def submit_text(self) -> bool:
        value = self.text_input.text().strip()
        if not value:
            self.text_error_label.setText("O nome não pode ficar vazio.")
            self.text_error_label.show()
            self.text_input.setFocus()
            return False
        if self._text_submit_cb is not None:
            error = self._text_submit_cb(value)
            if error:
                self.text_error_label.setText(error)
                self.text_error_label.show()
                self.text_input.setFocus()
                return False
        self._finish_close(cancelled=False)
        return True

    def submit_confirm(self) -> None:
        cb = self._confirm_cb
        self._finish_close(cancelled=False)
        if cb is not None:
            cb()

    # ------------------------------------------------------------------ #
    # Eventos: backdrop, redimensionamento e atalhos                     #
    # ------------------------------------------------------------------ #

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 115))
        painter.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            if not self.panel.geometry().contains(pos):
                self.dismiss()
                event.accept()
                return
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        mods = event.modifiers()
        if key == Qt.Key.Key_Escape:
            self.dismiss()
            event.accept()
            return
        if (
            self.pages.currentIndex() == self._PAGE_CARD
            and bool(mods & Qt.KeyboardModifier.ControlModifier)
            and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        ):
            self.submit_card()
            event.accept()
            return
        super().keyPressEvent(event)

    def eventFilter(self, obj, event) -> bool:
        if obj is self._host and event.type() == QEvent.Type.Resize:
            self.setGeometry(self._host.rect())
            if self.is_open:
                self._update_panel_dimensions(self.pages.currentIndex())
                self.raise_()
        elif event.type() == QEvent.Type.KeyPress and self.is_open:
            key = event.key()
            mods = event.modifiers()
            if key == Qt.Key.Key_Escape:
                self.dismiss()
                return True
            if (
                self.pages.currentIndex() == self._PAGE_CARD
                and bool(mods & Qt.KeyboardModifier.ControlModifier)
                and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            ):
                self.submit_card()
                return True
        return super().eventFilter(obj, event)
