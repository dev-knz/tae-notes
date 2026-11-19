"""Barra lateral: pasta atual, lista de notas e ações."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QStyledItemDelegate,
    QToolButton,
    QVBoxLayout,
)

from . import icons
from .theme import Palette

PATH_ROLE = Qt.ItemDataRole.UserRole


class _RenameDelegate(QStyledItemDelegate):
    """Edição inline do nome: em vez de alterar o modelo, emite um pedido."""

    def __init__(self, sidebar: "Sidebar") -> None:
        super().__init__(sidebar)
        self._sidebar = sidebar

    def createEditor(self, parent, option, index):
        editor = super().createEditor(parent, option, index)
        editor.setFrame(False)
        return editor

    def setEditorData(self, editor, index) -> None:
        editor.setText(index.data(Qt.ItemDataRole.DisplayRole))
        editor.selectAll()

    def setModelData(self, editor, model, index) -> None:
        path = Path(index.data(PATH_ROLE))
        new_name = editor.text().strip()
        if new_name and new_name != path.stem:
            # Emitido depois que o editor inline fecha, para evitar reentrância.
            self._sidebar._queue_rename(path, new_name)


class Sidebar(QFrame):
    noteActivated = Signal(Path)
    newNoteRequested = Signal()
    renameRequested = Signal(Path, str)
    renameFinished = Signal()
    deleteRequested = Signal(Path)
    chooseFolderRequested = Signal()
    themeToggleRequested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setMinimumWidth(180)
        self._palette: Palette | None = None
        self._pending_rename: tuple[Path, str] | None = None

        # Cabeçalho: nome da pasta + trocar pasta
        self.folder_label = QLabel("Sem pasta")
        self.folder_label.setObjectName("FolderLabel")
        self.folder_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)

        self.folder_btn = QToolButton()
        self.folder_btn.setToolTip("Escolher pasta de notas  (Ctrl+O)")
        self.folder_btn.setIconSize(QSize(16, 16))
        self.folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.folder_btn.clicked.connect(self.chooseFolderRequested)

        header = QHBoxLayout()
        header.setContentsMargins(14, 12, 8, 6)
        header.setSpacing(4)
        header.addWidget(self.folder_label, 1)
        header.addWidget(self.folder_btn)

        # Ações da barra lateral: Nova nota + Renomear + Excluir
        self.new_btn = QPushButton("Nova nota")
        self.new_btn.setObjectName("SidebarAction")
        self.new_btn.setToolTip("Criar nota  (Ctrl+N)")
        self.new_btn.setIconSize(QSize(15, 15))
        self.new_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_btn.clicked.connect(self.newNoteRequested)

        self.rename_btn = QToolButton()
        self.rename_btn.setToolTip("Renomear nota selecionada  (F2)")
        self.rename_btn.setIconSize(QSize(15, 15))
        self.rename_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rename_btn.clicked.connect(self._rename_selected)

        self.delete_btn = QToolButton()
        self.delete_btn.setToolTip("Excluir nota selecionada  (Del)")
        self.delete_btn.setIconSize(QSize(15, 15))
        self.delete_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.delete_btn.clicked.connect(self._delete_selected)

        new_row = QHBoxLayout()
        new_row.setContentsMargins(8, 0, 8, 6)
        new_row.setSpacing(2)
        new_row.addWidget(self.new_btn, 1)
        new_row.addWidget(self.rename_btn)
        new_row.addWidget(self.delete_btn)

        # Lista de notas
        self.list = QListWidget()
        self.list.setObjectName("NoteList")
        self.list.setIconSize(QSize(15, 15))
        self.list.setUniformItemSizes(True)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._show_context_menu)
        self.list.currentItemChanged.connect(self._on_current_changed)
        self.list.installEventFilter(self)

        self._delegate = _RenameDelegate(self)
        self.list.setItemDelegate(self._delegate)
        # Conectado depois de setItemDelegate: o slot da view roda primeiro.
        self._delegate.closeEditor.connect(self._on_editor_closed)

        self.empty_label = QLabel("Nenhuma nota nesta pasta")
        self.empty_label.setObjectName("EmptyListLabel")
        self.empty_label.hide()

        # Rodapé: alternar tema
        self.theme_btn = QPushButton()
        self.theme_btn.setObjectName("SidebarAction")
        self.theme_btn.setToolTip("Alternar tema claro/escuro  (Ctrl+Shift+L)")
        self.theme_btn.setIconSize(QSize(15, 15))
        self.theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_btn.clicked.connect(self.themeToggleRequested)

        footer = QHBoxLayout()
        footer.setContentsMargins(8, 6, 8, 10)
        footer.addWidget(self.theme_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(header)
        layout.addLayout(new_row)
        layout.addWidget(self.empty_label)
        layout.addWidget(self.list, 1)
        layout.addLayout(footer)

    # ------------------------------------------------------------------ #
    # Estado                                                             #
    # ------------------------------------------------------------------ #

    def set_folder(self, folder: Path | None) -> None:
        name = folder.name if folder else "Sem pasta"
        self.folder_label.setText(name or str(folder))
        self.folder_label.setToolTip(str(folder) if folder else "")

    def set_notes(self, notes: list[Path], current: Path | None) -> None:
        """Repovoa a lista preservando a seleção, sem emitir noteActivated."""
        if self.list.state() == QAbstractItemView.State.EditingState:
            return  # não interrompe uma renomeação em andamento
        scroll = self.list.verticalScrollBar().value()
        self.list.blockSignals(True)
        self.list.clear()
        file_icon = self._icon("file")
        for path in notes:
            item = QListWidgetItem(file_icon, path.stem)
            item.setData(PATH_ROLE, str(path))
            item.setToolTip(path.name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
            self.list.addItem(item)
            if current is not None and path == current:
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)
        self.list.verticalScrollBar().setValue(scroll)
        self.empty_label.setVisible(not notes)
        self._update_item_actions()

    def select(self, path: Path | None) -> None:
        self.list.blockSignals(True)
        item = self._item_for(path) if path else None
        if item:
            self.list.setCurrentItem(item)
            self.list.scrollToItem(item)
        else:
            self.list.clearSelection()
            self.list.setCurrentItem(None)
        self.list.blockSignals(False)
        self._update_item_actions()

    def start_rename(self, path: Path) -> None:
        item = self._item_for(path)
        if item:
            self.list.scrollToItem(item)
            self.list.setFocus()
            self.list.editItem(item)

    def is_renaming(self) -> bool:
        return self.list.state() == QAbstractItemView.State.EditingState

    def apply_theme(self, p: Palette, is_dark: bool) -> None:
        self._palette = p
        self.folder_btn.setIcon(icons.icon("folder", p.muted))
        self.new_btn.setIcon(icons.icon("plus", p.muted))
        self.rename_btn.setIcon(icons.icon("pencil", p.muted))
        self.delete_btn.setIcon(icons.icon("trash", p.muted))
        if is_dark:
            self.theme_btn.setIcon(icons.icon("sun", p.muted))
            self.theme_btn.setText("Tema claro")
        else:
            self.theme_btn.setIcon(icons.icon("moon", p.muted))
            self.theme_btn.setText("Tema escuro")
        file_icon = self._icon("file")
        for i in range(self.list.count()):
            self.list.item(i).setIcon(file_icon)

    # ------------------------------------------------------------------ #
    # Internos                                                           #
    # ------------------------------------------------------------------ #

    def _update_item_actions(self) -> None:
        has_current = self.list.currentItem() is not None
        self.rename_btn.setEnabled(has_current)
        self.delete_btn.setEnabled(has_current)

    def _rename_selected(self) -> None:
        item = self.list.currentItem()
        if item is not None:
            self.start_rename(Path(item.data(PATH_ROLE)))

    def _delete_selected(self) -> None:
        item = self.list.currentItem()
        if item is not None:
            self.deleteRequested.emit(Path(item.data(PATH_ROLE)))

    def _icon(self, name: str):
        color = self._palette.muted if self._palette else "#8f8e8a"
        return icons.icon(name, color)

    def _item_for(self, path: Path) -> QListWidgetItem | None:
        for i in range(self.list.count()):
            item = self.list.item(i)
            if Path(item.data(PATH_ROLE)) == path:
                return item
        return None

    def _on_current_changed(self, current: QListWidgetItem | None, _prev) -> None:
        self._update_item_actions()
        if current is not None:
            self.noteActivated.emit(Path(current.data(PATH_ROLE)))

    def _queue_rename(self, path: Path, new_name: str) -> None:
        self._pending_rename = (path, new_name)

    def _on_editor_closed(self, *_args) -> None:
        pending, self._pending_rename = self._pending_rename, None

        def emit() -> None:
            if pending:
                self.renameRequested.emit(*pending)
            self.renameFinished.emit()

        QTimer.singleShot(0, emit)

    def _show_context_menu(self, pos) -> None:
        item = self.list.itemAt(pos)
        menu = QMenu(self)
        if item is not None:
            path = Path(item.data(PATH_ROLE))
            rename = menu.addAction(self._icon("pencil"), "Renomear")
            rename.setShortcut("F2")
            rename.triggered.connect(lambda: self.start_rename(path))
            delete = menu.addAction(self._icon("trash"), "Excluir")
            delete.setShortcut("Del")
            delete.triggered.connect(lambda: self.deleteRequested.emit(path))
            menu.addSeparator()
        new = menu.addAction(self._icon("plus"), "Nova nota")
        new.triggered.connect(self.newNoteRequested)
        menu.exec(self.list.viewport().mapToGlobal(pos))

    def eventFilter(self, obj, event) -> bool:
        if obj is self.list and event.type() == QEvent.Type.KeyPress and not self.is_renaming():
            item = self.list.currentItem()
            key = event.key()
            if item is not None and key == Qt.Key.Key_F2:
                self.start_rename(Path(item.data(PATH_ROLE)))
                return True
            if item is not None and key in (Qt.Key.Key_Delete,):
                self.deleteRequested.emit(Path(item.data(PATH_ROLE)))
                return True
        return super().eventFilter(obj, event)
