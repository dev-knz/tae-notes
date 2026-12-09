"""Testes de suporte a e-books (.epub, .fb2, .cbz) na mesma pipeline de documentos paginados do PDF."""

from __future__ import annotations

import os
import tempfile
import unittest
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf as fitz
from PySide6.QtCore import QPointF, QSettings
from PySide6.QtWidgets import QApplication

from mdnotes import storage, theme
from mdnotes.drawing.view import DrawingView
from mdnotes.drawing_model import PAGE_TYPE_PDF, dumps_document, loads_document
from mdnotes.pdf_engine import PdfDocumentCache, export_annotated_pdf
from mdnotes.pdf_nav import search_notebook_pdf

CHAPTERS = [
    ("Capitulo Um", "Texto do primeiro capitulo sobre baleias."),
    ("Capitulo Dois", "Texto do segundo capitulo sobre navegacao."),
]


def make_epub(path: Path) -> Path:
    """Gera um EPUB 2 mínimo (zip) com dois capítulos e NCX para o sumário."""
    items = "".join(
        f'<item id="c{i}" href="c{i}.xhtml" media-type="application/xhtml+xml"/>' for i in range(len(CHAPTERS))
    )
    spine = "".join(f'<itemref idref="c{i}"/>' for i in range(len(CHAPTERS)))
    nav_points = "".join(
        f'<navPoint id="n{i}" playOrder="{i + 1}"><navLabel><text>{title}</text></navLabel>'
        f'<content src="c{i}.xhtml"/></navPoint>'
        for i, (title, _) in enumerate(CHAPTERS)
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container version="1.0" '
            'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
            '<rootfile full-path="content.opf" media-type="application/oebps-package+xml"/>'
            "</rootfiles></container>",
        )
        z.writestr(
            "content.opf",
            '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0" '
            'unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            "<dc:title>Livro Teste</dc:title><dc:language>pt</dc:language>"
            '<dc:identifier id="id">tae-test</dc:identifier></metadata><manifest>'
            '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
            f"{items}</manifest><spine toc=\"ncx\">{spine}</spine></package>",
        )
        z.writestr(
            "toc.ncx",
            '<?xml version="1.0"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
            '<head><meta name="dtb:uid" content="tae-test"/></head><docTitle><text>Livro Teste</text></docTitle>'
            f"<navMap>{nav_points}</navMap></ncx>",
        )
        for i, (title, body) in enumerate(CHAPTERS):
            z.writestr(
                f"c{i}.xhtml",
                '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                f"<head><title>{title}</title></head><body><h1>{title}</h1><p>{body}</p></body></html>",
            )
    return path


def make_cbz(path: Path, pages: int = 3) -> Path:
    """Gera um CBZ mínimo: zip com imagens PNG renderizadas via PyMuPDF."""
    with zipfile.ZipFile(path, "w") as z:
        for i in range(pages):
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 120, 160), False)
            pix.set_rect(pix.irect, (200 - i * 40, 220, 240))
            z.writestr(f"{i + 1:03d}.png", pix.tobytes("png"))
    return path


def make_fb2(path: Path) -> Path:
    sections = "".join(
        f"<section><title><p>{t}</p></title><p>{b}</p></section>" for t, b in CHAPTERS
    )
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"><description><title-info>'
        "<genre>prose</genre><author><first-name>A</first-name><last-name>B</last-name></author>"
        "<book-title>Livro Teste</book-title><lang>pt</lang></title-info></description>"
        f"<body>{sections}</body></FictionBook>",
        encoding="utf-8",
    )
    return path


MAKERS = {".epub": make_epub, ".cbz": make_cbz, ".fb2": make_fb2}


class EbookStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_suffix_recognition_and_listing(self) -> None:
        for suffix in (".pdf", ".epub", ".fb2", ".cbz", ".EPUB"):
            self.assertTrue(storage.is_paged_document(Path(f"a{suffix}")), suffix)
        self.assertFalse(storage.is_paged_document(Path("a.md")))
        self.assertFalse(storage.is_pdf(Path("a.epub")))
        self.assertTrue(storage.is_companion_notebook(Path(".livro.epub.taedraw")))
        self.assertFalse(storage.is_companion_notebook(Path(".oculto.taedraw")))

        for suffix, maker in MAKERS.items():
            maker(self.root / f"livro{suffix}")
        names = {p.name for p in storage.list_notes(self.root)}
        self.assertEqual(names, {"livro.epub", "livro.cbz", "livro.fb2"})

    def test_companion_follows_rename_and_is_asset_holder(self) -> None:
        epub = make_epub(self.root / "livro.epub")
        notebook = storage.ensure_pdf_notebook(epub)
        self.assertEqual(notebook.name, ".livro.epub.taedraw")
        self.assertIn(notebook, storage._iter_asset_holders(self.root))

        renamed = storage.rename_note(epub, "outro")
        self.assertEqual(renamed.name, "outro.epub")
        companion = storage.pdf_annotation_path(renamed)
        self.assertTrue(companion.is_file())
        self.assertFalse(notebook.exists())
        doc = loads_document(storage.read_note(companion))
        self.assertEqual(doc.pages[0].pdf_path, "outro.epub")


class EbookEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cache = PdfDocumentCache()

    def tearDown(self) -> None:
        self.cache.close_all()
        self._tmp.cleanup()

    def test_open_page_count_render_and_thumbnail(self) -> None:
        QApplication.instance() or QApplication([])
        for suffix, maker in MAKERS.items():
            with self.subTest(suffix=suffix):
                path = maker(self.root / f"livro{suffix}")
                count = self.cache.page_count(path)
                self.assertGreaterEqual(count, 2 if suffix != ".fb2" else 1)
                self.assertFalse(self.cache.render_page(path, 0, scale=1.0).isNull())
                self.assertFalse(self.cache.render_thumbnail(path, 0, target_width=80, invert_colors=False).isNull())
                notebook = storage.ensure_pdf_notebook(path)
                doc = loads_document(storage.read_note(notebook))
                self.assertEqual(len(doc.pages), count)
                self.assertTrue(all(p.type == PAGE_TYPE_PDF for p in doc.pages))

    def test_toc_epub(self) -> None:
        epub = make_epub(self.root / "livro.epub")
        toc = self.cache.get_toc(epub)
        titles = [t for _, t, _ in toc]
        self.assertEqual(titles, [c[0] for c in CHAPTERS])
        self.assertTrue(all(0 <= idx < self.cache.page_count(epub) for _, _, idx in toc))

    def test_text_search_epub(self) -> None:
        epub = make_epub(self.root / "livro.epub")
        total = self.cache.page_count(epub)
        hits = [i for i in range(total) if self.cache.search_page(epub, i, "baleias")]
        self.assertTrue(hits)


class EbookDrawingViewTests(unittest.TestCase):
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

    def test_strokes_and_highlights_saved_in_linked_taedraw(self) -> None:
        for suffix, maker in MAKERS.items():
            with self.subTest(suffix=suffix):
                path = maker(self.root / f"anot{suffix}")
                notebook = storage.ensure_pdf_notebook(path)
                self.view.load_file(notebook)
                c = self.view.canvas
                self.assertGreaterEqual(c.page_count, 1)
                self.assertTrue(c.has_pdf_pages)

                c.set_pen(3.4, False)
                c.begin_stroke(QPointF(100.0, 140.0), 0.7)
                c.extend_stroke(QPointF(220.0, 160.0), 0.8)
                self.assertIsNotNone(c.end_stroke())
                c.set_pen(16.0, True)
                c.begin_stroke(QPointF(90.0, 100.0), 1.0)
                c.extend_stroke(QPointF(260.0, 100.0), 1.0)
                self.assertIsNotNone(c.end_stroke())
                self.assertTrue(self.view.flush())

                saved = loads_document(storage.read_note(notebook))
                strokes = saved.pages[0].strokes
                self.assertEqual(len(strokes), 2)
                self.assertEqual(sorted(s.highlighter for s in strokes), [False, True])

                v2 = DrawingView(use_opengl=False, settings=self.settings)
                try:
                    v2.load_file(notebook)
                    self.assertEqual(len(v2.canvas.export_pages()[0].strokes), 2)
                finally:
                    v2.close()
                    v2.deleteLater()

    def test_search_goto_and_export_annotated_pdf(self) -> None:
        epub = make_epub(self.root / "livro.epub")
        notebook = storage.ensure_pdf_notebook(epub)
        self.view.load_file(notebook)
        c = self.view.canvas

        matches = search_notebook_pdf(c.page_nav_infos(), c.pdf_cache, c.base_dir, "baleias")
        self.assertTrue(matches)

        self.view.go_to_page(c.page_count)  # mesmo caminho do Ctrl+G
        self.assertEqual(c.current_page_index, c.page_count - 1)

        out = self.root / "anotado.pdf"
        doc = loads_document(storage.read_note(notebook))
        export_annotated_pdf(doc.pages, out, base_dir=notebook.parent)
        self.assertTrue(out.is_file())
        with fitz.open(str(out)) as exported:
            self.assertEqual(len(exported), c.page_count)


class EbookSourcePageCountTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        self.view = DrawingView(use_opengl=False, autosave_ms=20, settings=self.settings)
        self.mismatches: list[tuple[int, int]] = []
        self.view.pageCountMismatch.connect(lambda a, b: self.mismatches.append((a, b)))

    def tearDown(self) -> None:
        self.view.close()
        self.view.deleteLater()
        self._app.processEvents()
        self._tmp.cleanup()

    def test_saved_only_for_reflowable_and_roundtrips(self) -> None:
        epub = make_epub(self.root / "livro.epub")
        fb2 = make_fb2(self.root / "livro.fb2")
        cbz = make_cbz(self.root / "livro.cbz")
        n_epub = len(loads_document(storage.read_note(storage.ensure_pdf_notebook(epub))).pages)
        doc_epub = loads_document(storage.read_note(storage.pdf_annotation_path(epub)))
        doc_fb2 = loads_document(storage.read_note(storage.ensure_pdf_notebook(fb2)))
        doc_cbz = loads_document(storage.read_note(storage.ensure_pdf_notebook(cbz)))
        self.assertEqual(doc_epub.source_page_count, n_epub)
        self.assertEqual(doc_fb2.source_page_count, len(doc_fb2.pages))
        self.assertIsNone(doc_cbz.source_page_count)

        # Sobrevive a salvar pelo view e a renomear o e-book
        notebook = storage.pdf_annotation_path(epub)
        self.view.load_file(notebook)
        self.view.canvas.begin_stroke(QPointF(50.0, 60.0), 0.7)
        self.view.canvas.extend_stroke(QPointF(150.0, 90.0), 0.7)
        self.view.canvas.end_stroke()
        self.assertTrue(self.view.flush())
        self.assertEqual(loads_document(storage.read_note(notebook)).source_page_count, n_epub)
        self.view.cleanup()  # libera o handle do fitz.Document (WinError 32 no Windows)
        renamed = storage.rename_note(epub, "renomeado")
        companion = storage.pdf_annotation_path(renamed)
        self.addCleanup(self.view.cleanup)
        self.assertEqual(loads_document(storage.read_note(companion)).source_page_count, n_epub)

    def test_invalid_value_ignored_and_legacy_files_load(self) -> None:
        raw = dumps_document(source_page_count=0)
        self.assertNotIn("source_page_count", raw)
        self.assertIsNone(loads_document(raw).source_page_count)
        self.assertEqual(loads_document(dumps_document(source_page_count=7)).source_page_count, 7)

    def test_warns_only_when_page_count_differs(self) -> None:
        epub = make_epub(self.root / "livro.epub")
        notebook = storage.ensure_pdf_notebook(epub)
        self.view.load_file(notebook)
        self.assertEqual(self.mismatches, [])

        data = loads_document(storage.read_note(notebook))
        real = len(data.pages)
        notebook.write_text(
            dumps_document(pages=data.pages, base_dir=notebook.parent, source_page_count=real + 5),
            encoding="utf-8",
        )
        self.view.load_file(notebook)
        self.assertEqual(self.mismatches, [(real + 5, real)])


if __name__ == "__main__":
    unittest.main()
