"""Motor seguro de avaliação de expressões e conversão de bases para a Mini Calculadora."""

from __future__ import annotations

import ast
import math
import re
from dataclasses import dataclass
from typing import Callable

MAX_EXPRESSION_LENGTH = 256
MAX_AST_NODES = 128
MAX_INT_BITS = 1024
MAX_SHIFT = 256
MAX_EXPONENT = 1024


class CalcError(ValueError):
    """Erro controlado de sintaxe, domínio ou segurança ao avaliar expressões."""


@dataclass(frozen=True)
class CalcResult:
    """Resultado avaliado de uma expressão matemática ou bitwise."""

    expression: str
    value: int | float
    formatted: str
    is_integer: bool
    bin_str: str | None = None
    hex_str: str | None = None


_KEYWORD_OPS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bXOR\b", re.IGNORECASE), "^"),
    (re.compile(r"\bAND\b", re.IGNORECASE), "&"),
    (re.compile(r"\bOR\b", re.IGNORECASE), "|"),
    (re.compile(r"\bNOT\b", re.IGNORECASE), "~"),
    (re.compile(r"\bMOD\b", re.IGNORECASE), "%"),
)

_SAFE_FUNCTIONS: dict[str, Callable[[int | float], int | float]] = {
    "abs": abs,
    "sqrt": math.sqrt,
    "log2": math.log2,
    "log10": math.log10,
    "floor": math.floor,
    "ceil": math.ceil,
}

_SAFE_CONSTANTS: dict[str, float] = {
    "pi": math.pi,
}


def normalize_expression(expression: str) -> str:
    """Normaliza símbolos visuais e palavras-chave bitwise para sintaxe AST Python."""
    text = expression.strip()
    if not text:
        raise CalcError("Expressão vazia")
    if len(text) > MAX_EXPRESSION_LENGTH:
        raise CalcError("Expressão muito longa")

    # Normaliza símbolos tipográficos e separador decimal brasileiro
    text = (
        text.replace("×", "*")
        .replace("·", "*")
        .replace("÷", "/")
        .replace("−", "-")
        .replace("–", "-")
        .replace(",", ".")
    )

    # Converte '^' em exponenciação ('**') antes de mapear 'XOR' para '^'
    text = text.replace("^", "**")

    for pattern, replacement in _KEYWORD_OPS:
        text = pattern.sub(replacement, text)

    return text


def format_bases(value: int) -> tuple[str, str]:
    """Formata um inteiro em representações BIN e HEX diretamente copiáveis."""
    if value < 0:
        mag = abs(value)
        return f"-0b{mag:b}", f"-0x{mag:X}"
    return f"0b{value:b}", f"0x{value:X}"


def format_number(value: int | float) -> str:
    """Formata o valor numérico principal de forma limpa e legível."""
    if isinstance(value, int):
        return str(value)
    if value == 0.0:
        return "0"
    # Evita ruído binário de ponto flutuante (ex: 0.1 + 0.2 -> 0.3)
    rendered = f"{value:.12g}"
    if rendered == "-0":
        return "0"
    return rendered


def _check_int_bounds(value: int) -> int:
    if value.bit_length() > MAX_INT_BITS:
        raise CalcError("Valor fora do limite")
    return value


def _normalize_number(value: int | float | complex) -> int | float:
    if isinstance(value, bool):
        raise CalcError("Operação não suportada")
    if isinstance(value, complex):
        raise CalcError("Resultado complexo não suportado")
    if isinstance(value, int):
        return _check_int_bounds(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise CalcError("Valor fora do limite")
        if value == 0.0:
            return 0
        if value.is_integer():
            return _check_int_bounds(int(value))
        return value
    raise CalcError("Operação não suportada")


def _require_int(value: int | float) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise CalcError("Operação bitwise requer inteiros")
    return value


def _eval_node(node: ast.AST) -> int | float:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)

    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise CalcError("Literal não suportado")
        return _normalize_number(node.value)

    if isinstance(node, ast.Name):
        key = node.id.lower()
        if key in _SAFE_CONSTANTS:
            return _SAFE_CONSTANTS[key]
        raise CalcError(f"Símbolo não suportado: {node.id}")

    if isinstance(node, ast.UnaryOp):
        operand = _eval_node(node.operand)
        if isinstance(node.op, ast.UAdd):
            return _normalize_number(+operand)
        if isinstance(node.op, ast.USub):
            return _normalize_number(-operand)
        if isinstance(node.op, ast.Invert):
            return _check_int_bounds(~_require_int(operand))
        raise CalcError("Operador unário não suportado")

    if isinstance(node, ast.BinOp):
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        op = node.op

        if isinstance(op, ast.Add):
            return _normalize_number(left + right)
        if isinstance(op, ast.Sub):
            return _normalize_number(left - right)
        if isinstance(op, ast.Mult):
            if isinstance(left, int) and isinstance(right, int):
                if left != 0 and right != 0 and (left.bit_length() + right.bit_length()) > MAX_INT_BITS + 2:
                    raise CalcError("Valor fora do limite")
            return _normalize_number(left * right)
        if isinstance(op, ast.Div):
            if right == 0:
                raise CalcError("Divisão por zero")
            if isinstance(left, int) and isinstance(right, int) and left % right == 0:
                return _check_int_bounds(left // right)
            return _normalize_number(left / right)
        if isinstance(op, ast.FloorDiv):
            if right == 0:
                raise CalcError("Divisão por zero")
            return _normalize_number(left // right)
        if isinstance(op, ast.Mod):
            if right == 0:
                raise CalcError("Divisão por zero")
            return _normalize_number(left % right)
        if isinstance(op, ast.Pow):
            if left == 0 and right < 0:
                raise CalcError("Divisão por zero")
            if abs(right) > MAX_EXPONENT:
                raise CalcError("Expoente muito grande")
            if isinstance(left, int) and isinstance(right, int) and right >= 0:
                if abs(left) > 1 and right * max(1, abs(left).bit_length() - 1) > MAX_INT_BITS:
                    raise CalcError("Valor fora do limite")
            try:
                res = left ** right
            except OverflowError as exc:
                raise CalcError("Valor fora do limite") from exc
            return _normalize_number(res)
        if isinstance(op, ast.BitAnd):
            return _check_int_bounds(_require_int(left) & _require_int(right))
        if isinstance(op, ast.BitOr):
            return _check_int_bounds(_require_int(left) | _require_int(right))
        if isinstance(op, ast.BitXor):
            return _check_int_bounds(_require_int(left) ^ _require_int(right))
        if isinstance(op, ast.LShift):
            l_int = _require_int(left)
            r_int = _require_int(right)
            if r_int < 0:
                raise CalcError("Deslocamento negativo")
            if r_int > MAX_SHIFT or (l_int != 0 and l_int.bit_length() + r_int > MAX_INT_BITS):
                raise CalcError("Valor fora do limite")
            return _check_int_bounds(l_int << r_int)
        if isinstance(op, ast.RShift):
            l_int = _require_int(left)
            r_int = _require_int(right)
            if r_int < 0:
                raise CalcError("Deslocamento negativo")
            if r_int > MAX_SHIFT:
                raise CalcError("Valor fora do limite")
            return _check_int_bounds(l_int >> r_int)

        raise CalcError("Operador não suportado")

    if isinstance(node, ast.Call):
        if (
            not isinstance(node.func, ast.Name)
            or node.keywords
            or len(node.args) != 1
        ):
            raise CalcError("Chamada não suportada")
        fn = _SAFE_FUNCTIONS.get(node.func.id.lower())
        if fn is None:
            raise CalcError(f"Função não suportada: {node.func.id}")
        arg = _eval_node(node.args[0])
        try:
            return _normalize_number(fn(arg))
        except (ValueError, OverflowError) as exc:
            raise CalcError("Domínio matemático inválido") from exc

    raise CalcError("Expressão não suportada")


def evaluate_expression(expression: str) -> CalcResult:
    """Avalia uma expressão matemática/computacional de forma segura via AST."""
    normalized = normalize_expression(expression)
    try:
        tree = ast.parse(normalized, mode="eval")
    except SyntaxError as exc:
        raise CalcError("Expressão inválida") from exc

    if sum(1 for _ in ast.walk(tree)) > MAX_AST_NODES:
        raise CalcError("Expressão muito complexa")

    value = _eval_node(tree)
    is_int = isinstance(value, int)
    bin_str: str | None = None
    hex_str: str | None = None
    if is_int:
        bin_str, hex_str = format_bases(value)

    return CalcResult(
        expression=expression.strip(),
        value=value,
        formatted=format_number(value),
        is_integer=is_int,
        bin_str=bin_str,
        hex_str=hex_str,
    )
