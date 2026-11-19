"""Operações de arquivo sobre a pasta de notas (.md)."""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from PySide6.QtCore import QFile

NOTE_SUFFIX = ".md"
DEFAULT_NOTE_NAME = "Sem título"

# Caracteres proibidos em nomes de arquivo (cobre Linux, macOS e Windows).
_INVALID_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


class NoteError(Exception):
    """Erro amigável (mensagem pode ser exibida ao usuário)."""


def _natural_key(path: Path) -> list:
    parts = re.split(r"(\d+)", path.stem.casefold())
    return [int(p) if p.isdigit() else p for p in parts]


def list_notes(folder: Path) -> list[Path]:
    """Lista os arquivos .md (não recursivo), em ordem natural/alfabética."""
    try:
        entries = [
            p for p in folder.iterdir()
            if p.is_file() and p.suffix.lower() == NOTE_SUFFIX and not p.name.startswith(".")
        ]
    except OSError:
        return []
    return sorted(entries, key=_natural_key)


def read_note(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        # Arquivo com outra codificação: lê sem quebrar o app.
        return path.read_text(encoding="latin-1")


def write_note(path: Path, text: str) -> bool:
    """Grava de forma atômica. Retorna False se o conteúdo já era igual."""
    try:
        if path.exists() and path.read_text(encoding="utf-8") == text:
            return False
    except (OSError, UnicodeDecodeError):
        pass

    fd, tmp = tempfile.mkstemp(prefix=".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o777)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return True


def validate_name(name: str) -> str:
    """Normaliza o nome digitado pelo usuário (sem extensão)."""
    name = name.strip()
    if name.lower().endswith(NOTE_SUFFIX):
        name = name[: -len(NOTE_SUFFIX)].rstrip()
    if not name:
        raise NoteError("O nome não pode ficar vazio.")
    if name in {".", ".."} or name.startswith("."):
        raise NoteError("O nome não pode começar com ponto.")
    if _INVALID_CHARS.search(name):
        raise NoteError('O nome não pode conter: \\ / : * ? " < > |')
    if len(name) > 200:
        raise NoteError("O nome é longo demais.")
    return name


def unique_path(folder: Path, base: str) -> Path:
    candidate = folder / f"{base}{NOTE_SUFFIX}"
    n = 2
    while candidate.exists():
        candidate = folder / f"{base} {n}{NOTE_SUFFIX}"
        n += 1
    return candidate


def create_note(folder: Path, name: str | None = None) -> Path:
    base = validate_name(name) if name else DEFAULT_NOTE_NAME
    path = unique_path(folder, base)
    path.write_text("", encoding="utf-8")
    return path


def rename_note(path: Path, new_name: str) -> Path:
    name = validate_name(new_name)
    target = path.with_name(f"{name}{NOTE_SUFFIX}")
    if target == path:
        return path
    # Permite trocar apenas maiúsculas/minúsculas em sistemas case-insensitive.
    same_file = target.exists() and path.exists() and os.path.samefile(target, path)
    if target.exists() and not same_file:
        raise NoteError(f'Já existe uma nota chamada "{name}".')
    os.replace(path, target)
    return target


def delete_note(path: Path) -> None:
    """Move para a lixeira do sistema; se não for possível, exclui de vez."""
    if not path.exists():
        return
    ok = QFile.moveToTrash(str(path))
    if isinstance(ok, tuple):
        ok = ok[0]
    if not ok and path.exists():
        path.unlink()
