"""Reconhecimento geométrico puro em Python para o modo Draw-and-Hold (Desenhar e Segurar).

Converte traços à mão livre em retas, círculos, elipses, triângulos, retângulos e quadrados
(inclusive rotacionados) e suporta ajuste interativo contínuo enquanto o usuário mantém a ponta
pressionada.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

Point2 = tuple[float, float]
Point3 = tuple[float, float, float]

MIN_LINE_LENGTH = 18.0
MIN_CLOSED_PERIMETER = 40.0
MIN_SHAPE_SPAN = 14.0
CLOSED_GAP_RATIO = 0.16          # distância início-fim <= ~15-16% do perímetro -> forma fechada
CIRCLE_ASPECT_THRESHOLD = 0.86   # razão min/max dos semieixos para promover elipse a círculo
SQUARE_ASPECT_THRESHOLD = 0.88   # razão min/max dos lados para promover retângulo a quadrado
ELLIPSE_MIN_CIRCULARITY = 0.82   # circularidade de Polsby-Popper normalizada mínima para círculo/elipse
SHARP_CORNER_MIN_TURN_DEG = 46.0 # mudança angular local mínima para caracterizar um canto agudo claro


def _dist(a: Point2, b: Point2) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _point_to_segment_dist(p: Point2, a: Point2, b: Point2) -> float:
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    len2 = dx * dx + dy * dy
    if len2 <= 1e-12:
        return math.hypot(p[0] - a[0], p[1] - a[1])
    t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / len2
    t = max(0.0, min(1.0, t))
    proj_x = a[0] + t * dx
    proj_y = a[1] + t * dy
    return math.hypot(p[0] - proj_x, p[1] - proj_y)


def _path_length(pts: list[Point2]) -> float:
    return sum(_dist(a, b) for a, b in zip(pts, pts[1:]))


def _median_pressure(points: list[Point3]) -> float:
    pressures = sorted(max(0.0, min(1.0, p)) for _x, _y, p in points)
    if not pressures:
        return 1.0
    mid = len(pressures) // 2
    if len(pressures) % 2 == 1:
        return pressures[mid]
    return 0.5 * (pressures[mid - 1] + pressures[mid])


def snap_angle(
    theta: float,
    major_step_deg: float = 45.0,
    major_tol_deg: float = 5.5,
    minor_step_deg: float = 15.0,
    minor_tol_deg: float = 3.0,
) -> float:
    """Imã angular suave para múltiplos de 45° (prioritário) e 15°."""
    if major_step_deg > 0.0 and major_tol_deg > 0.0:
        step = math.radians(major_step_deg)
        nearest = round(theta / step) * step
        if abs(theta - nearest) <= math.radians(major_tol_deg):
            return nearest
    if minor_step_deg > 0.0 and minor_tol_deg > 0.0:
        step = math.radians(minor_step_deg)
        nearest = round(theta / step) * step
        if abs(theta - nearest) <= math.radians(minor_tol_deg):
            return nearest
    return theta


def _resample_closed(pts: list[Point2], count: int = 64) -> list[Point2]:
    """Reamostra um contorno fechado em `count` pontos igualmente espaçados por comprimento de arco."""
    ring = list(pts)
    if _dist(ring[0], ring[-1]) > 1e-6:
        ring.append(ring[0])
    cum = [0.0]
    for a, b in zip(ring, ring[1:]):
        cum.append(cum[-1] + _dist(a, b))
    total = cum[-1]
    if total <= 1e-6:
        return [ring[0]] * count

    out: list[Point2] = []
    seg = 0
    for i in range(count):
        target = (i / count) * total
        while seg < len(cum) - 2 and cum[seg + 1] < target:
            seg += 1
        d0, d1 = cum[seg], cum[seg + 1]
        span = d1 - d0
        t = 0.0 if span <= 1e-9 else (target - d0) / span
        x = ring[seg][0] + t * (ring[seg + 1][0] - ring[seg][0])
        y = ring[seg][1] + t * (ring[seg + 1][1] - ring[seg][1])
        out.append((x, y))
    return out


def rdp_simplify(pts: list[Point2], epsilon: float) -> list[Point2]:
    """Simplificação de polilinha via algoritmo de Ramer-Douglas-Peucker."""
    if len(pts) <= 2 or epsilon <= 0.0:
        return list(pts)

    start, end = pts[0], pts[-1]
    max_d = -1.0
    split_idx = 0
    for i in range(1, len(pts) - 1):
        d = _point_to_segment_dist(pts[i], start, end)
        if d > max_d:
            max_d = d
            split_idx = i

    if max_d > epsilon:
        left = rdp_simplify(pts[: split_idx + 1], epsilon)
        right = rdp_simplify(pts[split_idx:], epsilon)
        return left[:-1] + right
    return [start, end]


def _polygon_edge_distances(pts: list[Point2], vertices: list[Point2]) -> tuple[float, float]:
    """Retorna (erro_rms, erro_max) dos pontos em relação às arestas do polígono fechado."""
    n = len(vertices)
    edges = [(vertices[i], vertices[(i + 1) % n]) for i in range(n)]
    sq_sum = 0.0
    max_d = 0.0
    for p in pts:
        d = min(_point_to_segment_dist(p, a, b) for a, b in edges)
        sq_sum += d * d
        if d > max_d:
            max_d = d
    return math.sqrt(sq_sum / max(1, len(pts))), max_d


def _polygon_area(vertices: list[Point2]) -> float:
    n = len(vertices)
    if n < 3:
        return 0.0
    acc = 0.0
    for i in range(n):
        x0, y0 = vertices[i]
        x1, y1 = vertices[(i + 1) % n]
        acc += x0 * y1 - x1 * y0
    return abs(acc) * 0.5


def _is_convex_polygon(vertices: list[Point2]) -> bool:
    n = len(vertices)
    if n < 3:
        return False
    sign = 0.0
    for i in range(n):
        ax, ay = vertices[i]
        bx, by = vertices[(i + 1) % n]
        cx, cy = vertices[(i + 2) % n]
        cross = (bx - ax) * (cy - by) - (by - ay) * (cx - bx)
        if abs(cross) <= 1e-6:
            return False
        if sign == 0.0:
            sign = cross
        elif sign * cross < 0.0:
            return False
    return True


def _clean_polygon_vertices(verts: list[Point2], min_edge: float) -> list[Point2]:
    """Remove vértices duplicados, muito próximos ou quase colineares de um polígono fechado."""
    pts = list(verts)
    if len(pts) > 1 and _dist(pts[0], pts[-1]) <= 1e-6:
        pts.pop()

    changed = True
    while changed and len(pts) >= 3:
        changed = False
        # 1. Fundir vértices muito próximos
        for i in range(len(pts)):
            nxt = (i + 1) % len(pts)
            if _dist(pts[i], pts[nxt]) < min_edge:
                mid = (0.5 * (pts[i][0] + pts[nxt][0]), 0.5 * (pts[i][1] + pts[nxt][1]))
                if nxt == 0:
                    pts[0] = mid
                    pts.pop()
                else:
                    pts[i] = mid
                    pts.pop(nxt)
                changed = True
                break
        if changed or len(pts) < 3:
            continue
        # 2. Remover vértices quase colineares (ângulo de virada < 22°)
        for i in range(len(pts)):
            prev_p = pts[(i - 1) % len(pts)]
            cur_p = pts[i]
            next_p = pts[(i + 1) % len(pts)]
            v1x, v1y = cur_p[0] - prev_p[0], cur_p[1] - prev_p[1]
            v2x, v2y = next_p[0] - cur_p[0], next_p[1] - cur_p[1]
            l1, l2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
            if l1 <= 1e-6 or l2 <= 1e-6:
                pts.pop(i)
                changed = True
                break
            cos_turn = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / (l1 * l2)))
            if math.degrees(math.acos(cos_turn)) < 22.0:
                pts.pop(i)
                changed = True
                break
    return pts


def _rotate_point(p: Point2, center: Point2, cos_a: float, sin_a: float, scale: float = 1.0) -> Point2:
    dx = (p[0] - center[0]) * scale
    dy = (p[1] - center[1]) * scale
    return (center[0] + dx * cos_a - dy * sin_a, center[1] + dx * sin_a + dy * cos_a)


def _polygon_to_stroke_points(vertices: tuple[Point2, ...], pressure: float) -> list[Point3]:
    """Gera pontos de polígono fechado com pontos-guia junto aos cantos para preservar quinas vivas."""
    n = len(vertices)
    if n < 2:
        return [(vertices[0][0], vertices[0][1], pressure)] if n == 1 else []
    out: list[Point3] = []
    for i in range(n):
        a = vertices[i]
        b = vertices[(i + 1) % n]
        out.append((a[0], a[1], pressure))
        seg_len = _dist(a, b)
        if seg_len > 4.0:
            t = min(0.08, 1.5 / seg_len)
            out.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]), pressure))
            out.append((a[0] + (1.0 - t) * (b[0] - a[0]), a[1] + (1.0 - t) * (b[1] - a[1]), pressure))
    out.append((vertices[0][0], vertices[0][1], pressure))
    return out


# --------------------------------------------------------------------------- #
# Formas reconhecidas                                                         #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class LineShape:
    start: Point2
    end: Point2
    pressure: float = 1.0
    kind: str = "line"

    def to_points(self) -> list[Point3]:
        return [
            (self.start[0], self.start[1], self.pressure),
            (self.end[0], self.end[1], self.pressure),
        ]

    def with_drag(self, cursor: Point2, grab_pos: Point2 | None = None) -> "LineShape":
        dx = cursor[0] - self.start[0]
        dy = cursor[1] - self.start[1]
        length = math.hypot(dx, dy)
        if length < 2.0:
            return self
        snapped = snap_angle(math.atan2(dy, dx), major_step_deg=45.0, major_tol_deg=5.5, minor_step_deg=15.0, minor_tol_deg=3.0)
        new_end = (self.start[0] + length * math.cos(snapped), self.start[1] + length * math.sin(snapped))
        return LineShape(start=self.start, end=new_end, pressure=self.pressure)


@dataclass(frozen=True)
class EllipseShape:
    cx: float
    cy: float
    rx: float
    ry: float
    angle: float
    is_circle: bool
    pressure: float = 1.0

    @property
    def kind(self) -> str:
        return "circle" if self.is_circle else "ellipse"

    def to_points(self, segments: int = 64) -> list[Point3]:
        cos_a = math.cos(self.angle)
        sin_a = math.sin(self.angle)
        pts: list[Point3] = []
        for i in range(segments + 1):
            t = (2.0 * math.pi * i) / segments
            lx = self.rx * math.cos(t)
            ly = self.ry * math.sin(t)
            x = self.cx + lx * cos_a - ly * sin_a
            y = self.cy + lx * sin_a + ly * cos_a
            pts.append((x, y, self.pressure))
        return pts

    def with_drag(self, cursor: Point2, grab_pos: Point2 | None = None) -> "EllipseShape":
        center = (self.cx, self.cy)
        cur_r = _dist(center, cursor)
        if cur_r < 4.0:
            return self
        if self.is_circle:
            return EllipseShape(self.cx, self.cy, cur_r, cur_r, 0.0, True, self.pressure)
        base_r = max(_dist(center, grab_pos) if grab_pos is not None else max(self.rx, self.ry), 4.0)
        scale = max(0.15, cur_r / base_r)
        cur_a = math.atan2(cursor[1] - self.cy, cursor[0] - self.cx)
        base_a = math.atan2(grab_pos[1] - self.cy, grab_pos[0] - self.cx) if grab_pos is not None else cur_a
        new_angle = snap_angle(self.angle + (cur_a - base_a), major_step_deg=45.0, major_tol_deg=5.0, minor_step_deg=15.0, minor_tol_deg=0.0)
        return EllipseShape(
            self.cx,
            self.cy,
            max(4.0, self.rx * scale),
            max(4.0, self.ry * scale),
            new_angle,
            False,
            self.pressure,
        )


@dataclass(frozen=True)
class PolygonShape:
    kind: str                       # "triangle", "rectangle", "square"
    vertices: tuple[Point2, ...]
    center: Point2
    angle: float
    pressure: float = 1.0

    def to_points(self) -> list[Point3]:
        return _polygon_to_stroke_points(self.vertices, self.pressure)

    def with_drag(self, cursor: Point2, grab_pos: Point2 | None = None) -> "PolygonShape":
        cur_r = _dist(self.center, cursor)
        if cur_r < 4.0:
            return self
        base_r = max(_dist(self.center, grab_pos) if grab_pos is not None else cur_r, 4.0)
        scale = max(0.15, cur_r / base_r)
        cur_a = math.atan2(cursor[1] - self.center[1], cursor[0] - self.center[0])
        base_a = (
            math.atan2(grab_pos[1] - self.center[1], grab_pos[0] - self.center[0])
            if grab_pos is not None
            else cur_a
        )
        target_angle = snap_angle(
            self.angle + (cur_a - base_a),
            major_step_deg=45.0,
            major_tol_deg=5.0,
            minor_step_deg=15.0,
            minor_tol_deg=0.0,
        )
        delta = target_angle - self.angle
        cos_d, sin_d = math.cos(delta), math.sin(delta)
        new_verts = tuple(_rotate_point(v, self.center, cos_d, sin_d, scale=scale) for v in self.vertices)
        return PolygonShape(self.kind, new_verts, self.center, target_angle, self.pressure)


RecognizedShape = LineShape | EllipseShape | PolygonShape


# --------------------------------------------------------------------------- #
# Ajustadores de candidatos                                                   #
# --------------------------------------------------------------------------- #


def _try_line(pts: list[Point2], pressure: float) -> LineShape | None:
    total_len = _path_length(pts)
    if total_len < MIN_LINE_LENGTH:
        return None
    start, end = pts[0], pts[-1]
    chord = _dist(start, end)
    if chord < MIN_LINE_LENGTH or chord < 0.72 * total_len:
        return None
    max_dev = max(_point_to_segment_dist(p, start, end) for p in pts)
    if max_dev > max(5.5, 0.08 * chord):
        return None
    # Alinha suavemente se já estiver quase perfeitamente horizontal ou vertical (±4°)
    raw_angle = math.atan2(end[1] - start[1], end[0] - start[0])
    aligned = snap_angle(raw_angle, major_step_deg=90.0, major_tol_deg=4.0, minor_step_deg=0.0, minor_tol_deg=0.0)
    if aligned != raw_angle:
        end = (start[0] + chord * math.cos(aligned), start[1] + chord * math.sin(aligned))
    return LineShape(start=start, end=end, pressure=pressure)


def _fit_ellipse(sampled: list[Point2], pressure: float) -> tuple[EllipseShape, float, float] | None:
    """Ajusta elipse/círculo via PCA 2D. Retorna (forma, erro_normalizado, raio_médio)."""
    n = len(sampled)
    cx = sum(p[0] for p in sampled) / n
    cy = sum(p[1] for p in sampled) / n

    cxx = sum((p[0] - cx) ** 2 for p in sampled) / n
    cyy = sum((p[1] - cy) ** 2 for p in sampled) / n
    cxy = sum((p[0] - cx) * (p[1] - cy) for p in sampled) / n
    angle = 0.5 * math.atan2(2.0 * cxy, cxx - cyy)

    cos_a, sin_a = math.cos(angle), math.sin(angle)
    local = [((p[0] - cx) * cos_a + (p[1] - cy) * sin_a, -(p[0] - cx) * sin_a + (p[1] - cy) * cos_a) for p in sampled]

    u_min, u_max = min(u for u, _v in local), max(u for u, _v in local)
    v_min, v_max = min(v for _u, v in local), max(v for _u, v in local)
    span_u = u_max - u_min
    span_v = v_max - v_min
    if max(span_u, span_v) < MIN_SHAPE_SPAN or min(span_u, span_v) < max(6.0, 0.14 * max(span_u, span_v)):
        return None

    # Refina centro no referencial principal
    du = 0.5 * (u_min + u_max)
    dv = 0.5 * (v_min + v_max)
    cx += du * cos_a - dv * sin_a
    cy += du * sin_a + dv * cos_a
    centered = [(u - du, v - dv) for u, v in local]

    # Semieixos por momento RMS (imune a pequenos picos isolados de mão)
    rx = math.sqrt(2.0 * sum(u * u for u, _v in centered) / n)
    ry = math.sqrt(2.0 * sum(v * v for _u, v in centered) / n)
    if min(rx, ry) < 4.0:
        return None

    aspect = min(rx, ry) / max(rx, ry)
    is_circle = aspect >= CIRCLE_ASPECT_THRESHOLD
    if is_circle:
        r = 0.5 * (rx + ry)
        rx = ry = r
        angle = 0.0
    else:
        angle = snap_angle(angle, major_step_deg=90.0, major_tol_deg=5.0, minor_step_deg=0.0, minor_tol_deg=0.0)
        cos_a, sin_a = math.cos(angle), math.sin(angle)
        centered = [((p[0] - cx) * cos_a + (p[1] - cy) * sin_a, -(p[0] - cx) * sin_a + (p[1] - cy) * cos_a) for p in sampled]

    # Erro radial normalizado: 0 em elipse/círculo perfeito
    sq_err = 0.0
    for u, v in centered:
        r_norm = math.hypot(u / rx, v / ry)
        diff = r_norm - 1.0
        sq_err += diff * diff
    rms_err = math.sqrt(sq_err / n)
    mean_radius = math.sqrt(rx * ry)
    return EllipseShape(cx, cy, rx, ry, angle, is_circle, pressure), rms_err, mean_radius


def _fit_orthogonal_rect(
    sampled: list[Point2],
    quad: list[Point2],
    mean_radius: float,
    pressure: float,
) -> tuple[PolygonShape, float] | None:
    """Ortogonaliza um quadrilátero de 4 vértices em retângulo ou quadrado (incluindo rotacionados)."""
    if not _is_convex_polygon(quad):
        return None

    # Verifica se os 4 ângulos internos são razoavelmente próximos de 90°
    for i in range(4):
        prev_p = quad[(i - 1) % 4]
        cur_p = quad[i]
        next_p = quad[(i + 1) % 4]
        v1x, v1y = prev_p[0] - cur_p[0], prev_p[1] - cur_p[1]
        v2x, v2y = next_p[0] - cur_p[0], next_p[1] - cur_p[1]
        l1, l2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
        if l1 <= 1e-6 or l2 <= 1e-6:
            return None
        ang = math.degrees(math.acos(max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / (l1 * l2)))))
        if ang < 50.0 or ang > 130.0:
            return None

    # Orientação dominante das 4 arestas módulo 90° (média vetorial ponderada em 4*theta)
    sx = 0.0
    sy = 0.0
    for i in range(4):
        a, b = quad[i], quad[(i + 1) % 4]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        ang4 = 4.0 * math.atan2(dy, dx)
        sx += length * math.cos(ang4)
        sy += length * math.sin(ang4)
    theta = 0.25 * math.atan2(sy, sx)
    theta = snap_angle(theta, major_step_deg=90.0, major_tol_deg=6.0, minor_step_deg=0.0, minor_tol_deg=0.0)

    cos_t, sin_t = math.cos(theta), math.sin(theta)
    # Projeta o contorno completo nos eixos ortogonais para obter as dimensões exatas
    us = [p[0] * cos_t + p[1] * sin_t for p in sampled]
    vs = [-p[0] * sin_t + p[1] * cos_t for p in sampled]
    u_min, u_max = min(us), max(us)
    v_min, v_max = min(vs), max(vs)
    w = u_max - u_min
    h = v_max - v_min
    if min(w, h) < 8.0 or max(w, h) < MIN_SHAPE_SPAN:
        return None

    cu = 0.5 * (u_min + u_max)
    cv = 0.5 * (v_min + v_max)
    center = (cu * cos_t - cv * sin_t, cu * sin_t + cv * cos_t)

    is_square = (min(w, h) / max(w, h)) >= SQUARE_ASPECT_THRESHOLD
    if is_square:
        side = 0.5 * (w + h)
        hw = hh = 0.5 * side
        kind = "square"
    else:
        hw, hh = 0.5 * w, 0.5 * h
        kind = "rectangle"

    local_corners = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    verts = tuple((center[0] + lx * cos_t - ly * sin_t, center[1] + lx * sin_t + ly * cos_t) for lx, ly in local_corners)

    rms, max_d = _polygon_edge_distances(sampled, list(verts))
    norm_err = rms / max(mean_radius, 1.0)
    if norm_err > 0.14 or max_d > max(12.0, 0.35 * max(w, h)):
        return None
    return PolygonShape(kind=kind, vertices=verts, center=center, angle=theta, pressure=pressure), norm_err


def _fit_triangle(
    sampled: list[Point2],
    tri: list[Point2],
    mean_radius: float,
    pressure: float,
) -> tuple[PolygonShape, float] | None:
    if len(tri) != 3 or _polygon_area(tri) < 40.0:
        return None
    edges = [_dist(tri[i], tri[(i + 1) % 3]) for i in range(3)]
    max_edge = max(edges)
    if max_edge < MIN_SHAPE_SPAN or min(edges) < 0.20 * max_edge:
        return None

    rms, max_d = _polygon_edge_distances(sampled, tri)
    norm_err = rms / max(mean_radius, 1.0)
    if norm_err > 0.14 or max_d > max(12.0, 0.32 * max_edge):
        return None

    cx = sum(v[0] for v in tri) / 3.0
    cy = sum(v[1] for v in tri) / 3.0
    # Ângulo de referência: orientação da base mais longa
    longest_i = max(range(3), key=lambda i: edges[i])
    a, b = tri[longest_i], tri[(longest_i + 1) % 3]
    base_angle = math.atan2(b[1] - a[1], b[0] - a[0])
    return PolygonShape(kind="triangle", vertices=tuple(tri), center=(cx, cy), angle=base_angle, pressure=pressure), norm_err


def _normalized_polsby_popper(sampled: list[Point2], ellipse: EllipseShape) -> float:
    """Circularidade de Polsby-Popper (4π·Área / Perímetro²) normalizada pela proporção da forma.

    Normalizando os semieixos (rx, ry) no referencial principal:
    - Círculo ou elipse perfeita -> 1.00 (à mão livre: tipicamente > 0.84)
    - Quadrado ou retângulo perfeito -> π/4 ≈ 0.785 (à mão livre: tipicamente 0.72–0.81)
    - Triângulo -> <= 0.605
    """
    if len(sampled) < 3 or ellipse.rx <= 1e-6 or ellipse.ry <= 1e-6:
        return 0.0
    cos_a = math.cos(ellipse.angle)
    sin_a = math.sin(ellipse.angle)
    norm_pts: list[Point2] = []
    for px, py in sampled:
        dx = px - ellipse.cx
        dy = py - ellipse.cy
        u = (dx * cos_a + dy * sin_a) / ellipse.rx
        v = (-dx * sin_a + dy * cos_a) / ellipse.ry
        norm_pts.append((u, v))
    area = _polygon_area(norm_pts)
    perim = _path_length(norm_pts) + _dist(norm_pts[-1], norm_pts[0])
    if perim <= 1e-9:
        return 0.0
    return (4.0 * math.pi * area) / (perim * perim)


def _local_corner_turn_deg(sampled: list[Point2], vertex: Point2, window: int = 4) -> float:
    """Mede a mudança angular local (em graus) no contorno ao redor do ponto mais próximo de `vertex`."""
    n = len(sampled)
    if n < 2 * window + 1:
        return 0.0
    idx = min(range(n), key=lambda i: _dist(sampled[i], vertex))
    p_prev = sampled[(idx - window) % n]
    p_cur = sampled[idx]
    p_next = sampled[(idx + window) % n]
    v1x, v1y = p_cur[0] - p_prev[0], p_cur[1] - p_prev[1]
    v2x, v2y = p_next[0] - p_cur[0], p_next[1] - p_cur[1]
    l1, l2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
    if l1 <= 1e-6 or l2 <= 1e-6:
        return 0.0
    cos_a = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / (l1 * l2)))
    return math.degrees(math.acos(cos_a))


def _count_sharp_corners(
    sampled: list[Point2],
    vertices: list[Point2],
    min_turn_deg: float = SHARP_CORNER_MIN_TURN_DEG,
) -> int:
    """Conta quantos vértices do polígono candidato correspondem a cantos agudos reais no contorno."""
    return sum(1 for v in vertices if _local_corner_turn_deg(sampled, v, window=4) >= min_turn_deg)


def recognize_shape(points: list[Point3]) -> RecognizedShape | None:
    """Reconhece uma reta ou forma fechada (triângulo, retângulo/quadrado, círculo ou elipse)."""
    if len(points) < 2:
        return None

    pts2: list[Point2] = [(x, y) for x, y, _p in points]
    pressure = _median_pressure(points)

    # 1. Tenta linha reta primeiro (não fechada, baixo desvio em relação ao segmento)
    line = _try_line(pts2, pressure)
    if line is not None:
        return line

    # 2. Verifica fechamento automático para formas fechadas (~15-16% do perímetro)
    if len(pts2) < 6:
        return None
    perimeter = _path_length(pts2)
    if perimeter < MIN_CLOSED_PERIMETER:
        return None
    gap = _dist(pts2[0], pts2[-1])
    if gap > CLOSED_GAP_RATIO * perimeter:
        return None

    sampled = _resample_closed(pts2, count=64)
    ellipse_fit = _fit_ellipse(sampled, pressure)
    if ellipse_fit is None:
        return None
    ellipse_shape, ellipse_err, mean_radius = ellipse_fit
    norm_circularity = _normalized_polsby_popper(sampled, ellipse_shape)

    xs = [p[0] for p in sampled]
    ys = [p[1] for p in sampled]
    diag = math.hypot(max(xs) - min(xs), max(ys) - min(ys))
    if diag < MIN_SHAPE_SPAN:
        return None

    # Inicia o contorno fechado no ponto mais distante do centroide (garante que o corte caia num vértice)
    cx, cy = ellipse_shape.cx, ellipse_shape.cy
    farthest_idx = max(range(len(sampled)), key=lambda i: _dist(sampled[i], (cx, cy)))
    ring = sampled[farthest_idx:] + sampled[:farthest_idx] + [sampled[farthest_idx]]
    min_edge = max(8.0, 0.10 * (2.0 * mean_radius))

    # 3. Prioriza detecção de vértices/cantos agudos (RDP com epsilon ~4%–6% da diagonal) antes de elipses
    best_sharp_tri: tuple[float, PolygonShape] | None = None
    best_sharp_rect: tuple[float, PolygonShape] | None = None
    best_soft_tri: tuple[float, PolygonShape] | None = None
    best_soft_rect: tuple[float, PolygonShape] | None = None

    for eps_ratio in (0.04, 0.05, 0.06, 0.075):
        simplified = rdp_simplify(ring, epsilon=eps_ratio * diag)
        verts = _clean_polygon_vertices(simplified, min_edge=min_edge)
        if len(verts) == 3:
            res = _fit_triangle(sampled, verts, mean_radius, pressure)
            if res is None:
                continue
            sharp = _count_sharp_corners(sampled, verts)
            if sharp >= 3:
                if best_sharp_tri is None or res[1] < best_sharp_tri[0]:
                    best_sharp_tri = (res[1], res[0])
            elif best_soft_tri is None or res[1] < best_soft_tri[0]:
                best_soft_tri = (res[1], res[0])
        elif len(verts) == 4:
            res = _fit_orthogonal_rect(sampled, verts, mean_radius, pressure)
            if res is None:
                continue
            sharp = _count_sharp_corners(sampled, verts)
            # 3 ou 4 cantos agudos claros caracterizam retângulo/quadrado mesmo com 1 canto mais suave à mão
            if sharp >= 3:
                if best_sharp_rect is None or res[1] < best_sharp_rect[0]:
                    best_sharp_rect = (res[1], res[0])
            elif best_soft_rect is None or res[1] < best_soft_rect[0]:
                best_soft_rect = (res[1], res[0])

    sharp_polys = [c for c in (best_sharp_tri, best_sharp_rect) if c is not None]
    if sharp_polys:
        sharp_polys.sort(key=lambda item: item[0])
        return sharp_polys[0][1]

    # 4. Círculo / Elipse: somente sem cantos agudos marcados E com circularidade de Polsby-Popper > 0.82
    if norm_circularity > ELLIPSE_MIN_CIRCULARITY and ellipse_err <= 0.145:
        return ellipse_shape

    # 5. Fallback para polígonos de cantos mais suaves quando a forma não tem circularidade de elipse
    soft_polys = [c for c in (best_soft_tri, best_soft_rect) if c is not None]
    if soft_polys:
        soft_polys.sort(key=lambda item: item[0])
        return soft_polys[0][1]

    return None


# --------------------------------------------------------------------------- #
# Detector de gesto "Riscar para Apagar" (Scribble-to-Erase)                  #
# --------------------------------------------------------------------------- #

SCRIBBLE_MAX_DURATION_S = 2.5
SCRIBBLE_MIN_REVERSALS = 4
SCRIBBLE_MIN_TURN_DEG = 135.0


def _segments_intersect(a: Point2, b: Point2, c: Point2, d: Point2) -> bool:
    """Retorna True se os segmentos fechados AB e CD se cruzam propriamente."""
    def _orient(p: Point2, q: Point2, r: Point2) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    o1 = _orient(a, b, c)
    o2 = _orient(a, b, d)
    o3 = _orient(c, d, a)
    o4 = _orient(c, d, b)
    return (o1 * o2 < 0.0) and (o3 * o4 < 0.0)


def _extract_scribble_legs(pts2: list[Point2], min_step: float, min_leg: float) -> list[Point2]:
    """Extrai vértices de inversão preservando vai-e-vem colinear (que RDP colapsaria)."""
    sampled: list[Point2] = [pts2[0]]
    for p in pts2[1:]:
        if _dist(sampled[-1], p) >= min_step:
            sampled.append(p)
    if _dist(sampled[-1], pts2[-1]) > 1e-6:
        sampled.append(pts2[-1])
    if len(sampled) < 3:
        return sampled

    verts: list[Point2] = [sampled[0]]
    anchor = sampled[0]
    far = sampled[1]
    far_dist = _dist(anchor, far)

    for p in sampled[2:]:
        lx, ly = far[0] - anchor[0], far[1] - anchor[1]
        ll = math.hypot(lx, ly)
        sx, sy = p[0] - far[0], p[1] - far[1]
        sl = math.hypot(sx, sy)
        if ll >= min_leg and sl > 1e-6:
            cos_turn = (lx * sx + ly * sy) / (ll * sl)
            if cos_turn < 0.25:
                verts.append(far)
                anchor = far
                far = p
                far_dist = _dist(anchor, far)
                continue
        d = _dist(anchor, p)
        if d >= far_dist:
            far = p
            far_dist = d
        elif far_dist >= min_leg:
            verts.append(far)
            anchor = far
            far = p
            far_dist = _dist(anchor, far)
        else:
            far = p
            far_dist = d

    if _dist(verts[-1], far) > 1e-6:
        verts.append(far)
    return verts


def is_scribble_erase(points: list[Point3], duration_s: float | None = None) -> bool:
    """Identifica se o traço é um rabisco deliberado de zigue-zague (Scribble-to-Erase).

    Política conservadora para evitar falsos positivos na escrita cursiva/à mão livre:
    - Gesto rápido (<= 2,5 s quando informado), compacto e com tamanho mínimo relevante;
    - Alta razão comprimento / diagonal (>= 3,0) e pelo menos 5 pernas / 4 inversões agudas (>= 135°);
    - Pernas longas em relação à diagonal (vai-e-vem sobre a mesma região, não progressão linear);
    - Forte sobreposição espacial entre a 1ª e a 2ª metade do gesto ao longo do eixo principal.
    """
    if len(points) < 6:
        return False
    if duration_s is not None and duration_s > SCRIBBLE_MAX_DURATION_S:
        return False

    pts2: list[Point2] = [(x, y) for x, y, _p in points]
    xs = [p[0] for p in pts2]
    ys = [p[1] for p in pts2]
    w = max(xs) - min(xs)
    h = max(ys) - min(ys)
    diag = math.hypot(w, h)
    if diag < 24.0 or max(w, h) < 22.0:
        return False

    total_len = _path_length(pts2)
    if total_len < 100.0:
        return False
    density = total_len / diag
    if density < 3.0:
        return False

    min_leg = max(10.0, 0.16 * diag)
    min_step = max(3.0, 0.035 * diag)
    verts = _extract_scribble_legs(pts2, min_step=min_step, min_leg=min_leg)
    if len(verts) < 6:
        return False

    segs: list[tuple[Point2, Point2, float, float, float]] = []
    for a, b in zip(verts, verts[1:]):
        dx = b[0] - a[0]
        dy = b[1] - a[1]
        length = math.hypot(dx, dy)
        if length >= min_leg:
            segs.append((a, b, dx, dy, length))

    n_segs = len(segs)
    if n_segs < 5:
        return False

    avg_leg_len = sum(s[4] for s in segs) / n_segs
    if avg_leg_len / diag < 0.48:
        return False

    reversals = 0
    for (_, _, dx1, dy1, l1), (_, _, dx2, dy2, l2) in zip(segs, segs[1:]):
        cos_a = max(-1.0, min(1.0, (dx1 * dx2 + dy1 * dy2) / (l1 * l2)))
        turn_deg = math.degrees(math.acos(cos_a))
        if turn_deg >= SCRIBBLE_MIN_TURN_DEG:
            reversals += 1

    if reversals < SCRIBBLE_MIN_REVERSALS:
        return False

    # Eixo principal do vai-e-vem (direção média das pernas via vetor de ângulo dobrado)
    sx = sum(length * math.cos(2.0 * math.atan2(dy, dx)) for _, _, dx, dy, length in segs)
    sy = sum(length * math.sin(2.0 * math.atan2(dy, dx)) for _, _, dx, dy, length in segs)
    axis = 0.5 * math.atan2(sy, sx)
    ca, sa = math.cos(axis), math.sin(axis)

    u_vals = [p[0] * ca + p[1] * sa for p in verts]
    v_vals = [-p[0] * sa + p[1] * ca for p in verts]
    u_span = max(u_vals) - min(u_vals)
    v_span = max(v_vals) - min(v_vals)
    if u_span < 18.0 or u_span < 0.75 * v_span:
        return False

    # Sobreposição entre a 1ª e a 2ª metade do traço no eixo principal (rejeita escrita progressiva)
    mid = len(u_vals) // 2
    u1_min, u1_max = min(u_vals[: mid + 1]), max(u_vals[: mid + 1])
    u2_min, u2_max = min(u_vals[mid:]), max(u_vals[mid:])
    u_min_half = min(u1_max - u1_min, u2_max - u2_min)
    if u_min_half <= 1e-6:
        return False
    u_overlap = max(0.0, min(u1_max, u2_max) - max(u1_min, u2_min)) / u_min_half
    if u_overlap < 0.55:
        return False

    avg_cover = sum(abs((b[0] - a[0]) * ca + (b[1] - a[1]) * sa) for a, b, _, _, _ in segs) / (n_segs * u_span)

    crossings = 0
    for i in range(n_segs):
        a, b = segs[i][0], segs[i][1]
        for j in range(i + 2, n_segs):
            if _segments_intersect(a, b, segs[j][0], segs[j][1]):
                crossings += 1

    if crossings >= 3:
        return avg_cover >= 0.45
    return avg_cover >= 0.52

