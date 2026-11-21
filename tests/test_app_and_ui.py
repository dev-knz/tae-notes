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
from mdnotes.right_sidebar import (
    MODE_FOCUS,
    MODE_LONG_BREAK,
    MODE_SHORT_BREAK,
    RightSidebar,
)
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
            self.assertIn("QFrame#RightSidebar", qss)
            self.assertIn("QListWidget#TaskList", qss)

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

    def test_right_sidebar_pomodoro_timer_and_cycles(self) -> None:
        settings_ini = self.root / "right_pomo.ini"
        settings = QSettings(str(settings_ini), QSettings.Format.IniFormat)

        panel = RightSidebar(settings=settings)
        panel.apply_theme(theme.palette(theme.LIGHT))
        self.assertEqual(panel.pomodoro_mode, MODE_FOCUS)
        self.assertEqual(panel.format_remaining_time(), "25:00")
        self.assertFalse(panel.is_pomodoro_running)

        # Ajustar minutos persiste a duração
        panel.adjust_pomodoro_minutes(+5)
        self.assertEqual(panel.format_remaining_time(), "30:00")

        # Iniciar, simular tick e pausar
        panel.start_pomodoro()
        self.assertTrue(panel.is_pomodoro_running)
        panel._on_tick()
        self.assertEqual(panel.remaining_seconds, 30 * 60 - 1)
        panel.pause_pomodoro()
        self.assertFalse(panel.is_pomodoro_running)

        # Concluir 4 ciclos de foco deve alternar para pausa curta (1..3) e pausa longa no 4º
        for expected_cycle in range(1, 5):
            panel.set_pomodoro_mode(MODE_FOCUS)
            panel._remaining_seconds = 1
            panel._on_tick()
            self.assertEqual(panel.completed_cycles, expected_cycle)
            expected_next = MODE_LONG_BREAK if expected_cycle == 4 else MODE_SHORT_BREAK
            self.assertEqual(panel.pomodoro_mode, expected_next)

        panel.reset_pomodoro_cycles()
        self.assertEqual(panel.completed_cycles, 0)

    def test_right_sidebar_task_list_crud_and_persistence(self) -> None:
        settings_ini = self.root / "right_tasks.ini"
        settings = QSettings(str(settings_ini), QSettings.Format.IniFormat)

        panel = RightSidebar(settings=settings)
        t1 = panel.add_task("Estudar Markdown")
        t2 = panel.add_task("Revisar código")
        self.assertIsNotNone(t1)
        self.assertIsNotNone(t2)
        self.assertEqual(len(panel.tasks()), 2)
        self.assertEqual(panel.tasks_badge.text(), "0/2")

        # Concluir primeira tarefa e renomear segunda
        panel.toggle_task(t1["id"])
        panel.rename_task(t2["id"], "Revisar PR")
        self.assertEqual(panel.tasks_badge.text(), "1/2")

        # Recarregar em nova instância de RightSidebar deve restaurar estado salvo
        panel2 = RightSidebar(settings=settings)
        loaded = panel2.tasks()
        self.assertEqual(len(loaded), 2)
        by_id = {t["id"]: t for t in loaded}
        self.assertTrue(by_id[t1["id"]]["done"])
        self.assertEqual(by_id[t2["id"]]["text"], "Revisar PR")

        # Limpar tarefas concluídas
        panel2.clear_completed_tasks()
        self.assertEqual(len(panel2.tasks()), 1)
        self.assertEqual(panel2.tasks()[0]["id"], t2["id"])

        # Excluir tarefa restante
        panel2.delete_task(t2["id"])
        self.assertEqual(panel2.tasks(), [])


if __name__ == "__main__":
    unittest.main()
