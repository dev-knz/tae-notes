"""Canvas vetorial de desenho à mão livre: QGraphicsView com suporte a mesa digitalizadora.

O canvas cuida apenas da entrada (caneta/mouse), renderização, pan/zoom e fundo. Desfazer/refazer,
barra de ferramentas e persistência ficam em `drawing_view.DrawingView`.
"""

from __future__ import annotations

import atexit
import math
import time
from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QKeyEvent,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QPixmap,
    QPointingDevice,
    QPolygonF,
    QRadialGradient,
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
    DEFAULT_BLANK_PAGE_HEIGHT,
    DEFAULT_COLOR,
    HIGHLIGHTER_ALPHA,
    MODE_INFINITE,
    MODE_PAGED,
    PAGE_TYPE_BLANK,
    PAGE_TYPE_PDF,
    PAGE_WIDTH,
    Drawing,
    DrawingImage,
    DrawingPage,
    OneEuroStrokeFilter,
    PenSettings,
    Stroke,
    StrokeWidthModulator,
    adaptive_pattern_color,
    apply_pressure_curve,
    is_dark_color,
    new_page_id,
    new_stroke_id,
    normalize_background_color,
    resolve_color,
    resolve_portable_path,
    segment_width_for_pressure,
)
from .pdf_engine import PDF_RENDER_SCALE, PdfDocumentCache, resolve_pdf_path
from .shape_recognition import RecognizedShape, is_scribble_erase, recognize_shape
from .theme import DARK, Palette

TOOL_PEN = "pen"
TOOL_ERASER = "eraser"
TOOL_SELECT = "select"
TOOL_HAND = "hand"
TOOL_LASSO = "lasso"
TOOL_INSERT_SPACE = "insert_space"
TOOL_LASER = "laser"

MIN_SCALE = 0.25
MAX_SCALE = 6.0
MIN_POINT_DISTANCE = 0.65        # em unidades de cena: descarta pontos redundantes (escalado no zoom)
ERASER_RADIUS_PX = 7.0           # raio da borracha em pixels de tela
SCRIBBLE_ERASE_MARGIN_PX = 4.0   # margem justa da área de apagamento do rabisco
TABLET_MOUSE_GUARD_S = 0.15      # ignora mouse "fantasma" logo após eventos de caneta
DRAW_HOLD_DELAY_MS = 450         # tempo segurando parado para disparar Shape Snap
DRAW_HOLD_TOLERANCE_PX = 3.0     # limiar de tremor em pixels de tela durante a espera
SNAP_PULSE_DURATION_MS = 260     # duração do pulso visual sutil ao converter a forma
LASER_TICK_MS = 16               # ~60 FPS para animação e fade-out suave do laser
LASER_TRAIL_DURATION_S = 1.2     # duração do fade-out de cada segmento do rastro (1,2 s)
LASER_DOT_FADE_DURATION_S = 0.28 # duração do fade-out do ponto principal após soltar
LASER_MIN_DIST_PX = 3.0          # distância mínima em pixels de tela entre segmentos do rastro
LASER_FALLBACK_LIGHT = "#0097b2" # ciano de alto contraste no papel claro quando a cor ativa é "ink"
LASER_FALLBACK_DARK = "#22d3ee"  # ciano luminoso no papel escuro quando a cor ativa é "ink"
PATTERN_SPACING = 32.0
PAGE_GAP = 36.0                  # espaçamento vertical entre páginas consecutivas
SCENE_MARGIN_X = 80.0
SCENE_MIN_HEIGHT = 1800.0
SCENE_EXTRA_BELOW = 400.0
Z_PAGE = 0.0                     # container da página (filhos ficam acima ordenados por zValue)
Z_IMAGE = -10.0                  # imagens sempre atrás de marca-textos e tinta
Z_HIGHLIGHTER = 1.0              # marca-texto sempre abaixo da tinta normal
Z_PEN = 10.0                     # traços de caneta sempre acima do marca-texto
Z_LASSO = 90.0                   # contorno de laço e caixa de seleção acima dos traços
Z_LASER = 100.0                  # rastro do laser sempre acima das páginas e traços
Z_LASER_DOT = 101.0              # ponto brilhante do laser acima do rastro
MIN_IMAGE_SIZE = 32.0            # dimensão mínima (em unidades de cena) ao redimensionar imagem
MIN_SELECTION_SIZE = 16.0        # dimensão mínima ao redimensionar seleção de traços
SELECTION_BOX_PAD = 6.0          # folga visual discreta da caixa delimitadora do laço
HANDLE_SIZE_PX = 9.0             # tamanho visual das alças de redimensionamento em pixels de tela
_EPS = 0.01  # QRectF nulo (largura/altura 0) é ignorado por united(); usa-se tamanho mínimo
_LIVE_BOUNDS_CHUNK = 48.0        # folga temporária durante o traço para evitar rebuild de BSP a cada ponto
_STROKE_CACHE_MAX_AREA = 1_200_000.0  # área máxima em px² de cena para ativar DeviceCoordinateCache
_WIDTH_QUANT_STEPS = 4.0         # quantização de largura em 0,25 px para agrupar segmentos em poucos QPainterPaths


class StrokeItem(QGraphicsPathItem):
    """Traço vetorial com largura variável conforme a pressão (ou semitransparente, no marca-texto)."""

    def __init__(
        self,
        stroke: Stroke,
        dark: bool,
        parent: QGraphicsItem | None = None,
        page_id: str = "",
    ) -> None:
        super().__init__(parent)
        self.stroke = stroke
        self.page_id = page_id
        self._dark = dark
        self._qcolor = QColor(resolve_color(stroke.color, dark))
        self._hl_pen = self._make_highlighter_pen()
        self._poly = QPainterPath()
        self._width_buckets: dict[int, tuple[QPen, QPainterPath]] = {}
        self._last_bucket_key: int | None = None
        self._committed_x = 0.0
        self._committed_y = 0.0
        # Cauda viva (x0, y0, x1, y1, width) entre o último ponto médio consolidado e a ponta atual
        self._live_tail: tuple[float, float, float, float, float] | None = None
        self._min_x = 0.0
        self._max_x = 0.0
        self._min_y = 0.0
        self._max_y = 0.0
        self._bounds = QRectF()
        self._bounds_padded = False
        self._shape_cache: QPainterPath | None = None
        self._cached_dict: dict | None = None
        self._order = 0
        self._snap_pulse_alpha = 0.0
        self._snap_pulse_color = "#9aa7b4"
        self.setZValue(Z_HIGHLIGHTER if stroke.highlighter else Z_PEN)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemUsesExtendedStyleOption, True)
        self.setCacheMode(QGraphicsItem.CacheMode.NoCache)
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
        self._live_tail = None
        if not pts:
            self._poly = path
            self._width_buckets.clear()
            self._last_bucket_key = None
            self._committed_x = 0.0
            self._committed_y = 0.0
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
        self._committed_x, self._committed_y = pts[-1][0], pts[-1][1]
        self._shape_cache = None
        self._rebuild_width_buckets()

    def invalidate_dict_cache(self) -> None:
        """Invalida o dicionário serializado em cache (ex.: ao mover, escalar ou recolorir)."""
        self._cached_dict = None

    def serialized_dict(self) -> dict:
        """Retorna o dicionário JSON em cache O(1) para o traço finalizado (computando sob demanda)."""
        if self._cached_dict is None:
            self._cached_dict = self.stroke.to_dict()
        return self._cached_dict

    def rebuild_from_points(self, points: list[tuple[float, float, float]] | tuple[tuple[float, float, float], ...]) -> None:
        """Substitui os pontos do traço (ex.: após Shape Snap ou transformação) e consolida o QPainterPath."""
        self.setCacheMode(QGraphicsItem.CacheMode.NoCache)
        self._cached_dict = None
        self.prepareGeometryChange()
        self.stroke.points = list(points)
        self._rebuild_path()
        self.update()

    def commit_live_tail(self) -> None:
        """Consolida o último meio-segmento vivo no caminho quadrático sem alterar a geometria visível."""
        tail = self._live_tail
        if tail is None:
            return
        tx0, ty0, tx1, ty1, w_tail = tail
        self._live_tail = None
        self._poly.lineTo(tx1, ty1)
        if not self.stroke.highlighter:
            key, bucket_path = self._bucket_for_width(w_tail)
            if key != self._last_bucket_key:
                bucket_path.moveTo(tx0, ty0)
                self._last_bucket_key = key
            bucket_path.lineTo(tx1, ty1)
        self._committed_x = tx1
        self._committed_y = ty1
        self._shape_cache = None

    def freeze_for_snapshot(self) -> None:
        """Congela os pontos do traço em tupla imutável e atualiza o cache serializado."""
        if not isinstance(self.stroke.points, tuple):
            self.stroke.points = tuple(self.stroke.points)
        if self._cached_dict is None:
            self._cached_dict = self.stroke.to_dict()

    def finalize(self) -> None:
        """Consolida a cauda viva, congela pontos em tupla, armazena cache JSON e ativa cache em pixmap."""
        self.commit_live_tail()
        self.freeze_for_snapshot()
        if self._bounds_padded and self.stroke.points:
            self.prepareGeometryChange()
            self._bounds = self._tight_bounds()
            self._bounds_padded = False
        br = self.boundingRect()
        if not br.isEmpty() and (br.width() * br.height()) <= _STROKE_CACHE_MAX_AREA:
            self.setCacheMode(QGraphicsItem.CacheMode.DeviceCoordinateCache)
        else:
            self.setCacheMode(QGraphicsItem.CacheMode.NoCache)
        self.update()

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
        """Anexa um ponto com interpolação quadrática incremental por pontos médios em tempo real."""
        if self.cacheMode() != QGraphicsItem.CacheMode.NoCache:
            self.setCacheMode(QGraphicsItem.CacheMode.NoCache)
        self._cached_dict = None
        pts = self.stroke.points
        if not isinstance(pts, list):
            pts = list(pts)
            self.stroke.points = pts
        n_before = len(pts)
        pts.append((x, y, pressure))
        self._shape_cache = None

        if n_before == 0:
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
            self._committed_x = x
            self._committed_y = y
            self._live_tail = None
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

        pad = self._pad()
        if n_before == 1:
            p0 = pts[0]
            w = self.segment_width(0.5 * (p0[2] + pressure))
            self._live_tail = (p0[0], p0[1], x, y, w)
            dirty = QRectF(QPointF(p0[0], p0[1]), QPointF(x, y)).normalized()
            dirty.adjust(-pad, -pad, pad, pad)
            self.update(dirty)
            return

        # A partir do 3º ponto, consolida a curva quadrática suave até o ponto médio (ctrl, novo)
        # e mantém apenas o último meio-segmento como cauda viva — idêntico ao caminho finalizado.
        prev_pt = pts[-3]
        cx, cy, cp = pts[-2]
        mx = 0.5 * (cx + x)
        my = 0.5 * (cy + y)
        old_cx, old_cy = self._committed_x, self._committed_y

        self._poly.quadTo(cx, cy, mx, my)
        if not self.stroke.highlighter:
            w_seg = self.segment_width(0.5 * (prev_pt[2] + cp))
            key, bucket_path = self._bucket_for_width(w_seg)
            if key != self._last_bucket_key:
                bucket_path.moveTo(old_cx, old_cy)
                self._last_bucket_key = key
            bucket_path.quadTo(cx, cy, mx, my)

        self._committed_x = mx
        self._committed_y = my
        w_tail = self.segment_width(0.5 * (cp + pressure))
        self._live_tail = (mx, my, x, y, w_tail)

        # Envoltória convexa de {old_c, ctrl, novo} cobre integralmente a cauda anterior, o quadTo e a nova cauda
        d_min_x = min(old_cx, cx, x)
        d_max_x = max(old_cx, cx, x)
        d_min_y = min(old_cy, cy, y)
        d_max_y = max(old_cy, cy, y)
        dirty = QRectF(d_min_x, d_min_y, d_max_x - d_min_x, d_max_y - d_min_y)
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

    def set_color(self, color: str) -> None:
        if color != self.stroke.color:
            self.stroke.color = color
            self._cached_dict = None
            self._qcolor = QColor(resolve_color(color, self._dark))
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
                base = self._poly
                if self._live_tail is not None:
                    base = QPainterPath(self._poly)
                    base.lineTo(self._live_tail[2], self._live_tail[3])
                stroker = QPainterPathStroker()
                stroker.setWidth(radius * 2.0)
                stroker.setCapStyle(Qt.PenCapStyle.RoundCap)
                stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                path = stroker.createStroke(base)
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
                if self._live_tail is not None:
                    live_path = QPainterPath(self._poly)
                    live_path.lineTo(self._live_tail[2], self._live_tail[3])
                    painter.drawPath(live_path)
                else:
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

        if self._live_tail is not None:
            tx0, ty0, tx1, ty1, w_tail = self._live_tail
            key = max(1, int(round(w_tail * _WIDTH_QUANT_STEPS)))
            entry = self._width_buckets.get(key)
            tail_pen = entry[0] if entry is not None else self._make_pen_for_width(key / _WIDTH_QUANT_STEPS)
            painter.setPen(tail_pen)
            painter.drawLine(QPointF(tx0, ty0), QPointF(tx1, ty1))


class CanvasImageItem(QGraphicsItem):
    """Imagem colada/inserida no canvas, sempre posicionada atrás da tinta e do marca-texto."""

    def __init__(
        self,
        image: DrawingImage,
        pixmap: QPixmap,
        parent: QGraphicsItem | None = None,
        page_id: str = "",
    ) -> None:
        super().__init__(parent)
        self.image = image
        self.page_id = page_id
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


_PATTERN_TILE_CACHE_MAX = 64
_PATTERN_TILE_DPR = 2.0
_PATTERN_TILE_CACHE: OrderedDict[tuple[str, str, str, int], QPixmap] = OrderedDict()
_PATTERN_TILE_HOOKED_APP_ID: int | None = None


def clear_pattern_tile_cache() -> None:
    """Esvazia o cache global de tiles `QPixmap` antes do encerramento do Qt."""
    _PATTERN_TILE_CACHE.clear()


atexit.register(clear_pattern_tile_cache)


def _ensure_pattern_cache_shutdown_hook() -> None:
    global _PATTERN_TILE_HOOKED_APP_ID
    app = QCoreApplication.instance()
    if app is None:
        return
    app_id = id(app)
    if _PATTERN_TILE_HOOKED_APP_ID != app_id:
        _PATTERN_TILE_HOOKED_APP_ID = app_id
        app.aboutToQuit.connect(clear_pattern_tile_cache)


def pattern_tile_pixmap(
    background_style: str,
    paper_hex: str,
    grid_hex: str,
    spacing: float = PATTERN_SPACING,
) -> QPixmap:
    """Retorna um tile `QPixmap` em cache LRU para pauta, grade ou pontilhado.

    Renderizado em 2x DPR (ex.: 64×64 px físicos para 32×32 lógicos) para nitidez em HiDPI/zoom,
    permitindo pintar qualquer região exposta com uma única chamada `fillRect(..., QBrush(tile))`.
    """
    _ensure_pattern_cache_shutdown_hook()
    step = max(4, int(round(float(spacing))))
    key = (background_style, paper_hex.lower(), grid_hex.lower(), step)
    cached = _PATTERN_TILE_CACHE.get(key)
    if cached is not None:
        _PATTERN_TILE_CACHE.move_to_end(key)
        return cached

    phys = int(round(step * _PATTERN_TILE_DPR))
    tile = QPixmap(phys, phys)
    tile.setDevicePixelRatio(_PATTERN_TILE_DPR)
    tile.fill(QColor(paper_hex))

    painter = QPainter(tile)
    grid = QColor(grid_hex)
    if background_style == "dots":
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(grid)
        half = step / 2.0
        painter.drawEllipse(QPointF(half, half), 1.2, 1.2)
    elif background_style == "lines":
        painter.setPen(QPen(grid, 0.85))
        y = step - 0.5
        painter.drawLine(QPointF(0.0, y), QPointF(float(step), y))
    elif background_style == "grid":
        painter.setPen(QPen(grid, 0.85))
        pos = step - 0.5
        painter.drawLine(QPointF(0.0, pos), QPointF(float(step), pos))
        painter.drawLine(QPointF(pos, 0.0), QPointF(pos, float(step)))
    painter.end()

    _PATTERN_TILE_CACHE[key] = tile
    _PATTERN_TILE_CACHE.move_to_end(key)
    while len(_PATTERN_TILE_CACHE) > _PATTERN_TILE_CACHE_MAX:
        _PATTERN_TILE_CACHE.popitem(last=False)
    return tile


class PageItem(QGraphicsItem):
    """Container visual de uma página individual (folha em branco/pautada ou página de PDF com renderização lazy)."""

    def __init__(
        self,
        page: DrawingPage,
        pdf_cache: PdfDocumentCache,
        base_dir: Path | None,
        default_bg: str,
        dark: bool,
        paper: str,
        grid: str,
        muted: str,
        invert_pdf: bool,
        default_bg_color: str | None = None,
    ) -> None:
        super().__init__()
        self.page = page
        self._pdf_cache = pdf_cache
        self._base_dir = base_dir
        self._default_bg = default_bg
        self._default_bg_color = normalize_background_color(default_bg_color)
        self._dark = dark
        self._paper = paper
        self._grid = grid
        self._muted = muted
        self._invert_pdf = invert_pdf
        self._infinite = False
        self.setZValue(Z_PAGE)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemUsesExtendedStyleOption, True)

    @property
    def page_id(self) -> str:
        return self.page.page_id

    @property
    def is_pdf(self) -> bool:
        return self.page.type == PAGE_TYPE_PDF

    def effective_paper_color(self) -> str:
        """Cor real do papel desta página (páginas PDF mantêm renderização original)."""
        if self.is_pdf:
            return "#1e1e1e" if (self._dark and self._invert_pdf) else "#ffffff"
        custom = self.page.background_color or self._default_bg_color
        return custom if custom is not None else self._paper

    def effective_grid_color(self) -> str:
        """Cor adaptativa das linhas/pontos/grade conforme luminância do papel."""
        if self.is_pdf:
            return self._grid
        custom = self.page.background_color or self._default_bg_color
        return adaptive_pattern_color(custom) if custom is not None else self._grid

    def is_dark_surface(self) -> bool:
        """Retorna True quando a superfície da página é escura (para contraste automático da tinta)."""
        if self.is_pdf:
            return self._dark and self._invert_pdf
        return is_dark_color(self.effective_paper_color())

    def effective_background(self) -> str:
        return self.page.background if self.page.background in BACKGROUNDS else self._default_bg

    def set_base_dir(self, base_dir: Path | None) -> None:
        self._base_dir = base_dir
        if self.is_pdf:
            self.update()

    def set_default_background(self, background: str) -> None:
        if background != self._default_bg:
            self._default_bg = background
            if not self.is_pdf:
                self.update()

    def set_default_background_color(self, bg_color: str | None) -> None:
        norm = normalize_background_color(bg_color)
        if not self.is_pdf:
            self._default_bg_color = norm
            self.page.background_color = norm
            self.update()

    def set_theme_colors(self, dark: bool, paper: str, grid: str, muted: str) -> None:
        self._dark = dark
        self._paper = paper
        self._grid = grid
        self._muted = muted
        self.update()

    def set_invert_pdf(self, invert: bool) -> None:
        if invert != self._invert_pdf:
            self._invert_pdf = invert
            if self.is_pdf:
                self.update()

    def set_infinite_mode(self, flag: bool) -> None:
        val = bool(flag)
        if val != self._infinite:
            self._infinite = val
            self.update()

    def set_height(self, height: float) -> None:
        h = max(200.0, float(height))
        if abs(h - self.page.height) > 0.5:
            self.prepareGeometryChange()
            self.page.height = h
            self.update()

    def set_size(self, width: float, height: float) -> None:
        w = max(200.0, float(width))
        h = max(200.0, float(height))
        if abs(w - self.page.width) > 0.5 or abs(h - self.page.height) > 0.5:
            self.prepareGeometryChange()
            self.page.width = w
            self.page.height = h
            self.update()

    def boundingRect(self) -> QRectF:
        return QRectF(0.0, 0.0, self.page.width, self.page.height)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        if self._infinite:
            return
        rect = QRectF(0.0, 0.0, self.page.width, self.page.height)
        exposed = option.exposedRect.intersected(rect)
        if exposed.isEmpty():
            return

        if self.is_pdf:
            bg_color = QColor("#1e1e1e" if (self._dark and self._invert_pdf) else "#ffffff")
            painter.fillRect(exposed, bg_color)
            resolved = resolve_pdf_path(self.page.pdf_path, self._base_dir)
            pm = QPixmap()
            if resolved is not None and self.page.pdf_page_index is not None:
                pm = self._pdf_cache.render_page(
                    resolved,
                    self.page.pdf_page_index,
                    scale=PDF_RENDER_SCALE,
                    invert_colors=(self._dark and self._invert_pdf),
                )
            if not pm.isNull():
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                painter.drawPixmap(rect, pm, QRectF(pm.rect()))
            else:
                painter.setPen(QColor(self._muted))
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "PDF não encontrado")
            border_color = self._grid
        else:
            paper_hex = self.effective_paper_color()
            grid_hex = self.effective_grid_color()
            bg = self.effective_background()
            if bg in ("dots", "lines", "grid"):
                tile = pattern_tile_pixmap(bg, paper_hex, grid_hex, PATTERN_SPACING)
                painter.fillRect(exposed, QBrush(tile))
            else:
                painter.fillRect(exposed, QColor(paper_hex))
            border_color = grid_hex

        border_pen = QPen(QColor(border_color), 0)
        painter.setPen(border_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect)


def _blend_with_white(color: QColor, factor: float) -> QColor:
    f = max(0.0, min(1.0, float(factor)))
    inv = 1.0 - f
    return QColor(
        round(color.red() * inv + 255.0 * f),
        round(color.green() * inv + 255.0 * f),
        round(color.blue() * inv + 255.0 * f),
        color.alpha(),
    )


def _laser_color_for(color_token: str, dark_surface: bool) -> QColor:
    """Retorna uma cor luminosa de alto contraste para o laser baseada na paleta ativa."""
    if color_token == DEFAULT_COLOR:
        return QColor(LASER_FALLBACK_DARK if dark_surface else LASER_FALLBACK_LIGHT)
    base = QColor(resolve_color(color_token, dark_surface))
    h, s, v, _ = base.getHsvF()
    if h < 0.0:
        return QColor(LASER_FALLBACK_DARK if dark_surface else LASER_FALLBACK_LIGHT)
    boosted_s = min(1.0, s * 1.35 + 0.15)
    boosted_v = min(1.0, v * 1.15 + 0.08)
    return QColor.fromHsvF(h, boosted_s, boosted_v, 1.0)


class LaserSegmentItem(QGraphicsItem):
    """Segmento efêmero do rastro da ponteira laser com brilho suave em camadas."""

    def __init__(
        self,
        path: QPainterPath,
        color: QColor,
        base_width: float,
        created_ts: float,
        duration_s: float = LASER_TRAIL_DURATION_S,
    ) -> None:
        super().__init__()
        self._path = path
        self._color = QColor(color)
        self._base_width = max(1.0, float(base_width))
        self.created_ts = float(created_ts)
        self.duration_s = max(0.05, float(duration_s))

        outer_w = self._base_width * 3.4
        mid_w = self._base_width * 2.0
        core_w = self._base_width
        hot_w = self._base_width * 0.42

        outer_c = QColor(self._color)
        outer_c.setAlphaF(0.16)
        mid_c = QColor(self._color)
        mid_c.setAlphaF(0.34)
        core_c = QColor(self._color)
        core_c.setAlphaF(0.88)
        hot_c = _blend_with_white(self._color, 0.78)
        hot_c.setAlphaF(0.96)

        cap = Qt.PenCapStyle.FlatCap
        join = Qt.PenJoinStyle.RoundJoin
        self._pens = (
            QPen(outer_c, outer_w, Qt.PenStyle.SolidLine, cap, join),
            QPen(mid_c, mid_w, Qt.PenStyle.SolidLine, cap, join),
            QPen(core_c, core_w, Qt.PenStyle.SolidLine, cap, join),
            QPen(hot_c, hot_w, Qt.PenStyle.SolidLine, cap, join),
        )
        pad = outer_w / 2.0 + 2.0
        self._bounds = path.boundingRect().adjusted(-pad, -pad, pad, pad)
        self.setZValue(Z_LASER)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def boundingRect(self) -> QRectF:
        return self._bounds

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for pen in self._pens:
            painter.setPen(pen)
            painter.drawPath(self._path)


class LaserDotItem(QGraphicsItem):
    """Ponto brilhante principal da ponteira laser na posição atual do cursor/caneta."""

    def __init__(self, color: QColor, core_radius: float) -> None:
        super().__init__()
        self._color = QColor(color)
        self._core_radius = max(1.5, float(core_radius))
        self._outer_radius = self._core_radius * 3.2
        self._brush = self._make_brush()
        pad = self._outer_radius + 2.0
        self._bounds = QRectF(-pad, -pad, 2.0 * pad, 2.0 * pad)
        self.setZValue(Z_LASER_DOT)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def _make_brush(self) -> QBrush:
        grad = QRadialGradient(QPointF(0.0, 0.0), self._outer_radius)
        hot = _blend_with_white(self._color, 0.72)
        hot.setAlpha(245)
        mid = QColor(self._color)
        mid.setAlpha(220)
        soft = QColor(self._color)
        soft.setAlpha(90)
        edge = QColor(self._color)
        edge.setAlpha(0)
        grad.setColorAt(0.0, QColor(255, 255, 255, 255))
        grad.setColorAt(0.20, hot)
        grad.setColorAt(0.36, mid)
        grad.setColorAt(0.62, soft)
        grad.setColorAt(1.0, edge)
        return QBrush(grad)

    def set_color(self, color: QColor) -> None:
        if color != self._color:
            self._color = QColor(color)
            self._brush = self._make_brush()
            self.update()

    def boundingRect(self) -> QRectF:
        return self._bounds

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._brush)
        r = self._outer_radius
        painter.drawEllipse(QRectF(-r, -r, 2.0 * r, 2.0 * r))


class LassoPathItem(QGraphicsItem):
    """Contorno tracejado fechado automaticamente durante o desenho da seleção por laço."""

    def __init__(self, accent: str, parent: QGraphicsItem | None = None) -> None:
        super().__init__(parent)
        self._accent = accent
        self._points: list[QPointF] = []
        self._path = QPainterPath()
        self._bounds = QRectF()
        self.setZValue(Z_LASSO)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    @property
    def points(self) -> list[QPointF]:
        return self._points

    def add_point(self, pt: QPointF) -> None:
        p = QPointF(pt)
        self.prepareGeometryChange()
        self._points.append(p)
        path = QPainterPath()
        if self._points:
            path.moveTo(self._points[0])
            for q in self._points[1:]:
                path.lineTo(q)
            if len(self._points) >= 3:
                path.closeSubpath()
        self._path = path
        self._bounds = path.boundingRect().adjusted(-8.0, -8.0, 8.0, 8.0) if self._points else QRectF()
        self.update()

    def closed_path(self) -> QPainterPath:
        path = QPainterPath()
        if len(self._points) >= 3:
            path.addPolygon(QPolygonF(self._points))
            path.closeSubpath()
        return path

    def set_accent(self, accent: str) -> None:
        if accent != self._accent:
            self._accent = accent
            self.update()

    def boundingRect(self) -> QRectF:
        return self._bounds

    def paint(self, painter: QPainter, option, widget=None) -> None:
        if len(self._points) < 2:
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        accent = QColor(self._accent)
        fill = QColor(accent)
        fill.setAlpha(22)
        pen = QPen(accent, 1.6, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(fill if len(self._points) >= 3 else Qt.BrushStyle.NoBrush)
        painter.drawPath(self._path)


class StrokeSelectionBoxItem(QGraphicsItem):
    """Caixa delimitadora discreta com alças de redimensionamento proporcional ao redor de traços selecionados."""

    def __init__(
        self,
        rect: QRectF,
        accent: str,
        input_bg: str,
        parent: QGraphicsItem | None = None,
    ) -> None:
        super().__init__(parent)
        self._rect = QRectF(rect)
        self._accent = accent
        self._input_bg = input_bg
        self.setZValue(Z_LASSO)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def rect(self) -> QRectF:
        return QRectF(self._rect)

    def set_rect(self, rect: QRectF) -> None:
        self.prepareGeometryChange()
        self._rect = QRectF(rect)
        self.update()

    def set_theme_colors(self, accent: str, input_bg: str) -> None:
        self._accent = accent
        self._input_bg = input_bg
        self.update()

    def corner_points(self) -> dict[str, QPointF]:
        r = self._rect
        return {
            "tl": r.topLeft(),
            "tr": r.topRight(),
            "bl": r.bottomLeft(),
            "br": r.bottomRight(),
        }

    def hit_handle(self, local_pos: QPointF, scale_factor: float) -> str | None:
        tol = max(8.0, 13.0 / max(scale_factor, 1e-6))
        for name, pt in self.corner_points().items():
            if abs(local_pos.x() - pt.x()) <= tol and abs(local_pos.y() - pt.y()) <= tol:
                return name
        return None

    def boundingRect(self) -> QRectF:
        pad = 24.0
        return self._rect.adjusted(-pad, -pad, pad, pad)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        r = self._rect
        if r.isNull():
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        accent = QColor(self._accent)
        fill = QColor(accent)
        fill.setAlpha(14)

        border_pen = QPen(accent, 1.4, Qt.PenStyle.DashLine)
        border_pen.setCosmetic(True)
        painter.setPen(border_pen)
        painter.setBrush(fill)
        painter.drawRect(r)

        scale = max(painter.worldTransform().m11(), 0.2)
        hs = HANDLE_SIZE_PX / scale
        half = hs / 2.0
        handle_pen = QPen(accent, 1.5)
        handle_pen.setCosmetic(True)
        painter.setPen(handle_pen)
        painter.setBrush(QColor(self._input_bg))
        for pt in self.corner_points().values():
            painter.drawRoundedRect(
                QRectF(pt.x() - half, pt.y() - half, hs, hs),
                hs * 0.28,
                hs * 0.28,
            )


class SpaceGuideItem(QGraphicsItem):
    """Linha guia horizontal pontilhada exibida durante o gesto de Abrir / Fechar Espaço Vertical."""

    def __init__(
        self,
        page_width: float,
        start_y: float,
        accent: str,
        parent: QGraphicsItem | None = None,
    ) -> None:
        super().__init__(parent)
        self._page_width = float(page_width)
        self._start_y = float(start_y)
        self._dy = 0.0
        self._accent = accent
        self.setZValue(Z_LASSO)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def set_delta(self, dy: float) -> None:
        if abs(dy - self._dy) > 1e-4:
            self.prepareGeometryChange()
            self._dy = float(dy)
            self.update()

    def set_accent(self, accent: str) -> None:
        if accent != self._accent:
            self._accent = accent
            self.update()

    def boundingRect(self) -> QRectF:
        y0 = min(self._start_y, self._start_y + self._dy) - 6.0
        y1 = max(self._start_y, self._start_y + self._dy) + 6.0
        return QRectF(0.0, y0, self._page_width, max(12.0, y1 - y0))

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        accent = QColor(self._accent)
        cur_y = self._start_y + self._dy

        if abs(self._dy) > 1.0:
            band = QColor(accent)
            band.setAlpha(18)
            top = min(self._start_y, cur_y)
            painter.fillRect(QRectF(0.0, top, self._page_width, abs(self._dy)), band)

            ref_color = QColor(accent)
            ref_color.setAlpha(115)
            ref_pen = QPen(ref_color, 1.1, Qt.PenStyle.DotLine)
            ref_pen.setCosmetic(True)
            painter.setPen(ref_pen)
            painter.drawLine(QPointF(0.0, self._start_y), QPointF(self._page_width, self._start_y))

        main_pen = QPen(accent, 1.8, Qt.PenStyle.DotLine)
        main_pen.setCosmetic(True)
        painter.setPen(main_pen)
        painter.drawLine(QPointF(0.0, cur_y), QPointF(self._page_width, cur_y))


class DrawingCanvas(QGraphicsView):
    """Caderno vetorial multipágina (folhas em branco/pautadas + PDF), com caneta sensível à pressão, imagens, pan e zoom."""

    strokeAdded = Signal(object)                   # Stroke recém-desenhado
    strokeEnded = Signal()                         # emitido ao concluir/cancelar qualquer traço ativo
    strokesErased = Signal(object)                 # list[Stroke] apagados em um gesto de borracha
    strokesTransformed = Signal(object, str)       # (list[(id, old_pts, new_pts)], descrição)
    strokeSelectionChanged = Signal(bool)          # True quando há traços selecionados via laço
    strokeDeleteRequested = Signal()               # Delete/Backspace pressionado com traços selecionados
    imageAdded = Signal(object)                    # DrawingImage inserida/colada
    imageRemoved = Signal(object)                  # DrawingImage removida
    imageTransformed = Signal(str, object, object) # (id, old_rect, new_rect)
    imageFilesDropped = Signal(object, object)     # (list[Path], QPointF scene_pos)
    zoomChanged = Signal(float)                    # fator de escala atual
    currentPageChanged = Signal(int, int)          # (página_atual_1based, total_de_páginas)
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
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setAcceptDrops(True)
        self.setOptimizationFlag(QGraphicsView.OptimizationFlag.DontAdjustForAntialiasing, True)
        self._manual_zoom = False

        self.uses_opengl = False
        if use_opengl:
            self._install_opengl_viewport()
        else:
            # Raster com repintura parcial e cache de fundo evita redesenhar a cena inteira a cada evento da caneta
            self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.MinimalViewportUpdate)
            self.setCacheMode(QGraphicsView.CacheMode.CacheBackground)
        self._configure_tablet_viewport()

        # Ferramenta e estilo atuais
        self._tool = TOOL_PEN
        self._color = DEFAULT_COLOR
        self._pen_settings = PenSettings()
        self._width = self._pen_settings.espessura
        self._highlighter = False
        self._background = DEFAULT_BACKGROUND
        self._background_color: str | None = None
        self._mode: str = MODE_PAGED
        self._base_dir: Path | None = None
        self._invert_pdf_colors = False

        # Tema
        self._dark = False
        self._paper = "#ffffff"
        self._gutter = "#f6f6f4"
        self._grid = "#d6d5d0"
        self._accent = "#9aa7b4"
        self._input_bg = "#ffffff"
        self._muted = "#8f8e8a"

        # Conteúdo multipágina
        self._pdf_cache = PdfDocumentCache()
        self._pages: list[PageItem] = []
        self._pages_by_id: dict[str, PageItem] = {}
        self._items: dict[str, StrokeItem] = {}
        self._stroke_page: dict[str, str] = {}
        self._page_strokes: dict[str, set[str]] = {}
        self._stroke_seq = 0
        self._image_items: dict[str, CanvasImageItem] = {}
        self._image_page: dict[str, str] = {}
        self._last_erased_pages: dict[str, str] = {}
        self._last_removed_image_page: str | None = None
        self._selected_image_id: str | None = None
        self._content_bottom = 0.0
        self._current_page_index = 0

        # Estado de interação
        self.is_tablet_active = False
        self._last_tablet_ts = 0.0
        self._mouse_drawing = False
        self._temp_eraser = False
        self._current: StrokeItem | None = None
        self._active_page: PageItem | None = None
        self._one_euro: OneEuroStrokeFilter | None = None
        self._width_modulator: StrokeWidthModulator | None = None
        self._raw_points: list[tuple[float, float, float]] = []
        self._stroke_started_ts = 0.0
        self._erasing = False
        self._erased: list[Stroke] = []
        self._erased_pages_accum: dict[str, str] = {}
        self._last_erase_pos: QPointF | None = None
        self._img_drag_mode: str | None = None
        self._img_drag_start_local = QPointF()
        self._img_drag_orig_rect: tuple[float, float, float, float] | None = None
        self._panning = False
        self._pan_last = QPointF()
        self._pan_by_middle = False
        self._pan_by_right = False
        self._right_press_pos = QPointF()
        self._right_pan_moved = False
        self._temp_pan = False
        self._space_down = False

        # Estado de Draw-and-Hold (Desenhar e Segurar)
        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.setInterval(DRAW_HOLD_DELAY_MS)
        self._hold_timer.timeout.connect(self._on_hold_timeout)
        self._hold_anchor_vp: QPointF | None = None
        self._last_local_pos: QPointF | None = None
        self._snapped_shape: RecognizedShape | None = None
        self._snap_grab_pos: tuple[float, float] | None = None

        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(25)
        self._pulse_timer.timeout.connect(self._tick_snap_pulse)
        self._pulse_item: StrokeItem | None = None
        self._pulse_started_ts = 0.0

        # Estado efêmero da Ponteira Laser (nunca entra em _items, undo ou .taedraw)
        self._laser_active = False
        self._laser_last_pos: QPointF | None = None
        self._laser_prev_mid: QPointF | None = None
        self._laser_dot: LaserDotItem | None = None
        self._laser_dot_release_ts: float | None = None
        self._laser_segments: list[LaserSegmentItem] = []
        self._laser_timer = QTimer(self)
        self._laser_timer.setInterval(LASER_TICK_MS)
        self._laser_timer.timeout.connect(self._tick_laser)

        # Estado da seleção livre por Laço (Lasso Select)
        self._lasso_path_item: LassoPathItem | None = None
        self._lasso_page: PageItem | None = None
        self._selected_stroke_ids: list[str] = []
        self._selection_page_id: str | None = None
        self._selection_box: StrokeSelectionBoxItem | None = None
        self._lasso_drag_mode: str | None = None
        self._lasso_drag_start_local = QPointF()
        self._lasso_drag_orig_box: QRectF | None = None
        self._lasso_drag_orig_points: dict[str, list[tuple[float, float, float]]] = {}
        self._lasso_drag_delta = QPointF()
        self._lasso_drag_scale: tuple[float, float, float] | None = None  # (ax, ay, s)

        # Estado da ferramenta Abrir / Fechar Espaço Vertical (Insert Space)
        self._space_guide: SpaceGuideItem | None = None
        self._space_page: PageItem | None = None
        self._space_start_y = 0.0
        self._space_delta_y = 0.0
        self._space_affected_ids: list[str] = []
        self._space_min_top = 0.0
        self._space_max_bottom = 0.0

        self.verticalScrollBar().valueChanged.connect(self._on_scroll_changed)
        self._ensure_default_page()
        self._apply_cursor()

    # ------------------------------------------------------------------ #
    # Infra                                                              #
    # ------------------------------------------------------------------ #

    def _configure_tablet_viewport(self) -> None:
        """Habilita rastreamento de caneta e desativa compressão de eventos para captura real em alta frequência."""
        QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_CompressTabletEvents, False)
        QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_CompressHighFrequencyEvents, False)
        self.setAttribute(Qt.WidgetAttribute.WA_TabletTracking, True)
        vp = self.viewport()
        if vp is not None:
            vp.setAttribute(Qt.WidgetAttribute.WA_TabletTracking, True)
            if hasattr(Qt.WidgetAttribute, "WA_CompressTabletEvents"):
                vp.setAttribute(Qt.WidgetAttribute.WA_CompressTabletEvents, False)
            if hasattr(Qt.WidgetAttribute, "WA_NoX11EventCompression"):
                vp.setAttribute(Qt.WidgetAttribute.WA_NoX11EventCompression, True)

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
            self._configure_tablet_viewport()
        except Exception as exc:  # noqa: BLE001 - OpenGL indisponível: mantém viewport raster
            print(f"[drawing] OpenGL indisponível, usando renderização raster: {exc}")

    @property
    def scale_factor(self) -> float:
        return self.transform().m11()

    def _to_scene(self, pos: QPointF) -> QPointF:
        inverted, ok = self.viewportTransform().inverted()
        return inverted.map(pos) if ok else pos

    @staticmethod
    def _clamp_to_page(p: QPointF, width: float = PAGE_WIDTH, height: float | None = None) -> QPointF:
        y = max(p.y(), 0.0)
        if height is not None:
            y = min(y, height)
        return QPointF(min(max(p.x(), 0.0), width), y)

    def content_bounding_rect(self) -> QRectF | None:
        """Retorna o retângulo delimitador em cena de todos os traços e imagens (ou None se vazio)."""
        bounds: QRectF | None = None
        for item in self._items.values():
            if not item.stroke.points:
                continue
            r = item.mapRectToScene(item.boundingRect())
            bounds = r if bounds is None else bounds.united(r)
        for img in self._image_items.values():
            r = img.mapRectToScene(img.rect())
            bounds = r if bounds is None else bounds.united(r)
        return bounds

    def visible_scene_rect(self) -> QRectF:
        """Retorna o retângulo atualmente visível no viewport em coordenadas de cena."""
        return self.mapToScene(self.viewport().rect()).boundingRect()

    def minimap_item_rects(self) -> list[QRectF]:
        """Retorna retângulos simplificados em cena dos traços e imagens para renderização do minimapa."""
        rects: list[QRectF] = []
        for item in self._items.values():
            if item.stroke.points:
                rects.append(item.mapRectToScene(item.boundingRect()))
        for img in self._image_items.values():
            rects.append(img.mapRectToScene(img.rect()))
        return rects

    def pan_to_scene_point(self, scene_pos: QPointF) -> None:
        """Move a câmera diretamente para `scene_pos` sem alterar o `sceneRect` (usado pelo minimapa)."""
        self.centerOn(scene_pos)

    def _update_scene_rect(self) -> None:
        if self.is_infinite:
            base = QRectF(-10000.0, -10000.0, 20000.0, 20000.0)
            bounds = self.content_bounding_rect()
            if bounds is not None and not bounds.isNull():
                padded = bounds.adjusted(-4000.0, -4000.0, 4000.0, 4000.0)
                rect = base.united(padded)
            else:
                rect = base
        else:
            max_w = max((pi.page.width for pi in self._pages), default=PAGE_WIDTH)
            height = max(SCENE_MIN_HEIGHT, self._content_bottom + SCENE_EXTRA_BELOW)
            rect = QRectF(-SCENE_MARGIN_X, -80.0, max_w + 2 * SCENE_MARGIN_X, height + 80.0)
        if rect != self._scene.sceneRect():
            self._scene.setSceneRect(rect)

    def _make_page_item(self, page: DrawingPage) -> PageItem:
        pi = PageItem(
            page=page,
            pdf_cache=self._pdf_cache,
            base_dir=self._base_dir,
            default_bg=self._background,
            dark=self._dark,
            paper=self._paper,
            grid=self._grid,
            muted=self._muted,
            invert_pdf=self._invert_pdf_colors,
            default_bg_color=self._background_color,
        )
        pi.set_infinite_mode(self.is_infinite)
        return pi

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def is_infinite(self) -> bool:
        return self._mode == MODE_INFINITE

    def _ensure_default_page(self) -> PageItem:
        if self._pages:
            return self._pages[0]
        page = DrawingPage(
            page_id="page-1",
            type=PAGE_TYPE_BLANK,
            width=PAGE_WIDTH,
            height=DEFAULT_BLANK_PAGE_HEIGHT,
        )
        return self._append_page_item(page)

    def _append_page_item(self, page: DrawingPage) -> PageItem:
        pi = self._make_page_item(page)
        self._scene.addItem(pi)
        self._pages.append(pi)
        self._pages_by_id[page.page_id] = pi
        self._page_strokes.setdefault(page.page_id, set())
        self._relayout_pages()
        return pi

    def _relayout_pages(self) -> None:
        y = 0.0
        for pi in self._pages:
            pi.setPos(0.0, y)
            y += pi.page.height + PAGE_GAP
        self._content_bottom = max(0.0, y - PAGE_GAP) if self._pages else 0.0
        self._update_scene_rect()
        self._emit_current_page(force=True)

    def _page_item_for(self, page_id: str | None) -> PageItem:
        if page_id and page_id in self._pages_by_id:
            return self._pages_by_id[page_id]
        return self._ensure_default_page()

    def page_for_scene_pos(self, scene_pos: QPointF) -> PageItem:
        """Retorna o PageItem correspondente à coordenada Y de cena (ou o mais próximo em gaps)."""
        if not self._pages:
            return self._ensure_default_page()
        y = scene_pos.y()
        best = self._pages[0]
        best_dist = float("inf")
        for pi in self._pages:
            top = pi.pos().y()
            bottom = top + pi.page.height
            if top <= y <= bottom:
                return pi
            dist = (top - y) if y < top else (y - bottom)
            if dist < best_dist:
                best_dist = dist
                best = pi
        return best

    def _compute_current_page_index(self) -> int:
        if not self._pages:
            return 0
        vp = self.viewport()
        center_scene = self._to_scene(QPointF(vp.width() / 2.0, vp.height() / 2.0))
        pi = self.page_for_scene_pos(center_scene)
        try:
            return self._pages.index(pi)
        except ValueError:
            return 0

    def _emit_current_page(self, force: bool = False) -> None:
        total = max(1, len(self._pages))
        idx = min(max(0, self._compute_current_page_index()), total - 1)
        if force or idx != self._current_page_index:
            self._current_page_index = idx
            self.currentPageChanged.emit(idx + 1, total)

    def _on_scroll_changed(self, _value: int = 0) -> None:
        self._emit_current_page(force=False)

    # ------------------------------------------------------------------ #
    # API pública: páginas, ferramentas, tema e conteúdo                 #
    # ------------------------------------------------------------------ #

    @property
    def page_count(self) -> int:
        return len(self._pages)

    @property
    def current_page_index(self) -> int:
        return min(max(0, self._compute_current_page_index()), max(0, len(self._pages) - 1))

    @property
    def has_pdf_pages(self) -> bool:
        return any(pi.is_pdf for pi in self._pages)

    @property
    def invert_pdf_colors(self) -> bool:
        return self._invert_pdf_colors

    def set_invert_pdf_colors(self, invert: bool) -> None:
        flag = bool(invert)
        if flag == self._invert_pdf_colors:
            return
        self._invert_pdf_colors = flag
        for pi in self._pages:
            pi.set_invert_pdf(flag)
        self._sync_stroke_surfaces()
        self.viewport().update()

    def _sync_stroke_surfaces(self) -> None:
        for sid, item in self._items.items():
            pid = self._stroke_page.get(sid)
            pi = self._pages_by_id.get(pid) if pid else None
            surface_dark = pi.is_dark_surface() if pi is not None else self._dark
            item.set_dark(surface_dark)

    def insert_page(self, index: int, page: DrawingPage) -> PageItem:
        """Insere uma página na posição `index` (com seus traços/imagens locais) e realinha as demais."""
        idx = max(0, min(int(index), len(self._pages)))
        # Armazena uma cópia leve dos metadados da página no PageItem (filhos são a fonte da verdade)
        meta = DrawingPage(
            page_id=page.page_id,
            type=page.type,
            pdf_path=page.pdf_path,
            pdf_page_index=page.pdf_page_index,
            width=page.width,
            height=page.height,
            background=page.background,
            background_color=None if page.type == PAGE_TYPE_PDF else normalize_background_color(page.background_color),
        )
        pi = self._make_page_item(meta)
        self._scene.addItem(pi)
        self._pages.insert(idx, pi)
        self._pages_by_id[meta.page_id] = pi
        self._page_strokes.setdefault(meta.page_id, set())
        for img in page.images:
            self.add_image(img, page_id=meta.page_id)
        for st in page.strokes:
            self.add_stroke(st, page_id=meta.page_id)
        self._relayout_pages()
        return pi

    def remove_page(self, page_id: str) -> tuple[int, DrawingPage] | None:
        """Remove uma página (preservando ao menos 1 página no caderno) e retorna `(índice, snapshot)`."""
        if len(self._pages) <= 1:
            return None
        pi = self._pages_by_id.get(page_id)
        if pi is None:
            return None
        idx = self._pages.index(pi)
        snapshot = self._snapshot_page(pi)

        if self._lasso_page is pi:
            self._cancel_lasso_path()
        if self._space_page is pi:
            self._cancel_insert_space()
        if self._selection_page_id == page_id:
            self.clear_stroke_selection()

        # Remove traços e imagens pertencentes à página dos dicionários
        for st in snapshot.strokes:
            item = self._items.pop(st.id, None)
            self._stroke_page.pop(st.id, None)
            if item is not None and self._pulse_item is item:
                self._stop_snap_pulse()
        self._page_strokes.pop(page_id, None)
        for img in snapshot.images:
            self._image_items.pop(img.id, None)
            self._image_page.pop(img.id, None)
            if self._selected_image_id == img.id:
                self._selected_image_id = None

        self._pages.pop(idx)
        self._pages_by_id.pop(page_id, None)
        self._scene.removeItem(pi)
        self._relayout_pages()
        return idx, snapshot

    def scroll_to_page(self, index: int) -> None:
        if not self._pages:
            return
        idx = max(0, min(int(index), len(self._pages) - 1))
        pi = self._pages[idx]
        target_y = pi.pos().y() + min(pi.page.height / 2.0, self.viewport().height() / max(2.0 * self.scale_factor, 1e-6))
        self.centerOn(pi.page.width / 2.0, target_y)
        self._emit_current_page(force=True)

    def _page_stroke_items(self, page_id: str) -> list[StrokeItem]:
        """Retorna os `StrokeItem` pertencentes à página em O(k), preservando a ordem de desenho."""
        sids = self._page_strokes.get(page_id)
        if not sids:
            return []
        items = [self._items[sid] for sid in sids if sid in self._items]
        items.sort(key=lambda it: it._order)
        return items

    def _snapshot_page(self, pi: PageItem) -> DrawingPage:
        pid = pi.page_id
        page_strokes = [item.stroke for item in self._page_stroke_items(pid)]
        page_images = [item.image for iid, item in self._image_items.items() if self._image_page.get(iid) == pid]
        return DrawingPage(
            page_id=pid,
            type=pi.page.type,
            pdf_path=pi.page.pdf_path,
            pdf_page_index=pi.page.pdf_page_index,
            width=pi.page.width,
            height=pi.page.height,
            background=pi.page.background,
            background_color=None if pi.is_pdf else pi.page.background_color,
            strokes=page_strokes,
            images=page_images,
        )

    def export_pages(self) -> list[DrawingPage]:
        """Retorna todas as páginas ordenadas com seus respectivos traços e imagens em coordenadas locais."""
        if not self._pages:
            self._ensure_default_page()
        return [self._snapshot_page(pi) for pi in self._pages]

    def export_pages_with_cached_dicts(self) -> list[tuple[DrawingPage, tuple[dict, ...]]]:
        """Retorna `(DrawingPage_meta, stroke_dicts)` usando o índice por página e o cache O(1) de cada `StrokeItem`."""
        if not self._pages:
            self._ensure_default_page()
        out: list[tuple[DrawingPage, tuple[dict, ...]]] = []
        for pi in self._pages:
            pid = pi.page_id
            stroke_dicts = tuple(item.serialized_dict() for item in self._page_stroke_items(pid))
            page_images = [
                DrawingImage(
                    id=item.image.id,
                    src=item.image.src,
                    x=item.image.x,
                    y=item.image.y,
                    width=item.image.width,
                    height=item.image.height,
                )
                for iid, item in self._image_items.items()
                if self._image_page.get(iid) == pid
            ]
            meta = DrawingPage(
                page_id=pid,
                type=pi.page.type,
                pdf_path=pi.page.pdf_path,
                pdf_page_index=pi.page.pdf_page_index,
                width=pi.page.width,
                height=pi.page.height,
                background=pi.page.background,
                background_color=None if pi.is_pdf else pi.page.background_color,
                strokes=[],
                images=page_images,
            )
            out.append((meta, stroke_dicts))
        return out

    @property
    def has_active_stroke(self) -> bool:
        """Retorna True enquanto houver um traço ativo sendo desenhado na tela."""
        return self._current is not None

    def page_id_at(self, index: int) -> str:
        if not self._pages:
            self._ensure_default_page()
        idx = max(0, min(int(index), len(self._pages) - 1))
        return self._pages[idx].page_id

    def current_page_item(self) -> PageItem | None:
        if not self._pages:
            return None
        idx = self.current_page_index
        if 0 <= idx < len(self._pages):
            return self._pages[idx]
        return self._pages[0]

    def page_stroke_count(self, page_id: str) -> int:
        return len(self._page_strokes.get(page_id, ()))

    def page_image_count(self, page_id: str) -> int:
        return sum(1 for pid in self._image_page.values() if pid == page_id)

    def set_page_size(self, page_id: str, width: float, height: float) -> bool:
        """Redimensiona uma página em branco (`blank`) e realinha o caderno."""
        pi = self._pages_by_id.get(page_id)
        if pi is None or pi.is_pdf:
            return False
        pi.set_size(width, height)
        self._relayout_pages()
        self.resetCachedContent()
        self.viewport().update()
        return True

    def stroke_page_id(self, stroke_id: str) -> str:
        return self._stroke_page.get(stroke_id) or self.page_id_at(0)

    def image_page_id(self, image_id: str) -> str:
        return self._image_page.get(image_id) or self.page_id_at(0)

    @property
    def last_erased_pages(self) -> dict[str, str]:
        return dict(self._last_erased_pages)

    @property
    def last_removed_image_page(self) -> str | None:
        return self._last_removed_image_page

    @property
    def tool(self) -> str:
        return self._tool

    def set_tool(self, tool: str) -> None:
        if tool in (TOOL_PEN, TOOL_ERASER, TOOL_SELECT, TOOL_HAND, TOOL_LASSO, TOOL_INSERT_SPACE, TOOL_LASER):
            if tool != TOOL_LASER and self._laser_active:
                self.end_laser()
            if tool != TOOL_LASSO:
                self._cancel_lasso_path()
                self.clear_stroke_selection()
            if tool != TOOL_INSERT_SPACE:
                self._cancel_insert_space()
            self._tool = tool
            if tool != TOOL_SELECT:
                self.select_image(None)
            self._apply_cursor()

    def set_base_dir(self, base_dir: Path | None) -> None:
        if base_dir != self._base_dir:
            self._base_dir = base_dir
            for pi in self._pages:
                pi.set_base_dir(base_dir)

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
            for pi in self._pages:
                pi.set_default_background(background)
            self.resetCachedContent()
            self.viewport().update()

    @property
    def background_color(self) -> str | None:
        return self._background_color

    def set_background_color(self, bg_color: str | None) -> None:
        """Define a cor de fundo das páginas em branco/pautadas (None = seguir tema)."""
        norm = normalize_background_color(bg_color)
        self._background_color = norm
        for pi in self._pages:
            pi.set_default_background_color(norm)
        self._sync_stroke_surfaces()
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
        for pi in self._pages:
            pi.set_theme_colors(dark, self._paper, self._grid, self._muted)
        self._sync_stroke_surfaces()
        for img_item in self._image_items.values():
            img_item.set_theme_colors(p.accent, self._grid, p.input_bg, p.muted)
        if self._lasso_path_item is not None:
            self._lasso_path_item.set_accent(p.accent)
        if self._selection_box is not None:
            self._selection_box.set_theme_colors(p.accent, p.input_bg)
        if self._space_guide is not None:
            self._space_guide.set_accent(p.accent)
        self.resetCachedContent()
        self.viewport().update()

    def _maybe_grow_single_blank_page(self, pi: PageItem, local_bottom: float) -> None:
        """Em caderno de página única em branco, expande a altura suavemente ao escrever para baixo."""
        if self.is_infinite:
            self._update_scene_rect()
            return
        if len(self._pages) == 1 and not pi.is_pdf and local_bottom + 120.0 > pi.page.height:
            pi.set_height(max(pi.page.height + 600.0, local_bottom + 240.0))
            self._relayout_pages()

    def add_stroke(self, stroke: Stroke, page_id: str | None = None) -> StrokeItem:
        """Insere um traço já pronto na página especificada (carregamento, desfazer/refazer). Não emite sinais."""
        pi = self._page_item_for(page_id)
        prev_pid = self._stroke_page.get(stroke.id)
        if prev_pid is not None and prev_pid != pi.page_id:
            prev_set = self._page_strokes.get(prev_pid)
            if prev_set is not None:
                prev_set.discard(stroke.id)
        item = StrokeItem(stroke, pi.is_dark_surface(), parent=pi, page_id=pi.page_id)
        item.finalize()
        self._stroke_seq += 1
        item._order = self._stroke_seq
        self._items[stroke.id] = item
        self._stroke_page[stroke.id] = pi.page_id
        self._page_strokes.setdefault(pi.page_id, set()).add(stroke.id)
        if stroke.points:
            self._maybe_grow_single_blank_page(pi, item.boundingRect().bottom())
        return item

    def remove_stroke(self, stroke_id: str) -> Stroke | None:
        item = self._items.pop(stroke_id, None)
        pid = self._stroke_page.pop(stroke_id, None)
        if pid is not None:
            page_set = self._page_strokes.get(pid)
            if page_set is not None:
                page_set.discard(stroke_id)
        if item is None:
            return None
        if self._pulse_item is item:
            self._stop_snap_pulse()
        self._scene.removeItem(item)
        if stroke_id in self._selected_stroke_ids:
            self._selected_stroke_ids = [sid for sid in self._selected_stroke_ids if sid != stroke_id]
            self._refresh_selection_box()
        return item.stroke

    def strokes(self) -> list[Stroke]:
        return [item.stroke for item in self._items.values()]

    @property
    def stroke_count(self) -> int:
        return len(self._items)

    def _load_pixmap(self, src: str) -> QPixmap:
        candidate = resolve_portable_path(src, base_dir=self._base_dir)
        if candidate is not None and candidate.is_file():
            return QPixmap(str(candidate))
        return QPixmap()

    def add_image(
        self,
        image: DrawingImage,
        pixmap: QPixmap | None = None,
        select: bool = False,
        page_id: str | None = None,
    ) -> CanvasImageItem:
        """Insere uma imagem já pronta na página especificada (carregamento, desfazer/refazer). Não emite sinais."""
        pi = self._page_item_for(page_id)
        pm = pixmap if pixmap is not None else self._load_pixmap(image.src)
        item = CanvasImageItem(image, pm, parent=pi, page_id=pi.page_id)
        item.set_theme_colors(self._accent, self._grid, self._input_bg, self._muted)
        self._image_items[image.id] = item
        self._image_page[image.id] = pi.page_id
        self._maybe_grow_single_blank_page(pi, item.rect().bottom())
        if select:
            self.select_image(image.id)
        return item

    def insert_image(
        self,
        image: DrawingImage,
        pixmap: QPixmap | None = None,
        page_id: str | None = None,
    ) -> CanvasImageItem:
        """Insere e seleciona uma nova imagem no canvas, emitindo `imageAdded`."""
        item = self.add_image(image, pixmap=pixmap, select=True, page_id=page_id)
        self.imageAdded.emit(image)
        return item

    def remove_image(self, image_id: str) -> DrawingImage | None:
        item = self._image_items.pop(image_id, None)
        prev_page = self._image_page.pop(image_id, None)
        if item is None:
            return None
        self._last_removed_image_page = prev_page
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
        pid = self._image_page.get(image_id)
        pi = self._pages_by_id.get(pid) if pid else None
        if pi is not None:
            self._maybe_grow_single_blank_page(pi, item.rect().bottom())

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
        if self.is_infinite:
            return center
        return QPointF(min(max(center.x(), 0.0), PAGE_WIDTH), max(center.y(), 0.0))

    def scene_pos_to_page_local(self, scene_pos: QPointF) -> tuple[str, QPointF, float, float]:
        """Converte uma coordenada de cena para `(page_id, pos_local, page_w, page_h)`."""
        pi = self.page_for_scene_pos(scene_pos)
        local = pi.mapFromScene(scene_pos)
        if not self.is_infinite:
            local = self._clamp_to_page(local, pi.page.width, pi.page.height)
        return pi.page_id, local, pi.page.width, pi.page.height

    def clear_strokes(self, reset_pages: bool = True) -> None:
        had_selection = bool(self._selected_stroke_ids)
        self._hold_timer.stop()
        self._stop_snap_pulse()
        self.clear_laser()
        self._lasso_path_item = None
        self._lasso_page = None
        self._selected_stroke_ids = []
        self._selection_page_id = None
        self._selection_box = None
        self._lasso_drag_mode = None
        self._lasso_drag_orig_box = None
        self._lasso_drag_orig_points.clear()
        self._lasso_drag_delta = QPointF()
        self._lasso_drag_scale = None
        self._space_guide = None
        self._space_page = None
        self._space_start_y = 0.0
        self._space_delta_y = 0.0
        self._space_affected_ids = []
        self._space_min_top = 0.0
        self._space_max_bottom = 0.0
        self._current = None
        self._active_page = None
        self._one_euro = None
        self._width_modulator = None
        self._raw_points = []
        self._hold_anchor_vp = None
        self._last_local_pos = None
        self._snapped_shape = None
        self._snap_grab_pos = None
        self._selected_image_id = None
        self._img_drag_mode = None
        self._img_drag_orig_rect = None
        self._scene.clear()
        self._pages.clear()
        self._pages_by_id.clear()
        self._items.clear()
        self._stroke_page.clear()
        self._page_strokes.clear()
        self._stroke_seq = 0
        self._image_items.clear()
        self._image_page.clear()
        self._last_erased_pages.clear()
        self._last_removed_image_page = None
        self._content_bottom = 0.0
        self._pdf_cache.close_all()
        if reset_pages:
            self._mode = MODE_PAGED
            self._ensure_default_page()
        else:
            self._update_scene_rect()
        if had_selection:
            self.strokeSelectionChanged.emit(False)

    def load_document(self, doc: Drawing) -> None:
        """Carrega um caderno `Drawing` multipágina (páginas em branco e/ou PDF)."""
        self.clear_strokes(reset_pages=False)
        self._background = doc.background if doc.background in BACKGROUNDS else DEFAULT_BACKGROUND
        self._background_color = normalize_background_color(doc.background_color)
        pages = doc.pages if doc.pages else [
            DrawingPage(
                page_id="page-1",
                type=PAGE_TYPE_BLANK,
                width=PAGE_WIDTH,
                height=DEFAULT_BLANK_PAGE_HEIGHT,
                background_color=self._background_color,
                strokes=list(doc.strokes),
                images=list(doc.images),
            )
        ]
        self._mode = (
            MODE_INFINITE
            if (doc.mode == MODE_INFINITE and len(pages) == 1 and pages[0].type != PAGE_TYPE_PDF)
            else MODE_PAGED
        )
        # Se o documento não tiver background_color no topo mas a 1ª página blank tiver, adota como padrão do caderno
        if self._background_color is None:
            for page in pages:
                if page.type != PAGE_TYPE_PDF and page.background_color:
                    self._background_color = normalize_background_color(page.background_color)
                    break
        for page in pages:
            meta = DrawingPage(
                page_id=page.page_id,
                type=page.type,
                pdf_path=page.pdf_path,
                pdf_page_index=page.pdf_page_index,
                width=page.width,
                height=page.height,
                background=page.background,
                background_color=None if page.type == PAGE_TYPE_PDF else normalize_background_color(page.background_color),
            )
            pi = self._make_page_item(meta)
            self._scene.addItem(pi)
            self._pages.append(pi)
            self._pages_by_id[meta.page_id] = pi
            self._page_strokes.setdefault(meta.page_id, set())
            for img in page.images:
                self.add_image(img, page_id=meta.page_id)
            for st in page.strokes:
                self.add_stroke(st, page_id=meta.page_id)
        self._relayout_pages()
        self.resetCachedContent()
        self.viewport().update()

    def load(
        self,
        strokes: list[Stroke],
        background: str,
        images: list[DrawingImage] | None = None,
    ) -> None:
        bg = background if background in BACKGROUNDS else DEFAULT_BACKGROUND
        doc = Drawing(
            strokes=list(strokes),
            background=bg,
            images=list(images or []),
            pages=[
                DrawingPage(
                    page_id="page-1",
                    type=PAGE_TYPE_BLANK,
                    width=PAGE_WIDTH,
                    height=DEFAULT_BLANK_PAGE_HEIGHT,
                    strokes=list(strokes),
                    images=list(images or []),
                )
            ],
        )
        self.load_document(doc)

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
        source_points = self._raw_points if len(self._raw_points) >= 2 else item.stroke.points
        shape = recognize_shape(source_points)
        if shape is None:
            return
        self._snapped_shape = shape
        if self._last_local_pos is not None:
            self._snap_grab_pos = (self._last_local_pos.x(), self._last_local_pos.y())
        else:
            last_pt = item.stroke.points[-1]
            self._snap_grab_pos = (last_pt[0], last_pt[1])
        item.rebuild_from_points(shape.to_points())
        if self._active_page is not None:
            self._maybe_grow_single_blank_page(self._active_page, item.boundingRect().bottom())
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
        area = item.mapToScene(stroker.createStroke(item._poly))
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
        self._active_page = None
        self._one_euro = None
        self._width_modulator = None
        self._raw_points = []
        self._hold_anchor_vp = None

        removed: list[Stroke] = []
        erased_pages: dict[str, str] = {}
        for hit in hits:
            pid = self._stroke_page.get(hit.stroke.id) or hit.page_id or self.page_id_at(0)
            stroke = self.remove_stroke(hit.stroke.id)
            if stroke is not None:
                removed.append(stroke)
                erased_pages[stroke.id] = pid
        if not removed:
            return False

        self._last_erased_pages = erased_pages
        self.strokesErased.emit(removed)
        return True

    def _scene_to_active_local(self, scene_pos: QPointF, page_item: PageItem) -> QPointF:
        local = page_item.mapFromScene(scene_pos)
        if self.is_infinite:
            return local
        max_h = None if (len(self._pages) == 1 and not page_item.is_pdf) else page_item.page.height
        return self._clamp_to_page(local, page_item.page.width, max_h)

    def begin_stroke(
        self,
        scene_pos: QPointF,
        pressure: float,
        viewport_pos: QPointF | None = None,
        timestamp: float | None = None,
    ) -> None:
        self._hold_timer.stop()
        self._snapped_shape = None
        self._snap_grab_pos = None
        now = time.monotonic() if timestamp is None else float(timestamp)
        self._stroke_started_ts = now
        pi = self.page_for_scene_pos(scene_pos)
        self._active_page = pi
        local_pos = self._scene_to_active_local(scene_pos, pi)
        stroke = Stroke(new_stroke_id(), self._color, self._width, self._highlighter, [])
        item = StrokeItem(stroke, pi.is_dark_surface(), parent=pi, page_id=pi.page_id)
        raw_x, raw_y = local_pos.x(), local_pos.y()
        self._width_modulator = StrokeWidthModulator(
            sensitivity=self._pen_settings.sensibilidade_pressao,
            curva_gamma=self._pen_settings.curva_gamma,
            highlighter=self._highlighter,
        )
        eff_p = self._width_modulator.update(raw_x, raw_y, pressure, now)
        self._raw_points = [(raw_x, raw_y, eff_p)]
        self._one_euro = OneEuroStrokeFilter.from_smoothing(self._pen_settings.suavizacao)
        fx, fy, fp = self._one_euro.filter(raw_x, raw_y, eff_p, now)
        self._last_local_pos = QPointF(raw_x, raw_y)
        self._hold_anchor_vp = QPointF(viewport_pos) if viewport_pos is not None else QPointF(raw_x, raw_y)
        item.add_point(fx, fy, fp)
        self._current = item
        if self._pen_settings.ajuste_formas:
            self._hold_timer.start()

    def extend_stroke(
        self,
        scene_pos: QPointF,
        pressure: float,
        viewport_pos: QPointF | None = None,
        timestamp: float | None = None,
    ) -> None:
        item = self._current
        pi = self._active_page
        if item is None or pi is None:
            return
        local_pos = self._scene_to_active_local(scene_pos, pi)

        # Modo Shape Snap ativo: arraste redimensiona/rotaciona ou move a extremidade da reta
        if self._snapped_shape is not None:
            updated = self._snapped_shape.with_drag((local_pos.x(), local_pos.y()), self._snap_grab_pos)
            item.rebuild_from_points(updated.to_points())
            self._last_local_pos = QPointF(local_pos)
            self._maybe_grow_single_blank_page(pi, item.boundingRect().bottom())
            return

        now = time.monotonic() if timestamp is None else float(timestamp)
        raw_x, raw_y = local_pos.x(), local_pos.y()
        if self._width_modulator is not None:
            eff_p = self._width_modulator.update(raw_x, raw_y, pressure, now)
        else:
            eff_p = self._effective_pressure(pressure)
        self._last_local_pos = QPointF(raw_x, raw_y)

        # Guarda os pontos brutos (antes da suavização) para reconhecimento geométrico fiel
        if not self._raw_points or (raw_x - self._raw_points[-1][0]) ** 2 + (raw_y - self._raw_points[-1][1]) ** 2 >= 0.0625:
            self._raw_points.append((raw_x, raw_y, eff_p))

        # Reinicia o QTimer de 450ms se a ponta se mover além do limiar de tremor (~3px)
        if self._pen_settings.ajuste_formas:
            ref_pos = viewport_pos if viewport_pos is not None else scene_pos
            if self._hold_anchor_vp is None or (
                math.hypot(ref_pos.x() - self._hold_anchor_vp.x(), ref_pos.y() - self._hold_anchor_vp.y())
                > DRAW_HOLD_TOLERANCE_PX
            ):
                self._hold_anchor_vp = QPointF(ref_pos)
                self._hold_timer.start()

        if self._one_euro is not None:
            x, y, fp = self._one_euro.filter(raw_x, raw_y, eff_p, now)
        else:
            x, y, fp = raw_x, raw_y, eff_p

        lx, ly, _ = item.stroke.points[-1]
        min_dist = min(MIN_POINT_DISTANCE, MIN_POINT_DISTANCE / max(self.scale_factor, 1.0))
        if (x - lx) ** 2 + (y - ly) ** 2 < min_dist * min_dist:
            return
        item.add_point(x, y, fp)
        self._maybe_grow_single_blank_page(pi, y)

    def end_stroke(self) -> Stroke | None:
        self._hold_timer.stop()
        was_snapped = self._snapped_shape is not None
        self._snapped_shape = None
        self._snap_grab_pos = None
        self._hold_anchor_vp = None
        self._last_local_pos = None
        if was_snapped:
            self._apply_cursor()

        item, self._current = self._current, None
        pi, self._active_page = self._active_page, None
        self._one_euro = None
        self._width_modulator = None
        self._raw_points = []
        if item is None:
            return None
        if not was_snapped:
            item.commit_live_tail()
            if self._try_scribble_erase(item):
                self.strokeEnded.emit()
                return None
        if self._pulse_item is not item:
            item.finalize()
        else:
            item.freeze_for_snapshot()
        self._stroke_seq += 1
        item._order = self._stroke_seq
        self._items[item.stroke.id] = item
        pid = pi.page_id if pi is not None else (item.page_id or self.page_id_at(0))
        self._stroke_page[item.stroke.id] = pid
        self._page_strokes.setdefault(pid, set()).add(item.stroke.id)
        if pi is not None:
            self._maybe_grow_single_blank_page(pi, item.boundingRect().bottom())
        self.strokeAdded.emit(item.stroke)
        self.strokeEnded.emit()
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
                pid = self._stroke_page.get(item.stroke.id) or item.page_id or self.page_id_at(0)
                stroke = self.remove_stroke(item.stroke.id)
                if stroke is not None:
                    removed.append(stroke)
                    self._erased_pages_accum[stroke.id] = pid
        self._erased.extend(removed)
        return removed

    # ------------------------------------------------------------------ #
    # Ponteira Laser (rastro luminoso efêmero, fora do histórico/disco)  #
    # ------------------------------------------------------------------ #

    @property
    def laser_segment_count(self) -> int:
        return len(self._laser_segments)

    @property
    def has_laser_dot(self) -> bool:
        return self._laser_dot is not None

    def _laser_color(self, scene_pos: QPointF | None = None) -> QColor:
        dark_surface = self._dark
        if scene_pos is not None and self._pages:
            pi = self.page_for_scene_pos(scene_pos)
            dark_surface = pi.is_dark_surface()
        return _laser_color_for(self._color, dark_surface)

    def clear_laser(self) -> None:
        """Remove imediatamente todos os itens efêmeros do laser e para o timer."""
        self._laser_timer.stop()
        self._laser_active = False
        self._laser_last_pos = None
        self._laser_prev_mid = None
        self._laser_dot_release_ts = None
        for seg in self._laser_segments:
            if seg.scene() is self._scene:
                self._scene.removeItem(seg)
        self._laser_segments.clear()
        if self._laser_dot is not None:
            if self._laser_dot.scene() is self._scene:
                self._scene.removeItem(self._laser_dot)
            self._laser_dot = None

    def begin_laser(self, scene_pos: QPointF) -> None:
        """Inicia a ponteira laser exibindo o ponto brilhante na posição atual."""
        if self._laser_dot is not None:
            if self._laser_dot.scene() is self._scene:
                self._scene.removeItem(self._laser_dot)
            self._laser_dot = None
        self._laser_active = True
        self._laser_dot_release_ts = None
        self._laser_last_pos = QPointF(scene_pos)
        self._laser_prev_mid = QPointF(scene_pos)
        color = self._laser_color(scene_pos)
        core_radius = 4.6 / max(self.scale_factor, 0.4)
        dot = LaserDotItem(color, core_radius)
        dot.setPos(scene_pos)
        self._scene.addItem(dot)
        self._laser_dot = dot
        if not self._laser_timer.isActive():
            self._laser_timer.start()

    def extend_laser(self, scene_pos: QPointF) -> None:
        """Move o ponto brilhante e adiciona um segmento suave ao rastro luminoso."""
        if not self._laser_active or self._laser_last_pos is None or self._laser_prev_mid is None:
            return
        color = self._laser_color(scene_pos)
        if self._laser_dot is not None:
            self._laser_dot.set_color(color)
            self._laser_dot.setPos(scene_pos)

        last = self._laser_last_pos
        min_dist = LASER_MIN_DIST_PX / max(self.scale_factor, 0.4)
        if math.hypot(scene_pos.x() - last.x(), scene_pos.y() - last.y()) < min_dist:
            return

        mid = QPointF(0.5 * (last.x() + scene_pos.x()), 0.5 * (last.y() + scene_pos.y()))
        path = QPainterPath(self._laser_prev_mid)
        if self._laser_prev_mid == last:
            path.lineTo(mid)
        else:
            path.quadTo(last, mid)

        base_width = 4.2 / max(self.scale_factor, 0.4)
        seg = LaserSegmentItem(path, color, base_width, created_ts=time.monotonic())
        self._scene.addItem(seg)
        self._laser_segments.append(seg)
        self._laser_prev_mid = mid
        self._laser_last_pos = QPointF(scene_pos)
        if not self._laser_timer.isActive():
            self._laser_timer.start()

    def end_laser(self) -> None:
        """Encerra o movimento do laser e inicia o fade-out do ponto principal."""
        if not self._laser_active:
            return
        if self._laser_prev_mid is not None and self._laser_last_pos is not None:
            prev_mid = self._laser_prev_mid
            last = self._laser_last_pos
            if math.hypot(last.x() - prev_mid.x(), last.y() - prev_mid.y()) > 0.25:
                path = QPainterPath(prev_mid)
                path.lineTo(last)
                base_width = 4.2 / max(self.scale_factor, 0.4)
                seg = LaserSegmentItem(path, self._laser_color(last), base_width, created_ts=time.monotonic())
                self._scene.addItem(seg)
                self._laser_segments.append(seg)
        self._laser_active = False
        self._laser_last_pos = None
        self._laser_prev_mid = None
        self._laser_dot_release_ts = time.monotonic()
        if not self._laser_timer.isActive():
            self._laser_timer.start()

    def _tick_laser(self) -> None:
        """Atualiza gradualmente a opacidade (~60 FPS) e remove itens invisíveis da QGraphicsScene."""
        now = time.monotonic()
        alive: list[LaserSegmentItem] = []
        for seg in self._laser_segments:
            remaining = 1.0 - (now - seg.created_ts) / seg.duration_s
            if remaining <= 0.005:
                if seg.scene() is self._scene:
                    self._scene.removeItem(seg)
            else:
                seg.setOpacity(remaining ** 1.35)
                alive.append(seg)
        self._laser_segments = alive

        if self._laser_dot is not None and not self._laser_active and self._laser_dot_release_ts is not None:
            rem_dot = 1.0 - (now - self._laser_dot_release_ts) / LASER_DOT_FADE_DURATION_S
            if rem_dot <= 0.005:
                if self._laser_dot.scene() is self._scene:
                    self._scene.removeItem(self._laser_dot)
                self._laser_dot = None
                self._laser_dot_release_ts = None
            else:
                self._laser_dot.setOpacity(rem_dot ** 1.2)

        if not self._laser_active and not self._laser_segments and self._laser_dot is None:
            self._laser_timer.stop()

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
        if self.is_infinite:
            vp = self.viewport()
            vis = self.mapToScene(vp.rect()).boundingRect()
            sr = self._scene.sceneRect()
            margin = 2000.0
            if (
                vis.left() < sr.left() + margin
                or vis.right() > sr.right() - margin
                or vis.top() < sr.top() + margin
                or vis.bottom() > sr.bottom() - margin
            ):
                expanded = sr.united(vis.adjusted(-6000.0, -6000.0, 6000.0, 6000.0))
                self._scene.setSceneRect(expanded)

    def _end_pan(self) -> None:
        self._panning = False
        self._pan_by_middle = False
        self._pan_by_right = False
        self._temp_pan = False
        self._apply_cursor()

    def _image_at(self, scene_pos: QPointF) -> CanvasImageItem | None:
        for item in reversed(list(self._image_items.values())):
            local_pos = item.mapFromScene(scene_pos)
            if item.rect().contains(local_pos):
                return item
        return None

    def _begin_image_drag(self, item: CanvasImageItem, mode: str, scene_pos: QPointF) -> None:
        self._img_drag_mode = mode
        parent = item.parentItem()
        self._img_drag_start_local = parent.mapFromScene(scene_pos) if parent is not None else QPointF(scene_pos)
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
        parent = item.parentItem()
        local_pos = parent.mapFromScene(scene_pos) if parent is not None else QPointF(scene_pos)
        pi = self._pages_by_id.get(item.page_id)
        page_w = pi.page.width if pi is not None else PAGE_WIDTH
        clamp_h = None if (pi is not None and len(self._pages) == 1 and not pi.is_pdf) else (pi.page.height if pi is not None else None)

        ox, oy, ow, oh = self._img_drag_orig_rect
        mode = self._img_drag_mode
        if mode == "move":
            dx = local_pos.x() - self._img_drag_start_local.x()
            dy = local_pos.y() - self._img_drag_start_local.y()
            if self.is_infinite:
                nx, ny = ox + dx, oy + dy
            else:
                nx = min(max(ox + dx, 0.0), max(0.0, page_w - ow))
                ny = max(0.0, oy + dy)
                if clamp_h is not None:
                    ny = min(ny, max(0.0, clamp_h - oh))
            item.set_rect(QRectF(nx, ny, ow, oh))
        else:
            anchors = {
                "br": (ox, oy, 1.0, 1.0),
                "bl": (ox + ow, oy, -1.0, 1.0),
                "tr": (ox, oy + oh, 1.0, -1.0),
                "tl": (ox + ow, oy + oh, -1.0, -1.0),
            }
            ax, ay, sx, sy = anchors[mode]
            raw_w = sx * (local_pos.x() - ax)
            raw_h = sy * (local_pos.y() - ay)
            min_scale = max(MIN_IMAGE_SIZE / max(ow, 1.0), MIN_IMAGE_SIZE / max(oh, 1.0))
            if self.is_infinite:
                scale = max(max(raw_w / max(ow, 1.0), raw_h / max(oh, 1.0)), min_scale)
            else:
                max_scale = page_w / max(ow, 1.0)
                if clamp_h is not None:
                    max_scale = min(max_scale, clamp_h / max(oh, 1.0))
                scale = min(max(max(raw_w / max(ow, 1.0), raw_h / max(oh, 1.0)), min_scale), max_scale)
            nw, nh = ow * scale, oh * scale
            nx = ax if sx > 0 else ax - nw
            ny = ay if sy > 0 else ay - nh
            if not self.is_infinite:
                nx = min(max(nx, 0.0), max(0.0, page_w - nw))
                ny = max(0.0, ny)
                if clamp_h is not None:
                    ny = min(ny, max(0.0, clamp_h - nh))
            item.set_rect(QRectF(nx, ny, nw, nh))

        if pi is not None:
            self._maybe_grow_single_blank_page(pi, item.rect().bottom())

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

    # ------------------------------------------------------------------ #
    # Seleção livre por Laço (Lasso Select): seleção, mover, escalar     #
    # ------------------------------------------------------------------ #

    @property
    def selected_stroke_ids(self) -> list[str]:
        return list(self._selected_stroke_ids)

    def selected_strokes(self) -> list[Stroke]:
        return [self._items[sid].stroke for sid in self._selected_stroke_ids if sid in self._items]

    def page_dimensions(self, page_id: str | None) -> tuple[float, float, bool]:
        """Retorna `(largura, altura, pode_crescer_verticalmente)` da página."""
        pi = self._page_item_for(page_id)
        can_grow = len(self._pages) == 1 and not pi.is_pdf
        return pi.page.width, pi.page.height, can_grow

    @property
    def selection_page_id(self) -> str | None:
        return self._selection_page_id

    @property
    def has_stroke_selection(self) -> bool:
        return bool(self._selected_stroke_ids)

    @property
    def is_lasso_dragging(self) -> bool:
        return self._lasso_drag_mode is not None or self._lasso_path_item is not None

    def selection_viewport_rect(self) -> QRectF | None:
        """Retorna o retângulo da caixa de seleção atual em coordenadas da viewport."""
        if self._selection_box is None or not self._selected_stroke_ids:
            return None
        scene_rect = self._selection_box.mapRectToScene(self._selection_box.rect())
        top_left = self.viewportTransform().map(scene_rect.topLeft())
        bottom_right = self.viewportTransform().map(scene_rect.bottomRight())
        return QRectF(top_left, bottom_right).normalized()

    def _cancel_lasso_path(self) -> None:
        if self._lasso_path_item is not None:
            if self._lasso_path_item.scene() is self._scene:
                self._scene.removeItem(self._lasso_path_item)
            self._lasso_path_item = None
        self._lasso_page = None

    def _compute_selection_rect(self, stroke_ids: list[str]) -> QRectF:
        rect = QRectF()
        for sid in stroke_ids:
            item = self._items.get(sid)
            if item is None or not item.stroke.points:
                continue
            br = item.boundingRect()
            rect = br if rect.isNull() else rect.united(br)
        if rect.isNull():
            return QRectF()
        rect = rect.adjusted(
            -SELECTION_BOX_PAD,
            -SELECTION_BOX_PAD,
            SELECTION_BOX_PAD,
            SELECTION_BOX_PAD,
        )
        if rect.width() < MIN_SELECTION_SIZE:
            cx = rect.center().x()
            rect.setLeft(cx - MIN_SELECTION_SIZE / 2.0)
            rect.setRight(cx + MIN_SELECTION_SIZE / 2.0)
        if rect.height() < MIN_SELECTION_SIZE:
            cy = rect.center().y()
            rect.setTop(cy - MIN_SELECTION_SIZE / 2.0)
            rect.setBottom(cy + MIN_SELECTION_SIZE / 2.0)
        return rect

    def _refresh_selection_box(self) -> None:
        valid_ids = [sid for sid in self._selected_stroke_ids if sid in self._items]
        self._selected_stroke_ids = valid_ids
        if not valid_ids:
            self.clear_stroke_selection()
            return
        pid = self._selection_page_id or self._stroke_page.get(valid_ids[0])
        pi = self._pages_by_id.get(pid) if pid else None
        if pi is None:
            self.clear_stroke_selection()
            return
        self._selection_page_id = pi.page_id
        rect = self._compute_selection_rect(valid_ids)
        if rect.isNull():
            self.clear_stroke_selection()
            return
        if self._selection_box is not None and self._selection_box.parentItem() is not pi:
            if self._selection_box.scene() is self._scene:
                self._scene.removeItem(self._selection_box)
            self._selection_box = None
        if self._selection_box is None:
            self._selection_box = StrokeSelectionBoxItem(rect, self._accent, self._input_bg, parent=pi)
        else:
            self._selection_box.set_rect(rect)
        self.strokeSelectionChanged.emit(True)

    def select_strokes(self, stroke_ids: list[str], page_id: str | None = None) -> None:
        """Seleciona explicitamente um conjunto de traços na página informada e exibe a caixa delimitadora."""
        valid = [sid for sid in stroke_ids if sid in self._items]
        if not valid:
            self.clear_stroke_selection()
            return
        self.select_image(None)
        pid = page_id or self._stroke_page.get(valid[0])
        if pid is None:
            self.clear_stroke_selection()
            return
        self._selected_stroke_ids = [sid for sid in valid if self._stroke_page.get(sid) == pid]
        self._selection_page_id = pid
        self._refresh_selection_box()

    def clear_stroke_selection(self) -> None:
        had = bool(self._selected_stroke_ids) or self._selection_box is not None
        self._selected_stroke_ids = []
        self._selection_page_id = None
        self._lasso_drag_mode = None
        self._lasso_drag_orig_box = None
        self._lasso_drag_orig_points.clear()
        self._lasso_drag_delta = QPointF()
        self._lasso_drag_scale = None
        if self._selection_box is not None:
            if self._selection_box.scene() is self._scene:
                self._scene.removeItem(self._selection_box)
            self._selection_box = None
        if had:
            self.strokeSelectionChanged.emit(False)

    def set_strokes_points(self, points_by_id: dict[str, list[tuple[float, float, float]]]) -> None:
        """Atualiza coordenadas de múltiplos traços de uma só vez (usado por Undo/Redo)."""
        touched_pages: set[str] = set()
        for sid, pts in points_by_id.items():
            item = self._items.get(sid)
            if item is None:
                continue
            item.setPos(0.0, 0.0)
            item.setTransform(QTransform())
            item.rebuild_from_points(pts)
            item.finalize()
            pid = self._stroke_page.get(sid)
            if pid:
                touched_pages.add(pid)
        for pid in touched_pages:
            pi = self._pages_by_id.get(pid)
            if pi is not None:
                bottom = max(
                    (
                        it.boundingRect().bottom()
                        for s_id in self._page_strokes.get(pid, ())
                        if (it := self._items.get(s_id)) is not None and it.stroke.points
                    ),
                    default=0.0,
                )
                self._maybe_grow_single_blank_page(pi, bottom)
        if self._selected_stroke_ids:
            self._refresh_selection_box()

    def set_strokes_color(self, colors_by_id: dict[str, str]) -> None:
        """Atualiza a cor de múltiplos traços de uma só vez (usado pela barra de seleção e Undo/Redo)."""
        for sid, color in colors_by_id.items():
            item = self._items.get(sid)
            if item is not None:
                item.set_color(color)

    def begin_lasso(self, scene_pos: QPointF) -> None:
        self._cancel_lasso_path()
        self.clear_stroke_selection()
        pi = self.page_for_scene_pos(scene_pos)
        self._lasso_page = pi
        local_pos = self._scene_to_active_local(scene_pos, pi)
        lasso = LassoPathItem(self._accent, parent=pi)
        lasso.add_point(local_pos)
        self._lasso_path_item = lasso

    def extend_lasso(self, scene_pos: QPointF) -> None:
        if self._lasso_path_item is None or self._lasso_page is None:
            return
        local_pos = self._scene_to_active_local(scene_pos, self._lasso_page)
        pts = self._lasso_path_item.points
        if pts:
            last = pts[-1]
            min_dist = 2.0 / max(self.scale_factor, 0.5)
            if math.hypot(local_pos.x() - last.x(), local_pos.y() - last.y()) < min_dist:
                return
        self._lasso_path_item.add_point(local_pos)

    def end_lasso(self) -> list[str]:
        lasso = self._lasso_path_item
        pi = self._lasso_page
        self._cancel_lasso_path()
        if lasso is None or pi is None or len(lasso.points) < 3:
            self.clear_stroke_selection()
            return []

        poly_path = lasso.closed_path()
        poly_bounds = poly_path.boundingRect()
        if poly_bounds.width() < 4.0 and poly_bounds.height() < 4.0:
            self.clear_stroke_selection()
            return []

        selected: list[str] = []
        pid = pi.page_id
        for sid in self._page_strokes.get(pid, ()):
            item = self._items.get(sid)
            if item is None:
                continue
            pts = item.stroke.points
            if not pts:
                continue
            if not item.boundingRect().intersects(poly_bounds):
                continue
            n = len(pts)
            cx = sum(p[0] for p in pts) / n
            cy = sum(p[1] for p in pts) / n
            if poly_path.contains(QPointF(cx, cy)):
                selected.append(sid)
                continue
            inside = sum(1 for x, y, _p in pts if poly_path.contains(QPointF(x, y)))
            if inside * 2 >= n:
                selected.append(sid)

        if selected:
            self.select_strokes(selected, page_id=pid)
        else:
            self.clear_stroke_selection()
        return list(self._selected_stroke_ids)

    def _begin_lasso_drag(self, mode: str, scene_pos: QPointF) -> None:
        if self._selection_box is None or self._selection_page_id is None:
            return
        pi = self._pages_by_id.get(self._selection_page_id)
        if pi is None:
            return
        self._lasso_drag_mode = mode
        self._lasso_drag_start_local = pi.mapFromScene(scene_pos)
        self._lasso_drag_orig_box = self._selection_box.rect()
        self._lasso_drag_orig_points = {
            sid: list(self._items[sid].stroke.points)
            for sid in self._selected_stroke_ids
            if sid in self._items
        }
        self._lasso_drag_delta = QPointF(0.0, 0.0)
        self._lasso_drag_scale = None
        if mode == "move":
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
        else:
            for sid in self._selected_stroke_ids:
                it = self._items.get(sid)
                if it is not None:
                    it.setCacheMode(QGraphicsItem.CacheMode.NoCache)
            if mode in ("tl", "br"):
                self.viewport().setCursor(Qt.CursorShape.SizeFDiagCursor)
            else:
                self.viewport().setCursor(Qt.CursorShape.SizeBDiagCursor)
        self.strokeSelectionChanged.emit(True)

    def _do_lasso_drag(self, scene_pos: QPointF) -> None:
        if (
            self._lasso_drag_mode is None
            or self._lasso_drag_orig_box is None
            or self._selection_box is None
            or self._selection_page_id is None
        ):
            return
        pi = self._pages_by_id.get(self._selection_page_id)
        if pi is None:
            return
        local_pos = pi.mapFromScene(scene_pos)
        page_w = pi.page.width
        clamp_h = None if (len(self._pages) == 1 and not pi.is_pdf) else pi.page.height
        orig = self._lasso_drag_orig_box
        mode = self._lasso_drag_mode

        if mode == "move":
            dx = local_pos.x() - self._lasso_drag_start_local.x()
            dy = local_pos.y() - self._lasso_drag_start_local.y()
            if not self.is_infinite:
                if orig.width() <= page_w:
                    dx = min(max(dx, -orig.left()), page_w - orig.right())
                else:
                    dx = max(dx, -orig.left())
                dy = max(dy, -orig.top())
                if clamp_h is not None and orig.height() <= clamp_h:
                    dy = min(dy, clamp_h - orig.bottom())
            self._lasso_drag_delta = QPointF(dx, dy)
            for sid in self._selected_stroke_ids:
                it = self._items.get(sid)
                if it is not None:
                    it.setPos(dx, dy)
            new_box = orig.translated(dx, dy)
            self._selection_box.set_rect(new_box)
            self._maybe_grow_single_blank_page(pi, new_box.bottom())
        else:
            ox, oy, ow, oh = orig.x(), orig.y(), orig.width(), orig.height()
            anchors = {
                "br": (ox, oy, 1.0, 1.0),
                "bl": (ox + ow, oy, -1.0, 1.0),
                "tr": (ox, oy + oh, 1.0, -1.0),
                "tl": (ox + ow, oy + oh, -1.0, -1.0),
            }
            ax, ay, sx, sy = anchors[mode]
            raw_w = sx * (local_pos.x() - ax)
            raw_h = sy * (local_pos.y() - ay)
            min_scale = max(MIN_SELECTION_SIZE / max(ow, 1.0), MIN_SELECTION_SIZE / max(oh, 1.0), 0.15)
            max_w_avail = (page_w - ax) if sx > 0 else ax
            max_scale_x = (max_w_avail / max(ow, 1.0)) if max_w_avail > 1.0 else 1.0
            if clamp_h is not None:
                max_h_avail = (clamp_h - ay) if sy > 0 else ay
                max_scale_y = (max_h_avail / max(oh, 1.0)) if max_h_avail > 1.0 else 1.0
            elif sy < 0:
                max_scale_y = (ay / max(oh, 1.0)) if ay > 1.0 else 1.0
            else:
                max_scale_y = 8.0
            max_scale = max(min_scale, min(max_scale_x, max_scale_y, 8.0))
            scale = min(max(max(raw_w / max(ow, 1.0), raw_h / max(oh, 1.0)), min_scale), max_scale)
            self._lasso_drag_scale = (ax, ay, scale)

            t = QTransform()
            t.translate(ax, ay)
            t.scale(scale, scale)
            t.translate(-ax, -ay)
            for sid in self._selected_stroke_ids:
                it = self._items.get(sid)
                if it is not None:
                    it.setTransform(t)

            nw, nh = ow * scale, oh * scale
            nx = ax if sx > 0 else ax - nw
            ny = ay if sy > 0 else ay - nh
            new_box = QRectF(nx, ny, nw, nh)
            self._selection_box.set_rect(new_box)
            self._maybe_grow_single_blank_page(pi, new_box.bottom())

    def _end_lasso_drag(self) -> None:
        mode = self._lasso_drag_mode
        orig_points = dict(self._lasso_drag_orig_points)
        delta = QPointF(self._lasso_drag_delta)
        scale_info = self._lasso_drag_scale
        self._lasso_drag_mode = None
        self._lasso_drag_orig_box = None
        self._lasso_drag_orig_points.clear()
        self._lasso_drag_delta = QPointF()
        self._lasso_drag_scale = None
        self._apply_cursor()

        if mode is None or not orig_points:
            return

        changes: list[tuple[str, list[tuple[float, float, float]], list[tuple[float, float, float]]]] = []
        if mode == "move":
            dx, dy = delta.x(), delta.y()
            moved = abs(dx) > 0.25 or abs(dy) > 0.25
            for sid, old_pts in orig_points.items():
                it = self._items.get(sid)
                if it is None:
                    continue
                it.setPos(0.0, 0.0)
                if moved:
                    new_pts = [(x + dx, y + dy, p) for x, y, p in old_pts]
                    it.rebuild_from_points(new_pts)
                    it.finalize()
                    changes.append((sid, old_pts, new_pts))
            self._refresh_selection_box()
            if changes:
                self.strokesTransformed.emit(changes, "Mover seleção")
        else:
            scaled = scale_info is not None and abs(scale_info[2] - 1.0) > 1e-4
            ax, ay, s = scale_info if scale_info is not None else (0.0, 0.0, 1.0)
            for sid, old_pts in orig_points.items():
                it = self._items.get(sid)
                if it is None:
                    continue
                it.setTransform(QTransform())
                if scaled:
                    new_pts = [(ax + (x - ax) * s, ay + (y - ay) * s, p) for x, y, p in old_pts]
                    it.rebuild_from_points(new_pts)
                    it.finalize()
                    changes.append((sid, old_pts, new_pts))
                else:
                    it.finalize()
            self._refresh_selection_box()
            if changes:
                self.strokesTransformed.emit(changes, "Redimensionar seleção")

    # ------------------------------------------------------------------ #
    # Abrir / Fechar Espaço Vertical (Insert Space)                      #
    # ------------------------------------------------------------------ #

    def _cancel_insert_space(self) -> None:
        for sid in self._space_affected_ids:
            it = self._items.get(sid)
            if it is not None:
                it.setPos(0.0, 0.0)
        if self._space_guide is not None:
            if self._space_guide.scene() is self._scene:
                self._scene.removeItem(self._space_guide)
            self._space_guide = None
        self._space_page = None
        self._space_start_y = 0.0
        self._space_delta_y = 0.0
        self._space_affected_ids = []
        self._space_min_top = 0.0
        self._space_max_bottom = 0.0

    def begin_insert_space(self, scene_pos: QPointF) -> None:
        self._cancel_insert_space()
        pi = self.page_for_scene_pos(scene_pos)
        local_pos = self._scene_to_active_local(scene_pos, pi)
        cut_y = local_pos.y()
        pid = pi.page_id

        affected: list[str] = []
        min_top = float("inf")
        max_bottom = 0.0
        for sid in self._page_strokes.get(pid, ()):
            item = self._items.get(sid)
            if item is None:
                continue
            pts = item.stroke.points
            if not pts:
                continue
            cy = sum(p[1] for p in pts) / len(pts)
            if cy >= cut_y:
                affected.append(sid)
                ys = [p[1] for p in pts]
                min_top = min(min_top, min(ys))
                max_bottom = max(max_bottom, max(ys))

        self._space_page = pi
        self._space_start_y = cut_y
        self._space_delta_y = 0.0
        self._space_affected_ids = affected
        self._space_min_top = min_top if affected else cut_y
        self._space_max_bottom = max_bottom if affected else cut_y
        self._space_guide = SpaceGuideItem(pi.page.width, cut_y, self._accent, parent=pi)
        self.viewport().setCursor(Qt.CursorShape.SizeVerCursor)

    def extend_insert_space(self, scene_pos: QPointF) -> None:
        if self._space_guide is None or self._space_page is None:
            return
        pi = self._space_page
        local_pos = pi.mapFromScene(scene_pos)
        raw_dy = local_pos.y() - self._space_start_y
        can_grow = len(self._pages) == 1 and not pi.is_pdf

        if self.is_infinite:
            dy = raw_dy
        elif self._space_affected_ids:
            dy = max(raw_dy, -self._space_min_top)
            if not can_grow:
                max_down = max(0.0, pi.page.height - self._space_max_bottom)
                dy = min(dy, max_down)
        else:
            dy = max(raw_dy, -self._space_start_y)
            if not can_grow:
                dy = min(dy, pi.page.height - self._space_start_y)

        self._space_delta_y = dy
        self._space_guide.set_delta(dy)
        for sid in self._space_affected_ids:
            it = self._items.get(sid)
            if it is not None:
                it.setPos(0.0, dy)
        if can_grow and dy > 0.0 and self._space_affected_ids:
            self._maybe_grow_single_blank_page(pi, self._space_max_bottom + dy)

    def end_insert_space(self) -> int:
        if self._space_guide is None:
            return 0
        pi = self._space_page
        dy = self._space_delta_y
        affected = list(self._space_affected_ids)
        if self._space_guide.scene() is self._scene:
            self._scene.removeItem(self._space_guide)
        self._space_guide = None
        self._space_page = None
        self._space_start_y = 0.0
        self._space_delta_y = 0.0
        self._space_affected_ids = []
        self._space_min_top = 0.0
        self._space_max_bottom = 0.0
        self._apply_cursor()

        moved = abs(dy) > 0.5
        changes: list[tuple[str, list[tuple[float, float, float]], list[tuple[float, float, float]]]] = []
        for sid in affected:
            it = self._items.get(sid)
            if it is None:
                continue
            it.setPos(0.0, 0.0)
            if moved:
                old_pts = list(it.stroke.points)
                new_pts = [(x, y + dy, p) for x, y, p in old_pts]
                it.rebuild_from_points(new_pts)
                it.finalize()
                changes.append((sid, old_pts, new_pts))

        if changes:
            if pi is not None:
                bottom = max(
                    (it.boundingRect().bottom() for sid in affected if (it := self._items.get(sid)) is not None),
                    default=0.0,
                )
                self._maybe_grow_single_blank_page(pi, bottom)
            label = "Abrir espaço vertical" if dy > 0 else "Fechar espaço vertical"
            self.strokesTransformed.emit(changes, label)
        return len(changes)

    def _begin_interaction(self, pos: QPointF, pressure: float) -> None:
        self.interactionStarted.emit()
        if self._space_down or self._temp_pan or (self._tool == TOOL_HAND and not self._temp_eraser):
            self._begin_pan(pos)
            return
        scene_pos = self._to_scene(pos)

        # Interação com imagem selecionada (ex.: logo após Ctrl+V) ou ferramenta Selecionar
        if not self._temp_eraser and self._selected_image_id is not None:
            sel = self._image_items.get(self._selected_image_id)
            if sel is not None:
                sel_local = sel.mapFromScene(scene_pos)
                handle = sel.hit_handle(sel_local, self.scale_factor)
                if handle is not None:
                    self._begin_image_drag(sel, handle, scene_pos)
                    return
                if sel.rect().contains(sel_local):
                    self._begin_image_drag(sel, "move", scene_pos)
                    return
            self.select_image(None)

        # Interação com seleção ativa por laço (mover ou redimensionar pelas alças)
        if not self._temp_eraser and self._selection_box is not None and self._selected_stroke_ids:
            box_local = self._selection_box.mapFromScene(scene_pos)
            handle = self._selection_box.hit_handle(box_local, self.scale_factor)
            if handle is not None:
                self._begin_lasso_drag(handle, scene_pos)
                return
            if self._selection_box.rect().contains(box_local):
                self._begin_lasso_drag("move", scene_pos)
                return
            self.clear_stroke_selection()

        if self._tool == TOOL_LASSO and not self._temp_eraser:
            self.begin_lasso(scene_pos)
            return

        if self._tool == TOOL_INSERT_SPACE and not self._temp_eraser:
            self.begin_insert_space(scene_pos)
            return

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
            self._erased_pages_accum = {}
            self._last_erase_pos = None
            self.erase_at(scene_pos)
        elif self._tool == TOOL_LASER:
            self.begin_laser(scene_pos)
        else:
            self.begin_stroke(scene_pos, pressure, viewport_pos=pos)

    def _continue_interaction(self, pos: QPointF, pressure: float) -> None:
        if self._panning:
            self._do_pan(pos)
        elif self._img_drag_mode is not None:
            self._do_image_drag(self._to_scene(pos))
        elif self._lasso_drag_mode is not None:
            self._do_lasso_drag(self._to_scene(pos))
        elif self._lasso_path_item is not None:
            self.extend_lasso(self._to_scene(pos))
        elif self._space_guide is not None:
            self.extend_insert_space(self._to_scene(pos))
        elif self._erasing:
            self.erase_at(self._to_scene(pos))
        elif self._laser_active:
            self.extend_laser(self._to_scene(pos))
        elif self._current is not None:
            self.extend_stroke(self._to_scene(pos), pressure, viewport_pos=pos)

    def _end_interaction(self) -> None:
        if self._panning:
            self._end_pan()
        elif self._img_drag_mode is not None:
            self._end_image_drag()
        elif self._lasso_drag_mode is not None:
            self._end_lasso_drag()
        elif self._lasso_path_item is not None:
            self.end_lasso()
        elif self._space_guide is not None:
            self.end_insert_space()
        elif self._erasing:
            self._erasing = False
            self._last_erase_pos = None
            erased, self._erased = self._erased, []
            erased_pages, self._erased_pages_accum = self._erased_pages_accum, {}
            if erased:
                self._last_erased_pages = erased_pages
                self.strokesErased.emit(erased)
        elif self._laser_active:
            self.end_laser()
        elif self._current is not None:
            self.end_stroke()
        self._temp_eraser = False
        self._temp_pan = False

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

    def _is_tablet_side_pan(self, event: QTabletEvent) -> bool:
        """Retorna True para arraste de tela com botão lateral (direito/meio) da caneta."""
        if self._is_tablet_eraser(event):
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
            self._temp_pan = self._is_tablet_side_pan(event)
            self._begin_interaction(pos, event.pressure())
        elif etype == QTabletEvent.Type.TabletMove:
            if self.is_tablet_active:
                if not self._temp_pan:
                    want_eraser = self._is_tablet_eraser(event)
                    if want_eraser and not self._temp_eraser and self._tool != TOOL_ERASER:
                        if self._laser_active:
                            self.end_laser()
                        elif self._current is not None:
                            if len(self._current.stroke.points) <= 2:
                                self._hold_timer.stop()
                                self._scene.removeItem(self._current)
                                self._current = None
                                self._active_page = None
                                self._one_euro = None
                                self._width_modulator = None
                                self._raw_points = []
                                self.strokeEnded.emit()
                            else:
                                self.end_stroke()
                        self._temp_eraser = True
                        self._erasing = True
                        self._erased = []
                        self._erased_pages_accum = {}
                        self._last_erase_pos = None
                    elif not want_eraser and self._temp_eraser and self._tool != TOOL_ERASER:
                        self._temp_eraser = False
                        if self._erasing:
                            self._erasing = False
                            self._last_erase_pos = None
                            erased, self._erased = self._erased, []
                            erased_pages, self._erased_pages_accum = self._erased_pages_accum, {}
                            if erased:
                                self._last_erased_pages = erased_pages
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
            self._pan_by_right = True
            self._right_press_pos = QPointF(event.position())
            self._right_pan_moved = False
            self._begin_pan(event.position())
        elif event.button() == Qt.MouseButton.LeftButton:
            self.setFocus()
            self._mouse_drawing = True
            self._begin_interaction(event.position(), 1.0)

    def mouseMoveEvent(self, event) -> None:
        event.accept()
        if self._mouse_blocked():
            return
        if self._pan_by_right and not self._right_pan_moved:
            d = event.position() - self._right_press_pos
            if math.hypot(d.x(), d.y()) >= 4.0:
                self._right_pan_moved = True
        if self._panning or self._mouse_drawing:
            self._continue_interaction(event.position(), 1.0)

    def mouseReleaseEvent(self, event) -> None:
        event.accept()
        if event.button() == Qt.MouseButton.MiddleButton and self._pan_by_middle:
            self._end_pan()
        elif event.button() == Qt.MouseButton.RightButton and self._pan_by_right:
            moved = self._right_pan_moved
            self._end_pan()
            if not moved:
                hit = self._image_at(self._to_scene(event.position()))
                if hit is not None:
                    self._show_image_context_menu(hit, event.globalPosition().toPoint())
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
            raw_pos = self._to_scene(event.position())
            scene_pos = raw_pos if self.is_infinite else self._clamp_to_page(raw_pos)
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
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            if self._selected_stroke_ids:
                self.strokeDeleteRequested.emit()
                event.accept()
                return
            if self._selected_image_id is not None:
                self.delete_selected_image()
                event.accept()
                return
        if event.key() == Qt.Key.Key_Escape:
            if self._space_guide is not None:
                self._cancel_insert_space()
                self._apply_cursor()
                event.accept()
                return
            if self._selected_stroke_ids or self._lasso_path_item is not None:
                self._cancel_lasso_path()
                self.clear_stroke_selection()
                event.accept()
                return
            if self._selected_image_id is not None:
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
        if self._laser_active:
            self._mouse_drawing = False
            self.end_laser()
        if not self._panning:
            self._apply_cursor()
        super().focusOutEvent(event)

    def _apply_cursor(self) -> None:
        if self._tool == TOOL_SELECT:
            self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        elif self._tool == TOOL_HAND:
            self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
        elif self._tool == TOOL_INSERT_SPACE:
            self.viewport().setCursor(Qt.CursorShape.SizeVerCursor)
        else:
            self.viewport().setCursor(Qt.CursorShape.CrossCursor)

    # ------------------------------------------------------------------ #
    # Zoom / navegação                                                   #
    # ------------------------------------------------------------------ #

    def fit_scale(self) -> float:
        if self.is_infinite:
            return 1.0
        available = max(200.0, self.viewport().width() - 48.0)
        cur = self.current_page_item()
        page_w = cur.page.width if cur is not None else PAGE_WIDTH
        return min(max(available / max(page_w, 1.0), MIN_SCALE), 1.6)

    def zoom_percent(self) -> int:
        base = self.fit_scale()
        return max(1, round((self.scale_factor / max(base, 1e-6)) * 100))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if not self._manual_zoom and self._pages and not self.is_infinite:
            self.reset_view(scroll_to_top=False)

    def zoom_by(self, factor: float, anchor_pos: QPointF | None = None) -> None:
        current = self.scale_factor
        target = min(max(current * factor, MIN_SCALE), MAX_SCALE)
        if abs(target - current) < 1e-9:
            return
        self._manual_zoom = True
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
        self._emit_current_page(force=False)

    def reset_view(self, scroll_to_top: bool = True) -> None:
        """Ajusta a visualização: no modo paginado ajusta à largura; no infinito centraliza conteúdo ou (0, 0)."""
        self._manual_zoom = False
        if self.is_infinite:
            self._update_scene_rect()
            self.resetTransform()
            self.scale(1.0, 1.0)
            bounds = self.content_bounding_rect()
            center = bounds.center() if (bounds is not None and not bounds.isNull()) else QPointF(0.0, 0.0)
            self.centerOn(center)
            self.zoomChanged.emit(self.scale_factor)
            self._emit_current_page(force=True)
            return

        cur = self.current_page_item()
        page_w = cur.page.width if cur is not None else PAGE_WIDTH
        scale = self.fit_scale()
        if scroll_to_top:
            self.resetTransform()
            self.scale(scale, scale)
            self.centerOn(page_w / 2.0, 0.0)
            self.verticalScrollBar().setValue(self.verticalScrollBar().minimum())
        else:
            vp = self.viewport()
            cur_y = self._to_scene(QPointF(vp.width() / 2.0, vp.height() / 2.0)).y()
            half_view_h = vp.height() / (2.0 * max(scale, 1e-6))
            max_y = max(self._content_bottom, 0.0) + half_view_h
            target_y = max(0.0, min(cur_y, max_y))
            self.resetTransform()
            self.scale(scale, scale)
            self.centerOn(page_w / 2.0, target_y)
            if target_y <= half_view_h:
                self.verticalScrollBar().setValue(self.verticalScrollBar().minimum())
        self.zoomChanged.emit(self.scale_factor)
        self._emit_current_page(force=True)

    # ------------------------------------------------------------------ #
    # Fundo (área externa ou papel infinito com pauta dinâmica)          #
    # ------------------------------------------------------------------ #

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:
        if not self.is_infinite:
            painter.fillRect(rect, QColor(self._gutter))
            return

        pi = self._pages[0] if self._pages else None
        if pi is not None:
            paper_hex = pi.effective_paper_color()
            grid_hex = pi.effective_grid_color()
            bg = pi.effective_background()
        else:
            paper_hex = self._background_color if self._background_color is not None else self._paper
            grid_hex = adaptive_pattern_color(self._background_color) if self._background_color is not None else self._grid
            bg = self._background

        if bg in ("dots", "lines", "grid"):
            tile = pattern_tile_pixmap(bg, paper_hex, grid_hex, PATTERN_SPACING)
            painter.fillRect(rect, QBrush(tile))
        else:
            painter.fillRect(rect, QColor(paper_hex))
