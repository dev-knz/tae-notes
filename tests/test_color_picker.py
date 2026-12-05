"""Testes do seletor de cores personalizado (Gradiente HSV 2D, slider de matiz, HEX e presets)."""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QPointingDevice, QTabletEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from mdnotes import theme
from mdnotes.color_popover import PRESET_SWATCHES, ColorPickerPopover, HueSlider, SatValPicker
from mdnotes.drawing_model import (
    DEFAULT_PALETTE_SLOTS,
    dumps_color_palette,
    loads_color_palette,
    normalize_hex_color,
)


def _tablet_event(etype: QEvent.Type, x: float, y: float, pressure: float = 0.7) -> QTabletEvent:
    dev = QPointingDevice.primaryPointingDevice()
    pt = QPointF(x, y)
    btn = Qt.MouseButton.NoButton if etype == QEvent.Type.TabletRelease else Qt.MouseButton.LeftButton
    btns = Qt.MouseButton.NoButton if etype == QEvent.Type.TabletRelease else Qt.MouseButton.LeftButton
    return QTabletEvent(
        etype,
        dev,
        pt,
        pt,
        pressure,
        0.0,
        0.0,
        0.0,
        0.0,
        0.0,
        Qt.KeyboardModifier.NoModifier,
        btn,
        btns,
    )


class ColorModelHelpersTests(unittest.TestCase):
    def test_normalize_hex_color(self) -> None:
        self.assertEqual(normalize_hex_color("#3F6F9F"), "#3f6f9f")
        self.assertEqual(normalize_hex_color(" 2d7d63 "), "#2d7d63")
        self.assertEqual(normalize_hex_color("#0af"), "#00aaff")
        self.assertEqual(normalize_hex_color("abc", allow_short=True), "#aabbcc")
        self.assertIsNone(normalize_hex_color("abc", allow_short=False))
        self.assertIsNone(normalize_hex_color("#zzzzzz"))
        self.assertIsNone(normalize_hex_color(""))

    def test_palette_serialization_roundtrip_and_fallback(self) -> None:
        custom = ["ink", "#2e5fa1", "green", "#b87324", "#0e7c86", "purple"]
        raw = dumps_color_palette(custom)
        self.assertEqual(loads_color_palette(raw), custom)

        # JSON inválido, vazio ou com entradas inválidas volta com segurança para o padrão
        self.assertEqual(loads_color_palette(""), list(DEFAULT_PALETTE_SLOTS))
        self.assertEqual(loads_color_palette("{corrompido"), list(DEFAULT_PALETTE_SLOTS))
        partial = loads_color_palette('["#112233", "invalido"]')
        self.assertEqual(partial[0], "#112233")
        self.assertEqual(partial[1], DEFAULT_PALETTE_SLOTS[1])
        self.assertEqual(len(partial), len(DEFAULT_PALETTE_SLOTS))


class ColorPickerWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.host = QWidget()
        self.host.resize(600, 400)
        self.host.show()
        self.popover = ColorPickerPopover(self.host)
        self.popover.apply_theme(theme.palette(theme.LIGHT))
        self.popover.adjustSize()
        self.popover.move(40, 48)
        self.popover.show()
        self.popover.raise_()
        self._app.processEvents()

    def tearDown(self) -> None:
        self.popover.close()
        self.popover.deleteLater()
        self.host.close()
        self.host.deleteLater()
        self._app.processEvents()

    def test_embedded_overlay_flags_and_rendering_in_both_themes(self) -> None:
        flags = self.popover.windowFlags()
        # Nunca deve usar Qt.Popup nem janela separada (evita freeze no Wayland + QOpenGLWidget)
        self.assertFalse(bool(flags & Qt.WindowType.Popup))
        self.assertFalse(self.popover.isWindow())
        self.assertIs(self.popover.parentWidget(), self.host)
        self.assertIsInstance(self.popover.sat_val_picker, SatValPicker)
        self.assertIsInstance(self.popover.hue_slider, HueSlider)
        self.assertGreaterEqual(len(self.popover.preset_buttons), 6)
        self.assertLessEqual(len(self.popover.preset_buttons), 8)
        self.assertEqual(len(self.popover.preset_buttons), len(PRESET_SWATCHES))

        for name in (theme.LIGHT, theme.DARK):
            p = theme.palette(name)
            self._app.setStyleSheet(theme.stylesheet(p))
            self.popover.apply_theme(p)
            self._app.processEvents()
            self.assertFalse(self.popover.grab().isNull())

    def test_sat_val_pixmap_cache_reused_during_drag_and_rebuilt_on_hue_or_resize(self) -> None:
        sv = self.popover.sat_val_picker
        self.popover.set_color("#2e5fa1", emit=False)
        sv.grab()
        builds_initial = sv._cache_builds
        self.assertGreaterEqual(builds_initial, 1)

        # Arrastar Saturação/Brilho NÃO regenera o QPixmap em cache
        w, h = sv.width(), sv.height()
        QTest.mousePress(sv, Qt.MouseButton.LeftButton, pos=QPoint(w // 3, h // 3))
        for step in range(1, 6):
            QTest.mouseMove(sv, QPoint(min(w - 2, w // 3 + step * 12), min(h - 2, h // 3 + step * 8)))
            sv.grab()
        QTest.mouseRelease(sv, Qt.MouseButton.LeftButton, pos=QPoint(w - 10, h - 10))
        self.assertEqual(sv._cache_builds, builds_initial)

        # Alterar Matiz regenera o cache exatamente uma vez
        sv.set_hue((sv.hue() + 75.0) % 360.0)
        sv.grab()
        self.assertEqual(sv._cache_builds, builds_initial + 1)

        # Redimensionar o widget regenera o cache
        sv.resize(w + 20, h)
        sv.grab()
        self.assertEqual(sv._cache_builds, builds_initial + 2)

    def test_sat_val_mouse_and_tablet_drag_updates_hex_and_commits_on_release(self) -> None:
        emitted: list[str] = []
        committed: list[str] = []
        self.popover.colorChanged.connect(emitted.append)
        self.popover.colorCommitted.connect(committed.append)
        self.popover.set_color("#2e5fa1", emit=False)

        sv = self.popover.sat_val_picker
        w, h = sv.width(), sv.height()

        # Press + Move atualiza cor em tempo real sem commitar ainda
        QTest.mousePress(sv, Qt.MouseButton.LeftButton, pos=QPoint(w - 3, 3))
        self.assertTrue(emitted)
        self.assertEqual(committed, [])
        QTest.mouseRelease(sv, Qt.MouseButton.LeftButton, pos=QPoint(w - 3, 3))
        self.assertGreater(sv.saturation(), 0.9)
        self.assertGreater(sv.value(), 0.9)
        self.assertEqual(len(committed), 1)
        self.assertEqual(self.popover.hex_input.text().lower(), emitted[-1])

        # Arraste com caneta (tabletEvent): commita somente no TabletRelease
        sv.tabletEvent(_tablet_event(QEvent.Type.TabletPress, w * 0.5, h * 0.5))
        sv.tabletEvent(_tablet_event(QEvent.Type.TabletMove, 2.0, float(h - 2)))
        self.assertEqual(len(committed), 1)
        sv.tabletEvent(_tablet_event(QEvent.Type.TabletRelease, 2.0, float(h - 2), 0.0))
        self.assertEqual(len(committed), 2)
        self.assertLess(sv.value(), 0.05)
        self.assertEqual(self.popover.preview_swatch.color().name().lower(), self.popover.current_color())

    def test_hue_slider_drag_changes_hue_and_commits_on_release(self) -> None:
        emitted: list[str] = []
        committed: list[str] = []
        self.popover.colorChanged.connect(emitted.append)
        self.popover.colorCommitted.connect(committed.append)
        self.popover.set_color("#ff0000", emit=False)

        slider = self.popover.hue_slider
        mid_x = slider.width() // 2
        mid_y = slider.height() // 2

        QTest.mousePress(slider, Qt.MouseButton.LeftButton, pos=QPoint(mid_x, mid_y))
        self.assertEqual(committed, [])
        QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, pos=QPoint(mid_x, mid_y))
        self.assertEqual(len(committed), 1)
        self.assertGreater(slider.hue(), 150.0)
        self.assertLess(slider.hue(), 210.0)
        self.assertTrue(emitted)
        c = QColor(emitted[-1])
        # Próximo de 180° (ciano): verde e azul dominantes sobre vermelho
        self.assertGreater(c.blue(), c.red())
        self.assertGreater(c.green(), c.red())

        # Suporte a tablet no slider de matiz
        slider.tabletEvent(_tablet_event(QEvent.Type.TabletPress, slider.width() * 0.72, float(mid_y)))
        self.assertEqual(len(committed), 1)
        slider.tabletEvent(_tablet_event(QEvent.Type.TabletRelease, slider.width() * 0.72, float(mid_y), 0.0))
        self.assertEqual(len(committed), 2)
        self.assertGreater(slider.hue(), 220.0)

    def test_hex_input_typing_pasting_and_invalid_revert(self) -> None:
        emitted: list[str] = []
        self.popover.colorChanged.connect(emitted.append)

        # Digitar/colar HEX completo atualiza em tempo real
        self.popover.hex_input.setText("#2d7d63")
        self.popover.hex_input.textEdited.emit("#2d7d63")
        self.assertEqual(self.popover.current_color(), "#2d7d63")
        self.assertEqual(emitted[-1], "#2d7d63")
        self.assertEqual(self.popover.preview_swatch.color().name().lower(), "#2d7d63")

        # Código abreviado (#RGB) normaliza ao finalizar edição
        self.popover.hex_input.setText("09c")
        self.popover.hex_input.editingFinished.emit()
        self.assertEqual(self.popover.current_color(), "#0099cc")
        self.assertEqual(self.popover.hex_input.text(), "#0099CC")

        # Texto inválido reverte para a última cor válida
        self.popover.hex_input.setText("nao-e-cor")
        self.popover.hex_input.editingFinished.emit()
        self.assertEqual(self.popover.current_color(), "#0099cc")
        self.assertEqual(self.popover.hex_input.text(), "#0099CC")

    def test_preset_swatches_and_achromatic_hue_preservation(self) -> None:
        emitted: list[str] = []
        self.popover.colorChanged.connect(emitted.append)

        # Seleciona um preset de cor sóbria (ex.: azul cobalto)
        cobalt_btn = self.popover.preset_buttons[2]
        cobalt_btn.click()
        self.assertEqual(self.popover.current_color(), cobalt_btn.color_hex)
        self.assertTrue(cobalt_btn.isChecked())
        self.assertEqual(emitted[-1], cobalt_btn.color_hex)

        # Preserva o matiz ao definir cor acromática (cinza/preto/branco)
        hue_before = self.popover.hue_slider.hue()
        self.popover.set_color("#202020", emit=False)
        self.assertAlmostEqual(self.popover.hue_slider.hue(), hue_before, places=2)


if __name__ == "__main__":
    unittest.main()
