"""Testes da estabilização One Euro Filter + Catmull-Rom e do reconhecedor de formas (Draw-and-Hold)."""

from __future__ import annotations

import math
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from mdnotes.drawing_model import (
    OneEuroStrokeFilter,
    PenSettings,
    catmull_rom_smooth_points,
    ema_step,
    smooth_stroke_points,
)
from mdnotes.pen_popover import SMOOTHING_PRESETS, PenSettingsPopover


class OneEuroAndCatmullRomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_one_euro_reduces_slow_jitter_and_minimizes_fast_lag(self) -> None:
        # 1. Movimento lento a 100Hz com micro-tremor (±3 px) em y=100
        slow_filter = OneEuroStrokeFilter.from_smoothing(60)
        raw_ys: list[float] = []
        filt_ys: list[float] = []
        for i in range(60):
            x = 100.0 + i * 0.6  # ~60 px/s (escrita detalhada)
            jitter = 3.0 * (1.0 if i % 2 == 0 else -1.0)
            y = 100.0 + jitter
            p = 0.5 + (0.12 if i % 2 == 0 else -0.12)
            _fx, fy, fp = slow_filter.filter(x, y, p, timestamp=i * 0.01)
            self.assertGreaterEqual(fp, 0.0)
            self.assertLessEqual(fp, 1.0)
            if i >= 6:
                raw_ys.append(abs(y - 100.0))
                filt_ys.append(abs(fy - 100.0))

        self.assertLess(sum(filt_ys) / len(filt_ys), (sum(raw_ys) / len(raw_ys)) * 0.55)

        # 2. Movimento rápido a 100Hz (~1500 px/s): One Euro tem muito menos lag que EMA fixo
        fast_filter = OneEuroStrokeFilter.from_smoothing(60)
        ema_x, ema_y = 100.0, 200.0
        oe_lags: list[float] = []
        ema_lags: list[float] = []
        for i in range(40):
            rx = 100.0 + i * 15.0  # 1500 px/s
            ry = 200.0
            fx, _fy, _fp = fast_filter.filter(rx, ry, 0.8, timestamp=i * 0.01)
            ema_x, ema_y = ema_step(ema_x, ema_y, rx, ry, smoothing=60)
            if i >= 10:
                oe_lags.append(abs(rx - fx))
                ema_lags.append(abs(rx - ema_x))

        self.assertLess(sum(oe_lags) / len(oe_lags), (sum(ema_lags) / len(ema_lags)) * 0.5)

        # 3. Smoothing 0% faz bypass exato
        off = OneEuroStrokeFilter.from_smoothing(0)
        self.assertEqual(off.filter(12.5, 34.5, 0.7, 0.01), (12.5, 34.5, 0.7))

    def test_catmull_rom_preserves_endpoints_and_smooths_corners(self) -> None:
        poly = [
            (0.0, 0.0, 0.4),
            (20.0, 2.0, 0.6),
            (40.0, 14.0, 0.8),
            (60.0, 12.0, 0.7),
            (80.0, 0.0, 0.5),
        ]
        curve = catmull_rom_smooth_points(poly, subdivisions=3, alpha=0.5)
        self.assertEqual(curve[0], poly[0])
        self.assertEqual(curve[-1], poly[-1])
        self.assertGreater(len(curve), len(poly))

        # smooth_stroke_points com smoothing=0 preserva intacto; >0 suaviza
        self.assertEqual(smooth_stroke_points(poly, smoothing=0), poly)
        smoothed = smooth_stroke_points(poly, smoothing=50, min_distance=0.3)
        self.assertEqual(smoothed[0], poly[0])
        self.assertEqual(smoothed[-1], poly[-1])

    def test_pen_popover_smoothing_presets(self) -> None:
        popover = PenSettingsPopover()
        emitted: list[PenSettings] = []
        popover.settingsChanged.connect(emitted.append)

        for label, expected_val in SMOOTHING_PRESETS:
            popover.smoothing_preset_btns[label].click()
            self.assertEqual(popover.smoothing_slider.value(), expected_val)
            self.assertEqual(popover.pen_settings().suavizacao, expected_val)
            self.assertTrue(popover.smoothing_preset_btns[label].isChecked())

        # Valor intermediário desmarca todos os presets
        popover.smoothing_slider.setValue(33)
        for label, _val in SMOOTHING_PRESETS:
            self.assertFalse(popover.smoothing_preset_btns[label].isChecked())

        popover.close()
        popover.deleteLater()


if __name__ == "__main__":
    unittest.main()
