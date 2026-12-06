"""Testes de cor de fundo das páginas (.taedraw), contraste adaptativo de pautas e menu de papel."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from mdnotes import storage, theme
from mdnotes.drawing_canvas import DrawingCanvas
from mdnotes.drawing_model import (
    PAGE_TYPE_BLANK,
    PAGE_TYPE_PDF,
    PAPER_CREAM_GOODNOTES,
    PAPER_DARK_DEFAULT,
    PAPER_LIGHT_DEFAULT,
    DrawingPage,
    adaptive_pattern_color,
    dumps_document,
    is_dark_color,
    loads_document,
    relative_luminance,
)


class PaperColorModelAndCanvasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_luminance_and_adaptive_pattern_contrast(self) -> None:
        self.assertFalse(is_dark_color(PAPER_LIGHT_DEFAULT))
        self.assertFalse(is_dark_color(PAPER_CREAM_GOODNOTES))
        self.assertTrue(is_dark_color(PAPER_DARK_DEFAULT))

        # No papel creme (#f8f7e9), a pauta deve ser mais escura que o papel (cinza-chumbo sutil)
        cream_grid = adaptive_pattern_color(PAPER_CREAM_GOODNOTES)
        self.assertLess(relative_luminance(cream_grid), relative_luminance(PAPER_CREAM_GOODNOTES))
        self.assertGreater(relative_luminance(cream_grid), 0.55)

        # No papel escuro (#1e1e1e), a pauta deve ser mais clara que o papel (cinza-grafite sutil)
        dark_grid = adaptive_pattern_color(PAPER_DARK_DEFAULT)
        self.assertGreater(relative_luminance(dark_grid), relative_luminance(PAPER_DARK_DEFAULT))
        self.assertLess(relative_luminance(dark_grid), 0.45)

    def test_taedraw_roundtrip_and_backward_compatibility(self) -> None:
        # Arquivo antigo sem background_color continua carregando como None (padrão do tema)
        legacy = '{"formato":"taedraw","versao":2,"fundo":"dots","pages":[{"page_id":"p1","type":"blank","width":1000,"height":1414,"strokes":[]}]}'
        doc_old = loads_document(legacy)
        self.assertIsNone(doc_old.background_color)
        self.assertIsNone(doc_old.pages[0].background_color)

        # Roundtrip com Creme GoodNotes em página blank e PDF preservado sem background_color
        blank_page = DrawingPage(page_id="p_blank", type=PAGE_TYPE_BLANK, background="grid", background_color=PAPER_CREAM_GOODNOTES)
        pdf_page = DrawingPage(
            page_id="p_pdf",
            type=PAGE_TYPE_PDF,
            pdf_path="doc.pdf",
            pdf_page_index=0,
            background_color=PAPER_CREAM_GOODNOTES,  # deve ser ignorado em PDF
        )
        raw_json = dumps_document(background="grid", pages=[blank_page, pdf_page], background_color=PAPER_CREAM_GOODNOTES)
        parsed = json.loads(raw_json)
        self.assertEqual(parsed["background_color"], PAPER_CREAM_GOODNOTES)
        self.assertEqual(parsed["pages"][0]["background_color"], PAPER_CREAM_GOODNOTES)
        self.assertNotIn("background_color", parsed["pages"][1])

        reloaded = loads_document(raw_json)
        self.assertEqual(reloaded.background, "grid")
        self.assertEqual(reloaded.background_color, PAPER_CREAM_GOODNOTES)
        self.assertEqual(reloaded.pages[0].background_color, PAPER_CREAM_GOODNOTES)
        self.assertIsNone(reloaded.pages[1].background_color)

    def test_canvas_applies_paper_color_only_to_blank_pages_and_adapts_ink_surface(self) -> None:
        canvas = DrawingCanvas()
        canvas.set_theme(theme.palette(theme.LIGHT))

        blank = DrawingPage(page_id="b1", type=PAGE_TYPE_BLANK)
        pdf = DrawingPage(page_id="p1", type=PAGE_TYPE_PDF, pdf_path="fake.pdf", pdf_page_index=0)
        canvas.load_document(loads_document(dumps_document(pages=[blank, pdf])))

        canvas.set_background("grid")
        canvas.set_background_color(PAPER_CREAM_GOODNOTES)
        self.assertEqual(canvas._pages[0].effective_paper_color(), PAPER_CREAM_GOODNOTES)
        self.assertFalse(canvas._pages[0].is_dark_surface())
        # Página PDF mantém fundo branco original
        self.assertEqual(canvas._pages[1].effective_paper_color(), "#ffffff")

        # Papel escuro fixo no tema claro ativa superfície escura (tinta "ink" fica clara automaticamente)
        canvas.set_background_color(PAPER_DARK_DEFAULT)
        self.assertEqual(canvas._pages[0].effective_paper_color(), PAPER_DARK_DEFAULT)
        self.assertTrue(canvas._pages[0].is_dark_surface())
        self.assertEqual(canvas._pages[1].effective_paper_color(), "#ffffff")

        # Voltar para None segue o tema atual
        canvas.set_background_color(None)
        self.assertEqual(canvas._pages[0].effective_paper_color(), "#ffffff")
        canvas.set_theme(theme.palette(theme.DARK))
        self.assertEqual(canvas._pages[0].effective_paper_color(), "#1e1e1e")

        canvas.close()
        canvas.deleteLater()

    def test_storage_create_drawing_accepts_background_color(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = storage.create_drawing(Path(tmp), "CadernoCreme", background_color=PAPER_CREAM_GOODNOTES)
            doc = loads_document(storage.read_note(path))
            self.assertEqual(doc.background_color, PAPER_CREAM_GOODNOTES)
            self.assertEqual(doc.pages[0].background_color, PAPER_CREAM_GOODNOTES)


if __name__ == "__main__":
    unittest.main()
