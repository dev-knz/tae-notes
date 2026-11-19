"""Janela principal: barra lateral + editor, busca local, subpastas, auto-save e preferências."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import (
    QByteArray,
    QEasingCurve,
    QEvent,
    QFileSystemWatcher,
    QSettings,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
)
from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import __app_name__, icons, storage, theme
from .editor import EditorView
from .sidebar import Sidebar

DEFAULT_SIDEBAR_WIDTH = 250
DEFAULT_FOLDER = Path.home() / "Notas"


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.settings = QSettings()
        self.folder: Path | None = None
        self.current: Path | None = None
        self.theme_name = self.settings.value("theme", theme.LIGHT, str)
        self.sort_by = self.settings.value("sortOrder", "name", str)
        self.pinned: set[Path] = self._load_pinned()
        self._closing = False
        self._editor_loaded_once = False
        self._sidebar_width = int(self.settings.value("sidebarWidth", DEFAULT_SIDEBAR_WIDTH))
        self._sidebar_anim: QVariantAnimation | None = None
        self._open_request = 0

        self.setWindowTitle(__app_name__)
        self.setMinimumSize(QSize(640, 420))

        self._build_ui()
        self._build_shortcuts()
        self._apply_theme()

        # Observa a pasta e subpastas para refletir mudanças externas na árvore.
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(lambda _p: self._refresh_timer.start())
        self._refresh_timer = QTimer(self, singleShot=True, interval=200)
        self._refresh_timer.timeout.connect(self._refresh_list)

        self._restore_geometry()

    # ------------------------------------------------------------------ #
    # Construção da interface                                            #
    # ------------------------------------------------------------------ #

    def _build_ui(self) -> None:
        self.sidebar = Sidebar()
        self.sidebar.set_sort_order(self.sort_by)
        self.sidebar.set_pinned(self.pinned)
        self.sidebar.noteActivated.connect(self.open_note)
        self.sidebar.newNoteRequested.connect(self.new_note)
        self.sidebar.newFolderRequested.connect(self.new_subfolder)
        self.sidebar.renameRequested.connect(self.rename_note)
        self.sidebar.renameFinished.connect(self._after_rename_editing)
        self.sidebar.deleteRequested.connect(self.delete_note)
        self.sidebar.pinToggleRequested.connect(self.toggle_pin)
        self.sidebar.sortOrderChanged.connect(self._on_sort_order_changed)
        self.sidebar.chooseFolderRequested.connect(self.choose_folder)
        self.sidebar.themeToggleRequested.connect(self.toggle_theme)

        # Barra superior discreta (botão da lateral + título + barra Ctrl+F)
        self.toggle_btn = QToolButton()
        self.toggle_btn.setIconSize(QSize(17, 17))
        self.toggle_btn.setToolTip("Mostrar/ocultar barra lateral  (Ctrl+\\)")
        self.toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_btn.clicked.connect(self.toggle_sidebar)

        self.title_label = QLabel("")
        self.title_label.setObjectName("TitleLabel")

        # Barra de busca local na nota aberta (Ctrl+F)
        self.find_bar = QFrame()
        self.find_bar.setObjectName("FindBar")
        self.find_bar.hide()

        self.find_input = QLineEdit()
        self.find_input.setObjectName("FindInput")
        self.find_input.setPlaceholderText("Buscar na nota…")
        self.find_input.setFixedWidth(180)
        self.find_input.textChanged.connect(lambda text: self.editor.find_in_page(text, False))
        self.find_input.installEventFilter(self)

        self.find_prev_btn = QToolButton()
        self.find_prev_btn.setIconSize(QSize(14, 14))
        self.find_prev_btn.setToolTip("Anterior  (Shift+Enter)")
        self.find_prev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.find_prev_btn.clicked.connect(lambda: self._find_step(backward=True))

        self.find_next_btn = QToolButton()
        self.find_next_btn.setIconSize(QSize(14, 14))
        self.find_next_btn.setToolTip("Próximo  (Enter)")
        self.find_next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.find_next_btn.clicked.connect(lambda: self._find_step(backward=False))

        self.find_close_btn = QToolButton()
        self.find_close_btn.setIconSize(QSize(14, 14))
        self.find_close_btn.setToolTip("Fechar busca  (Esc)")
        self.find_close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.find_close_btn.clicked.connect(self.close_find_bar)

        find_layout = QHBoxLayout(self.find_bar)
        find_layout.setContentsMargins(6, 2, 4, 2)
        find_layout.setSpacing(2)
        find_layout.addWidget(self.find_input)
        find_layout.addWidget(self.find_prev_btn)
        find_layout.addWidget(self.find_next_btn)
        find_layout.addWidget(self.find_close_btn)

        topbar = QFrame()
        topbar.setObjectName("TopBar")
        top_layout = QHBoxLayout(topbar)
        top_layout.setContentsMargins(8, 6, 12, 0)
        top_layout.setSpacing(8)
        top_layout.addWidget(self.toggle_btn)
        top_layout.addWidget(self.title_label, 1)
        top_layout.addWidget(self.find_bar)

        self.editor = EditorView()
        self.editor.saveRequested.connect(self._on_save_requested)
        self.editor.imagePasteRequested.connect(self._on_image_pasted)
        self.editor.ready.connect(self._on_editor_ready)

        right = QWidget()
        right.setObjectName("Central")
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        right_layout.addWidget(topbar)
        right_layout.addWidget(self.editor, 1)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setHandleWidth(1)
        self.splitter.setChildrenCollapsible(True)
        self.splitter.addWidget(self.sidebar)
        self.splitter.addWidget(right)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setCollapsible(1, False)
        self.splitter.splitterMoved.connect(self._on_splitter_moved)

        self.setCentralWidget(self.splitter)

    def _build_shortcuts(self) -> None:
        def sc(keys, slot):
            for key in keys if isinstance(keys, (list, tuple)) else [keys]:
                s = QShortcut(QKeySequence(key), self)
                s.setContext(Qt.ShortcutContext.WindowShortcut)
                s.activated.connect(slot)

        sc(QKeySequence.StandardKey.New, self.new_note)
        sc("Ctrl+Shift+N", self.new_subfolder)
        sc(QKeySequence.StandardKey.Open, self.choose_folder)
        sc(QKeySequence.StandardKey.Save, self.save_now)
        sc(QKeySequence.StandardKey.Find, self.open_find_bar)
        sc("Ctrl+P", self.focus_sidebar_search)
        sc(["Ctrl+\\", "Ctrl+Shift+B"], self.toggle_sidebar)
        sc("Ctrl+Shift+L", self.toggle_theme)
        sc("F2", self._rename_current)
        sc(["Ctrl+=", "Ctrl++"], lambda: self._zoom(+0.1))
        sc("Ctrl+-", lambda: self._zoom(-0.1))
        sc("Ctrl+0", lambda: self._zoom(None))

    # ------------------------------------------------------------------ #
    # Inicialização                                                      #
    # ------------------------------------------------------------------ #

    def start(self) -> None:
        """Chamado após a janela aparecer: carrega a pasta salva ou pergunta."""
        saved = self.settings.value("folder", "", str)
        folder = Path(saved) if saved else None
        if folder is None or not folder.is_dir():
            folder = self._ask_folder(first_run=True) or DEFAULT_FOLDER
        self.set_folder(folder)

    def _restore_geometry(self) -> None:
        geometry = self.settings.value("geometry")
        if isinstance(geometry, QByteArray) and not geometry.isEmpty():
            self.restoreGeometry(geometry)
        else:
            self.resize(1180, 760)
        visible = self.settings.value("sidebarVisible", True, bool)
        self.splitter.setSizes([self._sidebar_width if visible else 0, 1000])
        self._update_toggle_icon()
        zoom = float(self.settings.value("zoom", 1.0))
        self.editor.setZoomFactor(zoom)

    def _load_pinned(self) -> set[Path]:
        raw = self.settings.value("pinnedNotes", [], list)
        if not isinstance(raw, list):
            return set()
        return {Path(p) for p in raw if isinstance(p, str) and p}

    def _save_pinned(self) -> None:
        self.settings.setValue("pinnedNotes", sorted(str(p) for p in self.pinned))

    # ------------------------------------------------------------------ #
    # Busca rápida (Ctrl+P) e Busca na nota (Ctrl+F)                     #
    # ------------------------------------------------------------------ #

    def focus_sidebar_search(self) -> None:
        self._ensure_sidebar_visible()
        self.sidebar.focus_search()

    def open_find_bar(self) -> None:
        self.find_bar.show()
        self.find_input.setFocus()
        self.find_input.selectAll()
        if self.find_input.text():
            self.editor.find_in_page(self.find_input.text(), backward=False)

    def close_find_bar(self) -> None:
        self.find_bar.hide()
        self.editor.find_in_page("")
        if self.current:
            self.editor.focus_editor()

    def _find_step(self, backward: bool = False) -> None:
        text = self.find_input.text()
        if text:
            self.editor.find_in_page(text, backward=backward)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.find_input and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Escape:
                self.close_find_bar()
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                backward = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                self._find_step(backward=backward)
                return True
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------ #
    # Pasta                                                              #
    # ------------------------------------------------------------------ #

    def _ask_folder(self, first_run: bool = False) -> Path | None:
        title = "Escolha a pasta das suas notas" if first_run else "Escolher pasta de notas"
        start = str(self.folder or Path.home())
        chosen = QFileDialog.getExistingDirectory(self, title, start)
        return Path(chosen) if chosen else None

    def choose_folder(self) -> None:
        folder = self._ask_folder()
        if folder and folder != self.folder:
            self._flush_then(lambda: self.set_folder(folder))

    def _sync_watcher(self) -> None:
        if self._watcher.directories():
            self._watcher.removePaths(self._watcher.directories())
        if self.folder and self.folder.is_dir():
            dirs = [str(d) for d in storage.iter_all_dirs(self.folder)]
            if dirs:
                self._watcher.addPaths(dirs)

    def set_folder(self, folder: Path) -> None:
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, __app_name__, f"Não foi possível usar a pasta:\n{exc}")
            return

        self.folder = folder
        self.current = None
        self._sync_watcher()
        self.settings.setValue("folder", str(folder))
        self.sidebar.set_folder(folder)
        self.editor.set_base_dir(folder)
        self.setWindowTitle(f"{folder.name} — {__app_name__}")

        notes = storage.list_notes(folder, sort_by=self.sort_by, pinned=self.pinned)
        self.sidebar.set_notes(notes, None)

        last = self.settings.value("lastNote", "", str)
        target = Path(last) if last else None
        if target not in notes:
            target = notes[0] if notes else None
        if target:
            self._load(target)
        else:
            self._show_empty()

    def _refresh_list(self) -> None:
        if not self.folder:
            return
        if not self.folder.is_dir():
            self._show_empty("A pasta de notas não está mais disponível")
            self.sidebar.set_notes([], None)
            return
        self._sync_watcher()
        notes = storage.list_notes(self.folder, sort_by=self.sort_by, pinned=self.pinned)
        if self.current and self.current not in notes:
            self._show_empty()
        self.sidebar.set_notes(notes, self.current)

    # ------------------------------------------------------------------ #
    # Abertura e salvamento                                              #
    # ------------------------------------------------------------------ #

    def _flush_then(self, continuation) -> None:
        """Salva o que estiver pendente no editor e então continua."""

        def done(result: dict | None) -> None:
            if result:
                self._write(Path(result["id"]), result["markdown"])
            continuation()

        self.editor.flush(done)

    def open_note(self, path: Path, focus: bool = False) -> None:
        if path == self.current or path.is_dir():
            return
        self._open_request += 1
        request = self._open_request

        def go() -> None:
            if request == self._open_request:
                self._load(path, focus)

        self._flush_then(go)

    def _format_title(self, path: Path) -> str:
        if self.folder and path.is_relative_to(self.folder):
            rel = path.relative_to(self.folder).with_suffix("")
            return " / ".join(rel.parts)
        return path.stem

    def _load(self, path: Path, focus: bool = False) -> None:
        try:
            text = storage.read_note(path)
        except OSError as exc:
            QMessageBox.warning(self, __app_name__, f"Não foi possível abrir a nota:\n{exc}")
            self._refresh_list()
            return
        self.current = path
        self.sidebar.select(path)
        self.title_label.setText(self._format_title(path))
        self.editor.load_document(path, text, focus)
        self.settings.setValue("lastNote", str(path))

    def _show_empty(self, message: str | None = None) -> None:
        self.current = None
        self.title_label.setText("")
        self.sidebar.select(None)
        self.editor.show_empty(message)

    def _on_save_requested(self, doc_id: str, markdown: str) -> None:
        self._write(Path(doc_id), markdown)

    def _write(self, path: Path, markdown: str) -> None:
        if not path.exists():
            return
        try:
            changed = storage.write_note(path, markdown)
            if changed and self.sort_by == "recent":
                self.sidebar.set_notes(
                    storage.list_notes(self.folder, sort_by=self.sort_by, pinned=self.pinned),
                    self.current,
                )
        except OSError as exc:
            self.statusBar().showMessage(f"Erro ao salvar “{path.name}”: {exc}", 8000)

    def save_now(self) -> None:
        self._flush_then(lambda: None)

    def _on_editor_ready(self) -> None:
        if self._editor_loaded_once and self.current and self.current.exists():
            self.editor.load_document(self.current, storage.read_note(self.current))
        self._editor_loaded_once = True

    def _on_image_pasted(self, data_url: str, filename: str) -> None:
        if not self.current and not self.folder:
            return
        base_dir = self.current.parent if self.current else self.folder
        try:
            rel_path = storage.save_image(base_dir, data_url, filename)
        except (storage.NoteError, OSError) as exc:
            QMessageBox.warning(self, __app_name__, f"Não foi possível salvar a imagem:\n{exc}")
            return
        alt = Path(filename).stem if filename else "imagem"
        self.editor.insert_image(rel_path, alt)

    # ------------------------------------------------------------------ #
    # Criar / renomear / excluir / fixar / ordenar                       #
    # ------------------------------------------------------------------ #

    def new_note(self, target_dir: Path | None = None) -> None:
        if not self.folder:
            return
        directory = (
            target_dir
            if isinstance(target_dir, Path) and target_dir.is_dir()
            else self.sidebar.target_directory()
        )

        def create() -> None:
            try:
                path = storage.create_note(directory)
            except OSError as exc:
                QMessageBox.warning(self, __app_name__, f"Não foi possível criar a nota:\n{exc}")
                return
            self._open_request += 1
            self.sidebar.set_notes(
                storage.list_notes(self.folder, sort_by=self.sort_by, pinned=self.pinned),
                path,
            )
            self._load(path)
            self._ensure_sidebar_visible()
            self.sidebar.start_rename(path)

        self._flush_then(create)

    def new_subfolder(self, target_dir: Path | None = None) -> None:
        if not self.folder:
            return
        directory = (
            target_dir
            if isinstance(target_dir, Path) and target_dir.is_dir()
            else self.sidebar.target_directory()
        )

        def create_dir() -> None:
            try:
                sub = storage.create_subfolder(directory)
            except (storage.NoteError, OSError) as exc:
                QMessageBox.warning(self, __app_name__, f"Não foi possível criar a pasta:\n{exc}")
                return
            self._sync_watcher()
            self.sidebar.set_notes(
                storage.list_notes(self.folder, sort_by=self.sort_by, pinned=self.pinned),
                self.current,
            )
            self._ensure_sidebar_visible()
            self.sidebar.start_rename(sub)

        self._flush_then(create_dir)

    def toggle_pin(self, path: Path) -> None:
        if path in self.pinned:
            self.pinned.discard(path)
        else:
            self.pinned.add(path)
        self._save_pinned()
        self.sidebar.set_pinned(self.pinned)
        if self.folder:
            self.sidebar.set_notes(
                storage.list_notes(self.folder, sort_by=self.sort_by, pinned=self.pinned),
                self.current,
            )

    def _on_sort_order_changed(self, sort_by: str) -> None:
        self.sort_by = sort_by
        self.settings.setValue("sortOrder", sort_by)

    def _rename_current(self) -> None:
        if self.current and not self.sidebar.is_renaming():
            self._ensure_sidebar_visible()
            self.sidebar.start_rename(self.current)

    def rename_note(self, path: Path, new_name: str) -> None:
        def do_rename() -> None:
            was_dir = path.is_dir()
            try:
                new_path = storage.rename_note(path, new_name)
            except storage.NoteError as exc:
                QMessageBox.information(self, "Renomear", str(exc))
                self._refresh_list()
                return
            except OSError as exc:
                QMessageBox.warning(self, "Renomear", f"Não foi possível renomear:\n{exc}")
                self._refresh_list()
                return

            # Atualiza referências de notas fixadas
            if path in self.pinned:
                self.pinned.discard(path)
                self.pinned.add(new_path)
                self._save_pinned()
                self.sidebar.set_pinned(self.pinned)
            elif was_dir:
                updated_pins: set[Path] = set()
                for p in self.pinned:
                    if p.is_relative_to(path):
                        updated_pins.add(new_path / p.relative_to(path))
                    else:
                        updated_pins.add(p)
                self.pinned = updated_pins
                self._save_pinned()
                self.sidebar.set_pinned(self.pinned)

            if self.current == path:
                self.current = new_path
                self.editor.set_doc_id(new_path)
                self.title_label.setText(self._format_title(new_path))
                self.settings.setValue("lastNote", str(new_path))
            elif was_dir and self.current and self.current.is_relative_to(path):
                rel = self.current.relative_to(path)
                self.current = new_path / rel
                self.editor.set_doc_id(self.current)
                self.editor.set_base_dir(self.current.parent)
                self.title_label.setText(self._format_title(self.current))
                self.settings.setValue("lastNote", str(self.current))

            self._sync_watcher()
            self.sidebar.set_notes(
                storage.list_notes(self.folder, sort_by=self.sort_by, pinned=self.pinned),
                self.current,
            )

        self._flush_then(do_rename)

    def _after_rename_editing(self) -> None:
        if self.current:
            self.editor.focus_editor()

    def delete_note(self, path: Path) -> None:
        is_dir = path.is_dir()
        label = path.name if is_dir else path.stem
        kind = "pasta" if is_dir else "nota"
        box = QMessageBox(self)
        box.setWindowTitle(f"Excluir {kind}")
        box.setIcon(QMessageBox.Icon.NoIcon)
        box.setText(f"Excluir “{label}”?")
        box.setInformativeText(f"A {kind} será movida para a lixeira.")
        delete_btn = box.addButton("Excluir", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(delete_btn)
        box.exec()
        if box.clickedButton() is not delete_btn:
            return

        def do_delete() -> None:
            notes = (
                storage.list_notes(self.folder, sort_by=self.sort_by, pinned=self.pinned)
                if self.folder
                else []
            )
            neighbor = None
            if not is_dir and path in notes:
                i = notes.index(path)
                rest = notes[:i] + notes[i + 1:]
                if rest:
                    neighbor = rest[min(i, len(rest) - 1)]
            try:
                storage.delete_note(path)
            except OSError as exc:
                QMessageBox.warning(self, "Excluir", f"Não foi possível excluir:\n{exc}")
                return

            if path in self.pinned:
                self.pinned.discard(path)
                self._save_pinned()
                self.sidebar.set_pinned(self.pinned)

            was_current = self.current == path or (
                is_dir and self.current is not None and self.current.is_relative_to(path)
            )
            if was_current:
                self.current = None
            self._sync_watcher()
            remaining = storage.list_notes(
                self.folder, sort_by=self.sort_by, pinned=self.pinned
            )
            self.sidebar.set_notes(remaining, self.current)
            if was_current:
                target = neighbor if (neighbor and neighbor.exists()) else (remaining[0] if remaining else None)
                if target:
                    self._load(target)
                else:
                    self._show_empty()

        self._flush_then(do_delete)

    # ------------------------------------------------------------------ #
    # Barra lateral retrátil                                             #
    # ------------------------------------------------------------------ #

    def _sidebar_visible(self) -> bool:
        return self.splitter.sizes()[0] > 0

    def toggle_sidebar(self) -> None:
        self._animate_sidebar(not self._sidebar_visible())

    def _ensure_sidebar_visible(self) -> None:
        if not self._sidebar_visible():
            self._animate_sidebar(True, animated=False)

    def _animate_sidebar(self, show: bool, animated: bool = True) -> None:
        if self._sidebar_anim:
            self._sidebar_anim.stop()
        total = sum(self.splitter.sizes())
        start = self.splitter.sizes()[0]
        end = self._sidebar_width if show else 0
        if show and self.sidebar.minimumWidth() > end:
            end = DEFAULT_SIDEBAR_WIDTH

        def apply(value) -> None:
            w = int(value)
            self.splitter.setSizes([w, max(total - w, 1)])

        if not animated:
            apply(end)
            self._update_toggle_icon()
            return

        self.sidebar.setMinimumWidth(0)
        anim = QVariantAnimation(self)
        anim.setDuration(170)
        anim.setStartValue(float(start))
        anim.setEndValue(float(end))
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(apply)

        def finished() -> None:
            self.sidebar.setMinimumWidth(200)
            apply(end)
            self._update_toggle_icon()
            if not show:
                self.editor.focus_editor()

        anim.finished.connect(finished)
        self._sidebar_anim = anim
        anim.start()

    def _on_splitter_moved(self, pos: int, _index: int) -> None:
        if pos > 0:
            self._sidebar_width = pos
        self._update_toggle_icon()

    def _update_toggle_icon(self) -> None:
        p = theme.palette(self.theme_name)
        self.toggle_btn.setIcon(icons.icon("sidebar", p.muted))
        self.find_prev_btn.setIcon(icons.icon("chevron_up", p.muted))
        self.find_next_btn.setIcon(icons.icon("chevron_down", p.muted))
        self.find_close_btn.setIcon(icons.icon("close", p.muted))

    # ------------------------------------------------------------------ #
    # Tema e zoom                                                        #
    # ------------------------------------------------------------------ #

    def toggle_theme(self) -> None:
        self.theme_name = theme.DARK if self.theme_name == theme.LIGHT else theme.LIGHT
        self.settings.setValue("theme", self.theme_name)
        self._apply_theme()

    def _apply_theme(self) -> None:
        p = theme.palette(self.theme_name)
        app = QApplication.instance()
        app.setPalette(theme.qpalette(p))
        app.setStyleSheet(theme.stylesheet(p))
        self.sidebar.apply_theme(p, self.theme_name == theme.DARK)
        self.editor.set_theme(self.theme_name, p.editor_bg)
        self._update_toggle_icon()

    def _zoom(self, delta: float | None) -> None:
        factor = 1.0 if delta is None else self.editor.zoomFactor() + delta
        factor = round(min(max(factor, 0.6), 2.0), 2)
        self.editor.setZoomFactor(factor)
        self.settings.setValue("zoom", factor)

    # ------------------------------------------------------------------ #
    # Encerramento                                                       #
    # ------------------------------------------------------------------ #

    def _save_ui_state(self) -> None:
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("sidebarVisible", self._sidebar_visible())
        self.settings.setValue("sidebarWidth", self._sidebar_width)
        self.settings.sync()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._closing:
            event.accept()
            return
        event.ignore()
        self._save_ui_state()

        def finish() -> None:
            if self._closing:
                return
            self._closing = True
            self.close()

        self._flush_then(finish)
        QTimer.singleShot(1500, finish)
