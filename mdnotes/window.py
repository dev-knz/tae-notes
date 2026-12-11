"""Janela principal: barra lateral + editor, busca local, subpastas, sumário, exportação, auto-save e preferências."""

from __future__ import annotations

import time
from pathlib import Path, PureWindowsPath

from PySide6.QtCore import (
    QByteArray,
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
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import __app_name__, icons, storage, theme
from .calendar_view import CalendarView
from .drawing.view import DrawingView
from .drawing_model import DrawingFormatError, resolve_portable_path
from .editor import EditorView
from .flashcards import FlashcardsWidget
from .flashcards.overlay import FlashcardModalOverlay
from .pdf_engine import PdfEngineError
from .right_sidebar import RightSidebar
from .settings_dialog import SettingsOverlay
from .sidebar import Sidebar
from .tasks import TaskStore

DEFAULT_SIDEBAR_WIDTH = 250
DEFAULT_RIGHT_SIDEBAR_WIDTH = 270
DEFAULT_FOLDER = Path.home() / "Notas"

TAB_NOTES = "notes"
TAB_CALENDAR = "calendar"
TAB_FLASHCARDS = "flashcards"


class MainWindow(QMainWindow):
    def __init__(self, settings: QSettings | None = None) -> None:
        super().__init__()
        self.settings = settings if settings is not None else QSettings()
        self.task_store = TaskStore(settings=self.settings)
        self.folder: Path | None = None
        self.current: Path | None = None
        self._active_tab: str = TAB_NOTES
        self.theme_name = self.settings.value("theme", theme.LIGHT, str)
        self.sort_by = self.settings.value("sortOrder", "name", str)
        self.pinned: set[Path] = self._load_pinned()
        self._closing = False
        self._editor_loaded_once = False
        self._sidebar_width = int(self.settings.value("sidebarWidth", DEFAULT_SIDEBAR_WIDTH))
        self._right_sidebar_width = int(
            self.settings.value("rightSidebarWidth", DEFAULT_RIGHT_SIDEBAR_WIDTH)
        )
        self._sidebar_anim: QVariantAnimation | None = None
        self._open_request = 0

        # Estado e metadados da nota aberta
        self._editor_dirty = False
        self._source_mode = False
        self._headings: list[dict] = []
        self._last_disk_text: str = ""
        self._ignore_file_events_until: float = 0.0

        self.setWindowTitle(__app_name__)
        self.setMinimumSize(QSize(640, 420))

        self._build_ui()
        self._build_shortcuts()
        self._apply_theme()

        # Observa a pasta, subpastas e o arquivo aberto para refletir mudanças externas.
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(self._on_watched_directory_changed)
        self._watcher.fileChanged.connect(self._on_watched_file_changed)
        self._refresh_timer = QTimer(self, singleShot=True, interval=200)
        self._refresh_timer.timeout.connect(self._on_refresh_timer_timeout)
        self._file_reload_timer = QTimer(self, singleShot=True, interval=250)
        self._file_reload_timer.timeout.connect(self._check_external_file_change)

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
        self.sidebar.newDrawingRequested.connect(self.new_drawing)
        self.sidebar.newFolderRequested.connect(self.new_subfolder)
        self.sidebar.renameRequested.connect(self.rename_note)
        self.sidebar.renameFinished.connect(self._after_rename_editing)
        self.sidebar.deleteRequested.connect(self.delete_note)
        self.sidebar.newInfiniteDrawingRequested.connect(self.new_infinite_drawing)
        self.sidebar.moveRequested.connect(self.move_item)
        self.sidebar.pinToggleRequested.connect(self.toggle_pin)
        self.sidebar.sortOrderChanged.connect(self._on_sort_order_changed)
        self.sidebar.chooseFolderRequested.connect(self.choose_folder)
        self.sidebar.themeToggleRequested.connect(self.toggle_theme)
        self.sidebar.settingsRequested.connect(self.open_settings)
        self.sidebar.cleanAssetsRequested.connect(self.clean_orphan_assets)
        self.sidebar.exportPdfRequested.connect(self.export_pdf)
        self.sidebar.exportHtmlRequested.connect(self.export_html)

        # Barra superior discreta (lateral + abas Notas/Calendário + ferramentas do editor + lateral direita)
        self.toggle_btn = QToolButton()
        self.toggle_btn.setIconSize(QSize(17, 17))
        self.toggle_btn.setToolTip("Mostrar/ocultar barra lateral  (Ctrl+\\)")
        self.toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_btn.clicked.connect(self.toggle_sidebar)

        # Seletor de abas (Notas | Calendário)
        self.view_tab_bar = QFrame()
        self.view_tab_bar.setObjectName("ViewTabBar")

        self.notes_tab_btn = QPushButton("Notas")
        self.notes_tab_btn.setObjectName("ViewTabBtn")
        self.notes_tab_btn.setCheckable(True)
        self.notes_tab_btn.setChecked(True)
        self.notes_tab_btn.setIconSize(QSize(13, 13))
        self.notes_tab_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.notes_tab_btn.setToolTip("Aba de Notas  (Ctrl+1)")
        self.notes_tab_btn.clicked.connect(lambda: self.set_active_tab(TAB_NOTES))

        self.calendar_tab_btn = QPushButton("Calendário")
        self.calendar_tab_btn.setObjectName("ViewTabBtn")
        self.calendar_tab_btn.setCheckable(True)
        self.calendar_tab_btn.setIconSize(QSize(13, 13))
        self.calendar_tab_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.calendar_tab_btn.setToolTip("Aba de Calendário  (Ctrl+2 ou Ctrl+Shift+C)")
        self.calendar_tab_btn.clicked.connect(lambda: self.set_active_tab(TAB_CALENDAR))

        self.flashcards_tab_btn = QPushButton("Flashcards")
        self.flashcards_tab_btn.setObjectName("ViewTabBtn")
        self.flashcards_tab_btn.setCheckable(True)
        self.flashcards_tab_btn.setIconSize(QSize(13, 13))
        self.flashcards_tab_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.flashcards_tab_btn.setToolTip("Aba de Flashcards  (Ctrl+3)")
        self.flashcards_tab_btn.clicked.connect(lambda: self.set_active_tab(TAB_FLASHCARDS))

        tab_bar_layout = QHBoxLayout(self.view_tab_bar)
        tab_bar_layout.setContentsMargins(2, 2, 2, 2)
        tab_bar_layout.setSpacing(2)
        tab_bar_layout.addWidget(self.notes_tab_btn)
        tab_bar_layout.addWidget(self.calendar_tab_btn)
        tab_bar_layout.addWidget(self.flashcards_tab_btn)

        self.title_label = QLabel("")
        self.title_label.setObjectName("TitleLabel")

        self.stats_label = QLabel("")
        self.stats_label.setObjectName("StatsLabel")

        self.toc_btn = QToolButton()
        self.toc_btn.setIconSize(QSize(15, 15))
        self.toc_btn.setToolTip("Sumário de cabeçalhos da nota  (Ctrl+Shift+O)")
        self.toc_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toc_btn.clicked.connect(self.show_toc_menu)

        self.source_btn = QToolButton()
        self.source_btn.setIconSize(QSize(15, 15))
        self.source_btn.setCheckable(True)
        self.source_btn.setToolTip("Alternar modo Markdown puro  (Ctrl+/)")
        self.source_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.source_btn.clicked.connect(self.toggle_source_mode)

        self.export_btn = QToolButton()
        self.export_btn.setIconSize(QSize(15, 15))
        self.export_btn.setToolTip("Exportar nota (PDF / HTML) e limpar imagens órfãs")
        self.export_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_btn.clicked.connect(self.show_export_menu)

        self.right_toggle_btn = QToolButton()
        self.right_toggle_btn.setIconSize(QSize(17, 17))
        self.right_toggle_btn.setToolTip(
            "Mostrar/ocultar barra lateral direita — Pomodoro e Tarefas  (Ctrl+Shift+\\)"
        )
        self.right_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.right_toggle_btn.clicked.connect(self.toggle_right_sidebar)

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

        # Controles exclusivos da aba de Notas na barra superior
        self.editor_topbar_tools = QWidget()
        editor_tools_layout = QHBoxLayout(self.editor_topbar_tools)
        editor_tools_layout.setContentsMargins(4, 0, 0, 0)
        editor_tools_layout.setSpacing(6)
        editor_tools_layout.addWidget(self.title_label, 1)
        editor_tools_layout.addWidget(self.stats_label)
        editor_tools_layout.addWidget(self.toc_btn)
        editor_tools_layout.addWidget(self.source_btn)
        editor_tools_layout.addWidget(self.export_btn)
        editor_tools_layout.addWidget(self.find_bar)

        self.topbar_spacer = QWidget()
        self.topbar_spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.topbar_spacer.hide()

        topbar = QFrame()
        topbar.setObjectName("TopBar")
        top_layout = QHBoxLayout(topbar)
        top_layout.setContentsMargins(8, 6, 12, 0)
        top_layout.setSpacing(6)
        top_layout.addWidget(self.toggle_btn)
        top_layout.addWidget(self.view_tab_bar)
        top_layout.addWidget(self.editor_topbar_tools, 1)
        top_layout.addWidget(self.topbar_spacer, 1)
        top_layout.addWidget(self.right_toggle_btn)

        self.editor = EditorView()
        self.editor.saveRequested.connect(self._on_save_requested)
        self.editor.imagePasteRequested.connect(self._on_image_pasted)
        self.editor.noteLinkClicked.connect(self._on_note_link_clicked)
        self.editor.metaUpdated.connect(self._on_meta_updated)
        self.editor.exportPdfRequested.connect(self.export_pdf)
        self.editor.exportHtmlRequested.connect(self.export_html)
        self.editor.ready.connect(self._on_editor_ready)

        self.flashcards_view = FlashcardsWidget()
        self.flashcards_view.studyFinished.connect(self._on_flashcards_study_finished)

        self.calendar_view = CalendarView(
            settings=self.settings,
            task_store=self.task_store,
            flashcard_store=self.flashcards_view.store,
        )
        self.calendar_view.studyDeckRequested.connect(self.open_flashcard_deck_study)

        self.drawing_view = DrawingView(settings=self.settings)
        self.drawing_view.metaChanged.connect(self._on_drawing_meta)
        self.drawing_view.aboutToSave.connect(self._on_drawing_about_to_save)
        self.drawing_view.saveFailed.connect(self._on_drawing_save_failed)
        self.drawing_view.pageCountMismatch.connect(self._on_page_count_mismatch)

        self.central_stack = QStackedWidget()
        self.central_stack.addWidget(self.editor)
        self.central_stack.addWidget(self.calendar_view)
        self.central_stack.addWidget(self.drawing_view)
        self.central_stack.addWidget(self.flashcards_view)

        self.right_sidebar = RightSidebar(settings=self.settings, task_store=self.task_store)
        self.right_sidebar.openDateInCalendarRequested.connect(self.open_calendar_date)
        self.right_sidebar.collapseSidebarRequested.connect(self.toggle_right_sidebar)

        center = QWidget()
        center.setObjectName("Central")
        center_layout = QVBoxLayout(center)
        center_layout.setContentsMargins(0, 0, 0, 0)
        center_layout.setSpacing(0)
        center_layout.addWidget(topbar)
        center_layout.addWidget(self.central_stack, 1)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setHandleWidth(1)
        self.splitter.setChildrenCollapsible(True)
        self.splitter.addWidget(self.sidebar)
        self.splitter.addWidget(center)
        self.splitter.addWidget(self.right_sidebar)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setStretchFactor(2, 0)
        self.splitter.setCollapsible(1, False)
        self.splitter.splitterMoved.connect(self._on_splitter_moved)

        self.setCentralWidget(self.splitter)
        self._modal_overlay = FlashcardModalOverlay(self)
        self._settings_overlay = SettingsOverlay(self)
        self._settings_overlay.themeSelected.connect(self.set_theme)
        self._settings_overlay.penCursorSelected.connect(self.drawing_view.set_pen_cursor_style)

    def _build_shortcuts(self) -> None:
        def sc(keys, slot):
            for key in keys if isinstance(keys, (list, tuple)) else [keys]:
                s = QShortcut(QKeySequence(key), self)
                s.setContext(Qt.ShortcutContext.WindowShortcut)
                s.activated.connect(slot)

        sc(QKeySequence.StandardKey.New, self.new_note)
        sc("Ctrl+Shift+N", self.new_subfolder)
        sc("Ctrl+Shift+D", self.new_drawing)
        sc(QKeySequence.StandardKey.Open, self.choose_folder)
        sc(QKeySequence.StandardKey.Save, self.save_now)
        sc(QKeySequence.StandardKey.Find, self.open_find_bar)
        sc("Ctrl+P", self.focus_sidebar_search)
        sc("Ctrl+1", lambda: self.set_active_tab(TAB_NOTES))
        sc("Ctrl+2", lambda: self.set_active_tab(TAB_CALENDAR))
        sc("Ctrl+3", lambda: self.set_active_tab(TAB_FLASHCARDS))
        sc("Ctrl+Shift+C", self.toggle_calendar_tab)
        sc(["Ctrl+\\", "Ctrl+Shift+B"], self.toggle_sidebar)
        sc(["Ctrl+Shift+\\", "Ctrl+Alt+B"], self.toggle_right_sidebar)
        sc("Ctrl+Shift+T", self.focus_right_task_input)
        sc("Ctrl+Shift+L", self.toggle_theme)
        sc("Ctrl+,", self.open_settings)
        sc("Ctrl+/", self.toggle_source_mode)
        sc("Ctrl+Shift+O", self.show_toc_menu)
        sc("Ctrl+Shift+E", self.export_pdf)
        for target_widget in (self.editor, self.drawing_view):
            f2_sc = QShortcut(QKeySequence("F2"), target_widget)
            f2_sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            f2_sc.activated.connect(self._rename_current)
        sc(["Ctrl+=", "Ctrl++"], lambda: self._zoom(+0.1))
        sc("Ctrl+-", lambda: self._zoom(-0.1))
        sc("Ctrl+0", lambda: self._zoom(None))

    # ------------------------------------------------------------------ #
    # Inicialização                                                      #
    # ------------------------------------------------------------------ #

    def start(self) -> None:
        """Chamado após a janela aparecer: carrega a pasta salva ou pergunta."""
        saved = self.settings.value("folder", "", str)
        folder = Path(saved).expanduser().resolve() if saved else None
        if folder is None or not folder.is_dir():
            folder = self._ask_folder(first_run=True) or DEFAULT_FOLDER
        self.set_folder(folder)

    def _restore_geometry(self) -> None:
        geometry = self.settings.value("geometry")
        if isinstance(geometry, QByteArray) and not geometry.isEmpty():
            self.restoreGeometry(geometry)
        else:
            self.resize(1280, 760)
        visible = self.settings.value("sidebarVisible", True, bool)
        if self.settings.contains("ui/right_sidebar_collapsed"):
            right_visible = not bool(
                self.settings.value("ui/right_sidebar_collapsed", False, bool)
            )
        else:
            right_visible = bool(self.settings.value("rightSidebarVisible", True, bool))
        self.sidebar.setVisible(visible)
        self.right_sidebar.setVisible(right_visible)
        left_w = self._sidebar_width if visible else 0
        right_w = self._right_sidebar_width if right_visible else 0
        center_w = max(400, self.width() - left_w - right_w)
        self.splitter.setSizes([left_w, center_w, right_w])
        self._update_toggle_icon()
        self._update_right_sidebar_toggle_tooltip(right_visible)
        zoom = float(self.settings.value("zoom", 1.0))
        self.editor.setZoomFactor(zoom)

    def _load_pinned(self) -> set[Path]:
        raw = self.settings.value("pinnedNotes", [], list)
        if not isinstance(raw, list):
            return set()
        return {Path(p).expanduser().resolve() for p in raw if isinstance(p, str) and p}

    def _save_pinned(self) -> None:
        self.settings.setValue("pinnedNotes", sorted(str(p) for p in self.pinned))

    # ------------------------------------------------------------------ #
    # Alternância entre abas (Notas / Calendário)                        #
    # ------------------------------------------------------------------ #

    @property
    def active_tab(self) -> str:
        return self._active_tab

    def set_active_tab(self, tab: str) -> None:
        if tab not in (TAB_NOTES, TAB_CALENDAR, TAB_FLASHCARDS):
            return
        if tab != TAB_NOTES and self._active_tab == TAB_NOTES:
            self.save_now()
        self._active_tab = tab
        is_notes = tab == TAB_NOTES
        is_calendar = tab == TAB_CALENDAR
        is_flashcards = tab == TAB_FLASHCARDS

        for btn, checked in (
            (self.notes_tab_btn, is_notes),
            (self.calendar_tab_btn, is_calendar),
            (self.flashcards_tab_btn, is_flashcards),
        ):
            btn.blockSignals(True)
            btn.setChecked(checked)
            btn.blockSignals(False)

        if is_notes:
            self.central_stack.setCurrentWidget(self._notes_surface())
        elif is_calendar:
            self.calendar_view.refresh_flashcard_reviews()
            self.central_stack.setCurrentWidget(self.calendar_view)
        else:
            self.flashcards_view.refresh()
            self.central_stack.setCurrentWidget(self.flashcards_view)

        self.editor_topbar_tools.setVisible(is_notes)
        self.topbar_spacer.setVisible(not is_notes)
        self._update_surface_controls()
        self._update_toggle_icon()

    def _current_is_drawing(self) -> bool:
        return self.current is not None and (
            storage.is_drawing(self.current) or storage.is_paged_document(self.current)
        )

    def _notes_surface(self) -> QWidget:
        """Widget da aba Notas: canvas de desenho para .taedraw/.pdf/.epub/.fb2/.cbz, editor Markdown para o resto."""
        return self.drawing_view if self._current_is_drawing() else self.editor

    def _update_surface_controls(self) -> None:
        """Ferramentas do editor Markdown (sumário, código, busca) não se aplicam a desenhos/PDFs."""
        is_draw = self._current_is_drawing()
        self.toc_btn.setVisible(not is_draw)
        self.source_btn.setVisible(not is_draw)
        self.export_btn.setVisible(True)
        if is_draw:
            self.find_bar.hide()

    def _show_notes_surface(self) -> None:
        self._update_surface_controls()
        if self._active_tab == TAB_NOTES:
            self.central_stack.setCurrentWidget(self._notes_surface())

    def toggle_calendar_tab(self) -> None:
        target = TAB_NOTES if self._active_tab == TAB_CALENDAR else TAB_CALENDAR
        self.set_active_tab(target)

    def open_calendar_date(self, iso_date: str) -> None:
        self.calendar_view.select_date(iso_date)
        self.set_active_tab(TAB_CALENDAR)

    def open_flashcard_deck_study(self, deck_id: int) -> None:
        self.set_active_tab(TAB_FLASHCARDS)
        self.flashcards_view.start_study(deck_id)

    def _on_flashcards_study_finished(self, _deck_id: int) -> None:
        self.calendar_view.refresh_flashcard_reviews()

    # ------------------------------------------------------------------ #
    # Desenhos (.taedraw): status e auto-save                            #
    # ------------------------------------------------------------------ #

    def _on_drawing_meta(self, strokes: int, dirty: bool) -> None:
        if not self._current_is_drawing():
            return
        unit = "traço" if strokes == 1 else "traços"
        state_str = "Editando…" if dirty else "Salvo"
        self.stats_label.setText(f"{strokes} {unit} · {state_str}")
        self.stats_label.setToolTip("")

    def _on_drawing_about_to_save(self) -> None:
        self._ignore_file_events_until = time.monotonic() + 0.65

    def _on_page_count_mismatch(self, saved: int, current: int) -> None:
        """Aviso discreto na barra de status: a paginação do e-book mudou desde a criação das anotações."""
        self.statusBar().showMessage(
            f"Este e-book agora tem {current} páginas (eram {saved} quando foi anotado); "
            "as anotações podem estar desalinhadas.",
            12000,
        )

    def _on_drawing_save_failed(self, message: str) -> None:
        name = self.current.name if self.current else "desenho"
        self.statusBar().showMessage(f"Erro ao salvar “{name}”: {message}", 8000)

    # ------------------------------------------------------------------ #
    # Busca rápida (Ctrl+P) e Busca na nota (Ctrl+F)                     #
    # ------------------------------------------------------------------ #

    def focus_sidebar_search(self) -> None:
        self._ensure_sidebar_visible()
        self.sidebar.focus_search()

    def open_find_bar(self) -> None:
        if self._active_tab != TAB_NOTES:
            self.set_active_tab(TAB_NOTES)
        if self._current_is_drawing():
            self.drawing_view.open_pdf_search()
            return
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
    # Metadados, Sumário (TOC), Modo Código-Fonte e Exportação           #
    # ------------------------------------------------------------------ #

    def _on_meta_updated(self, meta: dict) -> None:
        if self._current_is_drawing():
            return
        self._editor_dirty = bool(meta.get("dirty", False))
        self._source_mode = bool(meta.get("sourceMode", False))
        self._headings = list(meta.get("headings") or [])

        self.source_btn.blockSignals(True)
        self.source_btn.setChecked(self._source_mode)
        self.source_btn.blockSignals(False)

        if not self.current:
            self.stats_label.setText("")
            self.stats_label.setToolTip("")
            return

        words = int(meta.get("words", 0))
        chars = int(meta.get("chars", 0))
        read_min = max(1, round(words / 200)) if words > 0 else 0
        state_str = "Editando…" if self._editor_dirty else "Salvo"
        word_unit = "palavra" if words == 1 else "palavras"
        self.stats_label.setText(f"{words} {word_unit} · {state_str}")
        self.stats_label.setToolTip(
            f"{words} {word_unit} · {chars} caracteres"
            + (f" · ~{read_min} min de leitura" if read_min else "")
        )

    def toggle_source_mode(self) -> None:
        if not self.current or self._current_is_drawing():
            self.source_btn.setChecked(False)
            return
        if self._active_tab != TAB_NOTES:
            self.set_active_tab(TAB_NOTES)
        self.editor.toggle_source_mode()

    def show_toc_menu(self) -> None:
        if not self.current or self._current_is_drawing():
            return
        if self._active_tab != TAB_NOTES:
            self.set_active_tab(TAB_NOTES)
        menu = QMenu(self)
        if not self._headings:
            empty = menu.addAction("Nenhum cabeçalho (#) nesta nota")
            empty.setEnabled(False)
        else:
            for h in self._headings:
                level = max(1, min(6, int(h.get("level", 1))))
                text = str(h.get("text", "")).strip()
                idx = int(h.get("index", 0))
                indent = "    " * (level - 1)
                prefix = f"H{level}"
                act = menu.addAction(f"{indent}{prefix}  {text}")
                act.triggered.connect(
                    lambda _=False, i=idx: self.editor.scroll_to_heading(i)
                )
        pos = self.toc_btn.mapToGlobal(self.toc_btn.rect().bottomLeft())
        menu.exec(pos)

    def show_export_menu(self) -> None:
        menu = QMenu(self)
        is_draw = self._current_is_drawing()
        has_note = self.current is not None and not is_draw
        p = theme.palette(self.theme_name)

        pdf_label = "Exportar caderno como PDF anotado…" if is_draw else "Exportar nota como PDF…"
        pdf_act = menu.addAction(icons.icon("download", p.muted), pdf_label)
        pdf_act.setShortcut("Ctrl+Shift+E")
        pdf_act.setEnabled(self.current is not None)
        pdf_act.triggered.connect(self.export_pdf)

        html_act = menu.addAction(icons.icon("code", p.muted), "Exportar nota como HTML…")
        html_act.setEnabled(has_note)
        html_act.triggered.connect(self.export_html)

        menu.addSeparator()
        clean_act = menu.addAction(
            icons.icon("image_clean", p.muted),
            "Limpar imagens órfãs (assets/)…",
        )
        clean_act.setEnabled(self.folder is not None)
        clean_act.triggered.connect(self.clean_orphan_assets)

        pos = self.export_btn.mapToGlobal(self.export_btn.rect().bottomLeft())
        menu.exec(pos)

    def export_pdf(self) -> None:
        if not self.current:
            return
        if self._current_is_drawing():
            suggested = f"{self.current.stem}-anotado" if storage.is_paged_document(self.current) else self.current.stem
            self.drawing_view.choose_and_export_pdf(suggested_stem=suggested)
            return
        default_target = str(self.current.with_suffix(".pdf"))
        target_str, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar nota como PDF",
            default_target,
            "Documento PDF (*.pdf)",
        )
        if not target_str:
            return
        target = Path(target_str)
        if target.suffix.lower() != ".pdf":
            target = target.with_suffix(".pdf")

        def _do_export() -> None:
            def _finished(ok: bool) -> None:
                if not ok:
                    QMessageBox.warning(
                        self,
                        "Exportar PDF",
                        f"Não foi possível exportar o PDF em:\n{target}",
                    )

            self.editor.export_pdf(target, _finished)

        self._flush_then(_do_export)

    def export_html(self) -> None:
        if not self.current or self._current_is_drawing():
            return
        default_target = str(self.current.with_suffix(".html"))
        target_str, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar nota como HTML",
            default_target,
            "Página HTML (*.html)",
        )
        if not target_str:
            return
        target = Path(target_str)
        if target.suffix.lower() not in (".html", ".htm"):
            target = target.with_suffix(".html")
        title = self.current.stem

        def _do_export() -> None:
            def _finished(ok: bool) -> None:
                if not ok:
                    QMessageBox.warning(
                        self,
                        "Exportar HTML",
                        f"Não foi possível exportar o HTML em:\n{target}",
                    )

            self.editor.export_html(target, title, _finished)

        self._flush_then(_do_export)

    def clean_orphan_assets(self) -> None:
        if not self.folder:
            return
        folder = self.folder

        def _do_clean() -> None:
            orphans = storage.find_orphan_assets(folder)
            if not orphans:
                self._modal_overlay.open_notice(
                    "Limpar imagens órfãs",
                    "Nenhuma imagem órfã encontrada nas pastas assets/.",
                )
                return

            count = len(orphans)
            preview_limit = 8
            lines = [f"• {p.relative_to(folder).as_posix()}" for p in orphans[:preview_limit]]
            if count > preview_limit:
                lines.append(f"… e mais {count - preview_limit} arquivo(s).")
            item_label = "imagens órfãs serão movidas" if count > 1 else "imagem órfã será movida"
            message = (
                f"{count} {item_label} para a lixeira:\n\n"
                + "\n".join(lines)
                + "\n\nDeseja continuar?"
            )

            def _confirm_clean() -> None:
                removed = storage.clean_orphan_assets(folder)
                removed_count = len(removed)
                plural = (
                    "imagens órfãs foram movidas"
                    if removed_count > 1
                    else "imagem órfã foi movida"
                )
                self.statusBar().showMessage(f"{removed_count} {plural} para a lixeira.", 6000)

            self._modal_overlay.open_confirm(
                "Limpar imagens órfãs",
                message,
                confirm_label="Mover para lixeira",
                danger=True,
                on_confirm=_confirm_clean,
            )

        self._flush_then(_do_clean)

    # ------------------------------------------------------------------ #
    # Links internos entre notas (.md)                                   #
    # ------------------------------------------------------------------ #

    def _resolve_note_link(self, raw_href: str) -> Path | None:
        if not self.folder:
            return None
        href = raw_href.strip()
        if not href:
            return None

        base_dir = self.current.parent if self.current else self.folder
        candidates: list[Path] = []
        for root in (base_dir, self.folder):
            resolved = resolve_portable_path(href, base_dir=root)
            if resolved is None:
                continue
            c = resolved.resolve()
            if c not in candidates:
                candidates.append(c)
            if c.suffix.lower() != storage.NOTE_SUFFIX:
                with_md = c.with_suffix(storage.NOTE_SUFFIX)
                if with_md not in candidates:
                    candidates.append(with_md)

        for cand in candidates:
            if cand.is_file() and cand.suffix.lower() == storage.NOTE_SUFFIX:
                return cand

        # Busca por nome (stem) case-insensitive em toda a pasta de notas
        target_stem = PureWindowsPath(href).stem.casefold()
        for note in storage.list_notes(self.folder, recursive=True):
            if note.suffix.lower() == storage.NOTE_SUFFIX and note.stem.casefold() == target_stem:
                return note

        return None

    def _on_note_link_clicked(self, raw_href: str) -> None:
        if not self.folder:
            return
        resolved = self._resolve_note_link(raw_href)
        if resolved is not None and resolved.is_file():
            self.open_note(resolved, focus=True)
            return

        # Se a nota referenciada não existir, oferece criá-la
        base_dir = self.current.parent if self.current else self.folder
        raw_name = PureWindowsPath(raw_href.strip()).stem or raw_href.strip()
        try:
            clean_name = storage.validate_name(raw_name)
        except storage.NoteError:
            return

        ans = QMessageBox.question(
            self,
            "Nota não encontrada",
            f'A nota "{clean_name}" ainda não existe.\nDeseja criá-la agora?',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        def _create_linked() -> None:
            try:
                new_path = storage.create_note(base_dir, clean_name)
            except (storage.NoteError, OSError) as exc:
                QMessageBox.warning(self, __app_name__, f"Não foi possível criar a nota:\n{exc}")
                return
            self.sidebar.set_notes(
                storage.list_notes(self.folder, sort_by=self.sort_by, pinned=self.pinned),
                new_path,
            )
            self._load(new_path, focus=True)

        self._flush_then(_create_linked)

    # ------------------------------------------------------------------ #
    # Pasta e monitoramento de arquivos                                  #
    # ------------------------------------------------------------------ #

    def _ask_folder(self, first_run: bool = False) -> Path | None:
        title = "Escolha a pasta das suas notas" if first_run else "Escolher pasta de notas"
        start = str(self.folder or Path.home())
        chosen = QFileDialog.getExistingDirectory(self, title, start)
        return Path(chosen).expanduser().resolve() if chosen else None

    def choose_folder(self) -> None:
        folder = self._ask_folder()
        if folder and folder != self.folder:
            self._flush_then(lambda: self.set_folder(folder))

    def _watched_active_file(self) -> Path | None:
        if self._current_is_drawing() and self.drawing_view.path is not None:
            return self.drawing_view.path
        return self.current

    def _sync_watcher(self) -> None:
        if self._watcher.directories():
            self._watcher.removePaths(self._watcher.directories())
        if self._watcher.files():
            self._watcher.removePaths(self._watcher.files())
        if self.folder and self.folder.is_dir():
            dirs = [str(d) for d in storage.iter_all_dirs(self.folder)]
            if dirs:
                self._watcher.addPaths(dirs)
        watched = self._watched_active_file()
        if watched and watched.is_file():
            self._watcher.addPath(str(watched))

    def _on_watched_directory_changed(self, _path_str: str) -> None:
        if time.monotonic() < self._ignore_file_events_until:
            return
        self._refresh_timer.start()

    def _on_refresh_timer_timeout(self) -> None:
        if time.monotonic() < self._ignore_file_events_until:
            return
        self._refresh_list()

    def _on_watched_file_changed(self, _path_str: str) -> None:
        watched = self._watched_active_file()
        if watched and watched.is_file():
            if str(watched) not in self._watcher.files():
                self._watcher.addPath(str(watched))
        if time.monotonic() < self._ignore_file_events_until:
            return
        self._file_reload_timer.start()

    def _check_external_file_change(self) -> None:
        if time.monotonic() < self._ignore_file_events_until:
            return
        if self._current_is_drawing():
            self._check_external_drawing_change()
            return
        if not self.current or not self.current.is_file():
            return
        try:
            disk_text = storage.read_note(self.current)
        except OSError:
            return
        if disk_text == self._last_disk_text:
            return

        if not self._editor_dirty:
            self._last_disk_text = disk_text
            self.editor.load_document(self.current, disk_text, focus=False)
            return

        ans = QMessageBox.question(
            self,
            "Nota modificada externamente",
            f'A nota "{self.current.stem}" foi alterada por outro programa.\n'
            "Deseja recarregar a versão do disco (descartando edições não salvas)?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self._last_disk_text = disk_text
            self.editor.load_document(self.current, disk_text, focus=False)

    def _check_external_drawing_change(self) -> None:
        path = self.drawing_view.path
        if path is None or not path.is_file() or self.drawing_view.is_dirty:
            return
        try:
            disk_text = storage.read_note(path)
        except OSError:
            return
        if disk_text == self.drawing_view.last_text:
            return
        try:
            self.drawing_view.load_file(path)
        except (OSError, DrawingFormatError):
            pass

    def set_folder(self, folder: Path) -> None:
        folder = Path(folder).expanduser().resolve()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, __app_name__, f"Não foi possível usar a pasta:\n{exc}")
            return

        self.folder = folder
        self.current = None
        storage.clear_search_cache()
        self._sync_watcher()
        self.settings.setValue("folder", str(folder))
        self.sidebar.set_folder(folder)
        self.editor.set_base_dir(folder)
        self.flashcards_view.set_workspace(folder)
        self.calendar_view.refresh_flashcard_reviews()
        self.drawing_view.set_workspace(folder)
        self.setWindowTitle(f"{folder.name} — {__app_name__}")

        notes = storage.list_notes(folder, sort_by=self.sort_by, pinned=self.pinned)
        self.sidebar.set_notes(notes, None)

        last = self.settings.value("lastNote", "", str)
        target = Path(last).expanduser().resolve() if last else None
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

        self.drawing_view.flush()
        self.editor.flush(done)

    def _focus_active_surface(self) -> None:
        if self._active_tab != TAB_NOTES:
            return
        if self._current_is_drawing():
            self.drawing_view.canvas.setFocus()
        elif self.current:
            self.editor.focus_editor()

    def open_note(self, path: Path, focus: bool = False) -> None:
        if path.is_dir():
            return
        if self._active_tab != TAB_NOTES:
            self.set_active_tab(TAB_NOTES)
        if path == self.current:
            if focus:
                self._focus_active_surface()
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

    def _load_drawing(self, notebook_path: Path, display_path: Path | None = None) -> None:
        shown = display_path if display_path is not None else notebook_path
        try:
            self.drawing_view.load_file(notebook_path)
        except (OSError, DrawingFormatError) as exc:
            QMessageBox.warning(self, __app_name__, f"Não foi possível abrir o caderno:\n{exc}")
            self._refresh_list()
            return
        self.current = shown
        self._last_disk_text = ""
        self._editor_dirty = False
        self._sync_watcher()
        self.sidebar.select(shown)
        self.title_label.setText(self._format_title(shown))
        self.settings.setValue("lastNote", str(shown))
        self._show_notes_surface()
        self._on_drawing_meta(self.drawing_view.canvas.stroke_count, False)

    def _load(self, path: Path, focus: bool = False) -> None:
        if storage.is_paged_document(path):
            try:
                self._ignore_file_events_until = time.monotonic() + 0.65
                notebook = storage.ensure_pdf_notebook(path)
            except (OSError, PdfEngineError) as exc:
                QMessageBox.warning(self, __app_name__, f"Não foi possível abrir o documento:\n{exc}")
                self._refresh_list()
                return
            self._load_drawing(notebook, display_path=path)
            return
        if storage.is_drawing(path):
            self._load_drawing(path)
            return
        try:
            text = storage.read_note(path)
        except OSError as exc:
            QMessageBox.warning(self, __app_name__, f"Não foi possível abrir a nota:\n{exc}")
            self._refresh_list()
            return
        self.current = path
        self.drawing_view.clear_document()
        self._last_disk_text = text
        self._editor_dirty = False
        self._sync_watcher()
        self.sidebar.select(path)
        self.title_label.setText(self._format_title(path))
        self.editor.load_document(path, text, focus)
        self.settings.setValue("lastNote", str(path))
        self._show_notes_surface()

    def _show_empty(self, message: str | None = None) -> None:
        self.current = None
        self._last_disk_text = ""
        self._editor_dirty = False
        self._headings = []
        self.title_label.setText("")
        self.stats_label.setText("")
        self.sidebar.select(None)
        self.drawing_view.clear_document()
        self.editor.show_empty(message)
        self._show_notes_surface()

    def _on_save_requested(self, doc_id: str, markdown: str) -> None:
        self._write(Path(doc_id), markdown)

    def _write(self, path: Path, markdown: str) -> None:
        if self.folder is None:
            return
        try:
            resolved_root = self.folder.resolve()
            resolved_path = path.resolve()
        except OSError:
            return
        if resolved_path == resolved_root or not resolved_path.is_relative_to(resolved_root):
            return
        if not resolved_path.is_file():
            return
        try:
            self._ignore_file_events_until = time.monotonic() + 0.65
            changed = storage.write_note(resolved_path, markdown)
            if self.current is not None and resolved_path == self.current.resolve():
                self._last_disk_text = markdown
                if str(self.current) not in self._watcher.files():
                    self._watcher.addPath(str(self.current))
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
        if (
            self._editor_loaded_once
            and self.current
            and self.current.exists()
            and not self._current_is_drawing()
        ):
            text = storage.read_note(self.current)
            self._last_disk_text = text
            self.editor.load_document(self.current, text)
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
    # Criar / renomear / mover / excluir / fixar / ordenar               #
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
            self.set_active_tab(TAB_NOTES)
            self.sidebar.set_notes(
                storage.list_notes(self.folder, sort_by=self.sort_by, pinned=self.pinned),
                path,
            )
            self._load(path)
            self._ensure_sidebar_visible()
            self.sidebar.start_rename(path)

        self._flush_then(create)

    def new_drawing(self, target_dir: Path | None = None, *, mode: str = "paged") -> None:
        if not self.folder:
            return
        directory = (
            target_dir
            if isinstance(target_dir, Path) and target_dir.is_dir()
            else self.sidebar.target_directory()
        )

        def create() -> None:
            try:
                path = storage.create_drawing(
                    directory,
                    background_color=self.drawing_view.default_paper_color,
                    mode=mode,
                )
            except OSError as exc:
                QMessageBox.warning(self, __app_name__, f"Não foi possível criar o desenho:\n{exc}")
                return
            self._open_request += 1
            self.set_active_tab(TAB_NOTES)
            self.sidebar.set_notes(
                storage.list_notes(self.folder, sort_by=self.sort_by, pinned=self.pinned),
                path,
            )
            self._load(path)
            self._ensure_sidebar_visible()
            self.sidebar.start_rename(path)

        self._flush_then(create)

    def new_infinite_drawing(self, target_dir: Path | None = None) -> None:
        self.new_drawing(target_dir, mode="infinite")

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

    def _update_paths_after_relocate(self, old_path: Path, new_path: Path, was_dir: bool) -> None:
        """Atualiza referências de notas fixadas e nota aberta após renomear ou mover."""
        self.drawing_view.relocate_view_state(old_path, new_path)
        if old_path in self.pinned:
            self.pinned.discard(old_path)
            self.pinned.add(new_path)
            self._save_pinned()
            self.sidebar.set_pinned(self.pinned)
        elif was_dir:
            updated_pins: set[Path] = set()
            for p in self.pinned:
                if p.is_relative_to(old_path):
                    updated_pins.add(new_path / p.relative_to(old_path))
                else:
                    updated_pins.add(p)
            self.pinned = updated_pins
            self._save_pinned()
            self.sidebar.set_pinned(self.pinned)

        if self.current == old_path:
            self._retarget_current(new_path)
        elif was_dir and self.current and self.current.is_relative_to(old_path):
            self._retarget_current(new_path / self.current.relative_to(old_path))

    def _retarget_current(self, new_path: Path) -> None:
        """Atualiza o item aberto (nota, desenho ou PDF) após renomear/mover para `new_path`."""
        self.current = new_path
        if storage.is_paged_document(new_path):
            companion = storage.pdf_annotation_path(new_path)
            if companion.is_file():
                try:
                    self.drawing_view.load_file(companion)
                except (OSError, DrawingFormatError):
                    self.drawing_view.set_path(companion)
            else:
                self.drawing_view.set_path(companion)
        elif storage.is_drawing(new_path):
            self.drawing_view.set_path(new_path)
        else:
            self.editor.set_doc_id(new_path)
            self.editor.set_base_dir(new_path.parent)
        self.title_label.setText(self._format_title(new_path))
        self.settings.setValue("lastNote", str(new_path))

    def _release_paged_handles(self, path: Path) -> None:
        """Fecha handles de documentos paginados abertos (evita WinError 32 no Windows).

        Chamado antes de renomear, mover ou excluir `path`; o cache reabre sob demanda.
        """
        if path.is_dir() or storage.is_paged_document(path):
            self.drawing_view.canvas.pdf_cache.close_all()

    def rename_note(self, path: Path, new_name: str) -> None:
        def do_rename() -> None:
            was_dir = path.is_dir()
            self._release_paged_handles(path)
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

            self._update_paths_after_relocate(path, new_path, was_dir)
            self._sync_watcher()
            self.sidebar.set_notes(
                storage.list_notes(self.folder, sort_by=self.sort_by, pinned=self.pinned),
                self.current,
            )

        self._flush_then(do_rename)

    def move_item(self, path: Path, target_dir: Path) -> None:
        def do_move() -> None:
            was_dir = path.is_dir()
            self._release_paged_handles(path)
            try:
                new_path = storage.move_item(path, target_dir)
            except storage.NoteError as exc:
                QMessageBox.information(self, "Mover", str(exc))
                self._refresh_list()
                return
            except OSError as exc:
                QMessageBox.warning(self, "Mover", f"Não foi possível mover:\n{exc}")
                self._refresh_list()
                return

            self._update_paths_after_relocate(path, new_path, was_dir)
            self._sync_watcher()
            self.sidebar.set_notes(
                storage.list_notes(self.folder, sort_by=self.sort_by, pinned=self.pinned),
                self.current,
            )

        self._flush_then(do_move)

    def _after_rename_editing(self) -> None:
        self._focus_active_surface()

    def delete_note(self, path: Path) -> None:
        is_dir = path.is_dir()
        label = path.name if is_dir else path.stem
        is_pdf_file = not is_dir and storage.is_paged_document(path)
        is_draw = not is_dir and storage.is_drawing(path)
        is_masc = is_draw or is_pdf_file
        kind = "pasta" if is_dir else (("PDF" if storage.is_pdf(path) else "e-book") if is_pdf_file else ("desenho" if is_draw else "nota"))
        article = "O" if is_masc else "A"
        moved = "movido" if is_masc else "movida"
        box = QMessageBox(self)
        box.setWindowTitle(f"Excluir {kind}")
        box.setIcon(QMessageBox.Icon.NoIcon)
        box.setText(f"Excluir “{label}”?")
        box.setInformativeText(f"{article} {kind} será {moved} para a lixeira.")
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
            self._release_paged_handles(path)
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
    # Barras laterais retráteis (esquerda e direita)                     #
    # ------------------------------------------------------------------ #

    def _sidebar_visible(self) -> bool:
        sizes = self.splitter.sizes()
        return not self.sidebar.isHidden() and (
            not self.isVisible() or (bool(sizes) and sizes[0] > 0)
        )

    def toggle_sidebar(self) -> None:
        self._set_sidebar_visible(not self._sidebar_visible())

    def _ensure_sidebar_visible(self) -> None:
        if not self._sidebar_visible():
            self._set_sidebar_visible(True)

    def _set_sidebar_visible(self, show: bool) -> None:
        sizes = self.splitter.sizes()
        total = max(sum(sizes), self.width())
        right_w = (
            (sizes[2] if (len(sizes) > 2 and sizes[2] > 0) else self._right_sidebar_width)
            if self._right_sidebar_visible()
            else 0
        )
        if not show:
            current_w = sizes[0] if sizes else 0
            if current_w >= self.sidebar.minimumWidth():
                self._sidebar_width = current_w
            self.setUpdatesEnabled(False)
            self.sidebar.hide()
            self.splitter.setSizes([0, max(total - right_w, 1), right_w])
            self.setUpdatesEnabled(True)
            self._focus_active_surface()
        else:
            w = max(self._sidebar_width, self.sidebar.minimumWidth(), DEFAULT_SIDEBAR_WIDTH)
            self.setUpdatesEnabled(False)
            self.sidebar.show()
            self.splitter.setSizes([w, max(total - w - right_w, 1), right_w])
            self.setUpdatesEnabled(True)

    def _right_sidebar_visible(self) -> bool:
        sizes = self.splitter.sizes()
        return not self.right_sidebar.isHidden() and (
            not self.isVisible() or (len(sizes) > 2 and sizes[2] > 0)
        )

    def toggle_right_sidebar(self) -> None:
        self._set_right_sidebar_visible(not self._right_sidebar_visible())

    def _ensure_right_sidebar_visible(self) -> None:
        if not self._right_sidebar_visible():
            self._set_right_sidebar_visible(True)

    def focus_right_task_input(self) -> None:
        self._ensure_right_sidebar_visible()
        self.right_sidebar.focus_task_input()

    def _update_right_sidebar_toggle_tooltip(self, visible: bool | None = None) -> None:
        is_vis = self._right_sidebar_visible() if visible is None else bool(visible)
        action = "Recolher" if is_vis else "Expandir"
        self.right_toggle_btn.setToolTip(
            f"{action} barra lateral direita — Pomodoro e Tarefas  (Ctrl+Shift+\\ ou Ctrl+Alt+B)"
        )

    def _set_right_sidebar_visible(self, show: bool) -> None:
        sizes = self.splitter.sizes()
        total = max(sum(sizes), self.width())
        left_w = sizes[0] if self._sidebar_visible() else 0
        if not show:
            current_w = sizes[2] if len(sizes) > 2 else 0
            if current_w >= self.right_sidebar.minimumWidth():
                self._right_sidebar_width = current_w
            self.setUpdatesEnabled(False)
            self.right_sidebar.hide()
            self.splitter.setSizes([left_w, max(total - left_w, 1), 0])
            self.setUpdatesEnabled(True)
            self._focus_active_surface()
        else:
            w = max(
                self._right_sidebar_width,
                self.right_sidebar.minimumWidth(),
                DEFAULT_RIGHT_SIDEBAR_WIDTH,
            )
            self.setUpdatesEnabled(False)
            self.right_sidebar.show()
            self.splitter.setSizes([left_w, max(total - left_w - w, 1), w])
            self.setUpdatesEnabled(True)
        self.settings.setValue("ui/right_sidebar_collapsed", not show)
        self.settings.setValue("rightSidebarVisible", show)
        self._update_right_sidebar_toggle_tooltip(show)

    def _on_splitter_moved(self, _pos: int, _index: int) -> None:
        sizes = self.splitter.sizes()
        if self.sidebar.isVisible() and sizes and sizes[0] >= self.sidebar.minimumWidth():
            self._sidebar_width = sizes[0]
        if (
            self.right_sidebar.isVisible()
            and len(sizes) > 2
            and sizes[2] >= self.right_sidebar.minimumWidth()
        ):
            self._right_sidebar_width = sizes[2]

    def _update_toggle_icon(self) -> None:
        p = theme.palette(self.theme_name)
        is_notes = self._active_tab == TAB_NOTES
        is_calendar = self._active_tab == TAB_CALENDAR
        is_flashcards = self._active_tab == TAB_FLASHCARDS
        self.toggle_btn.setIcon(icons.icon("sidebar", p.muted))
        self.notes_tab_btn.setIcon(icons.icon("file", p.text_strong if is_notes else p.muted))
        self.calendar_tab_btn.setIcon(
            icons.icon("calendar", p.text_strong if is_calendar else p.muted)
        )
        self.flashcards_tab_btn.setIcon(
            icons.icon("flashcards", p.text_strong if is_flashcards else p.muted)
        )
        self.right_toggle_btn.setIcon(icons.icon("sidebar_right", p.muted))
        self.toc_btn.setIcon(icons.icon("toc", p.muted))
        self.source_btn.setIcon(icons.icon("code", p.muted))
        self.export_btn.setIcon(icons.icon("download", p.muted))
        self.find_prev_btn.setIcon(icons.icon("chevron_up", p.muted))
        self.find_next_btn.setIcon(icons.icon("chevron_down", p.muted))
        self.find_close_btn.setIcon(icons.icon("close", p.muted))

    # ------------------------------------------------------------------ #
    # Tema e zoom                                                        #
    # ------------------------------------------------------------------ #

    def set_theme(self, theme_name: str) -> None:
        target = theme.DARK if theme_name == theme.DARK else theme.LIGHT
        if target == self.theme_name:
            return
        self.theme_name = target
        self.settings.setValue("theme", self.theme_name)
        self._apply_theme()

    def toggle_theme(self) -> None:
        self.set_theme(theme.DARK if self.theme_name == theme.LIGHT else theme.LIGHT)

    def open_settings(self) -> None:
        if self._settings_overlay.is_open:
            self._settings_overlay.dismiss()
            return
        self._settings_overlay.open_settings(
            theme_name=self.theme_name,
            pen_cursor=self.drawing_view.pen_cursor_style,
        )

    def _apply_theme(self) -> None:
        p = theme.palette(self.theme_name)
        app = QApplication.instance()
        app.setPalette(theme.qpalette(p))
        app.setStyleSheet(theme.stylesheet(p))
        self.sidebar.apply_theme(p, self.theme_name == theme.DARK)
        self.right_sidebar.apply_theme(p)
        self.calendar_view.apply_theme(p)
        self.drawing_view.apply_theme(p)
        self.flashcards_view.apply_theme(p)
        self._modal_overlay.apply_theme(p)
        self._settings_overlay.apply_theme(p)
        self.editor.set_theme(self.theme_name, p.editor_bg)
        self._update_toggle_icon()

    def _zoom(self, delta: float | None) -> None:
        if self._active_tab == TAB_NOTES and self._current_is_drawing():
            if delta is None:
                self.drawing_view.reset_zoom()
            else:
                self.drawing_view.zoom_by(1.0 + delta)
            return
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
        right_visible = self._right_sidebar_visible()
        self.settings.setValue("ui/right_sidebar_collapsed", not right_visible)
        self.settings.setValue("rightSidebarVisible", right_visible)
        self.settings.setValue("rightSidebarWidth", self._right_sidebar_width)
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
            self._settings_overlay.cleanup()
            self.drawing_view.cleanup()
            self.flashcards_view.cleanup()
            if hasattr(self.editor, "cleanup"):
                self.editor.cleanup()
            self.close()

        self._flush_then(finish)
        if not self._closing:
            QTimer.singleShot(1500, finish)
