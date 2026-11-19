"""Área de edição: QWebEngineView hospedando o editor Milkdown local."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QUrl, Signal, Slot
from PySide6.QtGui import QAction, QColor, QDesktopServices
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QMenu

WEB_DIR = Path(__file__).resolve().parent / "web"
INDEX_URL = QUrl.fromLocalFile(str(WEB_DIR / "index.html"))


class _Bridge(QObject):
    """Objeto exposto ao JavaScript como `bridge`."""

    saveRequested = Signal(str, str)
    pageReady = Signal()
    linkRequested = Signal(str)
    imagePasteRequested = Signal(str, str)

    @Slot(str, str)
    def save(self, doc_id: str, markdown: str) -> None:
        self.saveRequested.emit(doc_id, markdown)

    @Slot()
    def ready(self) -> None:
        self.pageReady.emit()

    @Slot(str)
    def openLink(self, url: str) -> None:  # noqa: N802 (nome usado pelo JS)
        self.linkRequested.emit(url)

    @Slot(str, str)
    def saveImage(self, data_url: str, filename: str) -> None:  # noqa: N802
        self.imagePasteRequested.emit(data_url, filename)


class _Page(QWebEnginePage):
    """Impede que a página navegue para fora do editor."""

    def acceptNavigationRequest(self, url: QUrl, nav_type, is_main_frame: bool) -> bool:
        if url.isLocalFile() and url.path() == INDEX_URL.path():
            return True
        if nav_type == QWebEnginePage.NavigationType.NavigationTypeLinkClicked:
            QDesktopServices.openUrl(url)
        return False

    def createWindow(self, _type):  # links com target=_blank
        return None

    def javaScriptConsoleMessage(self, level, message, line, source) -> None:
        if level != QWebEnginePage.JavaScriptConsoleMessageLevel.InfoMessageLevel:
            print(f"[editor] {source}:{line}: {message}", file=sys.stderr)


class EditorView(QWebEngineView):
    """Encapsula a comunicação Python <-> editor JS.

    Sinais:
        saveRequested(path, markdown): o editor pediu para salvar (auto-save).
        imagePasteRequested(data_url, filename): imagem colada/arrastada no editor.
    """

    saveRequested = Signal(str, str)
    imagePasteRequested = Signal(str, str)
    ready = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._ready = False
        self._queue: list[str] = []
        self._theme = "light"
        self._base_url: str | None = None
        self._bg = QColor("#fbfbfa")

        page = _Page(self)
        self.setPage(page)

        s = page.settings()
        s.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)
        s.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True)
        s.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, False)
        s.setAttribute(QWebEngineSettings.WebAttribute.SpatialNavigationEnabled, False)

        self._bridge = _Bridge(self)
        self._bridge.saveRequested.connect(self.saveRequested)
        self._bridge.pageReady.connect(self._on_page_ready)
        self._bridge.linkRequested.connect(self._open_link)
        self._bridge.imagePasteRequested.connect(self.imagePasteRequested)
        self._channel = QWebChannel(page)
        self._channel.registerObject("bridge", self._bridge)
        page.setWebChannel(self._channel)

        page.renderProcessTerminated.connect(self._on_render_crash)
        self.loadStarted.connect(self._on_load_started)

        page.setBackgroundColor(self._bg)
        self.load(INDEX_URL)

    # ------------------------------------------------------------------ #
    # Infra                                                              #
    # ------------------------------------------------------------------ #

    def _on_load_started(self) -> None:
        self._ready = False

    def _on_page_ready(self) -> None:
        self._ready = True
        # Reaplica o estado visual (importante após recarregar a página).
        self.page().runJavaScript(f"editorAPI.setTheme({json.dumps(self._theme)})")
        if self._base_url:
            self.page().runJavaScript(f"editorAPI.setBaseUrl({json.dumps(self._base_url)})")
        queued, self._queue = self._queue, []
        for script in queued:
            self.page().runJavaScript(script)
        self.ready.emit()

    def _on_render_crash(self, *_args) -> None:
        print("[editor] processo de renderização terminou; recarregando", file=sys.stderr)
        self.load(INDEX_URL)

    def _call(self, func: str, *args) -> None:
        script = f"editorAPI.{func}({', '.join(json.dumps(a) for a in args)})"
        if self._ready:
            self.page().runJavaScript(script)
        else:
            self._queue.append(script)

    def _open_link(self, href: str) -> None:
        url = QUrl(href)
        if url.isRelative() and self._base_url:
            url = QUrl(self._base_url).resolved(url)
        if url.isValid():
            QDesktopServices.openUrl(url)

    # ------------------------------------------------------------------ #
    # API                                                                #
    # ------------------------------------------------------------------ #

    @property
    def is_ready(self) -> bool:
        return self._ready

    def load_document(self, path: Path, markdown: str, focus: bool = False) -> None:
        self.set_base_dir(path.parent)
        if focus:
            self.setFocus()
        self._call("load", str(path), markdown, focus)

    def insert_image(self, src: str, alt: str = "") -> None:
        self._call("insertImage", src, alt)

    def find_in_page(self, query: str, backward: bool = False) -> None:
        if not query:
            self.findText("")
            return
        flags = (
            QWebEnginePage.FindFlag.FindBackward
            if backward
            else QWebEnginePage.FindFlag(0)
        )
        self.findText(query, flags)

    def show_empty(self, message: str | None = None) -> None:
        self._call("showEmpty", message)

    def set_doc_id(self, path: Path) -> None:
        self._call("setDocId", str(path))

    def focus_editor(self) -> None:
        self.setFocus()
        self._call("focus")

    def set_theme(self, name: str, background: str) -> None:
        self._theme = name
        self._bg = QColor(background)
        self.page().setBackgroundColor(self._bg)
        if self._ready:
            self._call("setTheme", name)

    def set_base_dir(self, folder: Path) -> None:
        url = QUrl.fromLocalFile(str(folder) + "/").toString()
        self._base_url = url
        if self._ready:
            self._call("setBaseUrl", url)

    def flush(self, callback: Callable[[dict | None], None]) -> None:
        """Obtém do editor alterações ainda não salvas e chama `callback`.

        O callback recebe {"id": caminho, "markdown": texto} ou None.
        """
        if not self._ready:
            callback(None)
            return

        def _done(result) -> None:
            data = None
            if isinstance(result, str) and result:
                try:
                    data = json.loads(result)
                except ValueError:
                    data = None
            elif isinstance(result, dict):
                data = result
            callback(data if isinstance(data, dict) and data.get("id") else None)

        self.page().runJavaScript("JSON.stringify(editorAPI.flush())", 0, _done)

    # ------------------------------------------------------------------ #
    # Menu de contexto enxuto (só edição)                                #
    # ------------------------------------------------------------------ #

    def contextMenuEvent(self, event) -> None:
        WA = QWebEnginePage.WebAction
        menu = QMenu(self)
        entries = [
            (WA.Undo, "Desfazer"),
            (WA.Redo, "Refazer"),
            None,
            (WA.Cut, "Recortar"),
            (WA.Copy, "Copiar"),
            (WA.Paste, "Colar"),
            (WA.PasteAndMatchStyle, "Colar como texto"),
            None,
            (WA.SelectAll, "Selecionar tudo"),
        ]
        for entry in entries:
            if entry is None:
                menu.addSeparator()
                continue
            web_action, label = entry
            source = self.pageAction(web_action)
            action = QAction(label, menu)
            action.setEnabled(source.isEnabled())
            action.setShortcut(source.shortcut())
            action.triggered.connect(lambda _=False, wa=web_action: self.triggerPageAction(wa))
            menu.addAction(action)
        menu.exec(event.globalPos())
