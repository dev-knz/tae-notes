"""Testes de portabilidade de caminhos (Linux POSIX <-> Windows) e auditoria de encoding UTF-8."""

from __future__ import annotations

import ast
import json
import os
import tempfile
import unittest
from pathlib import Path, PureWindowsPath

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from mdnotes import storage
from mdnotes.drawing_canvas import DrawingCanvas
from mdnotes.drawing_model import (
    PAGE_TYPE_PDF,
    DrawingImage,
    DrawingPage,
    dumps_document,
    is_windows_absolute_path,
    loads_document,
    normalize_portable_path,
    resolve_portable_path,
)
from mdnotes.pdf_engine import export_annotated_pdf, resolve_pdf_path

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    fitz = None  # type: ignore[assignment]


def _make_sample_pdf(path: Path, page_count: int = 1) -> Path:
    assert fitz is not None
    doc = fitz.open()
    for i in range(page_count):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 96), f"Pagina {i + 1}")
    doc.save(str(path))
    doc.close()
    return path


def _make_png_bytes() -> bytes:
    from PySide6.QtCore import QBuffer, QIODevice

    img = QImage(16, 16, QImage.Format.Format_ARGB32)
    img.fill(QColor("#3f6f9f"))
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


class PathPortabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_normalize_portable_path_windows_posix_and_mixed(self) -> None:
        self.assertTrue(is_windows_absolute_path(r"C:\Users\Estudos\aula.pdf"))
        self.assertTrue(is_windows_absolute_path("C:/Users/Estudos/aula.pdf"))
        self.assertTrue(is_windows_absolute_path(r"\\servidor\compartilhado\aula.pdf"))
        self.assertFalse(is_windows_absolute_path("/home/kevin/Notas/aula.pdf"))
        self.assertFalse(is_windows_absolute_path(r"pdfs\aula.pdf"))

        # PureWindowsPath na mesma árvore -> relativo POSIX sem barras invertidas
        win_base = PureWindowsPath(r"C:\Users\Kevin\Notas")
        win_inside = PureWindowsPath(r"C:\Users\Kevin\Notas\Matematica\aula 1.pdf")
        self.assertEqual(
            normalize_portable_path(win_inside, base_dir=win_base),
            "Matematica/aula 1.pdf",
        )
        # Outra unidade no Windows -> normalizado em barras POSIX
        win_other_drive = PureWindowsPath(r"D:\Livros\Calculo.pdf")
        self.assertEqual(
            normalize_portable_path(win_other_drive, base_dir=win_base),
            "D:/Livros/Calculo.pdf",
        )

        # Caminhos relativos com barras invertidas e mistas
        self.assertEqual(normalize_portable_path(r"pdfs\modulo 1\aula.pdf"), "pdfs/modulo 1/aula.pdf")
        self.assertEqual(normalize_portable_path(r"sub\pasta/assets\img-01.png"), "sub/pasta/assets/img-01.png")

        # Caminho local real dentro de base_dir -> relativo POSIX
        sub = self.root / "Disciplinas" / "Fisica"
        sub.mkdir(parents=True)
        pdf = sub / "lista.pdf"
        pdf.write_bytes(b"%PDF-1.4\n")
        self.assertEqual(
            normalize_portable_path(pdf, base_dir=self.root),
            "Disciplinas/Fisica/lista.pdf",
        )

    def test_resolve_portable_path_and_pdf_resolution_cross_os(self) -> None:
        sub = self.root / "pdfs" / "cap1"
        sub.mkdir(parents=True)
        pdf_file = sub / "aula.pdf"
        pdf_file.write_bytes(b"%PDF-1.4\n")
        root_pdf = self.root / "apostila.pdf"
        root_pdf.write_bytes(b"%PDF-1.4\n")

        # Relativos: POSIX, Windows (\) e mistos (\/) resolvem para o mesmo arquivo
        for raw in (
            "pdfs/cap1/aula.pdf",
            r"pdfs\cap1\aula.pdf",
            r"pdfs\cap1/aula.pdf",
            r".\pdfs\cap1\aula.pdf",
        ):
            resolved = resolve_portable_path(raw, base_dir=self.root)
            self.assertIsNotNone(resolved)
            assert resolved is not None
            self.assertEqual(resolved.resolve(), pdf_file)
            self.assertEqual(resolve_pdf_path(raw, base_dir=self.root).resolve(), pdf_file)

        # Caminho absoluto criado no Windows sincronizado para Linux encontra o arquivo na pasta base
        win_abs = r"C:\Users\Estudante\OneDrive\Notas\apostila.pdf"
        self.assertEqual(resolve_portable_path(win_abs, base_dir=self.root).resolve(), root_pdf)
        self.assertEqual(resolve_pdf_path(win_abs, base_dir=self.root).resolve(), root_pdf)

        # Caminho absoluto POSIX de outra máquina também faz fallback para a pasta base
        other_posix = "/home/outro-usuario/Estudos/apostila.pdf"
        self.assertEqual(resolve_portable_path(other_posix, base_dir=self.root).resolve(), root_pdf)

    @unittest.skipIf(fitz is None, "PyMuPDF não instalado")
    def test_taedraw_json_normalizes_pdf_and_image_paths_and_loads_windows_legacy(self) -> None:
        pdf_dir = self.root / "pdfs"
        pdf_dir.mkdir(parents=True)
        pdf_file = _make_sample_pdf(pdf_dir / "guia.pdf", page_count=1)
        assets_dir = self.root / "assets"
        assets_dir.mkdir(parents=True)
        img_file = assets_dir / "img-win.png"
        img_file.write_bytes(_make_png_bytes())

        # 1. Ao serializar com base_dir, caminhos absolutos ou com '\' viram POSIX relativos limpos
        page = DrawingPage(
            page_id="p1",
            type=PAGE_TYPE_PDF,
            pdf_path=str(pdf_file),
            pdf_page_index=0,
            images=[DrawingImage("i1", r"assets\img-win.png", 10.0, 20.0, 64.0, 64.0)],
        )
        raw_json = dumps_document(pages=[page], base_dir=self.root)
        parsed = json.loads(raw_json)
        self.assertEqual(parsed["pages"][0]["pdf_path"], "pdfs/guia.pdf")
        self.assertEqual(parsed["pages"][0]["images"][0]["src"], "assets/img-win.png")
        self.assertNotIn("\\", parsed["pages"][0]["pdf_path"])
        self.assertNotIn("\\", parsed["pages"][0]["images"][0]["src"])

        # 2. Carregar um .taedraw salvo no Windows com '\' resolve PDF e imagem no Linux
        win_json = json.dumps(
            {
                "formato": "taedraw",
                "versao": 2,
                "fundo": "dots",
                "pages": [
                    {
                        "page_id": "p1",
                        "type": "pdf",
                        "pdf_path": r"pdfs\guia.pdf",
                        "pdf_page_index": 0,
                        "width": 1240.0,
                        "height": 1754.0,
                        "strokes": [],
                        "images": [
                            {
                                "id": "i1",
                                "src": r"assets\img-win.png",
                                "x": 12.0,
                                "y": 16.0,
                                "largura": 64.0,
                                "altura": 64.0,
                            }
                        ],
                    }
                ],
            }
        )
        doc = loads_document(win_json)
        canvas = DrawingCanvas(use_opengl=False)
        try:
            canvas.set_base_dir(self.root)
            canvas.load_document(doc)
            self.assertEqual(canvas.image_count, 1)
            img_item = canvas._image_items["i1"]
            self.assertFalse(img_item._pixmap.isNull())
            self.assertFalse(canvas.grab().isNull())

            out_pdf = self.root / "exportado.pdf"
            export_annotated_pdf(doc.pages, out_pdf, base_dir=self.root)
            self.assertTrue(out_pdf.is_file())
            self.assertGreater(out_pdf.stat().st_size, 0)
        finally:
            canvas.close()
            canvas.deleteLater()
            self._app.processEvents()

    @unittest.skipIf(fitz is None, "PyMuPDF não instalado")
    def test_storage_assets_search_and_pdf_rename_with_windows_separators(self) -> None:
        # 1. save_image_bytes retorna sempre caminho POSIX
        rel = storage.save_image_bytes(self.root, _make_png_bytes(), ext="png")
        self.assertTrue(rel.startswith("assets/"))
        self.assertNotIn("\\", rel)
        asset_name = Path(rel).name

        # 2. Nota com referência Windows 'assets\img-...' não perde asset na limpeza e migra ao mover
        note = storage.create_note(self.root, "WinRef")
        storage.write_note(note, f"![foto](assets\\{asset_name})\n")
        removed = storage.clean_orphan_assets(self.root)
        self.assertEqual(removed, [])
        self.assertTrue((self.root / "assets" / asset_name).is_file())

        sub = storage.create_subfolder(self.root, "Destino")
        moved = storage.move_item(note, sub)
        self.assertTrue((sub / "assets" / asset_name).is_file())
        self.assertEqual(moved.parent, sub)

        # 3. search_notes encontra subpasta usando barra POSIX
        storage.clear_search_cache()
        found = storage.search_notes(self.root, "destino/winref")
        self.assertIn(moved, found)

        # 4. Renomear PDF cujo .taedraw oculto continha caminho Windows atualiza para POSIX limpo
        pdf_old = _make_sample_pdf(self.root / "antigo.pdf", page_count=1)
        companion = storage.pdf_annotation_path(pdf_old)
        storage.write_note(
            companion,
            json.dumps(
                {
                    "formato": "taedraw",
                    "versao": 2,
                    "fundo": "dots",
                    "pages": [
                        {
                            "page_id": "p1",
                            "type": "pdf",
                            "pdf_path": r"C:\Users\Kevin\Notas\antigo.pdf",
                            "pdf_page_index": 0,
                            "width": 1240.0,
                            "height": 1754.0,
                            "strokes": [],
                        }
                    ],
                }
            ),
        )
        pdf_new = storage.rename_note(pdf_old, "novo")
        new_companion = storage.pdf_annotation_path(pdf_new)
        doc = loads_document(storage.read_note(new_companion))
        self.assertEqual(doc.pages[0].pdf_path, "novo.pdf")

    def test_static_audit_no_os_path_and_explicit_utf8_encoding(self) -> None:
        pkg_dir = Path(__file__).resolve().parent.parent / "mdnotes"
        py_files = sorted(pkg_dir.glob("*.py"))
        self.assertGreater(len(py_files), 5)

        os_path_violations: list[str] = []
        encoding_violations: list[str] = []

        for py_file in py_files:
            source = py_file.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(py_file))
            for node in ast.walk(tree):
                # Verifica ausência de `os.path`
                if (
                    isinstance(node, ast.Attribute)
                    and node.attr == "path"
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "os"
                ):
                    os_path_violations.append(f"{py_file.name}:{node.lineno}")
                elif isinstance(node, ast.ImportFrom) and node.module == "os.path":
                    os_path_violations.append(f"{py_file.name}:{node.lineno}")

                # Verifica encoding explícito em chamadas de texto (read_text, write_text, open, os.fdopen)
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                kw_names = {kw.arg for kw in node.keywords if kw.arg is not None}
                if isinstance(func, ast.Attribute) and func.attr in ("read_text", "write_text"):
                    if "encoding" not in kw_names:
                        encoding_violations.append(f"{py_file.name}:{node.lineno} ({func.attr})")
                elif isinstance(func, ast.Name) and func.id == "open":
                    # Modo binário ("rb"/"wb") não exige encoding
                    mode_arg = ""
                    if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
                        mode_arg = node.args[1].value
                    if "b" not in mode_arg and "encoding" not in kw_names:
                        encoding_violations.append(f"{py_file.name}:{node.lineno} (open)")
                elif (
                    isinstance(func, ast.Attribute)
                    and func.attr == "fdopen"
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "os"
                ):
                    mode_arg = ""
                    if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
                        mode_arg = node.args[1].value
                    if "b" not in mode_arg and "encoding" not in kw_names:
                        encoding_violations.append(f"{py_file.name}:{node.lineno} (os.fdopen)")

        self.assertEqual(os_path_violations, [], f"Uso residual de os.path encontrado: {os_path_violations}")
        self.assertEqual(encoding_violations, [], f"I/O de texto sem encoding explícito: {encoding_violations}")


if __name__ == "__main__":
    unittest.main()
