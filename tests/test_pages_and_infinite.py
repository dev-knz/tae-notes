"""Testes para tamanhos de página, orientação, exclusão de página e modo Quadro Infinito."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QSettings
from PySide6.QtWidgets import QApplication, QMessageBox

from mdnotes import storage, theme
from mdnotes.drawing_model import (
    DEFAULT_BLANK_PAGE_HEIGHT,
    MODE_INFINITE,
    MODE_PAGED,
    ORIENTATION_LANDSCAPE,
    ORIENTATION_PORTRAIT,
    PAGE_SIZE_A3,
    PAGE_SIZE_A4,
    PAGE_SIZE_WIDESCREEN,
    PAGE_WIDTH,
    Stroke,
    detect_page_size_and_orientation,
    dumps_document,
    loads_document,
    page_dimensions_for,
)
from mdnotes.drawing_view import DrawingView
from mdnotes.sidebar import Sidebar


class PageSizeOrientationAndDeleteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        self.view = DrawingView(use_opengl=False, autosave_ms=20, settings=self.settings)
        self.view.resize(960, 720)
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

    def test_default_a4_resolution_and_legacy_compatibility(self) -> None:
        self.assertEqual(PAGE_WIDTH, 1120.0)
        self.assertEqual(DEFAULT_BLANK_PAGE_HEIGHT, 1584.0)
        self.assertEqual(page_dimensions_for(PAGE_SIZE_A4, ORIENTATION_PORTRAIT), (1120.0, 1584.0))
        self.assertEqual(page_dimensions_for(PAGE_SIZE_A4, ORIENTATION_LANDSCAPE), (1584.0, 1120.0))
        self.assertEqual(page_dimensions_for(PAGE_SIZE_A3, ORIENTATION_PORTRAIT), (1584.0, 2240.0))
        self.assertEqual(page_dimensions_for(PAGE_SIZE_A3, ORIENTATION_LANDSCAPE), (2240.0, 1584.0))
        self.assertEqual(page_dimensions_for(PAGE_SIZE_WIDESCREEN, ORIENTATION_LANDSCAPE), (1920.0, 1080.0))
        self.assertEqual(page_dimensions_for(PAGE_SIZE_WIDESCREEN, ORIENTATION_PORTRAIT), (1080.0, 1920.0))

        # Retrocompatibilidade: arquivos legados 1000x1414 são reconhecidos como A4 Retrato sem quebrar dimensões
        self.assertEqual(detect_page_size_and_orientation(1000.0, 1414.0), (PAGE_SIZE_A4, ORIENTATION_PORTRAIT))
        legacy_json = json.dumps(
            {
                "formato": "taedraw",
                "versao": 2,
                "fundo": "dots",
                "pages": [
                    {
                        "page_id": "p1",
                        "type": "blank",
                        "width": 1000.0,
                        "height": 1414.0,
                        "strokes": [],
                        "images": [],
                    }
                ],
            }
        )
        doc = loads_document(legacy_json)
        self.assertEqual(len(doc.pages), 1)
        self.assertEqual((doc.pages[0].width, doc.pages[0].height), (1000.0, 1414.0))

    def test_change_page_size_orientation_undo_redo_and_persistence(self) -> None:
        path = storage.create_drawing(self.root, "Formatos")
        self.view.load_file(path)

        cur = self.view.canvas.current_page_item()
        assert cur is not None
        self.assertEqual((cur.page.width, cur.page.height), (1120.0, 1584.0))

        # Alterar para A3 via popover
        self.view.show_page_popover()
        self.view.page_popover.page_size_btns[PAGE_SIZE_A3].click()
        self.assertEqual((cur.page.width, cur.page.height), (1584.0, 2240.0))

        # Alternar para Paisagem
        self.view.page_popover.orientation_btns[ORIENTATION_LANDSCAPE].click()
        self.assertEqual((cur.page.width, cur.page.height), (2240.0, 1584.0))

        # Alterar para Widescreen 16:9
        self.view.page_popover.page_size_btns[PAGE_SIZE_WIDESCREEN].click()
        self.assertEqual((cur.page.width, cur.page.height), (1920.0, 1080.0))

        # Persistência no arquivo .taedraw
        self.assertTrue(self.view.flush())
        reloaded = loads_document(storage.read_note(path))
        self.assertEqual((reloaded.pages[0].width, reloaded.pages[0].height), (1920.0, 1080.0))

        # Ctrl+Z / Ctrl+Y desfaz e refaz os redimensionamentos
        self.view.undo()
        self.assertEqual((cur.page.width, cur.page.height), (2240.0, 1584.0))
        self.view.undo()
        self.assertEqual((cur.page.width, cur.page.height), (1584.0, 2240.0))
        self.view.undo()
        self.assertEqual((cur.page.width, cur.page.height), (1120.0, 1584.0))
        self.view.redo()
        self.assertEqual((cur.page.width, cur.page.height), (1584.0, 2240.0))

    def test_insert_page_inherits_current_blank_page_dimensions(self) -> None:
        path = storage.create_drawing(self.root, "Heranca")
        self.view.load_file(path)
        self.assertTrue(self.view.set_current_page_size(PAGE_SIZE_WIDESCREEN))

        new_pid = self.view.insert_blank_page_after_current()
        self.assertIsNotNone(new_pid)
        pages = self.view.canvas.export_pages()
        self.assertEqual(len(pages), 2)
        self.assertEqual((pages[1].width, pages[1].height), (1920.0, 1080.0))

    def test_remove_current_page_confirmation_and_undo(self) -> None:
        path = storage.create_drawing(self.root, "RemoverPagina")
        self.view.load_file(path)

        # Com apenas 1 página, botão fica desabilitado e não remove
        self.assertFalse(self.view.remove_page_btn.isEnabled())
        self.assertFalse(self.view.remove_current_page(confirm=False))
        self.assertEqual(self.view.canvas.page_count, 1)

        # Insere uma 2ª página e desenha um traço nela
        p2 = self.view.insert_blank_page_after_current()
        self.assertIsNotNone(p2)
        p2_id = p2.page_id
        self.assertEqual(self.view.canvas.page_count, 2)
        self.assertTrue(self.view.remove_page_btn.isEnabled())

        stroke = Stroke(
            id="s_test_remove",
            color="ink",
            width=3.0,
            highlighter=False,
            points=[(100.0, 100.0, 0.5), (220.0, 140.0, 0.5)],
        )
        self.view.canvas.add_stroke(stroke, page_id=p2_id)
        self.assertEqual(self.view.canvas.page_stroke_count(p2_id), 1)

        # Se o usuário cancelar a confirmação, a página não é removida
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel) as mock_q:
            self.assertFalse(self.view.remove_current_page(confirm=True))
            mock_q.assert_called_once()
        self.assertEqual(self.view.canvas.page_count, 2)

        # Se confirmar, a página é removida e Ctrl+Z restaura página + traços
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes) as mock_q:
            self.assertTrue(self.view.remove_current_page(confirm=True))
            mock_q.assert_called_once()
        self.assertEqual(self.view.canvas.page_count, 1)
        self.assertFalse(self.view.remove_page_btn.isEnabled())

        self.view.undo()
        self.assertEqual(self.view.canvas.page_count, 2)
        self.assertEqual(self.view.canvas.page_stroke_count(p2_id), 1)


class InfiniteCanvasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        self.view = DrawingView(use_opengl=False, autosave_ms=20, settings=self.settings)
        self.view.resize(960, 720)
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

    def test_infinite_mode_json_roundtrip_and_storage_detection(self) -> None:
        raw_inf = dumps_document([], mode=MODE_INFINITE)
        parsed = json.loads(raw_inf)
        self.assertEqual(parsed.get("mode"), MODE_INFINITE)
        doc_inf = loads_document(raw_inf)
        self.assertEqual(doc_inf.mode, MODE_INFINITE)

        # Padrão / legado continua "paged"
        raw_paged = dumps_document([])
        self.assertNotIn("mode", json.loads(raw_paged))
        self.assertEqual(loads_document(raw_paged).mode, MODE_PAGED)

        # Storage cria e detecta quadro infinito vs. paginado
        p_inf = storage.create_drawing(self.root, "Livre", mode=MODE_INFINITE)
        p_paged = storage.create_drawing(self.root, "Caderno")
        self.assertTrue(storage.is_infinite_drawing(p_inf))
        self.assertFalse(storage.is_infinite_drawing(p_paged))

    def test_sidebar_creates_infinite_board_and_renders_distinct_icon(self) -> None:
        p_inf = storage.create_drawing(self.root, "MapaMental", mode=MODE_INFINITE)
        p_paged = storage.create_drawing(self.root, "NotasAula")

        sidebar = Sidebar()
        sidebar.apply_theme(theme.palette(theme.LIGHT), is_dark=False)
        sidebar.set_folder(self.root)
        sidebar.set_notes([p_inf, p_paged], p_inf)

        requested: list[Path] = []
        sidebar.newInfiniteDrawingRequested.connect(requested.append)
        sidebar.new_infinite_btn.click()
        self.assertEqual(requested, [self.root])

        item_inf = sidebar._item_for(p_inf)
        item_paged = sidebar._item_for(p_paged)
        assert item_inf is not None and item_paged is not None
        pm_inf = item_inf.icon(0).pixmap(16, 16).toImage()
        pm_paged = item_paged.icon(0).pixmap(16, 16).toImage()
        self.assertNotEqual(pm_inf, pm_paged)

        sidebar.close()
        sidebar.deleteLater()
        self._app.processEvents()

    def test_popover_has_no_mode_switcher_and_adapts_by_document_mode(self) -> None:
        # Não há mais alternância de modo na toolbar / popover
        self.assertFalse(hasattr(self.view.page_popover, "mode_btns"))
        self.assertFalse(hasattr(self.view, "set_canvas_mode"))

        # Caderno paginado: controles de paginação e tamanho/orientação visíveis
        p_paged = storage.create_drawing(self.root, "Paginado")
        self.view.load_file(p_paged)
        self.assertFalse(self.view.canvas.is_infinite)
        self.assertTrue(self.view.add_page_btn.isVisible())
        self.assertTrue(self.view.remove_page_btn.isVisible())
        self.assertTrue(self.view.page_label.isVisible())
        self.view.show_page_popover()
        self.assertTrue(self.view.page_popover.size_section.isVisible())
        self.assertTrue(self.view.page_popover.pattern_btns["grid"].isVisible())
        self.assertTrue(self.view.page_popover.paper_preset_btns["Creme"].isVisible())

        # Quadro infinito: paginação e tamanho/orientação ocultos; pauta e cor do papel disponíveis
        p_inf = storage.create_drawing(self.root, "Infinito", mode=MODE_INFINITE)
        self.view.load_file(p_inf)
        self.assertTrue(self.view.canvas.is_infinite)
        self.assertFalse(self.view.add_page_btn.isVisible())
        self.assertFalse(self.view.remove_page_btn.isVisible())
        self.assertFalse(self.view.page_label.isVisible())
        self.view.show_page_popover()
        self.assertFalse(self.view.page_popover.size_section.isVisible())
        self.assertTrue(self.view.page_popover.pattern_btns["grid"].isVisible())
        self.assertTrue(self.view.page_popover.paper_preset_btns["Creme"].isVisible())

        # Alterar cor/pauta no quadro infinito persiste mantendo mode="infinite"
        self.view.page_popover.pattern_btns["grid"].click()
        self.view.page_popover.paper_preset_btns["Creme"].click()
        self.assertTrue(self.view.flush())
        reloaded = loads_document(storage.read_note(p_inf))
        self.assertEqual(reloaded.mode, MODE_INFINITE)
        self.assertEqual(reloaded.background, "grid")
        self.assertEqual(reloaded.background_color, "#f8f7e9")

    def test_infinite_canvas_auto_centers_on_open_and_reset_view(self) -> None:
        # 1) Quadro infinito vazio: ao abrir, centraliza automaticamente em (0, 0)
        p_empty = storage.create_drawing(self.root, "InfinitoVazio", mode=MODE_INFINITE)
        self.view.load_file(p_empty)
        c = self.view.canvas
        vp = c.viewport()
        center_empty = c._to_scene(QPointF(vp.width() / 2.0, vp.height() / 2.0))
        self.assertAlmostEqual(center_empty.x(), 0.0, delta=4.0)
        self.assertAlmostEqual(center_empty.y(), 0.0, delta=4.0)

        # 2) Desenhar em coordenadas negativas (-600, -400), salvar e reabrir: centraliza nos traços
        c.begin_stroke(QPointF(-650.0, -420.0), 0.6)
        c.extend_stroke(QPointF(-550.0, -380.0), 0.6)
        stroke = c.end_stroke()
        assert stroke is not None
        self.assertTrue(all(x < 0.0 and y < 0.0 for x, y, _ in stroke.points))
        self.assertTrue(self.view.flush())

        # Reabre o arquivo salvo: câmera já inicia centrada na bounding box dos traços
        self.view.load_file(p_empty)
        center_on_open = c._to_scene(QPointF(vp.width() / 2.0, vp.height() / 2.0))
        self.assertAlmostEqual(center_on_open.x(), -600.0, delta=20.0)
        self.assertAlmostEqual(center_on_open.y(), -400.0, delta=20.0)

        # Mesmo após navegar para longe e dar zoom, clicar em 100% / Centralizar volta para os traços
        c.zoom_by(2.0)
        c.centerOn(2000.0, 2000.0)
        self.view.reset_zoom_btn.click()
        center_after_reset = c._to_scene(QPointF(vp.width() / 2.0, vp.height() / 2.0))
        self.assertAlmostEqual(center_after_reset.x(), -600.0, delta=20.0)
        self.assertAlmostEqual(center_after_reset.y(), -400.0, delta=20.0)

        # Renderização de fundo infinito funciona em todos os padrões e temas
        for bg in ("plain", "dots", "lines", "grid"):
            self.view.set_background(bg)
            for tname in (theme.LIGHT, theme.DARK):
                self.view.apply_theme(theme.palette(tname))
                self.assertFalse(self.view.grab().isNull())


if __name__ == "__main__":
    unittest.main()
