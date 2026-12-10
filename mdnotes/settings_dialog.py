"""Overlay modal in-window de Configurações (Ctrl+,).

Usa um `QWidget` filho sobre a `MainWindow` com backdrop escuro semitransparente
para evitar problemas de foco/empilhamento de popups em compositores Wayland (ex.: Niri).
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QKeySequence, QMouseEvent, QPainter, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import icons, theme
from .drawing.canvas import (
    DEFAULT_PEN_CURSOR,
    PEN_CURSOR_CROSS,
    PEN_CURSOR_DOT,
    PEN_CURSOR_RING,
    PEN_CURSOR_STYLES,
)
from .theme import Palette

THEME_OPTIONS: tuple[tuple[str, str], ...] = (
    (theme.LIGHT, "Claro"),
    (theme.DARK, "Escuro"),
)

PEN_CURSOR_OPTIONS: tuple[tuple[str, str], ...] = (
    (PEN_CURSOR_DOT, "Ponto"),
    (PEN_CURSOR_CROSS, "Cruz"),
    (PEN_CURSOR_RING, "Círculo"),
)


class SettingsOverlay(QWidget):
    """Card modal de Configurações embutido na janela principal."""

    themeSelected = Signal(str)
    penCursorSelected = Signal(str)
    closed = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        theme_name: str = theme.LIGHT,
        pen_cursor: str = DEFAULT_PEN_CURSOR,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SettingsOverlay")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

        self._host: QWidget | None = parent
        self._palette: Palette | None = None
        self._previous_focus: QWidget | None = None

        self._build_ui(theme_name=theme_name, pen_cursor=pen_cursor)

        esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        esc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        esc.activated.connect(self.dismiss)

        if self._host is not None:
            self._host.installEventFilter(self)
        self.hide()

    def _build_ui(self, *, theme_name: str, pen_cursor: str) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)
        outer.addStretch(1)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch(1)

        self.panel = QFrame(self)
        self.panel.setObjectName("SettingsCard")
        self.panel.setMinimumWidth(400)

        card_layout = QVBoxLayout(self.panel)
        card_layout.setContentsMargins(22, 18, 22, 22)
        card_layout.setSpacing(16)

        # Cabeçalho limpo: título + botão ×
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        self.title_label = QLabel("Configurações", self.panel)
        self.title_label.setObjectName("SettingsModalTitle")
        header.addWidget(self.title_label)
        header.addStretch(1)

        self.close_btn = QToolButton(self.panel)
        self.close_btn.setObjectName("SettingsCloseBtn")
        self.close_btn.setToolTip("Fechar  (Esc)")
        self.close_btn.setIconSize(QSize(15, 15))
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(self.dismiss)
        header.addWidget(self.close_btn)
        card_layout.addLayout(header)

        # Seção: Tema
        theme_section = QVBoxLayout()
        theme_section.setSpacing(8)
        theme_lbl = QLabel("TEMA", self.panel)
        theme_lbl.setObjectName("SettingsSectionLabel")
        theme_section.addWidget(theme_lbl)

        theme_row = QHBoxLayout()
        theme_row.setSpacing(8)
        self._theme_group = QButtonGroup(self)
        self._theme_group.setExclusive(True)
        self.theme_buttons: dict[str, QPushButton] = {}
        for key, label in THEME_OPTIONS:
            btn = QPushButton(label, self.panel)
            btn.setObjectName("SettingsOptionBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, k=key: self.themeSelected.emit(k))
            self._theme_group.addButton(btn)
            self.theme_buttons[key] = btn
            theme_row.addWidget(btn, 1)
        theme_section.addLayout(theme_row)
        card_layout.addLayout(theme_section)

        # Seção: Cursor da caneta
        cursor_section = QVBoxLayout()
        cursor_section.setSpacing(8)
        cursor_lbl = QLabel("CURSOR DA CANETA", self.panel)
        cursor_lbl.setObjectName("SettingsSectionLabel")
        cursor_section.addWidget(cursor_lbl)

        cursor_row = QHBoxLayout()
        cursor_row.setSpacing(8)
        self._cursor_group = QButtonGroup(self)
        self._cursor_group.setExclusive(True)
        self.cursor_buttons: dict[str, QPushButton] = {}
        for key, label in PEN_CURSOR_OPTIONS:
            btn = QPushButton(label, self.panel)
            btn.setObjectName("SettingsOptionBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, k=key: self.penCursorSelected.emit(k))
            self._cursor_group.addButton(btn)
            self.cursor_buttons[key] = btn
            cursor_row.addWidget(btn, 1)
        cursor_section.addLayout(cursor_row)

        hint_lbl = QLabel("Aplicado às ferramentas Caneta e Borracha no modo de desenho.", self.panel)
        hint_lbl.setObjectName("SettingsHintLabel")
        hint_lbl.setWordWrap(True)
        cursor_section.addWidget(hint_lbl)
        card_layout.addLayout(cursor_section)

        row.addWidget(self.panel)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(1)

        self.sync_state(theme_name=theme_name, pen_cursor=pen_cursor)

    # ------------------------------------------------------------------ #
    # API pública                                                        #
    # ------------------------------------------------------------------ #

    @property
    def is_open(self) -> bool:
        return self.isVisible()

    def sync_state(self, *, theme_name: str, pen_cursor: str) -> None:
        current_theme = theme.DARK if theme_name == theme.DARK else theme.LIGHT
        for key, btn in self.theme_buttons.items():
            btn.setChecked(key == current_theme)

        current_cursor = pen_cursor if pen_cursor in PEN_CURSOR_STYLES else DEFAULT_PEN_CURSOR
        for key, btn in self.cursor_buttons.items():
            btn.setChecked(key == current_cursor)

    def open_settings(self, *, theme_name: str, pen_cursor: str) -> None:
        self.sync_state(theme_name=theme_name, pen_cursor=pen_cursor)
        self._previous_focus = QApplication.focusWidget()
        if self._host is not None:
            self.setGeometry(self._host.rect())
        self.show()
        self.raise_()
        self.setFocus(Qt.FocusReason.PopupFocusReason)

    def dismiss(self) -> None:
        if not self.isVisible():
            return
        self.hide()
        prev = self._previous_focus
        self._previous_focus = None
        if prev is not None:
            try:
                if prev.isVisible():
                    prev.setFocus()
            except RuntimeError:
                pass
        self.closed.emit()

    def apply_theme(self, p: Palette) -> None:
        self._palette = p
        self.close_btn.setIcon(icons.icon("close", p.muted))
        for widget in (self, self.panel, *self.theme_buttons.values(), *self.cursor_buttons.values()):
            style = widget.style()
            if style is not None:
                style.unpolish(widget)
                style.polish(widget)
            widget.update()

    def cleanup(self) -> None:
        if self._host is not None:
            try:
                self._host.removeEventFilter(self)
            except RuntimeError:
                pass
        self.hide()

    # ------------------------------------------------------------------ #
    # Eventos: backdrop, redimensionamento e Esc                         #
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
        if event.key() == Qt.Key.Key_Escape:
            self.dismiss()
            event.accept()
            return
        super().keyPressEvent(event)

    def eventFilter(self, obj, event) -> bool:
        if obj is self._host and event.type() == QEvent.Type.Resize:
            self.setGeometry(self._host.rect())
            if self.is_open:
                self.raise_()
        return super().eventFilter(obj, event)


SettingsDialog = SettingsOverlay
