"""Testes do formato .taedraw, do suporte no storage e do canvas/visualização de desenho."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from mdnotes import storage, theme
from mdnotes.sidebar import PATH_ROLE, Sidebar
from mdnotes.drawing_model import (
    DrawingFormatError,
    Stroke,
    dumps_document,
    loads_document,
    resolve_color,
)


class DrawingModelAndStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_roundtrip_serialization(self) -> None:
        stroke = Stroke("abc", "blue", 3.4, False, [(1.0, 2.0, 0.5), (3.126, 4.0, 1.0)])
        text = dumps_document([stroke], "lines")
        doc = loads_document(text)
        self.assertEqual(doc.background, "lines")
        self.assertEqual(len(doc.strokes), 1)
        got = doc.strokes[0]
        self.assertEqual((got.id, got.color, got.width, got.highlighter), ("abc", "blue", 3.4, False))
        self.assertEqual(got.points[1], (3.13, 4.0, 1.0))
        raw = stroke.to_dict()
        self.assertEqual(set(raw), {"id", "cor", "espessura_base", "is_highlighter", "pontos"})

    def test_invalid_documents(self) -> None:
        self.assertEqual(loads_document("").strokes, [])
        with self.assertRaises(DrawingFormatError):
            loads_document("{nao json")
        with self.assertRaises(DrawingFormatError):
            loads_document('{"formato": "outro"}')
        bad = '{"formato":"taedraw","tracos":[{"id":"x","espessura_base":2,"pontos":[[1,2]]}]}'
        with self.assertRaises(DrawingFormatError):
            loads_document(bad)

    def test_color_resolution_adapts_to_theme(self) -> None:
        self.assertNotEqual(resolve_color("ink", False), resolve_color("ink", True))
        self.assertEqual(resolve_color("#112233", True), "#112233")
        self.assertEqual(resolve_color("lixo", False), resolve_color("ink", False))

    def test_create_list_rename_move_drawing(self) -> None:
        d1 = storage.create_drawing(self.root)
        d2 = storage.create_drawing(self.root)
        note = storage.create_note(self.root, "Nota")
        self.assertEqual(d1.suffix, ".taedraw")
        self.assertNotEqual(d1, d2)
        self.assertEqual(loads_document(storage.read_note(d1)).strokes, [])

        listed = storage.list_notes(self.root)
        self.assertIn(d1, listed)
        self.assertIn(note, listed)

        renamed = storage.rename_note(d1, "Esboço.taedraw")
        self.assertEqual(renamed.name, "Esboço.taedraw")
        with self.assertRaises(storage.NoteError) as ctx:
            storage.rename_note(d2, "Esboço")
        self.assertIn("desenho", str(ctx.exception))

        sub = storage.create_subfolder(self.root, "Sub")
        moved = storage.move_item(renamed, sub)
        self.assertEqual(moved.parent, sub)

    def test_search_matches_drawing_by_name_only(self) -> None:
        d = storage.create_drawing(self.root, "Planta baixa")
        storage.clear_search_cache()
        self.assertIn(d, storage.search_notes(self.root, "planta"))
        self.assertNotIn(d, storage.search_notes(self.root, "formato"))


class SidebarDrawingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_new_drawing_button_and_tree_item(self) -> None:
        import gc

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            drawing = storage.create_drawing(root, "Rabisco")
            sidebar = Sidebar()
            sidebar.apply_theme(theme.palette(theme.LIGHT), False)
            sidebar.set_folder(root)
            sidebar.set_notes(storage.list_notes(root), None)

            emitted: list[Path] = []
            sidebar.newDrawingRequested.connect(emitted.append)
            sidebar.new_drawing_btn.click()
            self.assertEqual(emitted, [root])
            self.assertEqual(sidebar.new_drawing_btn.text(), "Novo desenho")

            item = sidebar.tree.invisibleRootItem().child(0)
            self.assertEqual(Path(item.data(0, PATH_ROLE)), drawing)
            self.assertFalse(item.icon(0).isNull())

            sidebar.close()
            sidebar.deleteLater()
            self._app.processEvents()
            gc.collect()


if __name__ == "__main__":
    unittest.main()
