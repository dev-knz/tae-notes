"""Testes unitários e de integração para marca-texto / grifo (==texto==) no editor Markdown."""

from __future__ import annotations

import gc
import json
import os
import re
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from mdnotes import storage, theme
from mdnotes.editor import WEB_DIR, EditorView


class EditorHighlightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._editor: EditorView | None = None

    def tearDown(self) -> None:
        from PySide6.QtCore import QCoreApplication, QEvent

        if self._editor is not None:
            self._editor.cleanup()
            self._editor.close()
            self._editor.deleteLater()
            self._editor = None
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self._app.processEvents()
        gc.collect()
        self._tmp.cleanup()

    def _create_ready_editor(self) -> EditorView:
        editor = EditorView()
        editor.resize(900, 650)
        self._editor = editor
        if not editor.is_ready:
            loop = QEventLoop()
            timer = QTimer()
            timer.setSingleShot(True)
            editor.ready.connect(loop.quit)
            timer.timeout.connect(loop.quit)
            timer.start(8000)
            loop.exec()
        self.assertTrue(editor.is_ready, "EditorView não ficou pronto a tempo")
        return editor

    def _run_js(self, editor: EditorView, script: str, timeout_ms: int = 5000):
        result_box: dict[str, object] = {"done": False, "value": None}
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)

        def _cb(value) -> None:
            result_box["done"] = True
            result_box["value"] = value
            loop.quit()

        timer.timeout.connect(loop.quit)
        timer.start(timeout_ms)
        editor.page().runJavaScript(script, 0, _cb)
        loop.exec()
        self.assertTrue(result_box["done"], "Timeout ao executar JS no EditorView")
        return result_box["value"]

    def _run_js_json(self, editor: EditorView, expr_js: str, timeout_ms: int = 5000):
        raw = self._run_js(editor, f"JSON.stringify({expr_js})", timeout_ms=timeout_ms)
        self.assertIsInstance(raw, str)
        return json.loads(raw)

    def _wait_until(self, editor: EditorView, predicate_js: str, timeout_ms: int = 4000) -> bool:
        elapsed = 0
        step = 50
        while elapsed < timeout_ms:
            val = self._run_js(editor, f"Boolean({predicate_js})")
            if val:
                return True
            loop = QEventLoop()
            QTimer.singleShot(step, loop.quit)
            loop.exec()
            elapsed += step
        return False

    def _flush_editor(self, editor: EditorView, timeout_ms: int = 4000) -> dict | None:
        box: dict[str, object] = {"done": False, "value": None}
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)

        def _cb(data) -> None:
            box["done"] = True
            box["value"] = data
            loop.quit()

        timer.timeout.connect(loop.quit)
        timer.start(timeout_ms)
        editor.flush(_cb)
        loop.exec()
        self.assertTrue(box["done"], "Timeout ao executar flush() no EditorView")
        return box["value"]  # type: ignore[return-value]

    def _select_text_in_editor(self, editor: EditorView, target: str) -> None:
        ok = self._run_js(
            editor,
            f"""
            (() => {{
              const pm = document.querySelector('.ProseMirror');
              if (!pm) return false;
              pm.focus();
              const walker = document.createTreeWalker(pm, NodeFilter.SHOW_TEXT);
              const needle = {json.dumps(target)};
              let node;
              while ((node = walker.nextNode())) {{
                const idx = node.nodeValue.indexOf(needle);
                if (idx !== -1) {{
                  const range = document.createRange();
                  range.setStart(node, idx);
                  range.setEnd(node, idx + needle.length);
                  const sel = window.getSelection();
                  sel.removeAllRanges();
                  sel.addRange(range);
                  document.dispatchEvent(new Event('selectionchange'));
                  return true;
                }}
              }}
              return false;
            }})()
            """,
        )
        self.assertTrue(ok, f"Texto {target!r} não encontrado no DOM do editor")
        shown = self._wait_until(
            editor,
            "!document.getElementById('selection-toolbar').hidden",
            timeout_ms=3000,
        )
        self.assertTrue(shown, "Toolbar flutuante de seleção não apareceu")

    def test_toolbar_markup_and_theme_css(self) -> None:
        html_text = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        css_text = (WEB_DIR / "editor.css").read_text(encoding="utf-8")

        # Botão de marca-texto (H) posicionado ao lado de S (tachado)
        self.assertRegex(
            html_text,
            re.compile(
                r'data-cmd="strikethrough"[^>]*><s>S</s></button>\s*'
                r'<button[^>]*data-cmd="highlight"[^>]*Ctrl\+Shift\+H[^>]*>.*?H.*?</button>',
                re.DOTALL,
            ),
        )
        self.assertIn("--highlight-bg: #fef08a;", css_text)
        self.assertIn(".ProseMirror mark", css_text)

    def test_wysiwyg_render_and_theme_colors(self) -> None:
        editor = self._create_ready_editor()
        note_path = self.root / "destaque.md"
        md = "Texto com ==trecho destacado== e **==negrito grifado==**.\n"
        storage.write_note(note_path, md)

        editor.set_theme(theme.LIGHT, theme.palette(theme.LIGHT).editor_bg)
        editor.load_document(note_path, md, focus=True)
        self.assertTrue(
            self._wait_until(
                editor,
                "document.querySelectorAll('.ProseMirror mark').length === 2",
            ),
            "Os dois trechos <mark> não foram renderizados no ProseMirror",
        )

        info = self._run_js_json(
            editor,
            """
            (() => {
              const marks = Array.from(document.querySelectorAll('.ProseMirror mark'));
              const style = getComputedStyle(marks[0]);
              return {
                texts: marks.map((m) => m.textContent),
                secondHasStrong: Boolean(marks[1].closest('strong') || marks[1].querySelector('strong')),
                lightBg: style.backgroundColor,
                lightColor: style.color,
              };
            })()
            """,
        )
        self.assertEqual(info["texts"], ["trecho destacado", "negrito grifado"])
        self.assertTrue(info["secondHasStrong"])
        # Amarelo pastel #fef08a no Tema Claro
        self.assertEqual(info["lightBg"], "rgb(254, 240, 138)")

        # Alterna para Tema Escuro e confirma tom âmbar escuro discreto (sem vermelho vivo)
        editor.set_theme(theme.DARK, theme.palette(theme.DARK).editor_bg)
        self.assertTrue(
            self._wait_until(
                editor,
                "document.documentElement.dataset.theme === 'dark'",
            )
        )
        dark_info = self._run_js_json(
            editor,
            """
            (() => {
              const mark = document.querySelector('.ProseMirror mark');
              const style = getComputedStyle(mark);
              return { bg: style.backgroundColor, color: style.color };
            })()
            """,
        )
        self.assertEqual(dark_info["bg"], "rgb(77, 62, 26)")
        self.assertEqual(dark_info["color"], "rgb(243, 231, 184)")

    def test_toggle_highlight_via_toolbar_button_and_shortcut(self) -> None:
        editor = self._create_ready_editor()
        note_path = self.root / "toggle.md"
        initial_md = "Palavra normal aqui.\n"
        storage.write_note(note_path, initial_md)

        editor.load_document(note_path, initial_md, focus=True)
        self.assertTrue(
            self._wait_until(
                editor,
                "(document.querySelector('.ProseMirror')?.textContent || '').includes('Palavra normal aqui.')",
            )
        )

        # 1. Aplicar grifo pelo botão da toolbar flutuante
        self._select_text_in_editor(editor, "normal")
        active_before = self._run_js(
            editor,
            "document.querySelector('#toolbar-buttons button[data-cmd=\"highlight\"]').classList.contains('is-active')",
        )
        self.assertFalse(active_before)

        self._run_js(
            editor,
            """
            (() => {
              const btn = document.querySelector('#toolbar-buttons button[data-cmd="highlight"]');
              btn.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true }));
              return true;
            })()
            """,
        )
        self.assertTrue(
            self._wait_until(
                editor,
                "document.querySelector('.ProseMirror mark')?.textContent === 'normal'",
            )
        )
        active_after = self._run_js(
            editor,
            "document.querySelector('#toolbar-buttons button[data-cmd=\"highlight\"]').classList.contains('is-active')",
        )
        self.assertTrue(active_after)

        flushed = self._flush_editor(editor)
        self.assertIsNotNone(flushed)
        self.assertEqual(flushed["markdown"].strip(), "Palavra ==normal== aqui.")
        self.assertNotIn("<mark", flushed["markdown"])

        # 2. Remover grifo clicando novamente no botão (toggle)
        self._select_text_in_editor(editor, "normal")
        self._run_js(
            editor,
            """
            (() => {
              const btn = document.querySelector('#toolbar-buttons button[data-cmd="highlight"]');
              btn.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true }));
              return true;
            })()
            """,
        )
        self.assertTrue(
            self._wait_until(
                editor,
                "document.querySelectorAll('.ProseMirror mark').length === 0",
            )
        )
        flushed_removed = self._flush_editor(editor)
        self.assertIsNotNone(flushed_removed)
        self.assertEqual(flushed_removed["markdown"].strip(), "Palavra normal aqui.")

        # 3. Aplicar grifo via atalho Ctrl+Shift+H
        self._select_text_in_editor(editor, "normal")
        self._run_js(
            editor,
            """
            (() => {
              const pm = document.querySelector('.ProseMirror');
              pm.dispatchEvent(new KeyboardEvent('keydown', {
                key: 'H',
                code: 'KeyH',
                ctrlKey: true,
                shiftKey: true,
                bubbles: true,
                cancelable: true,
              }));
              return true;
            })()
            """,
        )
        self.assertTrue(
            self._wait_until(
                editor,
                "document.querySelector('.ProseMirror mark')?.textContent === 'normal'",
            )
        )
        flushed_sc = self._flush_editor(editor)
        self.assertIsNotNone(flushed_sc)
        self.assertEqual(flushed_sc["markdown"].strip(), "Palavra ==normal== aqui.")

        # 4. Remover grifo via atalho Ctrl+Shift+H (toggle)
        self._select_text_in_editor(editor, "normal")
        self._run_js(
            editor,
            """
            (() => {
              const pm = document.querySelector('.ProseMirror');
              pm.dispatchEvent(new KeyboardEvent('keydown', {
                key: 'H',
                code: 'KeyH',
                ctrlKey: true,
                shiftKey: true,
                bubbles: true,
                cancelable: true,
              }));
              return true;
            })()
            """,
        )
        self.assertTrue(
            self._wait_until(
                editor,
                "document.querySelectorAll('.ProseMirror mark').length === 0",
            )
        )
        flushed_sc_off = self._flush_editor(editor)
        self.assertIsNotNone(flushed_sc_off)
        self.assertEqual(flushed_sc_off["markdown"].strip(), "Palavra normal aqui.")

    def test_markdown_roundtrip_and_combined_formatting(self) -> None:
        editor = self._create_ready_editor()
        note_path = self.root / "roundtrip.md"
        original_md = (
            "Simples: ==trecho==\n\n"
            "Combinado: **==negrito grifado==**\n\n"
            "Equacao: a = b\n"
        )
        storage.write_note(note_path, original_md)

        editor.load_document(note_path, storage.read_note(note_path), focus=True)
        self.assertTrue(
            self._wait_until(
                editor,
                "document.querySelectorAll('.ProseMirror mark').length === 2",
            )
        )

        # Alterna para modo código-fonte para obter a serialização exata do Milkdown
        editor.set_source_mode(True)
        self.assertTrue(
            self._wait_until(
                editor,
                "!document.getElementById('source-editor').hidden",
            )
        )
        serialized = self._run_js(
            editor,
            "document.getElementById('source-editor').value",
        )
        self.assertIn("==trecho==", serialized)
        self.assertIn("**==negrito grifado==**", serialized)
        self.assertIn("a = b", serialized)
        self.assertNotIn("<mark", serialized)

        # Salva o Markdown serializado no disco e recarrega em WYSIWYG (round-trip completo)
        storage.write_note(note_path, serialized)
        reloaded_disk = storage.read_note(note_path)
        self.assertEqual(reloaded_disk, serialized)

        editor.set_source_mode(False)
        editor.load_document(note_path, reloaded_disk, focus=True)
        self.assertTrue(
            self._wait_until(
                editor,
                "document.querySelectorAll('.ProseMirror mark').length === 2",
            )
        )
        marks_after = self._run_js_json(
            editor,
            "Array.from(document.querySelectorAll('.ProseMirror mark')).map((m) => m.textContent)",
        )
        self.assertEqual(marks_after, ["trecho", "negrito grifado"])


if __name__ == "__main__":
    unittest.main()
