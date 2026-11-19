"""Operações de arquivo sobre a pasta de notas (.md), subpastas e imagens."""

from __future__ import annotations

import base64
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QFile

NOTE_SUFFIX = ".md"
DEFAULT_NOTE_NAME = "Sem título"
DEFAULT_FOLDER_NAME = "Nova pasta"
IGNORED_DIRS = {"assets", ".assets", ".git", "__pycache__", "node_modules"}

# Caracteres proibidos em nomes de arquivo (cobre Linux, macOS e Windows).
_INVALID_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_DATA_URL_RE = re.compile(r"^data:image/([a-zA-Z0-9+.-]+);base64,(.+)$", re.DOTALL)


class NoteError(Exception):
    """Erro amigável (mensagem pode ser exibida ao usuário)."""


def natural_key(path: Path) -> list:
    parts = re.split(r"(\d+)", path.stem.casefold())
    return [int(p) if p.isdigit() else p for p in parts]


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def sort_notes(paths: list[Path], sort_by: str = "name", pinned: set[Path] | None = None) -> list[Path]:
    """Ordena notas colocando as fixadas no topo e depois A-Z ('name') ou 'recent'."""
    pinned_set = pinned or set()
    if sort_by == "recent":
        return sorted(
            paths,
            key=lambda p: (0 if p in pinned_set else 1, -_mtime(p), natural_key(p)),
        )
    return sorted(
        paths,
        key=lambda p: (0 if p in pinned_set else 1, natural_key(p)),
    )


def is_ignored_dir(path: Path) -> bool:
    return path.name.startswith(".") or path.name in IGNORED_DIRS


def list_subfolders(folder: Path) -> list[Path]:
    """Lista subpastas diretas (não ocultas e exceto assets/)."""
    try:
        dirs = [
            p for p in folder.iterdir()
            if p.is_dir() and not is_ignored_dir(p)
        ]
    except OSError:
        return []
    return sorted(dirs, key=natural_key)


def iter_all_dirs(folder: Path) -> list[Path]:
    """Retorna a pasta raiz e todas as subpastas válidas recursivamente."""
    result = [folder]
    for sub in list_subfolders(folder):
        result.extend(iter_all_dirs(sub))
    return result


def list_notes(
    folder: Path,
    recursive: bool = True,
    sort_by: str = "name",
    pinned: set[Path] | None = None,
) -> list[Path]:
    """Lista os arquivos .md da pasta (recursivamente ou apenas nível atual)."""
    notes: list[Path] = []
    try:
        for p in folder.iterdir():
            if p.name.startswith("."):
                continue
            if p.is_file() and p.suffix.lower() == NOTE_SUFFIX:
                notes.append(p)
            elif recursive and p.is_dir() and not is_ignored_dir(p):
                notes.extend(list_notes(p, recursive=True, sort_by=sort_by))
    except OSError:
        return []
    return sort_notes(notes, sort_by=sort_by, pinned=pinned)


def search_notes(folder: Path, query: str) -> set[Path]:
    """Retorna o conjunto de notas cujo título, caminho relativo ou conteúdo contém `query`."""
    q = query.strip().casefold()
    all_notes = list_notes(folder, recursive=True)
    if not q:
        return set(all_notes)
    matches: set[Path] = set()
    for note in all_notes:
        try:
            rel = str(note.relative_to(folder).with_suffix("")).casefold()
        except ValueError:
            rel = note.stem.casefold()
        if q in rel:
            matches.add(note)
            continue
        try:
            if q in read_note(note).casefold():
                matches.add(note)
        except OSError:
            pass
    return matches


def read_note(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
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


def validate_name(name: str, is_dir: bool = False) -> str:
    """Normaliza o nome digitado pelo usuário."""
    name = name.strip()
    if not is_dir and name.lower().endswith(NOTE_SUFFIX):
        name = name[: -len(NOTE_SUFFIX)].rstrip()
    if not name:
        raise NoteError("O nome não pode ficar vazio.")
    if name in {".", ".."} or name.startswith("."):
        raise NoteError("O nome não pode começar com ponto.")
    if is_dir and name in IGNORED_DIRS:
        raise NoteError(f'O nome "{name}" é reservado.')
    if _INVALID_CHARS.search(name):
        raise NoteError('O nome não pode conter: \\ / : * ? " < > |')
    if len(name) > 200:
        raise NoteError("O nome é longo demais.")
    return name


def unique_path(folder: Path, base: str, suffix: str = NOTE_SUFFIX) -> Path:
    candidate = folder / f"{base}{suffix}"
    n = 2
    while candidate.exists():
        candidate = folder / f"{base} {n}{suffix}"
        n += 1
    return candidate


def create_note(folder: Path, name: str | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    base = validate_name(name) if name else DEFAULT_NOTE_NAME
    path = unique_path(folder, base, NOTE_SUFFIX)
    path.write_text("", encoding="utf-8")
    return path


def create_subfolder(parent: Path, name: str | None = None) -> Path:
    base = validate_name(name, is_dir=True) if name else DEFAULT_FOLDER_NAME
    path = unique_path(parent, base, suffix="")
    path.mkdir(parents=True, exist_ok=False)
    return path


def rename_note(path: Path, new_name: str) -> Path:
    is_dir = path.is_dir()
    name = validate_name(new_name, is_dir=is_dir)
    target = path.with_name(name if is_dir else f"{name}{NOTE_SUFFIX}")
    if target == path:
        return path
    same_file = target.exists() and path.exists() and os.path.samefile(target, path)
    if target.exists() and not same_file:
        kind = "uma pasta" if is_dir else "uma nota"
        raise NoteError(f'Já existe {kind} chamada "{name}".')
    os.replace(path, target)
    return target


def delete_note(path: Path) -> None:
    """Move nota ou subpasta para a lixeira do sistema; fallback para remoção direta."""
    if not path.exists():
        return
    ok = QFile.moveToTrash(str(path))
    if isinstance(ok, tuple):
        ok = ok[0]
    if not ok and path.exists():
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()


def save_image(base_dir: Path, data_url: str, hint_name: str = "") -> str:
    """Salva uma imagem (data URL base64) em `<base_dir>/assets/` e retorna o caminho relativo."""
    match = _DATA_URL_RE.match(data_url.strip())
    if not match:
        raise NoteError("Formato de imagem inválido.")
    fmt, b64_data = match.groups()
    ext_map = {"jpeg": "jpg", "svg+xml": "svg", "webp": "webp", "gif": "gif", "png": "png"}
    ext = ext_map.get(fmt.lower(), "png")

    assets_dir = base_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    stem = f"img-{stamp}"
    target = unique_path(assets_dir, stem, suffix=f".{ext}")
    raw = base64.b64decode(b64_data)
    target.write_bytes(raw)
    return f"assets/{target.name}"
