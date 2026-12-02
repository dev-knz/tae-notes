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

from .drawing_model import dumps_document

NOTE_SUFFIX = ".md"
DRAW_SUFFIX = ".taedraw"
ITEM_SUFFIXES = (NOTE_SUFFIX, DRAW_SUFFIX)
DEFAULT_DRAWING_NAME = "Desenho sem título"
DEFAULT_NOTE_NAME = "Sem título"
DEFAULT_FOLDER_NAME = "Nova pasta"
IGNORED_DIRS = {"assets", ".assets", ".git", "__pycache__", "node_modules"}

# Caracteres proibidos em nomes de arquivo (cobre Linux, macOS e Windows).
_INVALID_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_DATA_URL_RE = re.compile(r"^data:image/([a-zA-Z0-9+.-]+);base64,(.+)$", re.DOTALL)
_ASSET_REF_RE = re.compile(r"assets/([^\s)\"'<>]+)")

# Cache em memória para busca rápida: Path -> (mtime_ns, tamanho_bytes, texto_casefold)
_SEARCH_CACHE: dict[Path, tuple[int, int, str]] = {}


class NoteError(Exception):
    """Erro amigável (mensagem pode ser exibida ao usuário)."""


def clear_search_cache() -> None:
    """Limpa o cache em memória utilizado pela busca rápida."""
    _SEARCH_CACHE.clear()


def _read_note_casefold_cached(path: Path) -> str:
    """Retorna o conteúdo da nota em casefold usando cache validado por mtime_ns e tamanho."""
    st = path.stat()
    cached = _SEARCH_CACHE.get(path)
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    lowered = read_note(path).casefold()
    if len(_SEARCH_CACHE) > 2048:
        _SEARCH_CACHE.clear()
    _SEARCH_CACHE[path] = (st.st_mtime_ns, st.st_size, lowered)
    return lowered


def natural_key(path: Path) -> list:
    parts = re.split(r"(\d+)", path.stem.casefold())
    return [int(p) if p.isdigit() else p for p in parts]


def is_drawing(path: Path) -> bool:
    return path.suffix.lower() == DRAW_SUFFIX


def _kind_label(path: Path) -> str:
    if path.is_dir():
        return "uma pasta"
    return "um desenho" if is_drawing(path) else "uma nota"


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
            if p.is_file() and p.suffix.lower() in ITEM_SUFFIXES:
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
        if is_drawing(note):
            continue  # desenhos são buscados apenas pelo nome
        try:
            if q in _read_note_casefold_cached(note):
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
        try:
            st = path.stat()
            _SEARCH_CACHE[path] = (st.st_mtime_ns, st.st_size, text.casefold())
        except OSError:
            _SEARCH_CACHE.pop(path, None)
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
    if not is_dir:
        for suffix in ITEM_SUFFIXES:
            if name.lower().endswith(suffix):
                name = name[: -len(suffix)].rstrip()
                break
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


def create_drawing(folder: Path, name: str | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    base = validate_name(name) if name else DEFAULT_DRAWING_NAME
    path = unique_path(folder, base, DRAW_SUFFIX)
    path.write_text(dumps_document([]), encoding="utf-8")
    return path


def create_subfolder(parent: Path, name: str | None = None) -> Path:
    base = validate_name(name, is_dir=True) if name else DEFAULT_FOLDER_NAME
    path = unique_path(parent, base, suffix="")
    path.mkdir(parents=True, exist_ok=False)
    return path


def rename_note(path: Path, new_name: str) -> Path:
    is_dir = path.is_dir()
    name = validate_name(new_name, is_dir=is_dir)
    suffix = path.suffix if path.suffix.lower() in ITEM_SUFFIXES else NOTE_SUFFIX
    target = path.with_name(name if is_dir else f"{name}{suffix}")
    if target == path:
        return path
    same_file = target.exists() and path.exists() and os.path.samefile(target, path)
    if target.exists() and not same_file:
        kind = _kind_label(path)
        raise NoteError(f'Já existe {kind} chamada "{name}".')
    _SEARCH_CACHE.pop(path, None)
    os.replace(path, target)
    return target


def _migrate_note_assets(note_path: Path, old_dir: Path, new_dir: Path) -> None:
    """Migra imagens locais de `old_dir/assets/` para `new_dir/assets/` ao mover uma nota."""
    if old_dir == new_dir:
        return
    old_assets = old_dir / "assets"
    if not old_assets.is_dir():
        return
    try:
        content = read_note(note_path)
    except OSError:
        return
    referenced = set(_ASSET_REF_RE.findall(content))
    if not referenced:
        return

    # Verifica quais assets ainda são usados por outras notas/desenhos em old_dir
    still_used: set[str] = set()
    for sibling in list_notes(old_dir, recursive=False):
        if sibling == note_path or sibling.suffix.lower() not in ITEM_SUFFIXES:
            continue
        try:
            still_used.update(_ASSET_REF_RE.findall(read_note(sibling)))
        except OSError:
            pass

    new_assets = new_dir / "assets"
    for asset_name in referenced:
        src = old_assets / asset_name
        if not src.is_file():
            continue
        new_assets.mkdir(parents=True, exist_ok=True)
        dst = new_assets / asset_name
        if not dst.exists():
            if asset_name in still_used:
                shutil.copy2(src, dst)
            else:
                shutil.move(str(src), str(dst))
        elif asset_name not in still_used:
            try:
                src.unlink()
            except OSError:
                pass


def move_item(path: Path, target_dir: Path) -> Path:
    """Move uma nota (.md), desenho (.taedraw) ou subpasta para `target_dir`, migrando assets se necessário."""
    if not path.exists():
        raise NoteError("O item de origem não existe mais.")
    if not target_dir.is_dir():
        raise NoteError("A pasta de destino não é válida.")

    old_dir = path.parent
    if old_dir == target_dir:
        return path

    is_dir = path.is_dir()
    if is_dir and (target_dir == path or target_dir.is_relative_to(path)):
        raise NoteError("Não é possível mover uma pasta para dentro dela mesma.")

    target = target_dir / path.name
    if target.exists():
        kind = _kind_label(path)
        label = path.name if is_dir else path.stem
        raise NoteError(f'Já existe {kind} chamada "{label}" na pasta de destino.')

    if not is_dir and path.suffix.lower() in ITEM_SUFFIXES:
        _migrate_note_assets(path, old_dir, target_dir)

    _SEARCH_CACHE.pop(path, None)
    shutil.move(str(path), str(target))
    return target


def delete_note(path: Path) -> None:
    """Move nota ou subpasta para a lixeira do sistema; fallback para remoção direta."""
    if not path.exists():
        return
    _SEARCH_CACHE.pop(path, None)
    ok = QFile.moveToTrash(str(path))
    if isinstance(ok, tuple):
        ok = ok[0]
    if not ok and path.exists():
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()


IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg"}


def save_image_bytes(base_dir: Path, raw: bytes, ext: str = "png") -> str:
    """Salva bytes de imagem em `<base_dir>/assets/` e retorna o caminho relativo."""
    clean_ext = ext.lstrip(".").lower() or "png"
    if clean_ext == "jpeg":
        clean_ext = "jpg"
    assets_dir = base_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    stem = f"img-{stamp}"
    target = unique_path(assets_dir, stem, suffix=f".{clean_ext}")
    target.write_bytes(raw)
    return f"assets/{target.name}"


def copy_image_file(base_dir: Path, src_path: Path) -> str:
    """Copia um arquivo de imagem externo para `<base_dir>/assets/` e retorna o caminho relativo."""
    if not src_path.is_file():
        raise NoteError("Arquivo de imagem não encontrado.")
    suffix = src_path.suffix.lower()
    if suffix not in IMAGE_SUFFIXES:
        raise NoteError("Formato de imagem não suportado.")
    return save_image_bytes(base_dir, src_path.read_bytes(), ext=suffix.lstrip("."))


def save_image(base_dir: Path, data_url: str, hint_name: str = "") -> str:
    """Salva uma imagem (data URL base64) em `<base_dir>/assets/` e retorna o caminho relativo."""
    match = _DATA_URL_RE.match(data_url.strip())
    if not match:
        raise NoteError("Formato de imagem inválido.")
    fmt, b64_data = match.groups()
    ext_map = {"jpeg": "jpg", "svg+xml": "svg", "webp": "webp", "gif": "gif", "png": "png"}
    ext = ext_map.get(fmt.lower(), "png")
    raw = base64.b64decode(b64_data)
    return save_image_bytes(base_dir, raw, ext=ext)


def clean_orphan_assets(root_folder: Path) -> list[Path]:
    """Move para a lixeira imagens em `assets/` que não são referenciadas por nenhuma nota ou desenho."""
    if not root_folder.is_dir():
        return []

    referenced_names: set[str] = set()
    for note in list_notes(root_folder, recursive=True):
        if note.suffix.lower() not in ITEM_SUFFIXES:
            continue
        try:
            content = read_note(note)
        except OSError:
            continue
        for match in _ASSET_REF_RE.findall(content):
            referenced_names.add(Path(match).name)

    removed: list[Path] = []
    for directory in iter_all_dirs(root_folder):
        assets_dir = directory / "assets"
        if not assets_dir.is_dir():
            continue
        try:
            entries = sorted(assets_dir.iterdir(), key=natural_key)
        except OSError:
            continue
        for asset in entries:
            if asset.name.startswith(".") or not asset.is_file():
                continue
            if asset.name not in referenced_names:
                delete_note(asset)
                removed.append(asset)
        try:
            if assets_dir.is_dir() and not any(assets_dir.iterdir()):
                assets_dir.rmdir()
        except OSError:
            pass

    return removed
