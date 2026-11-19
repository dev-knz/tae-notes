"""Janela principal: barra lateral + editor, auto-save e preferências."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import (
    QByteArray,
    QEasingCurve,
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

        # Observa a pasta para refletir mudanças externas na lista.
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
        self.sidebar.noteActivated.connect(self.open_note)
        self.sidebar.newNoteRequested.connect(self.new_note)
        self.sidebar.renameRequested.connect(self.rename_note)
        self.sidebar.renameFinished.connect(self._after_rename_editing)
        self.sidebar.deleteRequested.connect(self.delete_note)
        self.sidebar.chooseFolderRequested.connect(self.choose_folder)
        self.sidebar.themeToggleRequested.connect(self.toggle_theme)

        # Barra superior discreta (botão da lateral + título)
        self.toggle_btn = QToolButton()
        self.toggle_btn.setIconSize(QSize(17, 17))
        self.toggle_btn.setToolTip("Mostrar/ocultar barra lateral  (Ctrl+\\)")
        self.toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_btn.clicked.connect(self.toggle_sidebar)

        self.title_label = QLabel("")
        self.title_label.setObjectName("TitleLabel")

        topbar = QFrame()
        topbar.setObjectName("TopBar")
        top_layout = QHBoxLayout(topbar)
        top_layout.setContentsMargins(8, 6, 12, 0)
        top_layout.setSpacing(8)
        top_layout.addWidget(self.toggle_btn)
        top_layout.addWidget(self.title_label, 1)

        self.editor = EditorView()
        self.editor.saveRequested.connect(self._on_save_requested)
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
        sc(QKeySequence.StandardKey.Open, self.choose_folder)
        sc(QKeySequence.StandardKey.Save, self.save_now)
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

    def set_folder(self, folder: Path) -> None:
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, __app_name__, f"Não foi possível usar a pasta:\n{exc}")
            return

        if self._watcher.directories():
            self._watcher.removePaths(self._watcher.directories())
        self._watcher.addPath(str(folder))

        self.folder = folder
        self.current = None
        self.settings.setValue("folder", str(folder))
        self.sidebar.set_folder(folder)
        self.editor.set_base_dir(folder)
        self.setWindowTitle(f"{folder.name} — {__app_name__}")

        notes = storage.list_notes(folder)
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
        notes = storage.list_notes(self.folder)
        if self.current and self.current not in notes:
            # A nota aberta foi removida/renomeada fora do app.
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
        if path == self.current:
            return
        self._open_request += 1
        request = self._open_request

        def go() -> None:
            # Ignora pedidos superados por cliques mais recentes.
            if request == self._open_request:
                self._load(path, focus)

        self._flush_then(go)

    def _load(self, path: Path, focus: bool = False) -> None:
        try:
            text = storage.read_note(path)
        except OSError as exc:
            QMessageBox.warning(self, __app_name__, f"Não foi possível abrir a nota:\n{exc}")
            self._refresh_list()
            return
        self.current = path
        self.sidebar.select(path)
        self.title_label.setText(path.stem)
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
        # Não recria notas que foram excluídas/renomeadas nesse meio-tempo.
        if not path.exists():
            return
        try:
            storage.write_note(path, markdown)
        except OSError as exc:
            self.statusBar().showMessage(f"Erro ao salvar “{path.name}”: {exc}", 8000)

    def save_now(self) -> None:
        self._flush_then(lambda: None)

    def _on_editor_ready(self) -> None:
        # Se a página do editor foi recarregada (ex.: falha do renderizador),
        # reabre a nota atual a partir do disco.
        if self._editor_loaded_once and self.current and self.current.exists():
            self.editor.load_document(self.current, storage.read_note(self.current))
        self._editor_loaded_once = True

    # ------------------------------------------------------------------ #
    # Criar / renomear / excluir                                         #
    # ------------------------------------------------------------------ #

    def new_note(self) -> None:
        if not self.folder:
            return

        def create() -> None:
            try:
                path = storage.create_note(self.folder)
            except OSError as exc:
                QMessageBox.warning(self, __app_name__, f"Não foi possível criar a nota:\n{exc}")
                return
            self._open_request += 1
            self.sidebar.set_notes(storage.list_notes(self.folder), None)
            self._load(path)
            self._ensure_sidebar_visible()
            # Já entra no modo de renomear; Enter/Esc devolve o foco ao texto.
            self.sidebar.start_rename(path)

        self._flush_then(create)

    def _rename_current(self) -> None:
        if self.current and not self.sidebar.is_renaming():
            self._ensure_sidebar_visible()
            self.sidebar.start_rename(self.current)

    def rename_note(self, path: Path, new_name: str) -> None:
        def do_rename() -> None:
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
            if self.current == path:
                self.current = new_path
                self.editor.set_doc_id(new_path)
                self.title_label.setText(new_path.stem)
                self.settings.setValue("lastNote", str(new_path))
            self.sidebar.set_notes(storage.list_notes(self.folder), self.current)

        self._flush_then(do_rename)

    def _after_rename_editing(self) -> None:
        if self.current:
            self.editor.focus_editor()

    def delete_note(self, path: Path) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("Excluir nota")
        box.setIcon(QMessageBox.Icon.NoIcon)
        box.setText(f"Excluir “{path.stem}”?")
        box.setInformativeText("A nota será movida para a lixeira.")
        delete_btn = box.addButton("Excluir", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(delete_btn)
        box.exec()
        if box.clickedButton() is not delete_btn:
            return

        def do_delete() -> None:
            # Escolhe a vizinha para abrir em seguida.
            notes = storage.list_notes(self.folder) if self.folder else []
            neighbor = None
            if path in notes:
                i = notes.index(path)
                rest = notes[:i] + notes[i + 1:]
                if rest:
                    neighbor = rest[min(i, len(rest) - 1)]
            try:
                storage.delete_note(path)
            except OSError as exc:
                QMessageBox.warning(self, "Excluir", f"Não foi possível excluir:\n{exc}")
                return
            was_current = self.current == path
            if was_current:
                self.current = None
            self.sidebar.set_notes(storage.list_notes(self.folder), self.current)
            if was_current:
                if neighbor and neighbor.exists():
                    self._load(neighbor)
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

        # A largura mínima impede a animação; liberamos durante a transição.
        self.sidebar.setMinimumWidth(0)
        anim = QVariantAnimation(self)
        anim.setDuration(170)
        anim.setStartValue(float(start))
        anim.setEndValue(float(end))
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(apply)

        def finished() -> None:
            self.sidebar.setMinimumWidth(180)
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

        # Garante a gravação do último trecho digitado antes de sair.
        self._flush_then(finish)
        QTimer.singleShot(1500, finish)  # segurança caso o JS não responda
