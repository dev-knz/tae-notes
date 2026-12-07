"""Testes unitários para otimizações de desempenho do canvas vetorial (.taedraw).

Cobre:
- Adiamento de auto-save durante traço ativo e reprogramação em `end_stroke`.
- Imutabilidade de `Stroke.points` (`tuple`) e cache O(1) de `_cached_dict` com invalidação.
- Cache LRU de tiles `QPixmap` para pauta, grade e pontilhado (modo paginado e infinito).
- Índice `DrawingCanvas._page_strokes` (O(k)) sincronizado em adição, remoção, undo/redo, laço e espaço.
"""

from __future__ import annotations

import gc
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QSettings
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from mdnotes import storage, theme
from mdnotes.drawing_canvas import (
    _PATTERN_TILE_CACHE,
    PATTERN_SPACING,
    TOOL_INSERT_SPACE,
    TOOL_LASSO,
    clear_pattern_tile_cache,
    pattern_tile_pixmap,
)
from mdnotes.drawing_model import (
    MODE_INFINITE,
    PAGE_TYPE_BLANK,
    Drawing,
    DrawingPage,
    Stroke,
    loads_document,
    new_stroke_id,
)
from mdnotes.drawing_view import DrawingView


class CanvasPerformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        self.view = DrawingView(use_opengl=False, autosave_ms=30, settings=self.settings)
        self.view.resize(900, 680)
        self.view.apply_theme(theme.palette(theme.LIGHT))
        self.view.show()
        self._app.processEvents()

    def tearDown(self) -> None:
        self.view.wait_for_async_saves(2000)
        self.view.close()
        self.view.deleteLater()
        self._app.processEvents()
        gc.collect()
        self._tmp.cleanup()

    def _draw_on_page(self, page_index: int, x0: float, y0: float, x1: float, y1: float) -> Stroke:
        c = self.view.canvas
        pi = c._pages[page_index]
        p0 = pi.mapToScene(QPointF(x0, y0))
        p1 = pi.mapToScene(QPointF(x1, y1))
        c.begin_stroke(p0, 0.6)
        c.extend_stroke(p1, 0.6)
        st = c.end_stroke()
        assert st is not None
        return st

    def _assert_index_consistent(self) -> None:
        c = self.view.canvas
        expected: dict[str, set[str]] = {pi.page_id: set() for pi in c._pages}
        for sid, pid in c._stroke_page.items():
            self.assertIn(sid, c._items)
            expected.setdefault(pid, set()).add(sid)
        self.assertEqual(set(c._page_strokes.keys()), set(expected.keys()))
        for pid, expected_ids in expected.items():
            self.assertEqual(c._page_strokes[pid], expected_ids)
            self.assertEqual(c.page_stroke_count(pid), len(expected_ids))

    # ------------------------------------------------------------------ #
    # 1. Adiamento do auto-save durante traço ativo                      #
    # ------------------------------------------------------------------ #

    def test_autosave_deferred_while_stroke_is_active(self) -> None:
        path = storage.create_drawing(self.root, "DeferredSave")
        self.view.load_file(path)

        write_calls = 0
        real_write = storage.write_note

        def spy_write(p: Path, text: str) -> bool:
            nonlocal write_calls
            write_calls += 1
            return real_write(p, text)

        with patch("mdnotes.drawing_view.storage.write_note", side_effect=spy_write):
            # 1º traço deixa o documento sujo e arma _save_timer (30ms)
            self._draw_on_page(0, 80.0, 100.0, 220.0, 120.0)
            self.assertTrue(self.view.is_dirty)

            # Inicia 2º traço imediatamente e mantém a caneta encostada
            c = self.view.canvas
            pi = c._pages[0]
            c.begin_stroke(pi.mapToScene(QPointF(100.0, 200.0)), 0.7)
            c.extend_stroke(pi.mapToScene(QPointF(260.0, 220.0)), 0.7)
            self.assertTrue(c.has_active_stroke)

            # Mesmo com o timer expirando e chamada direta a save_async(), não grava durante o traço
            QTest.qWait(90)
            self.assertFalse(self.view.save_async())
            self.assertTrue(self.view._deferred_save)
            self.assertEqual(write_calls, 0)

            # Ao soltar a caneta, reprograma o timer e persiste ambos os traços em background
            finished = c.end_stroke()
            self.assertIsNotNone(finished)
            self.assertFalse(c.has_active_stroke)
            self.assertFalse(self.view._deferred_save)
            self.assertTrue(self.view._save_timer.isActive())

            QTest.qWait(120)
            self.view.wait_for_async_saves(2000)
            self._app.processEvents()

        self.assertGreaterEqual(write_calls, 1)
        self.assertFalse(self.view.is_dirty)
        reloaded = loads_document(storage.read_note(path))
        self.assertEqual(len(reloaded.strokes), 2)

    # ------------------------------------------------------------------ #
    # 2. Pontos imutáveis (tuple) + cache O(1) de _cached_dict           #
    # ------------------------------------------------------------------ #

    def test_finalized_stroke_freezes_points_and_caches_serialized_dict(self) -> None:
        path = storage.create_drawing(self.root, "CachedDict")
        self.view.load_file(path)

        st = self._draw_on_page(0, 100.0, 100.0, 240.0, 140.0)
        item = self.view.canvas._items[st.id]

        self.assertIsInstance(st.points, tuple)
        self.assertIsNotNone(item._cached_dict)

        snap1 = self.view._capture_save_snapshot(path, 1)
        snap2 = self.view._capture_save_snapshot(path, 2)
        self.assertIs(snap1.page_stroke_dicts[0][0], item._cached_dict)
        self.assertIs(snap2.page_stroke_dicts[0][0], snap1.page_stroke_dicts[0][0])

        # Recolorir invalida o cache e atualiza no próximo snapshot
        old_dict = item._cached_dict
        self.view.canvas.set_strokes_color({st.id: "#e63946"})
        self.assertIsNone(item._cached_dict)
        snap3 = self.view._capture_save_snapshot(path, 3)
        self.assertIsNot(snap3.page_stroke_dicts[0][0], old_dict)
        self.assertEqual(snap3.page_stroke_dicts[0][0]["cor"], "#e63946")

        # Mover / transformar pontos reconstrói o cache e mantém points como tuple
        moved_pts = [(x + 40.0, y + 30.0, p) for x, y, p in st.points]
        self.view.canvas.set_strokes_points({st.id: moved_pts})
        self.assertIsInstance(item.stroke.points, tuple)
        self.assertIsNotNone(item._cached_dict)
        snap4 = self.view._capture_save_snapshot(path, 4)
        self.assertAlmostEqual(snap4.page_stroke_dicts[0][0]["pontos"][0][0], moved_pts[0][0], places=1)
        self.assertAlmostEqual(snap4.page_stroke_dicts[0][0]["pontos"][0][1], moved_pts[0][1], places=1)

    # ------------------------------------------------------------------ #
    # 3. Cache de tile QPixmap para pauta, grade e pontilhado            #
    # ------------------------------------------------------------------ #

    def test_pattern_tile_cache_reuses_and_renders_all_styles(self) -> None:
        clear_pattern_tile_cache()
        self.assertEqual(len(_PATTERN_TILE_CACHE), 0)

        t_dots_1 = pattern_tile_pixmap("dots", "#ffffff", "#d0d0d0", PATTERN_SPACING)
        t_dots_2 = pattern_tile_pixmap("dots", "#FFFFFF", "#D0D0D0", PATTERN_SPACING)
        self.assertFalse(t_dots_1.isNull())
        self.assertIs(t_dots_1, t_dots_2)
        self.assertEqual(t_dots_1.devicePixelRatio(), 2.0)
        self.assertEqual(t_dots_1.width(), int(PATTERN_SPACING * 2))
        self.assertEqual(t_dots_1.height(), int(PATTERN_SPACING * 2))

        t_lines = pattern_tile_pixmap("lines", "#ffffff", "#d0d0d0", PATTERN_SPACING)
        t_grid = pattern_tile_pixmap("grid", "#ffffff", "#d0d0d0", PATTERN_SPACING)
        t_dark = pattern_tile_pixmap("grid", "#1e1e1e", "#333333", PATTERN_SPACING)
        self.assertIsNot(t_dots_1, t_lines)
        self.assertIsNot(t_lines, t_grid)
        self.assertIsNot(t_grid, t_dark)
        self.assertEqual(len(_PATTERN_TILE_CACHE), 4)

        # Renderiza modos paginado e infinito em todos os estilos sem falhas
        c = self.view.canvas
        for bg in ("dots", "lines", "grid", "blank"):
            c.set_background(bg)
            pm = QPixmap(320, 240)
            pm.fill()
            p = QPainter(pm)
            c.render(p)
            p.end()
            self.assertFalse(pm.isNull())

        c.load_document(
            Drawing(
                background="grid",
                mode=MODE_INFINITE,
                pages=[DrawingPage(page_id="inf-1", type=PAGE_TYPE_BLANK)],
            )
        )
        pm_inf = QPixmap(320, 240)
        pm_inf.fill()
        p_inf = QPainter(pm_inf)
        c.render(p_inf)
        p_inf.end()
        self.assertFalse(pm_inf.isNull())

    def test_pattern_tile_cache_dynamic_spacing_sizes(self) -> None:
        clear_pattern_tile_cache()
        tiles = {}
        for spacing in (32, 48, 64):
            tile = pattern_tile_pixmap("lines", "#ffffff", "#d0d0d0", spacing)
            self.assertEqual(tile.devicePixelRatio(), 2.0)
            self.assertEqual(tile.width(), spacing * 2)
            self.assertEqual(tile.height(), spacing * 2)
            tiles[spacing] = tile
        self.assertIsNot(tiles[32], tiles[48])
        self.assertIsNot(tiles[48], tiles[64])
        self.assertEqual(len(_PATTERN_TILE_CACHE), 3)

        # Renderiza canvas com cada espaçamento (paginado e infinito)
        c = self.view.canvas
        c.set_background("grid")
        for spacing in (32, 48, 64):
            c.set_grid_spacing(spacing)
            pm = QPixmap(320, 240)
            pm.fill()
            p = QPainter(pm)
            c.render(p)
            p.end()
            self.assertFalse(pm.isNull())

        c.load_document(
            Drawing(
                background="lines",
                mode=MODE_INFINITE,
                grid_spacing=64,
                pages=[DrawingPage(page_id="inf-64", type=PAGE_TYPE_BLANK)],
            )
        )
        self.assertEqual(c.grid_spacing, 64)
        pm_inf = QPixmap(320, 240)
        pm_inf.fill()
        p_inf = QPainter(pm_inf)
        c.render(p_inf)
        p_inf.end()
        self.assertFalse(pm_inf.isNull())

    # ------------------------------------------------------------------ #
    # 4. Índice _page_strokes O(k) em todas as operações                 #
    # ------------------------------------------------------------------ #

    def test_page_strokes_index_synced_across_crud_undo_redo_lasso_and_space(self) -> None:
        c = self.view.canvas
        # Prepara caderno com 3 páginas
        p1_id = c.page_id_at(0)
        p2 = DrawingPage(page_id="page-2", type=PAGE_TYPE_BLANK)
        p3 = DrawingPage(page_id="page-3", type=PAGE_TYPE_BLANK)
        c.insert_page(1, p2)
        c.insert_page(2, p3)
        self._assert_index_consistent()

        # Desenha traços nas 3 páginas (incluindo múltiplos traços na página 2)
        s1 = self._draw_on_page(0, 80.0, 120.0, 200.0, 120.0)
        s2a = self._draw_on_page(1, 100.0, 100.0, 200.0, 100.0)
        s2b = self._draw_on_page(1, 100.0, 320.0, 200.0, 320.0)
        s3 = self._draw_on_page(2, 100.0, 150.0, 220.0, 150.0)
        self._assert_index_consistent()

        # Ordem preservada em _snapshot_page
        snap_p2 = c._snapshot_page(c._pages[1])
        self.assertEqual([st.id for st in snap_p2.strokes], [s2a.id, s2b.id])

        # Undo e Redo mantêm _page_strokes sincronizado
        self.view.undo()  # desfaz s3
        self.assertEqual(c.page_stroke_count("page-3"), 0)
        self._assert_index_consistent()
        self.view.redo()  # refaz s3
        self.assertEqual(c.page_stroke_count("page-3"), 1)
        self._assert_index_consistent()

        # Laço na página 2 seleciona apenas s2a (sem afetar páginas 1 e 3)
        c.set_tool(TOOL_LASSO)
        pi2 = c._pages[1]
        c.begin_lasso(pi2.mapToScene(QPointF(60.0, 60.0)))
        c.extend_lasso(pi2.mapToScene(QPointF(240.0, 60.0)))
        c.extend_lasso(pi2.mapToScene(QPointF(240.0, 160.0)))
        c.extend_lasso(pi2.mapToScene(QPointF(60.0, 160.0)))
        selected = c.end_lasso()
        self.assertEqual(selected, [s2a.id])

        # Inserir Espaço na página 2 em y=200 move somente s2b (e mantém p1/p3 inalterados)
        p1_before = tuple(c._items[s1.id].stroke.points)
        p3_before = tuple(c._items[s3.id].stroke.points)
        s2a_before = tuple(c._items[s2a.id].stroke.points)
        s2b_y_before = c._items[s2b.id].stroke.points[0][1]

        c.set_tool(TOOL_INSERT_SPACE)
        c.begin_insert_space(pi2.mapToScene(QPointF(150.0, 200.0)))
        c.extend_insert_space(pi2.mapToScene(QPointF(150.0, 280.0)))
        c.end_insert_space()

        self.assertEqual(c._items[s1.id].stroke.points, p1_before)
        self.assertEqual(c._items[s3.id].stroke.points, p3_before)
        self.assertEqual(c._items[s2a.id].stroke.points, s2a_before)
        self.assertAlmostEqual(c._items[s2b.id].stroke.points[0][1], s2b_y_before + 80.0, places=1)
        self._assert_index_consistent()

        # Remoção e reinserção de página mantêm o índice íntegro
        removed = c.remove_page("page-2")
        self.assertIsNotNone(removed)
        assert removed is not None
        idx_removed, page_snap = removed
        self.assertNotIn("page-2", c._page_strokes)
        self.assertEqual(c.page_stroke_count(p1_id), 1)
        self.assertEqual(c.page_stroke_count("page-3"), 1)
        self._assert_index_consistent()

        c.insert_page(idx_removed, page_snap)
        self.assertEqual(c.page_stroke_count("page-2"), 2)
        self._assert_index_consistent()

        # add_stroke / remove_stroke diretos e clear_strokes
        extra = Stroke(
            id=new_stroke_id(),
            color="ink",
            width=3.0,
            highlighter=False,
            points=((10.0, 10.0, 0.5), (50.0, 50.0, 0.5)),
        )
        c.add_stroke(extra, page_id="page-3")
        self.assertIn(extra.id, c._page_strokes["page-3"])
        self._assert_index_consistent()

        c.remove_stroke(extra.id)
        self.assertNotIn(extra.id, c._page_strokes["page-3"])
        self._assert_index_consistent()

        c.clear_strokes()
        self._assert_index_consistent()


if __name__ == "__main__":
    unittest.main()
