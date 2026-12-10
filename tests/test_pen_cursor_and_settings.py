"""Testes de estilos de cursor da caneta, persistência no QSettings e diálogo de Configurações."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QApplication

from mdnotes import theme
from mdnotes.drawing.canvas import (
    DEFAULT_PEN_CURSOR,
    PEN_CURSOR_CROSS,
    PEN_CURSOR_DOT,
    PEN_CURSOR_RING,
    PEN_CURSOR_SETTINGS_KEY,
    TOOL_ERASER,
    TOOL_HAND,
    TOOL_INSERT_SPACE,
    TOOL_LASER,
    TOOL_LASSO,
    TOOL_PEN,
    TOOL_SELECT,
    DrawingCanvas,
    build_pen_cursor,
)
from mdnotes.drawing.view import DrawingView
from mdnotes.settings_dialog import SettingsDialog
from mdnotes.sidebar import Sidebar


class PenCursorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_build_pen_cursor_shapes_and_hotspots(self) -> None:
        cross = build_pen_cursor(PEN_CURSOR_CROSS)
        self.assertEqual(cross.shape(), Qt.CursorShape.CrossCursor)

        dot = build_pen_cursor(PEN_CURSOR_DOT)
        self.assertEqual(dot.shape(), Qt.CursorShape.BitmapCursor)
        dot_pm = dot.pixmap()
        self.assertFalse(dot_pm.isNull())
        self.assertEqual(dot.hotSpot().x(), dot_pm.width() // 2)
        self.assertEqual(dot.hotSpot().y(), dot_pm.height() // 2)

        small_ring = build_pen_cursor(PEN_CURSOR_RING, diameter=8.0)
        large_ring = build_pen_cursor(PEN_CURSOR_RING, diameter=36.0)
        self.assertEqual(small_ring.shape(), Qt.CursorShape.BitmapCursor)
        self.assertEqual(large_ring.shape(), Qt.CursorShape.BitmapCursor)
        small_pm = small_ring.pixmap()
        large_pm = large_ring.pixmap()
        self.assertGreater(large_pm.width(), small_pm.width())
        self.assertEqual(large_ring.hotSpot().x(), large_pm.width() // 2)
        self.assertEqual(large_ring.hotSpot().y(), large_pm.height() // 2)
        # Centro do anel deve permanecer vazado (transparente)
        center_color = large_pm.toImage().pixelColor(large_ring.hotSpot())
        self.assertEqual(center_color.alpha(), 0)

    def test_canvas_applies_custom_cursor_only_for_pen_and_eraser(self) -> None:
        canvas = DrawingCanvas()
        canvas.set_pen_cursor_style(PEN_CURSOR_DOT)

        canvas.set_tool(TOOL_PEN)
        self.assertEqual(canvas.viewport().cursor().shape(), Qt.CursorShape.BitmapCursor)

        canvas.set_tool(TOOL_ERASER)
        self.assertEqual(canvas.viewport().cursor().shape(), Qt.CursorShape.BitmapCursor)

        # Demais ferramentas mantêm seus cursores próprios
        canvas.set_tool(TOOL_HAND)
        self.assertEqual(canvas.viewport().cursor().shape(), Qt.CursorShape.OpenHandCursor)

        canvas.set_tool(TOOL_SELECT)
        self.assertEqual(canvas.viewport().cursor().shape(), Qt.CursorShape.ArrowCursor)

        canvas.set_tool(TOOL_INSERT_SPACE)
        self.assertEqual(canvas.viewport().cursor().shape(), Qt.CursorShape.SizeVerCursor)

        canvas.set_tool(TOOL_LASSO)
        self.assertEqual(canvas.viewport().cursor().shape(), Qt.CursorShape.CrossCursor)

        canvas.set_tool(TOOL_LASER)
        self.assertEqual(canvas.viewport().cursor().shape(), Qt.CursorShape.CrossCursor)

        # Voltando para caneta em modo cruz
        canvas.set_tool(TOOL_PEN)
        canvas.set_pen_cursor_style(PEN_CURSOR_CROSS)
        self.assertEqual(canvas.viewport().cursor().shape(), Qt.CursorShape.CrossCursor)
        canvas.cleanup()

    def test_ring_cursor_scales_with_pen_width_and_zoom(self) -> None:
        canvas = DrawingCanvas()
        canvas.set_tool(TOOL_PEN)
        canvas.set_pen_cursor_style(PEN_CURSOR_RING)

        canvas.set_pen(4.0, False)
        canvas.set_zoom_scale(1.0)
        w_small = canvas.viewport().cursor().pixmap().width()

        canvas.set_pen(24.0, False)
        w_thick = canvas.viewport().cursor().pixmap().width()
        self.assertGreater(w_thick, w_small)

        canvas.set_zoom_scale(2.0)
        w_zoomed = canvas.viewport().cursor().pixmap().width()
        self.assertGreater(w_zoomed, w_thick)
        canvas.cleanup()


class PenCursorPersistenceAndSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_drawing_view_persists_and_restores_pen_cursor_in_qsettings(self) -> None:
        view1 = DrawingView(settings=self.settings)
        self.assertEqual(view1.pen_cursor_style, DEFAULT_PEN_CURSOR)

        view1.set_pen_cursor_style(PEN_CURSOR_DOT)
        self.assertEqual(self.settings.value(PEN_CURSOR_SETTINGS_KEY), PEN_CURSOR_DOT)
        self.assertEqual(view1.canvas.viewport().cursor().shape(), Qt.CursorShape.BitmapCursor)
        view1.close()

        # Nova instância restaura automaticamente o cursor salvo
        view2 = DrawingView(settings=self.settings)
        self.assertEqual(view2.pen_cursor_style, PEN_CURSOR_DOT)
        self.assertEqual(view2.canvas.viewport().cursor().shape(), Qt.CursorShape.BitmapCursor)
        view2.close()

        # Valor inválido no QSettings faz fallback seguro para o padrão
        self.settings.setValue(PEN_CURSOR_SETTINGS_KEY, "invalido")
        view3 = DrawingView(settings=self.settings)
        self.assertEqual(view3.pen_cursor_style, DEFAULT_PEN_CURSOR)
        view3.close()

    def test_settings_dialog_updates_drawing_view_and_emits_theme(self) -> None:
        view = DrawingView(settings=self.settings)
        themes: list[str] = []

        dlg = SettingsDialog(theme_name=theme.LIGHT, pen_cursor=view.pen_cursor_style)
        dlg.themeSelected.connect(themes.append)
        dlg.penCursorSelected.connect(view.set_pen_cursor_style)

        dlg.theme_buttons[theme.DARK].click()
        dlg.cursor_buttons[PEN_CURSOR_RING].click()

        self.assertEqual(themes, [theme.DARK])
        self.assertEqual(view.pen_cursor_style, PEN_CURSOR_RING)
        self.assertEqual(self.settings.value(PEN_CURSOR_SETTINGS_KEY), PEN_CURSOR_RING)
        self.assertEqual(view.canvas.viewport().cursor().shape(), Qt.CursorShape.BitmapCursor)
        for t in (theme.LIGHT, theme.DARK):
            self.assertIn("QDialog#SettingsDialog", theme.stylesheet(theme.palette(t)))

        dlg.close()
        view.close()

    def test_sidebar_settings_button_emits_signal(self) -> None:
        sidebar = Sidebar()
        opened: list[bool] = []
        sidebar.settingsRequested.connect(lambda: opened.append(True))
        sidebar.settings_btn.click()
        self.assertEqual(opened, [True])
        sidebar.close()


if __name__ == "__main__":
    unittest.main()
