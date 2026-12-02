"""Testes para migração de QSettings, temas, barra lateral, Pomodoro, tarefas e calendário."""

from __future__ import annotations

import gc
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate, QSettings
from PySide6.QtWidgets import QApplication, QWidget

from mdnotes import storage, theme
from mdnotes.app import migrate_legacy_settings
from mdnotes.calendar_view import CalendarView
from mdnotes.right_sidebar import (
    MODE_FOCUS,
    MODE_LONG_BREAK,
    MODE_SHORT_BREAK,
    RightSidebar,
)
from mdnotes.sidebar import PATH_ROLE, Sidebar
from mdnotes.tasks import TaskStore, format_day_heading, format_short_date_badge, normalize_iso_date


class AppAndUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._widgets: list[QWidget] = []

    def tearDown(self) -> None:
        for w in self._widgets:
            w.close()
            w.deleteLater()
        self._widgets.clear()
        self._app.processEvents()
        gc.collect()
        self._tmp.cleanup()

    def _track(self, widget: QWidget):
        self._widgets.append(widget)
        return widget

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
            self.assertIn("QFrame#ViewTabBar", qss)
            self.assertIn("QWidget#CalendarView", qss)
            self.assertIn("QFrame#CalendarGridCard", qss)
            self.assertIn("QFrame#CalendarDayPanel", qss)
            self.assertIn("QLabel#TaskDateBadge", qss)

    def test_sidebar_hoists_pinned_notes_above_subfolders(self) -> None:
        sub = storage.create_subfolder(self.root, "AlphaPasta")
        n_root = storage.create_note(self.root, "ZetaNota")
        n_sub_pinned = storage.create_note(sub, "Importante")

        sidebar = self._track(Sidebar())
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

        panel = self._track(RightSidebar(settings=settings))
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

        panel = self._track(RightSidebar(settings=settings))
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
        panel2 = self._track(RightSidebar(settings=settings))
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

    def test_task_store_dates_and_formatting(self) -> None:
        settings_ini = self.root / "task_store_dates.ini"
        settings = QSettings(str(settings_ini), QSettings.Format.IniFormat)

        self.assertEqual(normalize_iso_date("2026-12-01"), "2026-12-01")
        self.assertEqual(normalize_iso_date(QDate(2026, 12, 1)), "2026-12-01")
        self.assertIsNone(normalize_iso_date("invalida"))
        self.assertIsNone(normalize_iso_date(""))

        ref = QDate(2026, 12, 1)
        self.assertEqual(format_short_date_badge("2026-12-01", today=ref), "Hoje")
        self.assertEqual(format_short_date_badge("2026-12-02", today=ref), "Amanhã")
        self.assertEqual(format_short_date_badge("2026-11-30", today=ref), "Ontem")
        self.assertEqual(format_short_date_badge("2026-12-15", today=ref), "15 dez")
        self.assertEqual(format_day_heading(QDate(2026, 12, 1)), "Terça, 1 de dezembro")

        store = TaskStore(settings=settings)
        t_undated = store.add_task("Tarefa solta")
        t_day1 = store.add_task("Reunião", date="2026-12-10")
        t_day2 = store.add_task("Entrega", date="2026-12-11")
        self.assertEqual(len(store.undated_tasks()), 1)
        self.assertEqual(len(store.tasks_for_date("2026-12-10")), 1)
        self.assertEqual(t_undated["date"], None)
        self.assertEqual(t_day1["date"], "2026-12-10")

        # Concluir tarefas de dias diferentes e limpar somente um dia
        store.toggle_task(t_day1["id"])
        store.toggle_task(t_day2["id"])
        removed = store.clear_completed_tasks(date="2026-12-10")
        self.assertEqual(removed, 1)
        self.assertEqual(store.tasks_for_date("2026-12-10"), [])
        self.assertEqual(len(store.tasks_for_date("2026-12-11")), 1)

        # Persistência entre recargas
        store2 = TaskStore(settings=settings)
        self.assertEqual(len(store2.tasks()), 2)
        self.assertEqual(store2.tasks_for_date("2026-12-11")[0]["text"], "Entrega")

    def test_calendar_view_navigation_day_tasks_and_themes(self) -> None:
        settings_ini = self.root / "calendar_view.ini"
        settings = QSettings(str(settings_ini), QSettings.Format.IniFormat)
        store = TaskStore(settings=settings)

        cal = self._track(CalendarView(settings=settings, task_store=store))
        cal.resize(920, 620)
        cal.apply_theme(theme.palette(theme.LIGHT))

        # Selecionar data específica e navegar entre meses
        cal.select_date(QDate(2026, 12, 15))
        self.assertEqual(cal.displayed_year, 2026)
        self.assertEqual(cal.displayed_month, 12)
        self.assertEqual(cal.month_label.text(), "Dezembro 2026")
        self.assertEqual(cal.selected_iso_date, "2026-12-15")

        cal.next_month()
        self.assertEqual((cal.displayed_year, cal.displayed_month), (2027, 1))
        self.assertEqual(cal.month_label.text(), "Janeiro 2027")
        cal.prev_month()
        self.assertEqual((cal.displayed_year, cal.displayed_month), (2026, 12))

        # Marcar várias tarefas no dia selecionado (incluindo overflow na célula)
        t1 = cal.add_task_for_selected_date("Planejar sprint")
        t2 = cal.add_task_for_selected_date("Escrever documentação")
        t3 = cal.add_task_for_selected_date("Revisar testes")
        t4 = cal.add_task_for_selected_date("Publicar release")
        self.assertEqual(cal.day_badge.text(), "0/4")
        self.assertEqual(cal.day_task_list.count(), 4)
        self.assertEqual(cal.month_stats_badge.text(), "0/4 tarefas")

        # Concluir e renomear tarefa no dia
        cal.toggle_task(t1["id"])
        cal.rename_task(t2["id"], "Atualizar README")
        self.assertEqual(cal.day_badge.text(), "1/4")
        self.assertEqual(cal.month_stats_badge.text(), "1/4 tarefas")

        # Reagendar tarefa para outro dia
        cal.reschedule_task(t4["id"], QDate(2026, 12, 20))
        self.assertEqual(len(cal.tasks_for_date("2026-12-15")), 3)
        self.assertEqual(len(cal.tasks_for_date("2026-12-20")), 1)
        self.assertEqual(cal.day_badge.text(), "1/3")

        # Renderizar offscreen em ambos os temas garante que paintEvent funciona sem erros
        cal.grab()
        cal.apply_theme(theme.palette(theme.DARK))
        cal.grab()

        # Limpar concluídas apenas do dia selecionado
        cal.clear_completed_for_selected_date()
        self.assertEqual(len(cal.tasks_for_date("2026-12-15")), 2)
        self.assertEqual(len(cal.tasks_for_date("2026-12-20")), 1)

        cal.go_to_today()
        self.assertEqual(cal.selected_date, QDate.currentDate())

    def test_calendar_and_right_sidebar_share_task_store(self) -> None:
        settings_ini = self.root / "shared_sync.ini"
        settings = QSettings(str(settings_ini), QSettings.Format.IniFormat)
        store = TaskStore(settings=settings)

        sidebar = self._track(RightSidebar(settings=settings, task_store=store))
        cal = self._track(CalendarView(settings=settings, task_store=store))

        # Tarefa adicionada na barra lateral aparece como agendável no calendário
        undated = sidebar.add_task("Organizar pasta de notas")
        self.assertEqual(sidebar.tasks_badge.text(), "0/1")
        self.assertEqual(len(store.undated_tasks()), 1)

        # Tarefa marcada em um dia no calendário sincroniza imediatamente na barra lateral
        cal.select_date("2026-12-18")
        scheduled = cal.add_task_for_selected_date("Apresentação")
        self.assertEqual(sidebar.tasks_badge.text(), "0/2")
        self.assertEqual(sidebar.task_list.count(), 2)

        # Concluir na barra lateral reflete no calendário
        sidebar.toggle_task(scheduled["id"])
        self.assertEqual(cal.day_badge.text(), "1/1")

        # Agendar a tarefa sem data para o dia selecionado atualiza o calendário
        cal.reschedule_task(undated["id"], "2026-12-18")
        self.assertEqual(cal.day_badge.text(), "1/2")
        self.assertEqual(len(store.undated_tasks()), 0)


if __name__ == "__main__":
    unittest.main()
