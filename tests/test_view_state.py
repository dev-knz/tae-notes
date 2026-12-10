"""Testes da persistência da posição de leitura/viewport por documento no DrawingView."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from mdnotes import storage
from mdnotes.drawing.view import DrawingView


class ViewStatePersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        self.view = DrawingView(settings=self.settings)
        self.view.set_workspace(self.root)
        self.view.resize(900, 700)
        self.view.show()
        self.app.processEvents()

    def tearDown(self) -> None:
        self.view.close()
        self._tmp.cleanup()

    def _paged(self, name: str, pages: int) -> Path:
        path = storage.create_drawing(self.root, name)
        self.view.load_file(path)
        self.app.processEvents()
        for _ in range(pages - self.view.canvas.page_count):
            self.view.insert_blank_page_after_current()
        self.view.flush()
        return path

    def _open(self, path: Path) -> None:
        self.view.load_file(path)
        self.app.processEvents()
        self.app.processEvents()

    def test_switching_documents_keeps_independent_pages(self) -> None:
        a = self._paged("a", 5)
        b = self._paged("b", 5)
        self._open(a)
        self.view.go_to_page(4)
        self._open(b)
        self.view.go_to_page(2)
        self._open(a)
        self.assertEqual(self.view.canvas.current_page_index, 3)
        self._open(b)
        self.assertEqual(self.view.canvas.current_page_index, 1)
        self.assertFalse(self.view.is_dirty)

    def test_scroll_does_not_dirty_document_and_debounces(self) -> None:
        a = self._paged("a", 4)
        self._open(a)
        before = a.read_text(encoding="utf-8")
        self.view.go_to_page(3)
        self.assertTrue(self.view._view_save_timer.isActive())
        self.view._save_view_state()
        self.assertFalse(self.view.is_dirty)
        self.assertEqual(a.read_text(encoding="utf-8"), before)
        self.assertIn("viewState/a.taedraw", self.settings.allKeys())

    def test_infinite_canvas_restores_center_and_zoom(self) -> None:
        path = storage.create_drawing(self.root, "quadro", mode="infinite")
        self._open(path)
        self.view.canvas.zoom_by(1.5)
        self.view.canvas.centerOn(400.0, -250.0)
        zoom = self.view.canvas.scale_factor
        self.view.flush()
        self.view._save_view_state()
        other = self._paged("outro", 2)
        self._open(other)
        self._open(path)
        center = self.view.canvas.visible_center_scene()
        self.assertAlmostEqual(self.view.canvas.scale_factor, zoom, places=4)
        self.assertAlmostEqual(center.x(), 400.0, delta=2.0)
        self.assertAlmostEqual(center.y(), -250.0, delta=2.0)

    def test_page_is_clamped_when_document_has_fewer_pages(self) -> None:
        a = self._paged("a", 3)
        self.view.clear_document()
        self.settings.setValue("viewState/a.taedraw", '{"page": 99, "zoom": 1.0}')
        self._open(a)
        self.assertEqual(self.view.canvas.current_page_index, 2)
        self.view.clear_document()
        self.settings.setValue("viewState/a.taedraw", '{"page": -5, "zoom": 1.0}')
        self._open(a)
        self.assertEqual(self.view.canvas.current_page_index, 0)

    def test_rename_and_directory_move_migrate_keys(self) -> None:
        a = self._paged("a", 4)
        self._open(a)
        self.view.go_to_page(3)
        renamed = storage.rename_note(a, "renomeado")
        self.view.relocate_view_state(a, renamed)
        self.assertNotIn("viewState/a.taedraw", self.settings.allKeys())
        self.assertIn("viewState/renomeado.taedraw", self.settings.allKeys())
        self.view.set_path(renamed)
        self._open(renamed)
        self.assertEqual(self.view.canvas.current_page_index, 2)

        folder = self.root / "pasta"
        folder.mkdir()
        self.view.flush()
        moved = storage.move_item(renamed, folder)
        self.view.relocate_view_state(renamed, moved)
        self.assertIn("viewState/pasta/renomeado.taedraw", self.settings.allKeys())
        self.assertNotIn("viewState/renomeado.taedraw", self.settings.allKeys())

    def test_cleanup_saves_position(self) -> None:
        a = self._paged("a", 4)
        self._open(a)
        self.view.go_to_page(4)
        self.view.cleanup()
        self.assertIn('"page": 3', str(self.settings.value("viewState/a.taedraw")))


if __name__ == "__main__":
    unittest.main()
