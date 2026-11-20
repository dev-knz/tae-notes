"""Testes para migração de QSettings, temas e árvore da barra lateral."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from mdnotes import storage, theme
from mdnotes.app import migrate_legacy_settings
from mdnotes.sidebar import PATH_ROLE, Sidebar


class AppAndUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_migrate_legacy_settings(self) -> None:
        legacy_ini = self.root / "legacy.ini"
        target_ini = self.root / "target.ini"

        legacy = QSettings(str(legacy_ini), QSettings.Format.IniFormat)
        legacy.setValue("theme", "dark")
        legacy.setValue("sortOrder", "recent")
        legacy.sync()

        target = QSettings(str(target_ini), QSettings.Format.IniFormat)
        migrated = migrate_legacy_settings(target=target, legacy=legacy)
        self.assertTrue(migrated)
        self.assertEqual(target.value("theme"), "dark")
        self.assertEqual(target.value("sortOrder"), "recent")

        # Segunda chamada não deve sobrescrever configurações já migradas
        legacy.setValue("theme", "light")
        self.assertFalse(migrate_legacy_settings(target=target, legacy=legacy))
        self.assertEqual(target.value("theme"), "dark")

    def test_theme_palettes_and_stylesheet(self) -> None:
        for name in (theme.LIGHT, theme.DARK):
            p = theme.palette(name)
            qss = theme.stylesheet(p)
            self.assertIn("QTreeWidget#NoteTree", qss)
            self.assertIn("QLabel#StatsLabel", qss)

    def test_sidebar_hoists_pinned_notes_above_subfolders(self) -> None:
        sub = storage.create_subfolder(self.root, "AlphaPasta")
        n_root = storage.create_note(self.root, "ZetaNota")
        n_sub_pinned = storage.create_note(sub, "Importante")

        sidebar = Sidebar()
        sidebar.set_folder(self.root)
        sidebar.set_pinned({n_sub_pinned})
        notes = storage.list_notes(self.root, pinned={n_sub_pinned})
        sidebar.set_notes(notes, n_sub_pinned)

        root_item = sidebar.tree.invisibleRootItem()
        self.assertGreaterEqual(root_item.childCount(), 3)
        # O primeiro item no topo absoluto da árvore deve ser a nota fixada
        first_child = root_item.child(0)
        self.assertEqual(Path(first_child.data(0, PATH_ROLE)), n_sub_pinned)
        self.assertIn("Importante", first_child.text(0))
        self.assertIn("AlphaPasta", first_child.text(0))


if __name__ == "__main__":
    unittest.main()
