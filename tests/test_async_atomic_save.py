"""Testes para escrita atômica (tmp + fsync + os.replace) e auto-save assíncrono em QThreadPool."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QSettings
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from mdnotes import storage, theme
from mdnotes.drawing_model import dumps_document, loads_document
from mdnotes.drawing_view import DrawingView


class AtomicAndAsyncSaveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        self.view = DrawingView(use_opengl=False, autosave_ms=25, settings=self.settings)
        self.view.resize(900, 680)
        self.view.apply_theme(theme.palette(theme.LIGHT))
        self.view.show()
        self._app.processEvents()

    def tearDown(self) -> None:
        import gc

        self.view.close()
        self.view.deleteLater()
        self._app.processEvents()
        gc.collect()
        self._tmp.cleanup()

    def _draw_stroke(self, y: float) -> None:
        c = self.view.canvas
        c.begin_stroke(QPointF(100.0, y), 0.6)
        c.extend_stroke(QPointF(240.0, y + 20.0), 0.6)
        c.end_stroke()

    def test_atomic_write_uses_fsync_and_preserves_original_on_failure(self) -> None:
        path = storage.create_drawing(self.root, "Atomico")
        original_content = path.read_text(encoding="utf-8")

        # Escrita normal usa fsync e não deixa arquivos .tmp residuais
        new_content = dumps_document([], background="grid")
        with patch("mdnotes.storage.os.fsync", wraps=os.fsync) as mock_fsync:
            changed = storage.write_note(path, new_content)
            self.assertTrue(changed)
            mock_fsync.assert_called_once()
        self.assertEqual(path.read_text(encoding="utf-8"), new_content)
        leftover_tmps = [p for p in self.root.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftover_tmps, [])

        # Se os.replace falhar, o arquivo anterior permanece intacto e o .tmp é limpo
        with patch("mdnotes.storage.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                storage.write_note(path, original_content)
        self.assertEqual(path.read_text(encoding="utf-8"), new_content)
        leftover_tmps = [p for p in self.root.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftover_tmps, [])

    def test_autosave_runs_in_background_worker_thread(self) -> None:
        path = storage.create_drawing(self.root, "AsyncThread")
        self.view.load_file(path)

        worker_threads: list[int] = []
        real_write = storage.write_note

        def spy_write(p: Path, text: str) -> bool:
            worker_threads.append(threading.get_ident())
            return real_write(p, text)

        main_tid = threading.get_ident()
        with patch("mdnotes.drawing_view.storage.write_note", side_effect=spy_write):
            self._draw_stroke(150.0)
            self.assertTrue(self.view.is_dirty)
            deadline = 0
            while self.view._save_timer.isActive() and deadline < 50:
                QTest.qWait(20)
                deadline += 1
            self._app.processEvents()
            self.view.wait_for_async_saves(2000)
            self._app.processEvents()

        self.assertGreaterEqual(len(worker_threads), 1)
        self.assertTrue(all(tid != main_tid for tid in worker_threads))
        self.assertFalse(self.view.is_dirty)
        reloaded = loads_document(storage.read_note(path))
        self.assertEqual(len(reloaded.strokes), 1)

    def test_save_revision_counter_discards_stale_tasks_and_keeps_latest_state(self) -> None:
        path = storage.create_drawing(self.root, "Revisoes")
        self.view.load_file(path)

        started = threading.Event()
        release = threading.Event()
        written_counts: list[int] = []
        real_write = storage.write_note

        def controlled_write(p: Path, text: str) -> bool:
            count = len(loads_document(text).strokes)
            written_counts.append(count)
            if not started.is_set():
                started.set()
                release.wait(timeout=3.0)
            return real_write(p, text)

        with patch("mdnotes.drawing_view.storage.write_note", side_effect=controlled_write):
            # Revisão 1: inicia gravação em background e pausa no worker
            self._draw_stroke(100.0)
            self.assertTrue(self.view.save_async())
            self.assertTrue(started.wait(timeout=2.0))

            # Enquanto revisão 1 está gravando, dispara revisões 2 e 3 rapidamente
            self._draw_stroke(200.0)
            self.assertTrue(self.view.save_async())
            self._draw_stroke(300.0)
            self.assertTrue(self.view.save_async())

            # Libera o worker: revisão 2 (obsoleta) deve ser descartada e revisão 3 prevalece
            release.set()
            self.assertTrue(self.view.wait_for_async_saves(3000))
            self._app.processEvents()

        self.assertNotIn(2, written_counts)
        self.assertEqual(written_counts[-1], 3)
        self.assertFalse(self.view.is_dirty)
        final_doc = loads_document(storage.read_note(path))
        self.assertEqual(len(final_doc.strokes), 3)

    def test_close_event_performs_synchronous_flush_for_pending_edits(self) -> None:
        path = storage.create_drawing(self.root, "FecharSeguro")
        # Debounce longo (10s) para garantir que o timer ainda NÃO disparou antes do close()
        v = DrawingView(use_opengl=False, autosave_ms=10_000, settings=self.settings)
        v.resize(800, 600)
        v.load_file(path)
        v.show()
        self._app.processEvents()

        v.canvas.begin_stroke(QPointF(120.0, 120.0), 0.7)
        v.canvas.extend_stroke(QPointF(300.0, 180.0), 0.7)
        v.canvas.end_stroke()
        self.assertTrue(v.is_dirty)
        self.assertTrue(v._save_timer.isActive())

        # Fechar o widget força flush síncrono imediato sem perder a alteração pendente
        v.close()
        v.deleteLater()
        self._app.processEvents()

        reloaded = loads_document(storage.read_note(path))
        self.assertEqual(len(reloaded.strokes), 1)


if __name__ == "__main__":
    unittest.main()
