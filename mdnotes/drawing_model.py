"""Modelo do formato `.taedraw` (JSON): traços vetoriais com pressão, cores adaptáveis ao tema."""

from __future__ import annotations

import json
import math
import re
import uuid
from dataclasses import dataclass, field

FORMAT_NAME = "taedraw"
FORMAT_VERSION = 1

# Largura lógica da página (a página é infinita na vertical).
PAGE_WIDTH = 1000.0

# Cores sóbrias; "ink" (preto/branco) se adapta ao tema. Valores: (claro, escuro).
COLOR_TOKENS: dict[str, tuple[str, str]] = {
    "ink": ("#2a2925", "#ebebe8"),
    "blue": ("#3f6f9f", "#6fa0d1"),
    "green": ("#3f846b", "#63ab8f"),
    "orange": ("#c07a2c", "#d99a4e"),
    "red": ("#c45544", "#e07a6a"),
    "purple": ("#7c59a8", "#a887d4"),
}
DEFAULT_COLOR = "ink"

WIDTH_THIN = 1.6
WIDTH_MEDIUM = 3.4
WIDTH_HIGHLIGHTER = 16.0
HIGHLIGHTER_ALPHA = 0.36

PEN_WIDTH_MIN = 0.6
PEN_WIDTH_MAX = 12.0
DEFAULT_PEN_WIDTH = WIDTH_MEDIUM
DEFAULT_PRESSURE_SENSITIVITY = 75   # 0% a 100%
DEFAULT_PRESSURE_CURVE = 0          # -50 (macia) a +50 (firme)
DEFAULT_SMOOTHING = 25              # 0% a 100%
DEFAULT_SHAPE_SNAP = True           # Ajuste automático de formas (Desenhar e Segurar)
DEFAULT_SCRIBBLE_ERASE = True       # Riscar em zigue-zague para apagar (Scribble-to-Erase)
DEFAULT_SIDE_BUTTON_ERASER = False  # Botão lateral da caneta como borracha temporária (opcional)
MIN_PRESSURE_WIDTH_RATIO = 0.15

BACKGROUNDS: tuple[str, ...] = ("plain", "dots", "lines")
DEFAULT_BACKGROUND = "dots"

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


class DrawingFormatError(Exception):
    """Arquivo .taedraw inválido ou corrompido."""


def new_stroke_id() -> str:
    return uuid.uuid4().hex[:12]


def resolve_color(color: str, dark: bool) -> str:
    """Converte um token de cor (ou '#rrggbb') na cor real para o tema atual."""
    if color in COLOR_TOKENS:
        light_hex, dark_hex = COLOR_TOKENS[color]
        return dark_hex if dark else light_hex
    if _HEX_RE.match(color or ""):
        return color
    light_hex, dark_hex = COLOR_TOKENS[DEFAULT_COLOR]
    return dark_hex if dark else light_hex


@dataclass
class Stroke:
    id: str
    color: str
    width: float
    highlighter: bool
    points: list[tuple[float, float, float]] = field(default_factory=list)  # (x, y, pressão)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "cor": self.color,
            "espessura_base": round(float(self.width), 2),
            "is_highlighter": bool(self.highlighter),
            "pontos": [[round(x, 2), round(y, 2), round(p, 3)] for x, y, p in self.points],
        }

    @classmethod
    def from_dict(cls, data: object) -> "Stroke":
        if not isinstance(data, dict):
            raise DrawingFormatError("Traço inválido.")
        try:
            raw_points = data["pontos"]
            points: list[tuple[float, float, float]] = []
            for pt in raw_points:
                x, y, p = float(pt[0]), float(pt[1]), float(pt[2])
                if not all(math.isfinite(v) for v in (x, y, p)):
                    raise ValueError("ponto não finito")
                points.append((x, y, min(1.0, max(0.0, p))))
            width = float(data["espessura_base"])
            if not math.isfinite(width) or width <= 0:
                raise ValueError("espessura inválida")
            return cls(
                id=str(data["id"]),
                color=str(data.get("cor", DEFAULT_COLOR)),
                width=width,
                highlighter=bool(data.get("is_highlighter", False)),
                points=points,
            )
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise DrawingFormatError(f"Traço inválido: {exc}") from exc


def new_image_id() -> str:
    return uuid.uuid4().hex[:12]


@dataclass
class DrawingImage:
    id: str
    src: str        # caminho relativo (ex.: "assets/img-20261202-122000.png")
    x: float
    y: float
    width: float
    height: float

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "src": self.src,
            "x": round(float(self.x), 2),
            "y": round(float(self.y), 2),
            "largura": round(float(self.width), 2),
            "altura": round(float(self.height), 2),
        }

    @classmethod
    def from_dict(cls, data: object) -> "DrawingImage":
        if not isinstance(data, dict):
            raise DrawingFormatError("Imagem inválida.")
        try:
            src = str(data["src"]).strip()
            if not src:
                raise ValueError("caminho de imagem vazio")
            x = float(data["x"])
            y = float(data["y"])
            width = float(data["largura"])
            height = float(data["altura"])
            if not all(math.isfinite(v) for v in (x, y, width, height)) or width <= 0 or height <= 0:
                raise ValueError("geometria de imagem inválida")
            return cls(
                id=str(data["id"]),
                src=src,
                x=x,
                y=y,
                width=width,
                height=height,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise DrawingFormatError(f"Imagem inválida: {exc}") from exc


@dataclass
class Drawing:
    strokes: list[Stroke] = field(default_factory=list)
    background: str = DEFAULT_BACKGROUND
    images: list[DrawingImage] = field(default_factory=list)


def dumps_document(
    strokes: list[Stroke],
    background: str = DEFAULT_BACKGROUND,
    images: list[DrawingImage] | None = None,
) -> str:
    doc: dict = {
        "formato": FORMAT_NAME,
        "versao": FORMAT_VERSION,
        "fundo": background if background in BACKGROUNDS else DEFAULT_BACKGROUND,
        "tracos": [s.to_dict() for s in strokes],
    }
    if images:
        doc["imagens"] = [img.to_dict() for img in images]
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":"))


def loads_document(text: str) -> Drawing:
    """Interpreta o conteúdo de um .taedraw. Texto vazio equivale a um desenho em branco."""
    if not text.strip():
        return Drawing()
    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise DrawingFormatError(f"JSON inválido: {exc}") from exc
    if not isinstance(doc, dict) or doc.get("formato") != FORMAT_NAME:
        raise DrawingFormatError("O arquivo não é um desenho do Tae Notes.")
    raw = doc.get("tracos", [])
    if not isinstance(raw, list):
        raise DrawingFormatError("Lista de traços inválida.")
    raw_images = doc.get("imagens", [])
    if not isinstance(raw_images, list):
        raise DrawingFormatError("Lista de imagens inválida.")
    background = doc.get("fundo", DEFAULT_BACKGROUND)
    if background not in BACKGROUNDS:
        background = DEFAULT_BACKGROUND
    return Drawing(
        strokes=[Stroke.from_dict(item) for item in raw],
        background=background,
        images=[DrawingImage.from_dict(item) for item in raw_images],
    )


# --------------------------------------------------------------------------- #
# Configurações da caneta, curva de pressão e suavização                      #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class PenSettings:
    """Preferências da ferramenta Caneta: espessura, pressão, estabilização, formas e rabisco para apagar."""

    espessura: float = DEFAULT_PEN_WIDTH
    sensibilidade_pressao: int = DEFAULT_PRESSURE_SENSITIVITY
    curva_gamma: int = DEFAULT_PRESSURE_CURVE
    suavizacao: int = DEFAULT_SMOOTHING
    ajuste_formas: bool = DEFAULT_SHAPE_SNAP
    riscar_apagar: bool = DEFAULT_SCRIBBLE_ERASE
    botao_borracha: bool = DEFAULT_SIDE_BUTTON_ERASER

    def clamped(self) -> "PenSettings":
        width = float(self.espessura)
        if not math.isfinite(width):
            width = DEFAULT_PEN_WIDTH
        width = round(min(PEN_WIDTH_MAX, max(PEN_WIDTH_MIN, width)), 2)

        sens = float(self.sensibilidade_pressao)
        sens_int = DEFAULT_PRESSURE_SENSITIVITY if not math.isfinite(sens) else max(0, min(100, int(round(sens))))

        curve = float(self.curva_gamma)
        curve_int = DEFAULT_PRESSURE_CURVE if not math.isfinite(curve) else max(-50, min(50, int(round(curve))))

        smooth = float(self.suavizacao)
        smooth_int = DEFAULT_SMOOTHING if not math.isfinite(smooth) else max(0, min(100, int(round(smooth))))

        return PenSettings(
            espessura=width,
            sensibilidade_pressao=sens_int,
            curva_gamma=curve_int,
            suavizacao=smooth_int,
            ajuste_formas=bool(self.ajuste_formas),
            riscar_apagar=bool(self.riscar_apagar),
            botao_borracha=bool(self.botao_borracha),
        )

    def to_dict(self) -> dict[str, float | int | bool]:
        c = self.clamped()
        return {
            "espessura": c.espessura,
            "sensibilidade_pressao": c.sensibilidade_pressao,
            "curva_gamma": c.curva_gamma,
            "suavizacao": c.suavizacao,
            "ajuste_formas": c.ajuste_formas,
            "riscar_apagar": c.riscar_apagar,
            "botao_borracha": c.botao_borracha,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)

    @classmethod
    def from_dict(cls, data: object) -> "PenSettings":
        if not isinstance(data, dict):
            return cls()
        defaults = cls()

        def _num(key: str, fallback: float) -> float:
            val = data.get(key, fallback)
            try:
                f = float(val)
            except (TypeError, ValueError):
                return fallback
            return f if math.isfinite(f) else fallback

        raw_snap = data.get("ajuste_formas", defaults.ajuste_formas)
        snap = raw_snap if isinstance(raw_snap, bool) else defaults.ajuste_formas
        raw_scribble = data.get("riscar_apagar", defaults.riscar_apagar)
        scribble = raw_scribble if isinstance(raw_scribble, bool) else defaults.riscar_apagar
        raw_side_btn = data.get("botao_borracha", defaults.botao_borracha)
        side_btn = raw_side_btn if isinstance(raw_side_btn, bool) else defaults.botao_borracha

        return cls(
            espessura=_num("espessura", defaults.espessura),
            sensibilidade_pressao=int(round(_num("sensibilidade_pressao", defaults.sensibilidade_pressao))),
            curva_gamma=int(round(_num("curva_gamma", defaults.curva_gamma))),
            suavizacao=int(round(_num("suavizacao", defaults.suavizacao))),
            ajuste_formas=snap,
            riscar_apagar=scribble,
            botao_borracha=side_btn,
        ).clamped()

    @classmethod
    def from_json(cls, raw: str) -> "PenSettings":
        if not raw or not raw.strip():
            return cls()
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return cls()
        return cls.from_dict(parsed)


def gamma_from_curve(curva_gamma: float) -> float:
    """Converte dureza [-50, +50] no expoente gamma de p^gamma.

    -50 (mais macia) -> gamma ≈ 0.35 (atinge espessura máxima com pouca força)
      0 (neutra)     -> gamma = 1.00 (resposta linear)
    +50 (mais firme) -> gamma ≈ 2.83 (exige mais pressão para engrossar o traço)
    """
    clamped = max(-50.0, min(50.0, float(curva_gamma)))
    return 2.0 ** (clamped / (50.0 / 1.5))


def apply_pressure_curve(raw_pressure: float, sensitivity: float, curva_gamma: float) -> float:
    """Calcula a pressão efetiva em [0, 1] após curva p^gamma e sensibilidade [0, 100].

    Com sensibilidade 0%, retorna sempre 1.0 (traço uniforme estilo monoline).
    Com sensibilidade 100%, retorna p^gamma (variação máxima entre fino e grosso).
    """
    p = max(0.0, min(1.0, float(raw_pressure)))
    s = max(0.0, min(100.0, float(sensitivity))) / 100.0
    if s <= 0.0:
        return 1.0
    gamma = gamma_from_curve(curva_gamma)
    curved = (p ** gamma) if p > 0.0 else 0.0
    return (1.0 - s) + s * curved


def segment_width_for_pressure(base_width: float, effective_pressure: float, highlighter: bool = False) -> float:
    """Converte a pressão efetiva [0, 1] na largura final do segmento."""
    if highlighter:
        return base_width
    p = max(0.0, min(1.0, float(effective_pressure)))
    return base_width * (MIN_PRESSURE_WIDTH_RATIO + (1.0 - MIN_PRESSURE_WIDTH_RATIO) * p)


def ema_alpha(smoothing: float) -> float:
    """Retorna o fator alpha do filtro EMA em [0.20, 1.0] conforme estabilização [0, 100]."""
    s = max(0.0, min(100.0, float(smoothing))) / 100.0
    return 1.0 - 0.80 * s


def ema_step(
    prev_x: float,
    prev_y: float,
    raw_x: float,
    raw_y: float,
    smoothing: float,
) -> tuple[float, float]:
    """Aplica um passo do filtro exponencial de média móvel (EMA) nas coordenadas (x, y)."""
    alpha = ema_alpha(smoothing)
    if alpha >= 1.0 - 1e-9:
        return raw_x, raw_y
    inv = 1.0 - alpha
    return alpha * raw_x + inv * prev_x, alpha * raw_y + inv * prev_y


def chaikin_smooth_points(
    points: list[tuple[float, float, float]],
    iterations: int = 1,
    ratio: float = 0.25,
) -> list[tuple[float, float, float]]:
    """Suaviza uma polilinha (x, y, p) via corte de cantos de Chaikin preservando as extremidades."""
    if iterations <= 0 or len(points) < 3:
        return list(points)
    cut = max(0.0, min(0.5, float(ratio)))
    if cut <= 0.0:
        return list(points)
    inv = 1.0 - cut
    pts = list(points)
    for _ in range(iterations):
        if len(pts) < 3:
            break
        nxt: list[tuple[float, float, float]] = [pts[0]]
        for (x0, y0, p0), (x1, y1, p1) in zip(pts, pts[1:]):
            nxt.append((inv * x0 + cut * x1, inv * y0 + cut * y1, inv * p0 + cut * p1))
            nxt.append((cut * x0 + inv * x1, cut * y0 + inv * y1, cut * p0 + inv * p1))
        nxt.append(pts[-1])
        pts = nxt
    return pts


def smooth_stroke_points(
    points: list[tuple[float, float, float]],
    smoothing: float,
    min_distance: float = 0.35,
) -> list[tuple[float, float, float]]:
    """Aplica suavização pós-traço (Laplaciana leve + Chaikin) proporcional a `smoothing` [0, 100]."""
    s = max(0.0, min(100.0, float(smoothing))) / 100.0
    if s <= 0.0 or len(points) < 3:
        return list(points)

    pts = list(points)

    # 1. Suavização Laplaciana preservando extremidades (atenua tremores de alta frequência)
    lap_passes = 1 if s <= 0.35 else (2 if s <= 0.70 else 3)
    weight = 0.50 * s
    inv_w = 1.0 - weight
    for _ in range(lap_passes):
        nxt = [pts[0]]
        for i in range(1, len(pts) - 1):
            px, py, _ = pts[i - 1]
            cx, cy, cp = pts[i]
            nx, ny, _ = pts[i + 1]
            mx = 0.5 * (px + nx)
            my = 0.5 * (py + ny)
            nxt.append((inv_w * cx + weight * mx, inv_w * cy + weight * my, cp))
        nxt.append(pts[-1])
        pts = nxt

    # 2. Subdivisão de Chaikin para arredondar cantos antes de consolidar o QPainterPath
    iterations = 1 if s <= 0.55 else 2
    cut = 0.25 * min(1.0, s / 0.20)
    pts = chaikin_smooth_points(pts, iterations=iterations, ratio=cut)

    # 3. Compactação de pontos redundantes mantendo as extremidades exatas
    if min_distance > 0.0 and len(pts) > 2:
        min_d2 = min_distance * min_distance
        compacted = [pts[0]]
        for pt in pts[1:-1]:
            lx, ly, _ = compacted[-1]
            if (pt[0] - lx) ** 2 + (pt[1] - ly) ** 2 >= min_d2:
                compacted.append(pt)
        compacted.append(pts[-1])
        pts = compacted

    return pts

