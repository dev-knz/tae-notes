"""Testes do formato .taedraw, do suporte no storage e do canvas/visualização de desenho."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QPointingDevice, QTabletEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from mdnotes import storage, theme
from mdnotes.drawing_canvas import TOOL_ERASER, TOOL_PEN, DrawingCanvas, StrokeItem
from mdnotes.drawing_view import DrawingView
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


def _tablet_event(kind, x: float, y: float, pressure: float) -> QTabletEvent:
    pressed = kind != QEvent.Type.TabletRelease
    button = Qt.MouseButton.LeftButton if pressed else Qt.MouseButton.NoButton
    pos = QPointF(x, y)
    return QTabletEvent(
        kind, QPointingDevice.primaryPointingDevice(), pos, pos, pressure,
        0.0, 0.0, 0.0, 0.0, 0.0, Qt.KeyboardModifier.NoModifier, button, button,
    )


class DrawingCanvasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.canvas = DrawingCanvas(use_opengl=False)
        self.canvas.resize(900, 700)
        self.canvas.show()
        self.canvas.reset_view()
        self._app.processEvents()
        self.added: list = []
        self.erased: list = []
        self.canvas.strokeAdded.connect(self.added.append)
        self.canvas.strokesErased.connect(self.erased.append)

    def tearDown(self) -> None:
        import gc

        self.canvas.close()
        self.canvas.deleteLater()
        self._app.processEvents()
        gc.collect()

    def _draw_with_pen(self, x0: float, y0: float, n: int = 8, step: float = 12.0) -> None:
        c = self.canvas
        c.tabletEvent(_tablet_event(QEvent.Type.TabletPress, x0, y0, 0.2))
        for i in range(1, n + 1):
            c.tabletEvent(_tablet_event(QEvent.Type.TabletMove, x0 + i * step, y0 + i * 3, 0.2 + i * 0.1))
        c.tabletEvent(_tablet_event(QEvent.Type.TabletRelease, x0 + n * step, y0 + n * 3, 0.0))

    def test_pen_records_pressure_and_flags(self) -> None:
        self.assertFalse(self.canvas.is_tablet_active)
        self._draw_with_pen(100, 100)
        self.assertFalse(self.canvas.is_tablet_active)
        self.assertEqual(len(self.added), 1)
        stroke = self.added[0]
        pressures = [p for _x, _y, p in stroke.points]
        self.assertEqual(pressures[0], pressures[0])
        self.assertGreater(max(pressures), min(pressures))
        item = self.canvas._items[stroke.id]
        self.assertLess(item.segment_width(0.1), item.segment_width(1.0))
        self.assertEqual(self.canvas.stroke_count, 1)

    def test_mouse_ignored_while_tablet_active_but_works_as_fallback(self) -> None:
        c = self.canvas
        vp = c.viewport()
        # Caneta em contato: mouse "fantasma" não pode gerar traço duplicado.
        c.tabletEvent(_tablet_event(QEvent.Type.TabletPress, 100, 100, 0.5))
        QTest.mousePress(vp, Qt.MouseButton.LeftButton, pos=QPoint(300, 300))
        QTest.mouseMove(vp, QPoint(340, 320))
        QTest.mouseRelease(vp, Qt.MouseButton.LeftButton, pos=QPoint(340, 320))
        c.tabletEvent(_tablet_event(QEvent.Type.TabletMove, 140, 120, 0.5))
        c.tabletEvent(_tablet_event(QEvent.Type.TabletRelease, 140, 120, 0.0))
        self.assertEqual(len(self.added), 1)

        # Sem caneta ativa (após a janela de guarda), o mouse funciona como fallback.
        c._last_tablet_ts = 0.0
        QTest.mousePress(vp, Qt.MouseButton.LeftButton, pos=QPoint(300, 300))
        QTest.mouseMove(vp, QPoint(340, 320))
        QTest.mouseMove(vp, QPoint(380, 340))
        QTest.mouseRelease(vp, Qt.MouseButton.LeftButton, pos=QPoint(380, 340))
        self.assertEqual(len(self.added), 2)

    def test_stroke_eraser_removes_whole_stroke(self) -> None:
        c = self.canvas
        self._draw_with_pen(100, 100, n=10)
        self._draw_with_pen(100, 400, n=10)
        self.assertEqual(c.stroke_count, 2)
        c.set_tool(TOOL_ERASER)
        c._last_tablet_ts = 0.0
        # Clique sobre o primeiro traço apaga o objeto inteiro.
        c.tabletEvent(_tablet_event(QEvent.Type.TabletPress, 160, 118, 0.5))
        c.tabletEvent(_tablet_event(QEvent.Type.TabletRelease, 160, 118, 0.0))
        self.assertEqual(c.stroke_count, 1)
        self.assertEqual(len(self.erased), 1)
        self.assertEqual(len(self.erased[0]), 1)
        self.assertEqual(len(self.added), 2)

    def test_pan_zoom_and_theme(self) -> None:
        c = self.canvas
        before = c.scale_factor
        c.zoom_by(1.5)
        self.assertAlmostEqual(c.scale_factor, before * 1.5, places=3)
        c.zoom_by(1000.0)
        self.assertLessEqual(c.scale_factor, 6.0 + 1e-9)
        c.zoom_by(1e-6)
        self.assertGreaterEqual(c.scale_factor, 0.25 - 1e-9)

        # Pan por botão do meio
        c.reset_view()
        c.zoom_by(2.0)
        hbar = c.horizontalScrollBar()
        start = hbar.value()
        vp = c.viewport()
        c._last_tablet_ts = 0.0
        QTest.mousePress(vp, Qt.MouseButton.MiddleButton, pos=QPoint(400, 300))
        QTest.mouseMove(vp, QPoint(360, 300))
        QTest.mouseRelease(vp, Qt.MouseButton.MiddleButton, pos=QPoint(360, 300))
        self.assertNotEqual(hbar.value(), start)
        self.assertEqual(c.stroke_count, 0)

        # Renderização em temas claro/escuro e com todos os fundos
        from mdnotes import theme

        self._draw_with_pen(100, 100)
        for name in (theme.LIGHT, theme.DARK):
            c.set_theme(theme.palette(name))
            for bg in ("plain", "dots", "lines"):
                c.set_background(bg)
                self.assertFalse(c.grab().isNull())
        self.assertEqual(c._paper, "#1e1e1e")
        self.assertTrue(all(isinstance(i, StrokeItem) for i in c._items.values()))


class DrawingViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.view = DrawingView(use_opengl=False, autosave_ms=20)
        self.view.resize(900, 700)
        self.view.apply_theme(theme.palette(theme.LIGHT))
        self.view.show()
        self.view.canvas.reset_view()
        self._app.processEvents()

    def tearDown(self) -> None:
        import gc

        self.view.close()
        self.view.deleteLater()
        self._app.processEvents()
        gc.collect()
        self._tmp.cleanup()

    def _draw(self, y: float) -> None:
        c = self.view.canvas
        c._last_tablet_ts = 0.0
        c.tabletEvent(_tablet_event(QEvent.Type.TabletPress, 100, y, 0.3))
        for i in range(1, 8):
            c.tabletEvent(_tablet_event(QEvent.Type.TabletMove, 100 + i * 15, y + i * 4, 0.3 + i * 0.08))
        c.tabletEvent(_tablet_event(QEvent.Type.TabletRelease, 205, y + 28, 0.0))

    def test_tools_colors_and_widths(self) -> None:
        v = self.view
        v.color_btns["blue"].click()
        v.width_btns["highlighter"].click()
        self.assertEqual(v.canvas.color, "blue")
        self.assertTrue(v.canvas.is_highlighter)
        v.eraser_btn.click()
        self.assertEqual(v.canvas.tool, TOOL_ERASER)
        v.color_btns["green"].click()  # escolher cor volta para a caneta
        self.assertEqual(v.canvas.tool, TOOL_PEN)
        self.assertTrue(v.pen_btn.isChecked())
        v.width_btns["thin"].click()
        self.assertFalse(v.canvas.is_highlighter)
        v.color_btns["red"].click()
        self.assertEqual(v.canvas.color, "red")
        v.color_btns["purple"].click()
        self.assertEqual(v.canvas.color, "purple")
        self.assertEqual(len(v.color_btns), 6)
        self.assertEqual(len(v.width_btns), 3)

    def test_undo_redo_for_added_and_erased_strokes(self) -> None:
        v = self.view
        self._draw(100)
        self._draw(300)
        self.assertEqual(v.canvas.stroke_count, 2)
        v.undo()
        self.assertEqual(v.canvas.stroke_count, 1)
        v.redo()
        self.assertEqual(v.canvas.stroke_count, 2)

        v.set_tool(TOOL_ERASER)
        c = v.canvas
        c._last_tablet_ts = 0.0
        c.tabletEvent(_tablet_event(QEvent.Type.TabletPress, 160, 100 + 4 * 4, 0.5))
        c.tabletEvent(_tablet_event(QEvent.Type.TabletRelease, 160, 116, 0.0))
        self.assertEqual(c.stroke_count, 1)
        v.undo()  # desfaz a borracha
        self.assertEqual(c.stroke_count, 2)
        v.redo()
        self.assertEqual(c.stroke_count, 1)
        self.assertTrue(v.redo_btn.isEnabled() is False)

    def test_autosave_roundtrip_and_status(self) -> None:
        path = storage.create_drawing(self.root, "Caderno")
        v = self.view
        states: list[tuple[int, bool]] = []
        v.metaChanged.connect(lambda n, d: states.append((n, d)))
        v.load_file(path)
        self.assertEqual(states[-1], (0, False))
        self.assertFalse(v.is_dirty)

        v.color_btns["orange"].click()
        v.width_btns["highlighter"].click()
        self._draw(120)
        self.assertTrue(v.is_dirty)
        self.assertEqual(states[-1], (1, True))

        QTest.qWait(150)  # debounce de 20 ms
        self.assertFalse(v.is_dirty)
        self.assertEqual(states[-1], (1, False))
        saved = loads_document(storage.read_note(path))
        self.assertEqual(len(saved.strokes), 1)
        s0 = saved.strokes[0]
        self.assertEqual((s0.color, s0.width, s0.highlighter), ("orange", 16.0, True))
        self.assertGreaterEqual(len(s0.points), 6)

        # Alterar o fundo também persiste
        v.cycle_background()
        self.assertTrue(v.is_dirty)
        self.assertTrue(v.flush())
        self.assertEqual(loads_document(storage.read_note(path)).background, v.canvas.background)

        # Reabrir reconstrói os traços e mantém "Salvo"
        v2 = DrawingView(use_opengl=False)
        v2.load_file(path)
        try:
            self.assertEqual(v2.canvas.stroke_count, 1)
            self.assertFalse(v2.is_dirty)
            self.assertEqual(v2.canvas.background, v.canvas.background)
            item = next(iter(v2.canvas._items.values()))
            self.assertIsInstance(item, StrokeItem)
            self.assertEqual(item.stroke.points, s0.points)
        finally:
            v2.close()
            v2.deleteLater()
            self._app.processEvents()

    def test_corrupt_file_is_rejected_and_not_overwritten(self) -> None:
        path = self.root / "ruim.taedraw"
        path.write_text("{isso nao e json", encoding="utf-8")
        with self.assertRaises(DrawingFormatError):
            self.view.load_file(path)
        self.assertEqual(path.read_text(encoding="utf-8"), "{isso nao e json")

    def test_toolbar_floats_over_canvas_in_both_themes(self) -> None:
        v = self.view
        for name in (theme.LIGHT, theme.DARK):
            v.apply_theme(theme.palette(name))
            self.assertFalse(v.grab().isNull())
        tb = v._toolbar
        self.assertTrue(tb.isVisible())
        self.assertLess(abs((tb.x() + tb.width() // 2) - v.width() // 2), 3)
        self.assertIn("QFrame#DrawToolbar", theme.stylesheet(theme.palette(theme.DARK)))
        self.assertIn("QToolButton#DrawZoomBtn", theme.stylesheet(theme.palette(theme.DARK)))

    def test_zoom_anchor_and_reset_view_button(self) -> None:
        v = self.view
        c = v.canvas
        c.reset_view()
        self.assertEqual(v.reset_zoom_btn.text(), "100%")

        # Zoom ancorado sob o cursor mantém o mesmo ponto da página sob o cursor
        anchor = QPointF(420.0, 260.0)
        scene_before = c._to_scene(anchor)
        c.zoom_by(2.0, anchor_pos=anchor)
        scene_after = c._to_scene(anchor)
        self.assertAlmostEqual(scene_before.x(), scene_after.x(), delta=3.0)
        self.assertAlmostEqual(scene_before.y(), scene_after.y(), delta=3.0)
        self.assertEqual(v.reset_zoom_btn.text(), "200%")

        # Clicar no botão de reset restaura 100% e centraliza a página na horizontal
        v.reset_zoom_btn.click()
        self.assertEqual(v.reset_zoom_btn.text(), "100%")
        vp_center = QPointF(c.viewport().width() / 2.0, c.viewport().height() / 2.0)
        self.assertAlmostEqual(c._to_scene(vp_center).x(), 500.0, delta=6.0)


if __name__ == "__main__":
    unittest.main()
