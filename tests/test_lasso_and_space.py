"""Testes da ferramenta Laço (Lasso Select), barra de ações da seleção e Abrir Espaço Vertical."""

from __future__ import annotations

import gc
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QSettings, Qt
from PySide6.QtWidgets import QApplication

from mdnotes import storage, theme
from mdnotes.drawing_canvas import (
    TOOL_INSERT_SPACE,
    TOOL_LASSO,
    TOOL_PEN,
    LassoPathItem,
    SpaceGuideItem,
    StrokeSelectionBoxItem,
)
from mdnotes.drawing_model import Stroke, loads_document
from mdnotes.drawing_view import DrawingView


class LassoSelectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    @classmethod
    def tearDownClass(cls) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.clear()
        cls._app.processEvents()
        gc.collect()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.drawing_path = storage.create_drawing(self.root, "LassoTest")
        self._settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        self.view = DrawingView(autosave_ms=50, settings=self._settings)
        self.view.resize(900, 700)
        self.view.apply_theme(theme.palette(theme.LIGHT))
        self.view.load_file(self.drawing_path)
        self.canvas = self.view.canvas

    def tearDown(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.clear()
        self.view.cleanup()
        self.view.close()
        self.view.deleteLater()
        self.canvas = None
        self.view = None
        self._app.processEvents()
        gc.collect()
        self._tmp.cleanup()

    def _add_sample_strokes(self) -> tuple[Stroke, Stroke, Stroke]:
        s1 = Stroke("s1", "ink", 3.4, False, [(100.0, 100.0, 0.8), (160.0, 100.0, 0.8), (160.0, 140.0, 0.8)])
        s2 = Stroke("s2", "blue", 3.4, False, [(120.0, 110.0, 0.7), (150.0, 130.0, 0.7)])
        s3 = Stroke("s3", "green", 3.4, False, [(500.0, 500.0, 0.9), (620.0, 520.0, 0.9)])
        pid = self.canvas.page_id_at(0)
        self.canvas.add_stroke(s1, page_id=pid)
        self.canvas.add_stroke(s2, page_id=pid)
        self.canvas.add_stroke(s3, page_id=pid)
        return s1, s2, s3

    def _draw_lasso_polygon(self, pts: list[tuple[float, float]]) -> list[str]:
        self.view.set_tool(TOOL_LASSO)
        self.canvas.begin_lasso(QPointF(*pts[0]))
        self.assertIsInstance(self.canvas._lasso_path_item, LassoPathItem)
        for x, y in pts[1:]:
            self.canvas.extend_lasso(QPointF(x, y))
        return self.canvas.end_lasso()

    def test_lasso_selects_strokes_inside_polygon_and_shows_bounding_box(self) -> None:
        self._add_sample_strokes()
        selected = self._draw_lasso_polygon([
            (80.0, 80.0),
            (200.0, 80.0),
            (200.0, 180.0),
            (80.0, 180.0),
        ])
        self.assertEqual(set(selected), {"s1", "s2"})
        self.assertNotIn("s3", selected)
        self.assertTrue(self.canvas.has_stroke_selection)
        self.assertIsInstance(self.canvas._selection_box, StrokeSelectionBoxItem)
        self.assertTrue(self.view.lasso_btn.isChecked())

        # Trocar de ferramenta limpa a seleção
        self.view.set_tool(TOOL_PEN)
        self.assertFalse(self.canvas.has_stroke_selection)
        self.assertIsNone(self.canvas._selection_box)

    def test_lasso_move_updates_real_coordinates_with_single_undo_and_saves(self) -> None:
        self._add_sample_strokes()
        self._draw_lasso_polygon([
            (80.0, 80.0),
            (200.0, 80.0),
            (200.0, 180.0),
            (80.0, 180.0),
        ])
        orig_s1_x0, orig_s1_y0, _ = self.canvas._items["s1"].stroke.points[0]
        orig_s3 = list(self.canvas._items["s3"].stroke.points)

        box_center = self.canvas._selection_box.mapToScene(self.canvas._selection_box.rect().center())
        self.canvas._begin_lasso_drag("move", box_center)
        self.canvas._do_lasso_drag(QPointF(box_center.x() + 60.0, box_center.y() + 45.0))
        self.canvas._end_lasso_drag()

        new_s1_x0, new_s1_y0, _ = self.canvas._items["s1"].stroke.points[0]
        self.assertAlmostEqual(new_s1_x0, orig_s1_x0 + 60.0, delta=0.6)
        self.assertAlmostEqual(new_s1_y0, orig_s1_y0 + 45.0, delta=0.6)
        # Traço fora da seleção não foi movido
        self.assertEqual(list(self.canvas._items["s3"].stroke.points), orig_s3)

        # Persiste no .taedraw
        self.assertTrue(self.view.flush())
        reloaded = loads_document(storage.read_note(self.drawing_path))
        by_id = {s.id: s for s in reloaded.strokes}
        self.assertAlmostEqual(by_id["s1"].points[0][0], orig_s1_x0 + 60.0, delta=0.6)
        self.assertAlmostEqual(by_id["s1"].points[0][1], orig_s1_y0 + 45.0, delta=0.6)

        # Ctrl+Z desfaz toda a movimentação em uma única ação
        self.view.undo()
        undone_x0, undone_y0, _ = self.canvas._items["s1"].stroke.points[0]
        self.assertAlmostEqual(undone_x0, orig_s1_x0, delta=0.5)
        self.assertAlmostEqual(undone_y0, orig_s1_y0, delta=0.5)

        # Ctrl+Y refaz
        self.view.redo()
        redone_x0, redone_y0, _ = self.canvas._items["s1"].stroke.points[0]
        self.assertAlmostEqual(redone_x0, orig_s1_x0 + 60.0, delta=0.6)
        self.assertAlmostEqual(redone_y0, orig_s1_y0 + 45.0, delta=0.6)

    def test_lasso_proportional_resize_with_corner_handle_and_undo(self) -> None:
        self._add_sample_strokes()
        self._draw_lasso_polygon([
            (80.0, 80.0),
            (200.0, 80.0),
            (200.0, 180.0),
            (80.0, 180.0),
        ])
        orig_box = self.canvas._selection_box.rect()
        orig_w = orig_box.width()
        orig_h = orig_box.height()
        orig_ratio = orig_w / orig_h
        orig_span_x = (
            max(p[0] for p in self.canvas._items["s1"].stroke.points)
            - min(p[0] for p in self.canvas._items["s1"].stroke.points)
        )

        br_scene = self.canvas._selection_box.mapToScene(orig_box.bottomRight())
        self.canvas._begin_lasso_drag("br", br_scene)
        # Arrasta o canto inferior direito para dobrar a largura
        self.canvas._do_lasso_drag(QPointF(br_scene.x() + orig_w, br_scene.y() + orig_h))
        self.canvas._end_lasso_drag()

        new_box = self.canvas._selection_box.rect()
        new_span_x = (
            max(p[0] for p in self.canvas._items["s1"].stroke.points)
            - min(p[0] for p in self.canvas._items["s1"].stroke.points)
        )
        self.assertGreater(new_span_x, orig_span_x * 1.8)
        self.assertAlmostEqual(new_box.width() / new_box.height(), orig_ratio, delta=0.15)

        # Tema escuro não quebra o overlay de seleção
        self.view.apply_theme(theme.palette(theme.DARK))
        self.assertTrue(self.canvas.has_stroke_selection)

        # Ctrl+Z restaura escala original
        self.view.undo()
        restored_span_x = (
            max(p[0] for p in self.canvas._items["s1"].stroke.points)
            - min(p[0] for p in self.canvas._items["s1"].stroke.points)
        )
        self.assertAlmostEqual(restored_span_x, orig_span_x, delta=0.5)

    def test_selection_action_bar_overlay_recolor_duplicate_delete_and_undo(self) -> None:
        self._add_sample_strokes()
        # Overlay embutido QFrame (nunca Qt.Popup)
        self.assertIs(self.view.selection_bar.parent(), self.view)
        self.assertFalse(bool(self.view.selection_bar.windowFlags() & Qt.WindowType.Popup))
        self.assertTrue(self.view.selection_bar.isHidden())

        self._draw_lasso_polygon([
            (80.0, 80.0),
            (200.0, 80.0),
            (200.0, 180.0),
            (80.0, 180.0),
        ])
        self.assertFalse(self.view.selection_bar.isHidden())

        # Trocar cor em lote via botão da barra (slot 2 = green)
        self.view.selection_color_btns[2].click()
        self.assertEqual(self.canvas._items["s1"].stroke.color, "green")
        self.assertEqual(self.canvas._items["s2"].stroke.color, "green")
        self.view.undo()
        self.assertEqual(self.canvas._items["s1"].stroke.color, "ink")
        self.assertEqual(self.canvas._items["s2"].stroke.color, "blue")
        self.view.redo()
        self.assertEqual(self.canvas._items["s1"].stroke.color, "green")
        self.assertEqual(self.canvas._items["s2"].stroke.color, "green")

        # Duplicar seleção (Ctrl+D)
        self.assertEqual(self.canvas.stroke_count, 3)
        dups = self.view.duplicate_selected_strokes()
        self.assertEqual(len(dups), 2)
        self.assertEqual(self.canvas.stroke_count, 5)
        self.assertEqual(set(self.canvas.selected_stroke_ids), {d.id for d in dups})
        # Verifica deslocamento para baixo/direita
        orig_x0, orig_y0, _ = self.canvas._items["s1"].stroke.points[0]
        dup_s1 = next(d for d in dups if len(d.points) == 3)
        self.assertGreater(dup_s1.points[0][0], orig_x0)
        self.assertGreater(dup_s1.points[0][1], orig_y0)

        # Excluir seleção duplicada em uma única ação desfazível
        removed = self.view.delete_selected_strokes()
        self.assertEqual(len(removed), 2)
        self.assertEqual(self.canvas.stroke_count, 3)
        self.assertFalse(self.canvas.has_stroke_selection)
        self.assertTrue(self.view.selection_bar.isHidden())

        # Desfazer restaura os dois traços removidos de uma vez
        self.view.undo()
        self.assertEqual(self.canvas.stroke_count, 5)

    def test_copy_and_paste_strokes_across_pages_with_undo(self) -> None:
        self._add_sample_strokes()
        self._draw_lasso_polygon([
            (80.0, 80.0),
            (200.0, 80.0),
            (200.0, 180.0),
            (80.0, 180.0),
        ])
        self.assertTrue(self.view.copy_selected_strokes())

        # Cola na mesma página
        self.assertTrue(self.view.paste_from_clipboard())
        self.assertEqual(self.canvas.stroke_count, 5)
        p1_id = self.canvas.page_id_at(0)
        self.assertEqual(self.canvas.selection_page_id, p1_id)

        # Insere segunda página e navega até ela
        page2 = self.view.insert_blank_page_after_current()
        self.canvas.scroll_to_page(1)
        self.assertEqual(self.canvas.page_id_at(self.canvas.current_page_index), page2.page_id)

        # Cola na página 2
        self.assertTrue(self.view.paste_from_clipboard())
        self.assertEqual(self.canvas.stroke_count, 7)
        self.assertEqual(self.canvas.selection_page_id, page2.page_id)
        for sid in self.canvas.selected_stroke_ids:
            self.assertEqual(self.canvas.stroke_page_id(sid), page2.page_id)

        # Salva e recarrega para garantir persistência correta por página
        self.assertTrue(self.view.flush())
        reloaded = loads_document(storage.read_note(self.drawing_path))
        self.assertEqual(len(reloaded.pages), 2)
        self.assertEqual(len(reloaded.pages[1].strokes), 2)

        # Ctrl+Z desfaz a colagem na página 2 em uma única operação
        self.view.undo()
        self.assertEqual(self.canvas.stroke_count, 5)

    def test_insert_space_opens_and_closes_vertical_gap_with_undo_and_save(self) -> None:
        self._add_sample_strokes()
        # s1 e s2 estão em y ~ 100..140; s3 está em y ~ 500..520
        orig_s1 = list(self.canvas._items["s1"].stroke.points)
        orig_s3_y0 = self.canvas._items["s3"].stroke.points[0][1]

        self.view.set_tool(TOOL_INSERT_SPACE)
        self.assertTrue(self.view.insert_space_btn.isChecked())

        # Corte em y=300 e arraste para baixo (+120px)
        self.canvas.begin_insert_space(QPointF(250.0, 300.0))
        self.assertIsInstance(self.canvas._space_guide, SpaceGuideItem)
        self.canvas.extend_insert_space(QPointF(250.0, 420.0))
        moved_count = self.canvas.end_insert_space()

        self.assertEqual(moved_count, 1)
        self.assertIsNone(self.canvas._space_guide)
        # Traços acima do corte (s1, s2) permanecem intactos
        self.assertEqual(list(self.canvas._items["s1"].stroke.points), orig_s1)
        # Traço abaixo do corte (s3) desceu 120px
        self.assertAlmostEqual(self.canvas._items["s3"].stroke.points[0][1], orig_s3_y0 + 120.0, delta=0.5)

        # Salva e verifica no .taedraw
        self.assertTrue(self.view.flush())
        reloaded = loads_document(storage.read_note(self.drawing_path))
        by_id = {s.id: s for s in reloaded.strokes}
        self.assertAlmostEqual(by_id["s3"].points[0][1], orig_s3_y0 + 120.0, delta=0.5)

        # Arraste para cima (fechar espaço vazio em -80px)
        self.canvas.begin_insert_space(QPointF(250.0, 400.0))
        self.canvas.extend_insert_space(QPointF(250.0, 320.0))
        self.canvas.end_insert_space()
        self.assertAlmostEqual(self.canvas._items["s3"].stroke.points[0][1], orig_s3_y0 + 40.0, delta=0.5)

        # Ctrl+Z desfaz o fechamento (-80px) e depois a abertura (+120px)
        self.view.undo()
        self.assertAlmostEqual(self.canvas._items["s3"].stroke.points[0][1], orig_s3_y0 + 120.0, delta=0.5)
        self.view.undo()
        self.assertAlmostEqual(self.canvas._items["s3"].stroke.points[0][1], orig_s3_y0, delta=0.5)

        # Ctrl+Y refaz a abertura
        self.view.redo()
        self.assertAlmostEqual(self.canvas._items["s3"].stroke.points[0][1], orig_s3_y0 + 120.0, delta=0.5)


if __name__ == "__main__":
    unittest.main()
