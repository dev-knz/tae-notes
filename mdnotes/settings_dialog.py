"""Diálogo modal minimalista de Configurações (Ctrl+,)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from . import theme
from .drawing.canvas import (
    DEFAULT_PEN_CURSOR,
    PEN_CURSOR_CROSS,
    PEN_CURSOR_DOT,
    PEN_CURSOR_RING,
    PEN_CURSOR_STYLES,
)

THEME_OPTIONS: tuple[tuple[str, str], ...] = (
    (theme.LIGHT, "Claro"),
    (theme.DARK, "Escuro"),
)

PEN_CURSOR_OPTIONS: tuple[tuple[str, str], ...] = (
    (PEN_CURSOR_DOT, "Ponto"),
    (PEN_CURSOR_CROSS, "Cruz"),
    (PEN_CURSOR_RING, "Círculo da ponta"),
)


class SettingsDialog(QDialog):
    """Diálogo minimalista para preferências globais (Tema e Cursor da caneta)."""

    themeSelected = Signal(str)
    penCursorSelected = Signal(str)

    def __init__(
        self,
        *,
        theme_name: str = theme.LIGHT,
        pen_cursor: str = DEFAULT_PEN_CURSOR,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SettingsDialog")
        self.setWindowTitle("Configurações")
        self.setModal(True)
        self.setMinimumWidth(360)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(14)

        # Seção: Tema
        theme_section = QVBoxLayout()
        theme_section.setSpacing(6)
        theme_lbl = QLabel("TEMA")
        theme_lbl.setObjectName("SettingsSectionLabel")
        theme_section.addWidget(theme_lbl)

        theme_row = QHBoxLayout()
        theme_row.setSpacing(6)
        self._theme_group = QButtonGroup(self)
        self._theme_group.setExclusive(True)
        self.theme_buttons: dict[str, QPushButton] = {}
        current_theme = theme.DARK if theme_name == theme.DARK else theme.LIGHT
        for key, label in THEME_OPTIONS:
            btn = QPushButton(label)
            btn.setObjectName("SettingsOptionBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setChecked(key == current_theme)
            btn.clicked.connect(lambda _checked=False, k=key: self.themeSelected.emit(k))
            self._theme_group.addButton(btn)
            self.theme_buttons[key] = btn
            theme_row.addWidget(btn, 1)
        theme_section.addLayout(theme_row)
        layout.addLayout(theme_section)

        # Seção: Cursor da caneta
        cursor_section = QVBoxLayout()
        cursor_section.setSpacing(6)
        cursor_lbl = QLabel("CURSOR DA CANETA")
        cursor_lbl.setObjectName("SettingsSectionLabel")
        cursor_section.addWidget(cursor_lbl)

        cursor_row = QHBoxLayout()
        cursor_row.setSpacing(6)
        self._cursor_group = QButtonGroup(self)
        self._cursor_group.setExclusive(True)
        self.cursor_buttons: dict[str, QPushButton] = {}
        current_cursor = pen_cursor if pen_cursor in PEN_CURSOR_STYLES else DEFAULT_PEN_CURSOR
        for key, label in PEN_CURSOR_OPTIONS:
            btn = QPushButton(label)
            btn.setObjectName("SettingsOptionBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setChecked(key == current_cursor)
            btn.clicked.connect(lambda _checked=False, k=key: self.penCursorSelected.emit(k))
            self._cursor_group.addButton(btn)
            self.cursor_buttons[key] = btn
            cursor_row.addWidget(btn, 1)
        cursor_section.addLayout(cursor_row)

        hint_lbl = QLabel("Aplicado às ferramentas Caneta e Borracha no modo de desenho.")
        hint_lbl.setObjectName("SettingsHintLabel")
        hint_lbl.setWordWrap(True)
        cursor_section.addWidget(hint_lbl)
        layout.addLayout(cursor_section)

        # Rodapé: botão Fechar
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 6, 0, 0)
        footer.addStretch(1)
        self.close_btn = QPushButton("Fechar")
        self.close_btn.setDefault(True)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(self.accept)
        footer.addWidget(self.close_btn)
        layout.addLayout(footer)
