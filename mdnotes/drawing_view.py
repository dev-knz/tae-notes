"""Visualização de um caderno de desenho (.taedraw): canvas + barra flutuante + desfazer/refazer + auto-save."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPen, QPixmap, QShortcut, QUndoCommand, QUndoStack
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import icons, storage
from .drawing_canvas import TOOL_ERASER, TOOL_PEN, DrawingCanvas
from .drawing_model import (
    BACKGROUNDS,
    COLOR_TOKENS,
    HIGHLIGHTER_ALPHA,
    WIDTH_HIGHLIGHTER,
    WIDTH_MEDIUM,
    WIDTH_THIN,
    Stroke,
    dumps_document,
    loads_document,
    resolve_color,
)
from .theme import DARK, Palette

AUTOSAVE_DEBOUNCE_MS = 700

COLOR_LABELS = {
    "ink": "Preto / Branco (adapta ao tema)",
    "blue": "Azul",
    "green": "Verde",
    "orange": "Laranja",
    "red": "Vermelho",
    "purple": "Roxo",
}
BACKGROUND_LABELS = {"plain": "Fundo liso", "dots": "Fundo pontilhado", "lines": "Fundo pautado"}


class _StrokeChangeCommand(QUndoCommand):
    """Comando de desfazer/refazer: adiciona e/ou remove traços. O 1º redo é ignorado (já aplicado)."""

    def __init__(self, canvas: DrawingCanvas, added: list[Stroke], removed: list[Stroke], text: str) -> None:
        super().__init__(text)
        self._canvas = canvas
        self._added = list(added)
        self._removed = list(removed)
        self._first = True

    def redo(self) -> None:
        if self._first:
            self._first = False
            return
        for stroke in self._removed:
            self._canvas.remove_stroke(stroke.id)
        for stroke in self._added:
            self._canvas.add_stroke(stroke)

    def undo(self) -> None:
        for stroke in self._added:
            self._canvas.remove_stroke(stroke.id)
        for stroke in self._removed:
            self._canvas.add_stroke(stroke)


def _swatch_icon(color_hex: str) -> QIcon:
    pm = QPixmap(32, 32)
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color_hex))
    painter.drawEllipse(QRectF(2.0, 2.0, 12.0, 12.0))
    painter.end()
    return QIcon(pm)


def _width_icon(color_hex: str, width: float, highlighter: bool) -> QIcon:
    pm = QPixmap(48, 32)
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    color = QColor(color_hex)
    if highlighter:
        color.setAlphaF(max(HIGHLIGHTER_ALPHA, 0.45))
    cap = Qt.PenCapStyle.FlatCap if highlighter else Qt.PenCapStyle.RoundCap
    painter.setPen(QPen(color, width, Qt.PenStyle.SolidLine, cap))
    painter.drawLine(4, 8, 20, 8)
    painter.end()
    return QIcon(pm)


class DrawingView(QWidget):
    """Área central para arquivos .taedraw."""

    metaChanged = Signal(int, bool)   # (nº de traços, tem alterações não salvas)
    aboutToSave = Signal()            # emitido imediatamente antes de gravar no disco
    saveFailed = Signal(str)

    def __init__(self, parent=None, use_opengl: bool = True, autosave_ms: int = AUTOSAVE_DEBOUNCE_MS) -> None:
        super().__init__(parent)
        self.setObjectName("DrawingView")
        self._path: Path | None = None
        self._palette: Palette | None = None
        self._extra_dirty = False
        self._last_text = ""
        self._needs_fit = False

        self.canvas = DrawingCanvas(self, use_opengl=use_opengl)
        self._undo = QUndoStack(self)
        self._save_timer = QTimer(self, singleShot=True, interval=autosave_ms)
        self._save_timer.timeout.connect(self.flush)

        self.canvas.strokeAdded.connect(self._on_stroke_added)
        self.canvas.strokesErased.connect(self._on_strokes_erased)
        self.canvas.zoomChanged.connect(self._update_zoom_label)
        self._undo.indexChanged.connect(self._on_stack_changed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.canvas, 1)

        self._build_toolbar()
        self._build_shortcuts()
        self._sync_toolbar_state()

    # ------------------------------------------------------------------ #
    # Barra de ferramentas flutuante                                     #
    # ------------------------------------------------------------------ #

    def _tool_button(self, tooltip: str, checkable: bool = True) -> QToolButton:
        btn = QToolButton(self._toolbar)
        btn.setObjectName("DrawToolBtn")
        btn.setCheckable(checkable)
        btn.setToolTip(tooltip)
        btn.setIconSize(QSize(16, 16))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return btn

    def _separator(self) -> QFrame:
        sep = QFrame(self._toolbar)
        sep.setObjectName("DrawToolbarSep")
        sep.setFixedSize(1, 18)
        return sep

    def _build_toolbar(self) -> None:
        self._toolbar = QFrame(self)
        self._toolbar.setObjectName("DrawToolbar")
        row = QHBoxLayout(self._toolbar)
        row.setContentsMargins(6, 4, 6, 4)
        row.setSpacing(2)

        # Ferramentas: caneta / borracha de traço
        self.pen_btn = self._tool_button("Caneta")
        self.eraser_btn = self._tool_button("Borracha de traço (apaga o traço inteiro)")
        tool_group = QButtonGroup(self)
        tool_group.setExclusive(True)
        for btn, tool in ((self.pen_btn, TOOL_PEN), (self.eraser_btn, TOOL_ERASER)):
            tool_group.addButton(btn)
            btn.clicked.connect(lambda _=False, t=tool: self.set_tool(t))
            row.addWidget(btn)
        row.addWidget(self._separator())

        # Cores
        self.color_btns: dict[str, QToolButton] = {}
        color_group = QButtonGroup(self)
        color_group.setExclusive(True)
        for token in COLOR_TOKENS:
            btn = self._tool_button(f"Cor: {COLOR_LABELS[token]}")
            color_group.addButton(btn)
            btn.clicked.connect(lambda _=False, t=token: self.set_color(t))
            self.color_btns[token] = btn
            row.addWidget(btn)
        row.addWidget(self._separator())

        # Espessuras: fina, média e marca-texto
        self.width_btns: dict[str, QToolButton] = {}
        width_group = QButtonGroup(self)
        width_group.setExclusive(True)
        for key, label in (("thin", "Fina"), ("medium", "Média"), ("highlighter", "Marca-texto (semitransparente)")):
            btn = self._tool_button(f"Espessura: {label}")
            width_group.addButton(btn)
            btn.clicked.connect(lambda _=False, k=key: self.set_width_preset(k))
            self.width_btns[key] = btn
            row.addWidget(btn)
        row.addWidget(self._separator())

        # Desfazer / refazer / fundo / resetar visualização
        self.undo_btn = self._tool_button("Desfazer  (Ctrl+Z)", checkable=False)
        self.undo_btn.clicked.connect(self.undo)
        self.redo_btn = self._tool_button("Refazer  (Ctrl+Y)", checkable=False)
        self.redo_btn.clicked.connect(self.redo)
        self.bg_btn = self._tool_button("Alternar fundo (liso / pontilhado / pautado)", checkable=False)
        self.bg_btn.clicked.connect(self.cycle_background)

        self.reset_zoom_btn = QToolButton(self._toolbar)
        self.reset_zoom_btn.setObjectName("DrawZoomBtn")
        self.reset_zoom_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.reset_zoom_btn.setIconSize(QSize(13, 13))
        self.reset_zoom_btn.setText("100%")
        self.reset_zoom_btn.setToolTip("Resetar visualização normal da página  (Ctrl+0)")
        self.reset_zoom_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_zoom_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.reset_zoom_btn.clicked.connect(self.reset_zoom)

        for btn in (self.undo_btn, self.redo_btn):
            row.addWidget(btn)
        row.addWidget(self._separator())
        row.addWidget(self.bg_btn)
        row.addWidget(self._separator())
        row.addWidget(self.reset_zoom_btn)

        self._undo.canUndoChanged.connect(self.undo_btn.setEnabled)
        self._undo.canRedoChanged.connect(self.redo_btn.setEnabled)
        self.undo_btn.setEnabled(False)
        self.redo_btn.setEnabled(False)

        self._toolbar.adjustSize()
        self._toolbar.raise_()

    def _build_shortcuts(self) -> None:
        for keys, slot in (
            ("Ctrl+Z", self.undo),
            ("Ctrl+Y", self.redo),
            ("Ctrl+Shift+Z", self.redo),
        ):
            sc = QShortcut(QKeySequence(keys), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(slot)

    def _reposition_toolbar(self) -> None:
        self._toolbar.adjustSize()
        x = max(8, (self.width() - self._toolbar.width()) // 2)
        self._toolbar.move(x, 12)
        self._toolbar.raise_()

    def _update_zoom_label(self, _scale: float | None = None) -> None:
        self.reset_zoom_btn.setText(f"{self.canvas.zoom_percent()}%")
        self._reposition_toolbar()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_zoom_label()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._reposition_toolbar()
        if self._needs_fit:
            self._needs_fit = False
            self.canvas.reset_view()

    def _sync_toolbar_state(self) -> None:
        self.pen_btn.setChecked(self.canvas.tool == TOOL_PEN)
        self.eraser_btn.setChecked(self.canvas.tool == TOOL_ERASER)
        for token, btn in self.color_btns.items():
            btn.setChecked(token == self.canvas.color)
        if self.canvas.is_highlighter:
            key = "highlighter"
        elif self.canvas.pen_width <= WIDTH_THIN + 1e-6:
            key = "thin"
        else:
            key = "medium"
        for k, btn in self.width_btns.items():
            btn.setChecked(k == key)

    # ------------------------------------------------------------------ #
    # Ferramentas                                                        #
    # ------------------------------------------------------------------ #

    def set_tool(self, tool: str) -> None:
        self.canvas.set_tool(tool)
        self._sync_toolbar_state()

    def set_color(self, token: str) -> None:
        self.canvas.set_color(token)
        self.canvas.set_tool(TOOL_PEN)
        self._sync_toolbar_state()

    def set_width_preset(self, key: str) -> None:
        presets = {
            "thin": (WIDTH_THIN, False),
            "medium": (WIDTH_MEDIUM, False),
            "highlighter": (WIDTH_HIGHLIGHTER, True),
        }
        width, highlighter = presets[key]
        self.canvas.set_pen(width, highlighter)
        self.canvas.set_tool(TOOL_PEN)
        self._sync_toolbar_state()

    def cycle_background(self) -> None:
        idx = BACKGROUNDS.index(self.canvas.background)
        self.canvas.set_background(BACKGROUNDS[(idx + 1) % len(BACKGROUNDS)])
        self._extra_dirty = True
        self._after_change()
        self._update_bg_tooltip()

    def _update_bg_tooltip(self) -> None:
        self.bg_btn.setToolTip(
            f"{BACKGROUND_LABELS[self.canvas.background]} — clique para alternar (liso / pontilhado / pautado)"
        )

    def undo(self) -> None:
        self._undo.undo()

    def redo(self) -> None:
        self._undo.redo()

    def zoom_by(self, factor: float) -> None:
        self.canvas.zoom_by(factor)

    def reset_zoom(self) -> None:
        self.canvas.reset_view(scroll_to_top=False)

    # ------------------------------------------------------------------ #
    # Alterações e estado                                                #
    # ------------------------------------------------------------------ #

    def _on_stroke_added(self, stroke: Stroke) -> None:
        self._undo.push(_StrokeChangeCommand(self.canvas, [stroke], [], "Desenhar traço"))

    def _on_strokes_erased(self, strokes: list[Stroke]) -> None:
        self._undo.push(_StrokeChangeCommand(self.canvas, [], strokes, "Apagar traço"))

    def _on_stack_changed(self, _index: int) -> None:
        self._after_change()

    def _after_change(self) -> None:
        if self.is_dirty and self._path is not None:
            self._save_timer.start()
        self.metaChanged.emit(self.canvas.stroke_count, self.is_dirty)

    @property
    def is_dirty(self) -> bool:
        return (not self._undo.isClean()) or self._extra_dirty

    @property
    def path(self) -> Path | None:
        return self._path

    def set_path(self, path: Path) -> None:
        self._path = path

    @property
    def last_text(self) -> str:
        return self._last_text

    # ------------------------------------------------------------------ #
    # Persistência                                                       #
    # ------------------------------------------------------------------ #

    def load_file(self, path: Path) -> None:
        """Carrega um .taedraw. Levanta OSError ou DrawingFormatError se não for possível."""
        text = storage.read_note(path)
        doc = loads_document(text)
        self._save_timer.stop()
        self._path = path
        self.canvas.load(doc.strokes, doc.background)
        self._undo.clear()
        self._undo.setClean()
        self._extra_dirty = False
        self._last_text = text
        self._update_bg_tooltip()
        self._sync_toolbar_state()
        if self.isVisible():
            self.canvas.reset_view()
        else:
            self._needs_fit = True
        self.metaChanged.emit(self.canvas.stroke_count, False)

    def clear_document(self) -> None:
        self._save_timer.stop()
        self._path = None
        self.canvas.clear_strokes()
        self._undo.clear()
        self._undo.setClean()
        self._extra_dirty = False
        self._last_text = ""
        self.metaChanged.emit(0, False)

    def flush(self) -> bool:
        """Grava imediatamente se houver alterações pendentes. Retorna False em caso de erro."""
        self._save_timer.stop()
        path = self._path
        if path is None or not self.is_dirty:
            return True
        if not path.exists():
            return True  # arquivo removido/movido externamente: não recria
        text = dumps_document(self.canvas.strokes(), self.canvas.background)
        self.aboutToSave.emit()
        try:
            storage.write_note(path, text)
        except OSError as exc:
            self.saveFailed.emit(str(exc))
            return False
        self._last_text = text
        self._undo.setClean()
        self._extra_dirty = False
        self.metaChanged.emit(self.canvas.stroke_count, False)
        return True

    # ------------------------------------------------------------------ #
    # Tema                                                               #
    # ------------------------------------------------------------------ #

    def apply_theme(self, p: Palette) -> None:
        self._palette = p
        self.canvas.set_theme(p)
        dark = p.name == DARK
        strong = p.text_strong
        self.pen_btn.setIcon(icons.icon("pen", strong))
        self.eraser_btn.setIcon(icons.icon("eraser", strong))
        self.undo_btn.setIcon(icons.icon("undo", strong))
        self.redo_btn.setIcon(icons.icon("redo", strong))
        self.bg_btn.setIcon(icons.icon("grid", strong))
        self.reset_zoom_btn.setIcon(icons.icon("rotate_ccw", p.muted))
        for token, btn in self.color_btns.items():
            btn.setIcon(_swatch_icon(resolve_color(token, dark)))
        self.width_btns["thin"].setIcon(_width_icon(strong, 1.4, False))
        self.width_btns["medium"].setIcon(_width_icon(strong, 3.2, False))
        self.width_btns["highlighter"].setIcon(_width_icon(strong, 9.0, True))
        self._update_bg_tooltip()
        self._reposition_toolbar()
