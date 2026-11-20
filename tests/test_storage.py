"""Testes unitários completos para mdnotes.storage."""

from __future__ import annotations

import base64
import os
import tempfile
import unittest
from pathlib import Path

from mdnotes import storage

# PNG 1x1 transparente válido em base64
_TINY_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
_TINY_DATA_URL = f"data:image/png;base64,{_TINY_PNG_B64}"


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        storage.clear_search_cache()

    def tearDown(self) -> None:
        storage.clear_search_cache()
        self._tmp.cleanup()

    def test_validate_name_rules(self) -> None:
        self.assertEqual(storage.validate_name("  Minha Nota.md "), "Minha Nota")
        self.assertEqual(storage.validate_name("Projetos", is_dir=True), "Projetos")

        with self.assertRaises(storage.NoteError):
            storage.validate_name("   ")
        with self.assertRaises(storage.NoteError):
            storage.validate_name(".oculta")
        with self.assertRaises(storage.NoteError):
            storage.validate_name("assets", is_dir=True)
        with self.assertRaises(storage.NoteError):
            storage.validate_name("invalido/nome")
        with self.assertRaises(storage.NoteError):
            storage.validate_name("a" * 205)

    def test_create_note_and_subfolder_unique_numbering(self) -> None:
        n1 = storage.create_note(self.root)
        n2 = storage.create_note(self.root)
        self.assertEqual(n1.name, "Sem título.md")
        self.assertEqual(n2.name, "Sem título 2.md")

        d1 = storage.create_subfolder(self.root)
        d2 = storage.create_subfolder(self.root)
        self.assertEqual(d1.name, "Nova pasta")
        self.assertEqual(d2.name, "Nova pasta 2")

    def test_write_and_read_note_atomic(self) -> None:
        note = storage.create_note(self.root, " Ideias ")
        self.assertTrue(storage.write_note(note, "# Olá Mundo\n"))
        self.assertEqual(storage.read_note(note), "# Olá Mundo\n")
        # Gravar o mesmo conteúdo deve retornar False sem reescrever
        self.assertFalse(storage.write_note(note, "# Olá Mundo\n"))

    def test_natural_and_pinned_sorting(self) -> None:
        n10 = storage.create_note(self.root, "Nota 10")
        n2 = storage.create_note(self.root, "Nota 2")
        n1 = storage.create_note(self.root, "Nota 1")

        ordered = storage.list_notes(self.root, sort_by="name")
        self.assertEqual(ordered, [n1, n2, n10])

        pinned_order = storage.list_notes(self.root, sort_by="name", pinned={n10})
        self.assertEqual(pinned_order, [n10, n1, n2])

        os.utime(n2, (2000, 2000))
        os.utime(n1, (1000, 1000))
        os.utime(n10, (500, 500))
        recent_order = storage.list_notes(self.root, sort_by="recent")
        self.assertEqual(recent_order, [n2, n1, n10])

    def test_search_notes_with_cache(self) -> None:
        sub = storage.create_subfolder(self.root, "Estudos")
        n1 = storage.create_note(self.root, "Receita")
        n2 = storage.create_note(sub, "Algoritmos")
        storage.write_note(n1, "Bolo de cenoura com chocolate")
        storage.write_note(n2, "Busca binária em grafos e árvores")

        # Busca por conteúdo
        self.assertEqual(storage.search_notes(self.root, "cenoura"), {n1})
        # Busca por caminho relativo / subpasta
        self.assertEqual(storage.search_notes(self.root, "estudos/alg"), {n2})
        # Atualiza conteúdo e verifica invalidação automática do cache
        storage.write_note(n1, "Torta de maçã")
        self.assertEqual(storage.search_notes(self.root, "cenoura"), set())
        self.assertEqual(storage.search_notes(self.root, "maçã"), {n1})

    def test_rename_note_and_collision(self) -> None:
        n1 = storage.create_note(self.root, "Alfa")
        n2 = storage.create_note(self.root, "Beta")

        renamed = storage.rename_note(n1, "Gama")
        self.assertEqual(renamed.name, "Gama.md")
        self.assertTrue(renamed.exists())
        self.assertFalse(n1.exists())

        with self.assertRaises(storage.NoteError):
            storage.rename_note(renamed, "Beta")
        self.assertTrue(n2.exists())

    def test_move_item_and_asset_migration(self) -> None:
        sub = storage.create_subfolder(self.root, "Arquivo")
        rel_img = storage.save_image(self.root, _TINY_DATA_URL, "print.png")
        img_name = Path(rel_img).name
        self.assertTrue((self.root / "assets" / img_name).is_file())

        n1 = storage.create_note(self.root, "Nota com Print")
        storage.write_note(n1, f"Veja a imagem:\n![print]({rel_img})\n")

        moved = storage.move_item(n1, sub)
        self.assertEqual(moved, sub / "Nota com Print.md")
        self.assertTrue(moved.is_file())
        # A imagem deve ter sido migrada para sub/assets/
        self.assertTrue((sub / "assets" / img_name).is_file())
        self.assertFalse((self.root / "assets" / img_name).exists())

    def test_move_item_shared_asset_is_copied(self) -> None:
        sub = storage.create_subfolder(self.root, "Sub")
        rel_img = storage.save_image(self.root, _TINY_DATA_URL, "compartilhada.png")
        img_name = Path(rel_img).name

        n1 = storage.create_note(self.root, "Nota 1")
        n2 = storage.create_note(self.root, "Nota 2")
        storage.write_note(n1, f"![a]({rel_img})")
        storage.write_note(n2, f"![b]({rel_img})")

        storage.move_item(n1, sub)
        # Como n2 ainda usa a imagem na raiz, ambos os diretórios devem tê-la
        self.assertTrue((self.root / "assets" / img_name).is_file())
        self.assertTrue((sub / "assets" / img_name).is_file())

    def test_move_folder_into_itself_raises(self) -> None:
        parent = storage.create_subfolder(self.root, "Pai")
        child = storage.create_subfolder(parent, "Filho")
        with self.assertRaises(storage.NoteError):
            storage.move_item(parent, child)

    def test_clean_orphan_assets(self) -> None:
        used_rel = storage.save_image(self.root, _TINY_DATA_URL, "usada.png")
        orphan_path = self.root / "assets" / "orfa.png"
        orphan_path.write_bytes(base64.b64decode(_TINY_PNG_B64))

        note = storage.create_note(self.root, "Resumo")
        storage.write_note(note, f"Imagem válida: ![ok]({used_rel})")

        removed = storage.clean_orphan_assets(self.root)
        self.assertEqual(removed, [orphan_path])
        self.assertFalse(orphan_path.exists())
        self.assertTrue((self.root / used_rel).is_file())


if __name__ == "__main__":
    unittest.main()
