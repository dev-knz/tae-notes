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


@dataclass
class Drawing:
    strokes: list[Stroke] = field(default_factory=list)
    background: str = DEFAULT_BACKGROUND


def dumps_document(strokes: list[Stroke], background: str = DEFAULT_BACKGROUND) -> str:
    doc = {
        "formato": FORMAT_NAME,
        "versao": FORMAT_VERSION,
        "fundo": background if background in BACKGROUNDS else DEFAULT_BACKGROUND,
        "tracos": [s.to_dict() for s in strokes],
    }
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
    background = doc.get("fundo", DEFAULT_BACKGROUND)
    if background not in BACKGROUNDS:
        background = DEFAULT_BACKGROUND
    return Drawing(strokes=[Stroke.from_dict(item) for item in raw], background=background)
