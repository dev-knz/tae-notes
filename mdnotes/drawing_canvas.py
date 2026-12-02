"""Canvas vetorial de desenho à mão livre: QGraphicsView com suporte a mesa digitalizadora.

O canvas cuida apenas da entrada (caneta/mouse), renderização, pan/zoom e fundo. Desfazer/refazer,
barra de ferramentas e persistência ficam em `drawing_view.DrawingView`.
"""

from __future__ import annotations

import math
import time
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QKeyEvent,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QPixmap,
    QPointingDevice,
    QPolygonF,
    QSurfaceFormat,
    QTabletEvent,
    QTransform,
)
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsItem,
    QGraphicsPathItem,
    QGraphicsScene,
    QGraphicsView,
    QMenu,
)

from . import storage
from .drawing_model import (
    BACKGROUNDS,
    DEFAULT_BACKGROUND,
    DEFAULT_COLOR,
    HIGHLIGHTER_ALPHA,
    PAGE_WIDTH,
    DrawingImage,
    PenSettings,
    Stroke,
    apply_pressure_curve,
    ema_step,
    new_stroke_id,
    resolve_color,
    segment_width_for_pressure,
    smooth_stroke_points,
)
from .shape_recognition import RecognizedShape, is_scribble_erase, recognize_shape
from .theme import DARK, Palette

TOOL_PEN = "pen"
TOOL_ERASER = "eraser"
TOOL_SELECT = "select"

MIN_SCALE = 0.25
MAX_SCALE = 6.0
MIN_POINT_DISTANCE = 0.85        # em unidades de cena: descarta pontos redundantes (escalado no zoom)
ERASER_RADIUS_PX = 7.0           # raio da borracha em pixels de tela
SCRIBBLE_ERASE_MARGIN_PX = 4.0   # margem justa da área de apagamento do rabisco
TABLET_MOUSE_GUARD_S = 0.15      # ignora mouse "fantasma" logo após eventos de caneta
DRAW_HOLD_DELAY_MS = 450         # tempo segurando parado para disparar Shape Snap
DRAW_HOLD_TOLERANCE_PX = 3.0     # limiar de tremor em pixels de tela durante a espera
SNAP_PULSE_DURATION_MS = 260     # duração do pulso visual sutil ao converter a forma
PATTERN_SPACING = 42.0
SCENE_MARGIN_X = 80.0
SCENE_MIN_HEIGHT = 2400.0
SCENE_EXTRA_BELOW = 1600.0
Z_IMAGE = -10.0                  # imagens sempre atrás de marca-textos e tinta
Z_HIGHLIGHTER = 1.0              # marca-texto sempre abaixo da tinta normal
Z_PEN = 10.0                     # traços de caneta sempre acima do marca-texto
MIN_IMAGE_SIZE = 32.0            # dimensão mínima (em unidades de cena) ao redimensionar imagem
HANDLE_SIZE_PX = 9.0             # tamanho visual das alças de redimensionamento em pixels de tela
_EPS = 0.01  # QRectF nulo (largura/altura 0) é ignorado por united(); usa-se tamanho mínimo
_LIVE_BOUNDS_CHUNK = 48.0        # folga temporária durante o traço para evitar rebuild de BSP a cada ponto
_STROKE_CACHE_MAX_AREA = 400_000.0  # área máxima em px² de cena para ativar DeviceCoordinateCache
_WIDTH_QUANT_STEPS = 4.0         # quantização de largura em 0,25 px para agrupar segmentos em poucos QPainterPaths


class StrokeItem(QGraphicsPathItem):
    """Traço vetorial com largura variável conforme a pressão (ou semitransparente, no marca-texto)."""

    def __init__(self, stroke: Stroke, dark: bool) -> None:
        super().__init__()
        self.stroke = stroke
        self._dark = dark
        self._qcolor = QColor(resolve_color(stroke.color, dark))
        self._hl_pen = self._make_highlighter_pen()
        self._poly = QPainterPath()
        self._width_buckets: dict[int, tuple[QPen, QPainterPath]] = {}
        self._last_bucket_key: int | None = None
        self._min_x = 0.0
        self._max_x = 0.0
        self._min_y = 0.0
        self._max_y = 0.0
        self._bounds = QRectF()
        self._bounds_padded = False
        self._shape_cache: QPainterPath | None = None
        self._snap_pulse_alpha = 0.0
        self._snap_pulse_color = "#9aa7b4"
        self.setZValue(Z_HIGHLIGHTER if stroke.highlighter else Z_PEN)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemUsesExtendedStyleOption, True)
        self._rebuild_path()

    def _make_highlighter_pen(self) -> QPen:
        color = QColor(self._qcolor)
        color.setAlphaF(HIGHLIGHTER_ALPHA)
        return QPen(
            color,
            self.stroke.width,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.FlatCap,
            Qt.PenJoinStyle.RoundJoin,
        )

    def _make_pen_for_width(self, width: float) -> QPen:
        return QPen(
            self._qcolor,
            width,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )

    def _bucket_for_width(self, width: float) -> tuple[int, QPainterPath]:
        key = max(1, int(round(width * _WIDTH_QUANT_STEPS)))
        entry = self._width_buckets.get(key)
        if entry is None:
            path = QPainterPath()
            self._width_buckets[key] = (self._make_pen_for_width(key / _WIDTH_QUANT_STEPS), path)
            return key, path
        return key, entry[1]

    # -- geometria ------------------------------------------------------ #

    def _tight_bounds(self) -> QRectF:
        return QRectF(
            self._min_x - _EPS,
            self._min_y - _EPS,
            max(self._max_x - self._min_x, 0.0) + 2 * _EPS,
            max(self._max_y - self._min_y, 0.0) + 2 * _EPS,
        )

    def _rebuild_width_buckets(self) -> None:
        self._width_buckets.clear()
        self._last_bucket_key = None
        pts = self.stroke.points
        if self.stroke.highlighter or len(pts) < 2:
            return

        # Caminho único quando todas as pressões caem no mesmo balde (ex.: monoline ou formas ajustadas)
        first_key = max(1, int(round(self.segment_width(0.5 * (pts[0][2] + pts[1][2])) * _WIDTH_QUANT_STEPS)))
        uniform = True
        for i in range(1, len(pts) - 1):
            k = max(1, int(round(self.segment_width(0.5 * (pts[i][2] + pts[i + 1][2])) * _WIDTH_QUANT_STEPS)))
            if k != first_key:
                uniform = False
                break
        if uniform:
            self._width_buckets[first_key] = (self._make_pen_for_width(first_key / _WIDTH_QUANT_STEPS), self._poly)
            self._last_bucket_key = first_key
            return

        if len(pts) == 2:
            w = self.segment_width(0.5 * (pts[0][2] + pts[1][2]))
            key, path = self._bucket_for_width(w)
            path.moveTo(pts[0][0], pts[0][1])
            path.lineTo(pts[1][0], pts[1][1])
            self._last_bucket_key = key
            return

        # Curvas quadráticas suaves distribuídas em poucos baldes de largura (tipicamente 4..10 drawPath)
        prev_x, prev_y = pts[0][0], pts[0][1]
        last_key: int | None = None
        n = len(pts)
        for i in range(1, n - 1):
            cx, cy, cp = pts[i]
            nx, ny, np_ = pts[i + 1]
            mx, my = 0.5 * (cx + nx), 0.5 * (cy + ny)
            w = self.segment_width(0.5 * (pts[i - 1][2] + cp))
            key, path = self._bucket_for_width(w)
            if key != last_key:
                path.moveTo(prev_x, prev_y)
            path.quadTo(cx, cy, mx, my)
            prev_x, prev_y = mx, my
            last_key = key

        lx, ly, lp = pts[-1]
        w_last = self.segment_width(0.5 * (pts[-2][2] + lp))
        key, path = self._bucket_for_width(w_last)
        if key != last_key:
            path.moveTo(prev_x, prev_y)
        path.lineTo(lx, ly)
        self._last_bucket_key = key

    def _rebuild_path(self) -> None:
        """Reconstrói o QPainterPath (com curvas quadráticas suaves), os baldes de largura e o bounding rect."""
        pts = self.stroke.points
        path = QPainterPath()
        if not pts:
            self._poly = path
            self._width_buckets.clear()
            self._last_bucket_key = None
            self._bounds = QRectF()
            self._bounds_padded = False
            self._shape_cache = None
            return

        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        self._min_x, self._max_x = min(xs), max(xs)
        self._min_y, self._max_y = min(ys), max(ys)
        self._bounds = self._tight_bounds()
        self._bounds_padded = False

        path.moveTo(pts[0][0], pts[0][1])
        if len(pts) == 2:
            path.lineTo(pts[1][0], pts[1][1])
        elif len(pts) >= 3:
            for i in range(1, len(pts) - 1):
                cx, cy, _ = pts[i]
                nx, ny, _ = pts[i + 1]
                path.quadTo(cx, cy, 0.5 * (cx + nx), 0.5 * (cy + ny))
            path.lineTo(pts[-1][0], pts[-1][1])

        self._poly = path
        self._shape_cache = None
        self._rebuild_width_buckets()

    def rebuild_from_points(self, points: list[tuple[float, float, float]]) -> None:
        """Substitui os pontos do traço (ex.: após suavização Chaikin ou Shape Snap) e consolida o QPainterPath."""
        self.setCacheMode(QGraphicsItem.CacheMode.NoCache)
        self.prepareGeometryChange()
        self.stroke.points = list(points)
        self._rebuild_path()
        self.update()

    def finalize(self) -> None:
        """Ajusta o retângulo delimitador final e ativa cache em pixmap para traços concluídos."""
        if self._bounds_padded and self.stroke.points:
            self.prepareGeometryChange()
            self._bounds = self._tight_bounds()
            self._bounds_padded = False
        br = self.boundingRect()
        if not br.isEmpty() and (br.width() * br.height()) <= _STROKE_CACHE_MAX_AREA:
            self.setCacheMode(QGraphicsItem.CacheMode.DeviceCoordinateCache)
        else:
            self.setCacheMode(QGraphicsItem.CacheMode.NoCache)

    def set_snap_pulse(self, alpha: float, color_hex: str | None = None) -> None:
        clamped = max(0.0, min(1.0, float(alpha)))
        was_active = self._snap_pulse_alpha > 0.0
        now_active = clamped > 0.0
        if now_active:
            self.setCacheMode(QGraphicsItem.CacheMode.NoCache)
        if was_active != now_active:
            self.prepareGeometryChange()
        self._snap_pulse_alpha = clamped
        if color_hex is not None:
            self._snap_pulse_color = color_hex
        self.update()

    def _pad(self) -> float:
        extra = 6.0 if self._snap_pulse_alpha > 0.0 else 2.0
        return self.stroke.width / 2.0 + extra

    def add_point(self, x: float, y: float, pressure: float) -> None:
        pts = self.stroke.points
        last = pts[-1] if pts else None
        pts.append((x, y, pressure))
        self._shape_cache = None

        if last is None:
            self._min_x = self._max_x = x
            self._min_y = self._max_y = y
            self.prepareGeometryChange()
            self._bounds = QRectF(
                x - _LIVE_BOUNDS_CHUNK,
                y - _LIVE_BOUNDS_CHUNK,
                2.0 * _LIVE_BOUNDS_CHUNK,
                2.0 * _LIVE_BOUNDS_CHUNK,
            )
            self._bounds_padded = True
            self._poly.moveTo(x, y)
            pad = self._pad()
            self.update(QRectF(x - pad, y - pad, 2 * pad, 2 * pad))
            return

        if x < self._min_x:
            self._min_x = x
        elif x > self._max_x:
            self._max_x = x
        if y < self._min_y:
            self._min_y = y
        elif y > self._max_y:
            self._max_y = y

        if (
            x < self._bounds.left()
            or x > self._bounds.right()
            or y < self._bounds.top()
            or y > self._bounds.bottom()
        ):
            self.prepareGeometryChange()
            self._bounds = QRectF(
                self._min_x - _LIVE_BOUNDS_CHUNK,
                self._min_y - _LIVE_BOUNDS_CHUNK,
                (self._max_x - self._min_x) + 2.0 * _LIVE_BOUNDS_CHUNK,
                (self._max_y - self._min_y) + 2.0 * _LIVE_BOUNDS_CHUNK,
            )
            self._bounds_padded = True

        self._poly.lineTo(x, y)
        if not self.stroke.highlighter:
            w = self.segment_width(0.5 * (last[2] + pressure))
            key, bucket_path = self._bucket_for_width(w)
            if key != self._last_bucket_key:
                bucket_path.moveTo(last[0], last[1])
                self._last_bucket_key = key
            bucket_path.lineTo(x, y)

        pad = self._pad()
        dirty = QRectF(QPointF(last[0], last[1]), QPointF(x, y)).normalized()
        dirty.adjust(-pad, -pad, pad, pad)
        self.update(dirty)

    def set_dark(self, dark: bool) -> None:
        if dark != self._dark:
            self._dark = dark
            self._qcolor = QColor(resolve_color(self.stroke.color, dark))
            self._hl_pen = self._make_highlighter_pen()
            for pen, _path in self._width_buckets.values():
                pen.setColor(self._qcolor)
            self.update()

    def boundingRect(self) -> QRectF:
        if not self.stroke.points:
            return QRectF()
        pad = self._pad()
        return self._bounds.adjusted(-pad, -pad, pad, pad)

    def shape(self) -> QPainterPath:
        if self._shape_cache is None:
            radius = max(self.stroke.width, 10.0) / 2.0
            path = QPainterPath()
            pts = self.stroke.points
            if len(pts) == 1:
                path.addEllipse(QPointF(pts[0][0], pts[0][1]), radius, radius)
            elif pts:
                stroker = QPainterPathStroker()
                stroker.setWidth(radius * 2.0)
                stroker.setCapStyle(Qt.PenCapStyle.RoundCap)
                stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                path = stroker.createStroke(self._poly)
            self._shape_cache = path
        return self._shape_cache

    # -- renderização --------------------------------------------------- #

    def segment_width(self, pressure: float) -> float:
        return segment_width_for_pressure(self.stroke.width, pressure, self.stroke.highlighter)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        pts = self.stroke.points
        if not pts:
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        if self._snap_pulse_alpha > 0.01 and len(pts) >= 2:
            halo = QColor(self._snap_pulse_color)
            halo.setAlphaF(0.42 * self._snap_pulse_alpha)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(
                    halo,
                    self.stroke.width + 6.0,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            painter.drawPath(self._poly)

        if self.stroke.highlighter:
            if len(pts) == 1:
                pen = QPen(self._hl_pen)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                painter.setPen(pen)
                painter.drawPoint(QPointF(pts[0][0], pts[0][1]))
            else:
                painter.setPen(self._hl_pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(self._poly)
            return

        if len(pts) == 1:
            pen = self._make_pen_for_width(self.segment_width(pts[0][2]))
            painter.setPen(pen)
            painter.drawPoint(QPointF(pts[0][0], pts[0][1]))
            return

        painter.setBrush(Qt.BrushStyle.NoBrush)
        for pen, path in self._width_buckets.values():
            painter.setPen(pen)
            painter.drawPath(path)


class CanvasImageItem(QGraphicsItem):
    """Imagem colada/inserida no canvas, sempre posicionada atrás da tinta e do marca-texto."""

    def __init__(self, image: DrawingImage, pixmap: QPixmap) -> None:
        super().__init__()
        self.image = image
        self._pixmap = pixmap
        self._selected = False
        self._accent = "#9aa7b4"
        self._border = "#d6d5d0"
        self._input_bg = "#ffffff"
        self._muted = "#8f8e8a"
        self.setZValue(Z_IMAGE)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def rect(self) -> QRectF:
        return QRectF(self.image.x, self.image.y, self.image.width, self.image.height)

    def set_rect(self, rect: QRectF) -> None:
        self.prepareGeometryChange()
        self.image.x = float(rect.x())
        self.image.y = float(rect.y())
        self.image.width = max(MIN_IMAGE_SIZE, float(rect.width()))
        self.image.height = max(MIN_IMAGE_SIZE, float(rect.height()))
        self.update()

    def set_selected(self, selected: bool) -> None:
        if selected != self._selected:
            self.prepareGeometryChange()
            self._selected = selected
            self.update()

    def set_theme_colors(self, accent: str, border: str, input_bg: str, muted: str) -> None:
        self._accent = accent
        self._border = border
        self._input_bg = input_bg
        self._muted = muted
        self.update()

    def corner_points(self) -> dict[str, QPointF]:
        r = self.rect()
        return {
            "tl": r.topLeft(),
            "tr": r.topRight(),
            "bl": r.bottomLeft(),
            "br": r.bottomRight(),
        }

    def hit_handle(self, scene_pos: QPointF, scale_factor: float) -> str | None:
        if not self._selected:
            return None
        tol = max(8.0, 13.0 / max(scale_factor, 1e-6))
        for name, pt in self.corner_points().items():
            if abs(scene_pos.x() - pt.x()) <= tol and abs(scene_pos.y() - pt.y()) <= tol:
                return name
        return None

    def boundingRect(self) -> QRectF:
        pad = 24.0 if self._selected else 2.0
        return self.rect().adjusted(-pad, -pad, pad, pad)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        r = self.rect()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        if not self._pixmap.isNull():
            painter.drawPixmap(r, self._pixmap, QRectF(self._pixmap.rect()))
        else:
            painter.setBrush(QColor(self._input_bg))
            pen = QPen(QColor(self._border), 1.5, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawRoundedRect(r, 6.0, 6.0)
            painter.setPen(QColor(self._muted))
            painter.drawText(r, Qt.AlignmentFlag.AlignCenter, "Imagem não encontrada")

        if self._selected:
            border_pen = QPen(QColor(self._accent), 1.6, Qt.PenStyle.SolidLine)
            border_pen.setCosmetic(True)
            painter.setPen(border_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(r)

            scale = max(painter.worldTransform().m11(), 0.2)
            hs = HANDLE_SIZE_PX / scale
            half = hs / 2.0
            handle_pen = QPen(QColor(self._accent), 1.6)
            handle_pen.setCosmetic(True)
            painter.setPen(handle_pen)
            painter.setBrush(QColor(self._input_bg))
            for pt in self.corner_points().values():
                painter.drawRoundedRect(QRectF(pt.x() - half, pt.y() - half, hs, hs), hs * 0.25, hs * 0.25)


class DrawingCanvas(QGraphicsView):
    """Página infinita na vertical, com caneta sensível à pressão, borracha de traço, imagens, pan e zoom."""

    strokeAdded = Signal(object)                   # Stroke recém-desenhado
    strokesErased = Signal(object)                 # list[Stroke] apagados em um gesto de borracha
    imageAdded = Signal(object)                    # DrawingImage inserida/colada
    imageRemoved = Signal(object)                  # DrawingImage removida
    imageTransformed = Signal(str, object, object) # (id, old_rect, new_rect)
    imageFilesDropped = Signal(object, object)     # (list[Path], QPointF scene_pos)
    zoomChanged = Signal(float)                    # fator de escala atual
    interactionStarted = Signal()                  # emitido ao iniciar desenho/apagamento/pan no canvas
    shapeSnapped = Signal(str)                     # emitido ao converter traço em forma geométrica (Draw-and-Hold)

    def __init__(self, parent=None, use_opengl: bool = False) -> None:
        super().__init__(parent)
        self.setObjectName("DrawCanvas")
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)

        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setAcceptDrops(True)
        self.setOptimizationFlag(QGraphicsView.OptimizationFlag.DontAdjustForAntialiasing, True)

        self.uses_opengl = False
        if use_opengl:
            self._install_opengl_viewport()
        else:
            # Raster com repintura parcial e cache de fundo evita redesenhar a cena inteira a cada evento da caneta
            self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.MinimalViewportUpdate)
            self.setCacheMode(QGraphicsView.CacheMode.CacheBackground)

        # Ferramenta e estilo atuais
        self._tool = TOOL_PEN
        self._color = DEFAULT_COLOR
        self._pen_settings = PenSettings()
        self._width = self._pen_settings.espessura
        self._highlighter = False
        self._background = DEFAULT_BACKGROUND
        self._base_dir: Path | None = None

        # Tema
        self._dark = False
        self._paper = "#ffffff"
        self._gutter = "#f6f6f4"
        self._grid = "#d6d5d0"
        self._accent = "#9aa7b4"
        self._input_bg = "#ffffff"
        self._muted = "#8f8e8a"

        # Conteúdo
        self._items: dict[str, StrokeItem] = {}
        self._image_items: dict[str, CanvasImageItem] = {}
        self._selected_image_id: str | None = None
        self._content_bottom = 0.0

        # Estado de interação
        self.is_tablet_active = False
        self._last_tablet_ts = 0.0
        self._mouse_drawing = False
        self._temp_eraser = False
        self._current: StrokeItem | None = None
        self._ema_pos: tuple[float, float] | None = None
        self._stroke_started_ts = 0.0
        self._erasing = False
        self._erased: list[Stroke] = []
        self._last_erase_pos: QPointF | None = None
        self._img_drag_mode: str | None = None
        self._img_drag_start_scene = QPointF()
        self._img_drag_orig_rect: tuple[float, float, float, float] | None = None
        self._panning = False
        self._pan_last = QPointF()
        self._pan_by_middle = False
        self._space_down = False

        # Estado de Draw-and-Hold (Desenhar e Segurar)
        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.setInterval(DRAW_HOLD_DELAY_MS)
        self._hold_timer.timeout.connect(self._on_hold_timeout)
        self._hold_anchor_vp: QPointF | None = None
        self._last_scene_pos: QPointF | None = None
        self._snapped_shape: RecognizedShape | None = None
        self._snap_grab_pos: tuple[float, float] | None = None

        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(25)
        self._pulse_timer.timeout.connect(self._tick_snap_pulse)
        self._pulse_item: StrokeItem | None = None
        self._pulse_started_ts = 0.0

        self._update_scene_rect()
        self._apply_cursor()

    # ------------------------------------------------------------------ #
    # Infra                                                              #
    # ------------------------------------------------------------------ #

    def _install_opengl_viewport(self) -> None:
        try:
            from PySide6.QtOpenGLWidgets import QOpenGLWidget

            gl = QOpenGLWidget()
            fmt = QSurfaceFormat()
            fmt.setSamples(4)
            gl.setFormat(fmt)
            self.setViewport(gl)
            self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
            self.uses_opengl = True
        except Exception as exc:  # noqa: BLE001 - OpenGL indisponível: mantém viewport raster
            print(f"[drawing] OpenGL indisponível, usando renderização raster: {exc}")

    @property
    def scale_factor(self) -> float:
        return self.transform().m11()

    def _to_scene(self, pos: QPointF) -> QPointF:
        inverted, ok = self.viewportTransform().inverted()
        return inverted.map(pos) if ok else pos

    @staticmethod
    def _clamp_to_page(p: QPointF) -> QPointF:
        return QPointF(min(max(p.x(), 0.0), PAGE_WIDTH), max(p.y(), 0.0))

    def _update_scene_rect(self) -> None:
        height = max(SCENE_MIN_HEIGHT, self._content_bottom + SCENE_EXTRA_BELOW)
        rect = QRectF(-SCENE_MARGIN_X, -100.0, PAGE_WIDTH + 2 * SCENE_MARGIN_X, height + 100.0)
        if rect != self._scene.sceneRect():
            self._scene.setSceneRect(rect)

    # ------------------------------------------------------------------ #
    # API pública: ferramentas, tema e conteúdo                          #
    # ------------------------------------------------------------------ #

    @property
    def tool(self) -> str:
        return self._tool

    def set_tool(self, tool: str) -> None:
        if tool in (TOOL_PEN, TOOL_ERASER, TOOL_SELECT):
            self._tool = tool
            if tool != TOOL_SELECT:
                self.select_image(None)
            self._apply_cursor()

    def set_base_dir(self, base_dir: Path | None) -> None:
        self._base_dir = base_dir

    @property
    def color(self) -> str:
        return self._color

    def set_color(self, color: str) -> None:
        self._color = color

    @property
    def pen_width(self) -> float:
        return self._width

    @property
    def is_highlighter(self) -> bool:
        return self._highlighter

    def set_pen(self, width: float, highlighter: bool) -> None:
        self._width = float(width)
        self._highlighter = bool(highlighter)
        if not self._highlighter:
            self._pen_settings = PenSettings(
                espessura=self._width,
                sensibilidade_pressao=self._pen_settings.sensibilidade_pressao,
                curva_gamma=self._pen_settings.curva_gamma,
                suavizacao=self._pen_settings.suavizacao,
                ajuste_formas=self._pen_settings.ajuste_formas,
                riscar_apagar=self._pen_settings.riscar_apagar,
                botao_borracha=self._pen_settings.botao_borracha,
            ).clamped()

    @property
    def pen_settings(self) -> PenSettings:
        return self._pen_settings

    def set_pen_settings(self, settings: PenSettings) -> None:
        self._pen_settings = settings.clamped()
        if not self._highlighter:
            self._width = self._pen_settings.espessura

    @property
    def background(self) -> str:
        return self._background

    def set_background(self, background: str) -> None:
        if background in BACKGROUNDS and background != self._background:
            self._background = background
            self.resetCachedContent()
            self.viewport().update()

    def set_theme(self, p: Palette) -> None:
        dark = p.name == DARK
        self._dark = dark
        self._paper = "#1e1e1e" if dark else "#ffffff"
        self._gutter = "#181818" if dark else p.sidebar_bg
        self._grid = "#3a3a3a" if dark else "#d6d5d0"
        self._accent = p.accent
        self._input_bg = p.input_bg
        self._muted = p.muted
        for item in self._items.values():
            item.set_dark(dark)
        for img_item in self._image_items.values():
            img_item.set_theme_colors(p.accent, self._grid, p.input_bg, p.muted)
        self.resetCachedContent()
        self.viewport().update()

    def add_stroke(self, stroke: Stroke) -> StrokeItem:
        """Insere um traço já pronto na cena (carregamento, desfazer/refazer). Não emite sinais."""
        item = StrokeItem(stroke, self._dark)
        item.finalize()
        self._scene.addItem(item)
        self._items[stroke.id] = item
        if stroke.points:
            self._content_bottom = max(self._content_bottom, item.boundingRect().bottom())
            self._update_scene_rect()
        return item

    def remove_stroke(self, stroke_id: str) -> Stroke | None:
        item = self._items.pop(stroke_id, None)
        if item is None:
            return None
        if self._pulse_item is item:
            self._stop_snap_pulse()
        self._scene.removeItem(item)
        return item.stroke

    def strokes(self) -> list[Stroke]:
        return [item.stroke for item in self._items.values()]

    @property
    def stroke_count(self) -> int:
        return len(self._items)

    def _load_pixmap(self, src: str) -> QPixmap:
        if not src:
            return QPixmap()
        candidate = Path(src)
        if not candidate.is_absolute() and self._base_dir is not None:
            candidate = self._base_dir / candidate
        if candidate.is_file():
            return QPixmap(str(candidate))
        return QPixmap()

    def add_image(
        self,
        image: DrawingImage,
        pixmap: QPixmap | None = None,
        select: bool = False,
    ) -> CanvasImageItem:
        """Insere uma imagem já pronta na cena (carregamento, desfazer/refazer). Não emite sinais."""
        pm = pixmap if pixmap is not None else self._load_pixmap(image.src)
        item = CanvasImageItem(image, pm)
        item.set_theme_colors(self._accent, self._grid, self._input_bg, self._muted)
        self._scene.addItem(item)
        self._image_items[image.id] = item
        self._content_bottom = max(self._content_bottom, item.rect().bottom())
        self._update_scene_rect()
        if select:
            self.select_image(image.id)
        return item

    def insert_image(self, image: DrawingImage, pixmap: QPixmap | None = None) -> CanvasImageItem:
        """Insere e seleciona uma nova imagem no canvas, emitindo `imageAdded`."""
        item = self.add_image(image, pixmap=pixmap, select=True)
        self.imageAdded.emit(image)
        return item

    def remove_image(self, image_id: str) -> DrawingImage | None:
        item = self._image_items.pop(image_id, None)
        if item is None:
            return None
        if self._selected_image_id == image_id:
            self._selected_image_id = None
        self._scene.removeItem(item)
        return item.image

    def set_image_geometry(self, image_id: str, rect: tuple[float, float, float, float]) -> None:
        item = self._image_items.get(image_id)
        if item is None:
            return
        x, y, w, h = rect
        item.set_rect(QRectF(x, y, w, h))
        self._content_bottom = max(self._content_bottom, item.rect().bottom())
        self._update_scene_rect()

    def images(self) -> list[DrawingImage]:
        return [item.image for item in self._image_items.values()]

    @property
    def image_count(self) -> int:
        return len(self._image_items)

    @property
    def selected_image_id(self) -> str | None:
        return self._selected_image_id

    def select_image(self, image_id: str | None) -> None:
        if image_id == self._selected_image_id:
            return
        if self._selected_image_id is not None:
            prev = self._image_items.get(self._selected_image_id)
            if prev is not None:
                prev.set_selected(False)
        self._selected_image_id = image_id if (image_id in self._image_items) else None
        if self._selected_image_id is not None:
            self._image_items[self._selected_image_id].set_selected(True)

    def delete_selected_image(self) -> DrawingImage | None:
        if self._selected_image_id is None:
            return None
        removed = self.remove_image(self._selected_image_id)
        if removed is not None:
            self.imageRemoved.emit(removed)
        return removed

    def visible_center_scene(self) -> QPointF:
        vp = self.viewport()
        center = self._to_scene(QPointF(vp.width() / 2.0, vp.height() / 2.0))
        return self._clamp_to_page(center)

    def clear_strokes(self) -> None:
        self._hold_timer.stop()
        self._stop_snap_pulse()
        self._current = None
        self._ema_pos = None
        self._hold_anchor_vp = None
        self._last_scene_pos = None
        self._snapped_shape = None
        self._snap_grab_pos = None
        self._selected_image_id = None
        self._img_drag_mode = None
        self._img_drag_orig_rect = None
        self._scene.clear()
        self._items.clear()
        self._image_items.clear()
        self._content_bottom = 0.0
        self._update_scene_rect()

    def load(
        self,
        strokes: list[Stroke],
        background: str,
        images: list[DrawingImage] | None = None,
    ) -> None:
        self.clear_strokes()
        self._background = background if background in BACKGROUNDS else DEFAULT_BACKGROUND
        for img in images or []:
            self.add_image(img)
        for stroke in strokes:
            self.add_stroke(stroke)
        self.viewport().update()

    # ------------------------------------------------------------------ #
    # Desenho, Draw-and-Hold e borracha                                  #
    # ------------------------------------------------------------------ #

    def _effective_pressure(self, raw_pressure: float) -> float:
        if self._highlighter:
            return 1.0
        return apply_pressure_curve(
            raw_pressure,
            self._pen_settings.sensibilidade_pressao,
            self._pen_settings.curva_gamma,
        )

    def _start_snap_pulse(self, item: StrokeItem) -> None:
        self._stop_snap_pulse()
        self._pulse_item = item
        self._pulse_started_ts = time.monotonic()
        item.set_snap_pulse(1.0, self._accent)
        self._pulse_timer.start()

    def _stop_snap_pulse(self) -> None:
        self._pulse_timer.stop()
        if self._pulse_item is not None:
            item = self._pulse_item
            self._pulse_item = None
            try:
                item.set_snap_pulse(0.0)
                if item is not self._current and item.stroke.id in self._items:
                    item.finalize()
            except RuntimeError:
                pass

    def _tick_snap_pulse(self) -> None:
        item = self._pulse_item
        if item is None:
            self._pulse_timer.stop()
            return
        elapsed_ms = (time.monotonic() - self._pulse_started_ts) * 1000.0
        if elapsed_ms >= SNAP_PULSE_DURATION_MS:
            self._stop_snap_pulse()
            return
        alpha = max(0.0, 1.0 - elapsed_ms / SNAP_PULSE_DURATION_MS)
        item.set_snap_pulse(alpha, self._accent)

    def _on_hold_timeout(self) -> None:
        item = self._current
        if item is None or self._snapped_shape is not None or not self._pen_settings.ajuste_formas:
            return
        shape = recognize_shape(item.stroke.points)
        if shape is None:
            return
        self._snapped_shape = shape
        if self._last_scene_pos is not None:
            self._snap_grab_pos = (self._last_scene_pos.x(), self._last_scene_pos.y())
        else:
            last_pt = item.stroke.points[-1]
            self._snap_grab_pos = (last_pt[0], last_pt[1])
        item.rebuild_from_points(shape.to_points())
        self._content_bottom = max(self._content_bottom, item.boundingRect().bottom())
        self._update_scene_rect()
        self._start_snap_pulse(item)
        self.viewport().setCursor(Qt.CursorShape.SizeAllCursor)
        self.shapeSnapped.emit(shape.kind)

    @property
    def is_shape_snapped(self) -> bool:
        return self._snapped_shape is not None

    def _scribble_hits(self, item: StrokeItem) -> list[StrokeItem]:
        """Retorna os traços existentes (caneta ou marca-texto) cuja geometria intersecta o rabisco."""
        margin = max(3.5, SCRIBBLE_ERASE_MARGIN_PX / max(self.scale_factor, 1e-6))
        stroker = QPainterPathStroker()
        stroker.setWidth(margin * 2.0)
        stroker.setCapStyle(Qt.PenCapStyle.RoundCap)
        stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        area = stroker.createStroke(item._poly)
        hits = self._scene.items(
            area, Qt.ItemSelectionMode.IntersectsItemShape, Qt.SortOrder.DescendingOrder, QTransform()
        )
        return [
            hit for hit in hits
            if isinstance(hit, StrokeItem) and hit is not item and hit.stroke.id in self._items
        ]

    def _try_scribble_erase(self, item: StrokeItem) -> bool:
        """Detecta Scribble-to-Erase ao soltar a caneta, descarta o rabisco e apaga os traços intersectados."""
        if (
            not self._pen_settings.riscar_apagar
            or item.stroke.highlighter
            or self._snapped_shape is not None
            or not self._items
        ):
            return False
        duration = max(0.0, time.monotonic() - self._stroke_started_ts)
        if not is_scribble_erase(item.stroke.points, duration_s=duration):
            return False
        hits = self._scribble_hits(item)
        if not hits:
            return False

        self._hold_timer.stop()
        if self._pulse_item is item:
            self._stop_snap_pulse()
        self._scene.removeItem(item)
        self._current = None
        self._ema_pos = None
        self._hold_anchor_vp = None

        removed: list[Stroke] = []
        for hit in hits:
            stroke = self.remove_stroke(hit.stroke.id)
            if stroke is not None:
                removed.append(stroke)
        if not removed:
            return False

        self.strokesErased.emit(removed)
        return True

    def begin_stroke(
        self,
        scene_pos: QPointF,
        pressure: float,
        viewport_pos: QPointF | None = None,
    ) -> None:
        self._hold_timer.stop()
        self._snapped_shape = None
        self._snap_grab_pos = None
        self._stroke_started_ts = time.monotonic()
        stroke = Stroke(new_stroke_id(), self._color, self._width, self._highlighter, [])
        item = StrokeItem(stroke, self._dark)
        self._scene.addItem(item)
        x, y = scene_pos.x(), scene_pos.y()
        self._ema_pos = (x, y)
        self._last_scene_pos = QPointF(x, y)
        self._hold_anchor_vp = QPointF(viewport_pos) if viewport_pos is not None else QPointF(x, y)
        item.add_point(x, y, self._effective_pressure(pressure))
        self._current = item
        if self._pen_settings.ajuste_formas:
            self._hold_timer.start()

    def extend_stroke(
        self,
        scene_pos: QPointF,
        pressure: float,
        viewport_pos: QPointF | None = None,
    ) -> None:
        item = self._current
        if item is None:
            return

        # Modo Shape Snap ativo: arraste redimensiona/rotaciona ou move a extremidade da reta
        if self._snapped_shape is not None:
            updated = self._snapped_shape.with_drag((scene_pos.x(), scene_pos.y()), self._snap_grab_pos)
            item.rebuild_from_points(updated.to_points())
            self._last_scene_pos = QPointF(scene_pos)
            bottom = item.boundingRect().bottom()
            if bottom + SCENE_EXTRA_BELOW / 2 > self._content_bottom:
                self._content_bottom = max(self._content_bottom, bottom)
                self._update_scene_rect()
            return

        raw_x, raw_y = scene_pos.x(), scene_pos.y()
        self._last_scene_pos = QPointF(raw_x, raw_y)

        # Reinicia o QTimer de 450ms se a ponta se mover além do limiar de tremor (~3px)
        if self._pen_settings.ajuste_formas:
            ref_pos = viewport_pos if viewport_pos is not None else scene_pos
            if self._hold_anchor_vp is None or (
                math.hypot(ref_pos.x() - self._hold_anchor_vp.x(), ref_pos.y() - self._hold_anchor_vp.y())
                > DRAW_HOLD_TOLERANCE_PX
            ):
                self._hold_anchor_vp = QPointF(ref_pos)
                self._hold_timer.start()

        if self._ema_pos is not None:
            x, y = ema_step(
                self._ema_pos[0],
                self._ema_pos[1],
                raw_x,
                raw_y,
                self._pen_settings.suavizacao,
            )
        else:
            x, y = raw_x, raw_y
        self._ema_pos = (x, y)

        lx, ly, _ = item.stroke.points[-1]
        min_dist = min(MIN_POINT_DISTANCE, MIN_POINT_DISTANCE / max(self.scale_factor, 1.0))
        if (x - lx) ** 2 + (y - ly) ** 2 < min_dist * min_dist:
            return
        item.add_point(x, y, self._effective_pressure(pressure))

        if y + SCENE_EXTRA_BELOW / 2 > self._content_bottom:
            self._content_bottom = max(self._content_bottom, y)
            self._update_scene_rect()

    def end_stroke(self) -> Stroke | None:
        self._hold_timer.stop()
        was_snapped = self._snapped_shape is not None
        self._snapped_shape = None
        self._snap_grab_pos = None
        self._hold_anchor_vp = None
        self._last_scene_pos = None
        if was_snapped:
            self._apply_cursor()

        item, self._current = self._current, None
        self._ema_pos = None
        if item is None:
            return None
        if not was_snapped and self._try_scribble_erase(item):
            return None
        if not was_snapped and len(item.stroke.points) >= 3:
            if self._pen_settings.suavizacao > 0:
                smoothed = smooth_stroke_points(
                    item.stroke.points,
                    self._pen_settings.suavizacao,
                    min_distance=MIN_POINT_DISTANCE,
                )
                item.rebuild_from_points(smoothed)
            else:
                item.rebuild_from_points(item.stroke.points)
        if self._pulse_item is not item:
            item.finalize()
        self._items[item.stroke.id] = item
        self._content_bottom = max(self._content_bottom, item.boundingRect().bottom())
        self._update_scene_rect()
        self.strokeAdded.emit(item.stroke)
        return item.stroke

    def erase_at(self, scene_pos: QPointF) -> list[Stroke]:
        """Apaga por inteiro os traços sob o ponto (e ao longo do segmento desde o último ponto)."""
        radius = ERASER_RADIUS_PX / max(self.scale_factor, 1e-6)
        start = self._last_erase_pos if self._last_erase_pos is not None else scene_pos
        line = QPainterPath(start)
        line.lineTo(scene_pos)
        stroker = QPainterPathStroker()
        stroker.setWidth(radius * 2.0)
        stroker.setCapStyle(Qt.PenCapStyle.RoundCap)
        area = stroker.createStroke(line)
        area.addEllipse(scene_pos, radius, radius)
        self._last_erase_pos = scene_pos

        removed: list[Stroke] = []
        hits = self._scene.items(
            area, Qt.ItemSelectionMode.IntersectsItemShape, Qt.SortOrder.DescendingOrder, QTransform()
        )
        for item in hits:
            if isinstance(item, StrokeItem) and item.stroke.id in self._items:
                stroke = self.remove_stroke(item.stroke.id)
                if stroke is not None:
                    removed.append(stroke)
        self._erased.extend(removed)
        return removed

    # ------------------------------------------------------------------ #
    # Gestos (compartilhados entre caneta e mouse)                       #
    # ------------------------------------------------------------------ #

    def _begin_pan(self, pos: QPointF) -> None:
        self._panning = True
        self._pan_last = QPointF(pos)
        self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)

    def _do_pan(self, pos: QPointF) -> None:
        delta = pos - self._pan_last
        self._pan_last = QPointF(pos)
        hbar, vbar = self.horizontalScrollBar(), self.verticalScrollBar()
        hbar.setValue(hbar.value() - round(delta.x()))
        vbar.setValue(vbar.value() - round(delta.y()))

    def _end_pan(self) -> None:
        self._panning = False
        self._pan_by_middle = False
        self._apply_cursor()

    def _image_at(self, scene_pos: QPointF) -> CanvasImageItem | None:
        for item in reversed(list(self._image_items.values())):
            if item.rect().contains(scene_pos):
                return item
        return None

    def _begin_image_drag(self, item: CanvasImageItem, mode: str, scene_pos: QPointF) -> None:
        self._img_drag_mode = mode
        self._img_drag_start_scene = QPointF(scene_pos)
        r = item.rect()
        self._img_drag_orig_rect = (r.x(), r.y(), r.width(), r.height())
        if mode == "move":
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
        elif mode in ("tl", "br"):
            self.viewport().setCursor(Qt.CursorShape.SizeFDiagCursor)
        else:
            self.viewport().setCursor(Qt.CursorShape.SizeBDiagCursor)

    def _do_image_drag(self, scene_pos: QPointF) -> None:
        if self._selected_image_id is None or self._img_drag_orig_rect is None or self._img_drag_mode is None:
            return
        item = self._image_items.get(self._selected_image_id)
        if item is None:
            return
        ox, oy, ow, oh = self._img_drag_orig_rect
        mode = self._img_drag_mode
        if mode == "move":
            dx = scene_pos.x() - self._img_drag_start_scene.x()
            dy = scene_pos.y() - self._img_drag_start_scene.y()
            nx = min(max(ox + dx, 0.0), max(0.0, PAGE_WIDTH - ow))
            ny = max(0.0, oy + dy)
            item.set_rect(QRectF(nx, ny, ow, oh))
        else:
            anchors = {
                "br": (ox, oy, 1.0, 1.0),
                "bl": (ox + ow, oy, -1.0, 1.0),
                "tr": (ox, oy + oh, 1.0, -1.0),
                "tl": (ox + ow, oy + oh, -1.0, -1.0),
            }
            ax, ay, sx, sy = anchors[mode]
            raw_w = sx * (scene_pos.x() - ax)
            raw_h = sy * (scene_pos.y() - ay)
            min_scale = max(MIN_IMAGE_SIZE / max(ow, 1.0), MIN_IMAGE_SIZE / max(oh, 1.0))
            max_scale = PAGE_WIDTH / max(ow, 1.0)
            scale = min(max(max(raw_w / max(ow, 1.0), raw_h / max(oh, 1.0)), min_scale), max_scale)
            nw, nh = ow * scale, oh * scale
            nx = ax if sx > 0 else ax - nw
            ny = ay if sy > 0 else ay - nh
            nx = min(max(nx, 0.0), max(0.0, PAGE_WIDTH - nw))
            ny = max(0.0, ny)
            item.set_rect(QRectF(nx, ny, nw, nh))

        bottom = item.rect().bottom()
        if bottom + SCENE_EXTRA_BELOW / 2 > self._content_bottom:
            self._content_bottom = max(self._content_bottom, bottom)
            self._update_scene_rect()

    def _end_image_drag(self) -> None:
        mode = self._img_drag_mode
        orig = self._img_drag_orig_rect
        self._img_drag_mode = None
        self._img_drag_orig_rect = None
        self._apply_cursor()
        if mode is None or orig is None or self._selected_image_id is None:
            return
        item = self._image_items.get(self._selected_image_id)
        if item is None:
            return
        r = item.rect()
        new_rect = (r.x(), r.y(), r.width(), r.height())
        if any(abs(a - b) > 0.5 for a, b in zip(orig, new_rect)):
            self.imageTransformed.emit(item.image.id, orig, new_rect)

    def _begin_interaction(self, pos: QPointF, pressure: float) -> None:
        self.interactionStarted.emit()
        if self._space_down:
            self._begin_pan(pos)
            return
        scene_pos = self._to_scene(pos)

        # Interação com imagem selecionada (ex.: logo após Ctrl+V) ou ferramenta Selecionar
        if not self._temp_eraser and self._selected_image_id is not None:
            sel = self._image_items.get(self._selected_image_id)
            if sel is not None:
                handle = sel.hit_handle(scene_pos, self.scale_factor)
                if handle is not None:
                    self._begin_image_drag(sel, handle, scene_pos)
                    return
                if sel.rect().contains(scene_pos):
                    self._begin_image_drag(sel, "move", scene_pos)
                    return
            self.select_image(None)

        if self._tool == TOOL_SELECT and not self._temp_eraser:
            hit = self._image_at(scene_pos)
            if hit is not None:
                self.select_image(hit.image.id)
                self._begin_image_drag(hit, "move", scene_pos)
            else:
                self.select_image(None)
            return

        if self._tool == TOOL_ERASER or self._temp_eraser:
            self._erasing = True
            self._erased = []
            self._last_erase_pos = None
            self.erase_at(scene_pos)
        else:
            self.begin_stroke(self._clamp_to_page(scene_pos), pressure, viewport_pos=pos)

    def _continue_interaction(self, pos: QPointF, pressure: float) -> None:
        if self._panning:
            self._do_pan(pos)
        elif self._img_drag_mode is not None:
            self._do_image_drag(self._to_scene(pos))
        elif self._erasing:
            self.erase_at(self._to_scene(pos))
        elif self._current is not None:
            self.extend_stroke(self._clamp_to_page(self._to_scene(pos)), pressure, viewport_pos=pos)

    def _end_interaction(self) -> None:
        if self._panning:
            self._end_pan()
        elif self._img_drag_mode is not None:
            self._end_image_drag()
        elif self._erasing:
            self._erasing = False
            self._last_erase_pos = None
            erased, self._erased = self._erased, []
            if erased:
                self.strokesErased.emit(erased)
        elif self._current is not None:
            self.end_stroke()
        self._temp_eraser = False

    # ------------------------------------------------------------------ #
    # Eventos: caneta (prioridade), mouse (fallback) e drag-and-drop     #
    # ------------------------------------------------------------------ #

    def _is_tablet_eraser(self, event: QTabletEvent) -> bool:
        """Retorna True para ponta borracha física ou botão lateral (quando habilitado nas preferências)."""
        if event.pointerType() == QPointingDevice.PointerType.Eraser:
            return True
        if not self._pen_settings.botao_borracha:
            return False
        side_buttons = Qt.MouseButton.RightButton | Qt.MouseButton.MiddleButton
        return bool(event.buttons() & side_buttons) or event.button() in (
            Qt.MouseButton.RightButton,
            Qt.MouseButton.MiddleButton,
        )

    def tabletEvent(self, event: QTabletEvent) -> None:
        # Aceitar impede que o Qt sintetize eventos de mouse (duplicação em Wayland/Linux).
        event.accept()
        self._last_tablet_ts = time.monotonic()
        etype = event.type()
        pos = event.position()
        if etype == QTabletEvent.Type.TabletPress:
            self.is_tablet_active = True
            self.setFocus()
            self._temp_eraser = self._is_tablet_eraser(event)
            self._begin_interaction(pos, event.pressure())
        elif etype == QTabletEvent.Type.TabletMove:
            if self.is_tablet_active:
                want_eraser = self._is_tablet_eraser(event)
                if want_eraser and not self._temp_eraser and self._tool != TOOL_ERASER:
                    if self._current is not None:
                        if len(self._current.stroke.points) <= 2:
                            self._hold_timer.stop()
                            self._scene.removeItem(self._current)
                            self._current = None
                            self._ema_pos = None
                        else:
                            self.end_stroke()
                    self._temp_eraser = True
                    self._erasing = True
                    self._erased = []
                    self._last_erase_pos = None
                elif not want_eraser and self._temp_eraser and self._tool != TOOL_ERASER:
                    self._temp_eraser = False
                    if self._erasing:
                        self._erasing = False
                        self._last_erase_pos = None
                        erased, self._erased = self._erased, []
                        if erased:
                            self.strokesErased.emit(erased)
                self._continue_interaction(pos, event.pressure())
        elif etype == QTabletEvent.Type.TabletRelease:
            if self.is_tablet_active:
                self._end_interaction()
            self.is_tablet_active = False

    def _mouse_blocked(self) -> bool:
        return self.is_tablet_active or (time.monotonic() - self._last_tablet_ts) < TABLET_MOUSE_GUARD_S

    def _show_image_context_menu(self, item: CanvasImageItem, global_pos) -> None:
        menu = QMenu(self)
        act_select = menu.addAction("Mover / redimensionar")
        act_remove = menu.addAction("Remover imagem")
        chosen = menu.exec(global_pos)
        if chosen is act_select:
            self.select_image(item.image.id)
        elif chosen is act_remove:
            self.select_image(item.image.id)
            self.delete_selected_image()

    def mousePressEvent(self, event) -> None:
        event.accept()
        if self._mouse_blocked():
            return
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan_by_middle = True
            self._begin_pan(event.position())
        elif event.button() == Qt.MouseButton.RightButton:
            hit = self._image_at(self._to_scene(event.position()))
            if hit is not None:
                self._show_image_context_menu(hit, event.globalPosition().toPoint())
        elif event.button() == Qt.MouseButton.LeftButton:
            self.setFocus()
            self._mouse_drawing = True
            self._begin_interaction(event.position(), 1.0)

    def mouseMoveEvent(self, event) -> None:
        event.accept()
        if self._mouse_blocked():
            return
        if self._panning or self._mouse_drawing:
            self._continue_interaction(event.position(), 1.0)

    def mouseReleaseEvent(self, event) -> None:
        event.accept()
        if event.button() == Qt.MouseButton.MiddleButton and self._pan_by_middle:
            self._end_pan()
        elif event.button() == Qt.MouseButton.LeftButton and self._mouse_drawing:
            self._mouse_drawing = False
            self._end_interaction()

    @staticmethod
    def _dropped_image_paths(mime) -> list[Path]:
        if mime is None or not mime.hasUrls():
            return []
        paths: list[Path] = []
        for url in mime.urls():
            if url.isLocalFile():
                p = Path(url.toLocalFile())
                if p.is_file() and p.suffix.lower() in storage.IMAGE_SUFFIXES:
                    paths.append(p)
        return paths

    def dragEnterEvent(self, event) -> None:
        if self._dropped_image_paths(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if self._dropped_image_paths(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        paths = self._dropped_image_paths(event.mimeData())
        if paths:
            event.acceptProposedAction()
            scene_pos = self._clamp_to_page(self._to_scene(event.position()))
            self.imageFilesDropped.emit(paths, scene_pos)
            return
        super().dropEvent(event)

    def wheelEvent(self, event) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            dy = event.angleDelta().y()
            if dy:
                clamped_dy = max(-240, min(240, dy))
                self.zoom_by(1.0012 ** clamped_dy, anchor_pos=event.position())
            event.accept()
            return
        super().wheelEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Space:
            if not event.isAutoRepeat() and not self._space_down:
                self._space_down = True
                if not self._panning:
                    self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self._selected_image_id is not None:
            self.delete_selected_image()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape and self._selected_image_id is not None:
            self.select_image(None)
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                self._space_down = False
                if not self._panning:
                    self._apply_cursor()
            event.accept()
            return
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event) -> None:
        self._space_down = False
        if not self._panning:
            self._apply_cursor()
        super().focusOutEvent(event)

    def _apply_cursor(self) -> None:
        if self._tool == TOOL_SELECT:
            self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        else:
            self.viewport().setCursor(Qt.CursorShape.CrossCursor)

    # ------------------------------------------------------------------ #
    # Zoom / navegação                                                   #
    # ------------------------------------------------------------------ #

    def fit_scale(self) -> float:
        available = max(200.0, self.viewport().width() - 48.0)
        return min(max(available / PAGE_WIDTH, MIN_SCALE), 1.6)

    def zoom_percent(self) -> int:
        base = self.fit_scale()
        return max(1, round((self.scale_factor / max(base, 1e-6)) * 100))

    def zoom_by(self, factor: float, anchor_pos: QPointF | None = None) -> None:
        current = self.scale_factor
        target = min(max(current * factor, MIN_SCALE), MAX_SCALE)
        if abs(target - current) < 1e-9:
            return
        if anchor_pos is None:
            anchor = QPointF(self.viewport().width() / 2.0, self.viewport().height() / 2.0)
        else:
            anchor = QPointF(anchor_pos)
        before_scene = self._to_scene(anchor)

        ratio = target / current
        self.scale(ratio, ratio)

        after_vp = self.viewportTransform().map(before_scene)
        delta = after_vp - anchor
        hbar, vbar = self.horizontalScrollBar(), self.verticalScrollBar()
        hbar.setValue(hbar.value() + round(delta.x()))
        vbar.setValue(vbar.value() + round(delta.y()))
        self.zoomChanged.emit(self.scale_factor)

    def reset_view(self, scroll_to_top: bool = True) -> None:
        """Ajusta a página à largura visível, centraliza na horizontal e (opcionalmente) volta ao topo."""
        scale = self.fit_scale()
        if scroll_to_top:
            self.resetTransform()
            self.scale(scale, scale)
            self.centerOn(PAGE_WIDTH / 2.0, 0.0)
            self.verticalScrollBar().setValue(self.verticalScrollBar().minimum())
        else:
            vp = self.viewport()
            cur_y = self._to_scene(QPointF(vp.width() / 2.0, vp.height() / 2.0)).y()
            half_view_h = vp.height() / (2.0 * max(scale, 1e-6))
            max_y = max(self._content_bottom, 0.0) + half_view_h
            target_y = max(0.0, min(cur_y, max_y))
            self.resetTransform()
            self.scale(scale, scale)
            self.centerOn(PAGE_WIDTH / 2.0, target_y)
            if target_y <= half_view_h:
                self.verticalScrollBar().setValue(self.verticalScrollBar().minimum())
        self.zoomChanged.emit(self.scale_factor)

    # ------------------------------------------------------------------ #
    # Fundo (papel + grade pontilhada/pautada)                           #
    # ------------------------------------------------------------------ #

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:
        painter.fillRect(rect, QColor(self._gutter))
        paper = rect.intersected(QRectF(0.0, 0.0, PAGE_WIDTH, 1.0e7))
        if paper.isEmpty():
            return
        painter.fillRect(paper, QColor(self._paper))

        grid = QColor(self._grid)
        step = PATTERN_SPACING
        if self._background == "dots":
            first_x = int(paper.left() // step) * step
            first_y = int(paper.top() // step) * step
            points = QPolygonF()
            x = first_x
            while x <= paper.right():
                y = first_y
                while y <= paper.bottom():
                    if 0.0 < x < PAGE_WIDTH and y > 0.0:
                        points.append(QPointF(x, y))
                    y += step
                x += step
            painter.setPen(QPen(grid, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawPoints(points)
        elif self._background == "lines":
            painter.setPen(QPen(grid, 0))
            y = max(int(paper.top() // step) * step, step)
            while y <= paper.bottom():
                painter.drawLine(QPointF(paper.left(), y), QPointF(paper.right(), y))
                y += step

        painter.setPen(QPen(grid, 0))
        if rect.left() <= 0.0:
            painter.drawLine(QPointF(0.0, paper.top()), QPointF(0.0, paper.bottom()))
        if rect.right() >= PAGE_WIDTH:
            painter.drawLine(QPointF(PAGE_WIDTH, paper.top()), QPointF(PAGE_WIDTH, paper.bottom()))
