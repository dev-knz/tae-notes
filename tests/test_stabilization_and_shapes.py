"""Testes da estabilização One Euro Filter + Catmull-Rom e do reconhecedor de formas (Draw-and-Hold)."""

from __future__ import annotations

import math
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QPointF, Qt
from PySide6.QtGui import QPainterPath
from PySide6.QtWidgets import QApplication, QGraphicsItem

from mdnotes.drawing_canvas import DrawingCanvas, StrokeItem
from mdnotes.drawing_model import (
    DEFAULT_SMOOTHING,
    OneEuroStrokeFilter,
    PenSettings,
    StrokeWidthModulator,
    catmull_rom_smooth_points,
    ema_step,
    segment_width_for_pressure,
    smooth_stroke_points,
    velocity_attenuation,
)
from mdnotes.pen_popover import SMOOTHING_PRESETS, PenSettingsPopover
from mdnotes.shape_recognition import (
    ELLIPSE_MIN_CIRCULARITY,
    EllipseShape,
    PolygonShape,
    _fit_ellipse,
    _normalized_polsby_popper,
    _resample_closed,
    recognize_shape,
)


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

    def test_one_euro_calibrated_for_high_freq_windows_digitizers(self) -> None:
        # Digitalizadores modernos no Windows operam em 200–240 Hz (dt ≈ 4.17 ms)
        hz = 240.0
        dt = 1.0 / hz
        slow_filter = OneEuroStrokeFilter.from_smoothing(DEFAULT_SMOOTHING)
        raw_err: list[float] = []
        filt_err: list[float] = []
        for i in range(120):
            x = 50.0 + i * (40.0 * dt)  # escrita lenta (~40 px/s)
            jitter = 2.0 * (1.0 if i % 2 == 0 else -1.0)
            y = 100.0 + jitter
            _fx, fy, _fp = slow_filter.filter(x, y, 0.6, timestamp=i * dt)
            if i >= 20:
                raw_err.append(abs(y - 100.0))
                filt_err.append(abs(fy - 100.0))
        self.assertLess(sum(filt_err) / len(filt_err), (sum(raw_err) / len(raw_err)) * 0.45)

        # Movimento rápido a 240 Hz (~1500 px/s): ponta permanece colada sem lag perceptível
        fast_filter = OneEuroStrokeFilter.from_smoothing(DEFAULT_SMOOTHING)
        lags: list[float] = []
        for i in range(80):
            rx = 50.0 + i * (1500.0 * dt)
            fx, _fy, _fp = fast_filter.filter(rx, 200.0, 0.7, timestamp=i * dt)
            if i >= 15:
                lags.append(abs(rx - fx))
        self.assertLess(sum(lags) / len(lags), 3.5)

    def test_realtime_incremental_quadratic_rendering_without_release_snap(self) -> None:
        canvas = DrawingCanvas(use_opengl=False)
        canvas.resize(800, 600)
        canvas.show()
        canvas.reset_view()
        self._app.processEvents()
        try:
            canvas.set_pen_settings(PenSettings(espessura=3.5, sensibilidade_pressao=75, suavizacao=DEFAULT_SMOOTHING))
            canvas.begin_stroke(QPointF(100.0, 120.0), 0.35, timestamp=0.0)
            for i in range(1, 14):
                x = 100.0 + i * 14.0
                y = 120.0 + 26.0 * math.sin(i * 0.55)
                p = 0.35 + 0.5 * (i / 14.0)
                canvas.extend_stroke(QPointF(x, y), p, timestamp=i * 0.005)

            active = canvas._current
            self.assertIsNotNone(active)
            assert active is not None
            # Durante o movimento (antes de soltar), o caminho ativo já usa curvas quadráticas suaves
            poly_types = [active._poly.elementAt(k).type for k in range(active._poly.elementCount())]
            self.assertIn(QPainterPath.ElementType.CurveToElement, poly_types)
            bucket_types = [
                path.elementAt(k).type
                for _pen, path in active._width_buckets.values()
                for k in range(path.elementCount())
            ]
            self.assertIn(QPainterPath.ElementType.CurveToElement, bucket_types)
            self.assertIsNotNone(active._live_tail)
            self.assertFalse(canvas.grab().isNull())

            pre_release_points = list(active.stroke.points)
            stroke = canvas.end_stroke()
            self.assertIsNotNone(stroke)
            assert stroke is not None
            # Ao soltar a caneta, os pontos são congelados em tupla imutável sem "estalo" pós-soltura
            self.assertIsInstance(stroke.points, tuple)
            self.assertEqual(list(stroke.points), pre_release_points)
            finalized = canvas._items[stroke.id]
            self.assertIsNone(finalized._live_tail)

            # A geometria incremental finalizada coincide exatamente com um StrokeItem reconstruído do disco
            rebuilt = StrokeItem(stroke, dark=False)
            self.assertEqual(finalized._poly.elementCount(), rebuilt._poly.elementCount())
            for k in range(finalized._poly.elementCount()):
                e_fin = finalized._poly.elementAt(k)
                e_reb = rebuilt._poly.elementAt(k)
                self.assertEqual(e_fin.type, e_reb.type)
                self.assertAlmostEqual(e_fin.x, e_reb.x, places=4)
                self.assertAlmostEqual(e_fin.y, e_reb.y, places=4)

            # Marca-texto também renderiza incrementalmente sem falhas antes e depois de soltar
            canvas.set_pen(16.0, True)
            canvas.begin_stroke(QPointF(100.0, 260.0), 0.7, timestamp=1.0)
            for i in range(1, 8):
                canvas.extend_stroke(QPointF(100.0 + i * 16.0, 260.0 + 12.0 * math.sin(i)), 0.7, timestamp=1.0 + i * 0.005)
            self.assertFalse(canvas.grab().isNull())
            hl = canvas.end_stroke()
            self.assertIsNotNone(hl)
            self.assertFalse(canvas.grab().isNull())
        finally:
            canvas.close()
            canvas.deleteLater()
            self._app.processEvents()

    def test_pressure_velocity_modulation_and_constant_pressure_fallback(self) -> None:
        # 1. Atenuação por velocidade: lenta = 1.0; rápida afina sutilmente; monoline (sens=0) = 1.0
        self.assertAlmostEqual(velocity_attenuation(50.0, sensitivity=75), 1.0, places=6)
        self.assertLess(velocity_attenuation(1600.0, sensitivity=75), 0.90)
        self.assertGreater(velocity_attenuation(1600.0, sensitivity=75), 0.75)
        self.assertAlmostEqual(velocity_attenuation(2500.0, sensitivity=0), 1.0, places=6)

        # 2. Pressão real combinada com velocidade: traço rápido afina levemente em relação ao lento
        slow_mod = StrokeWidthModulator(sensitivity=80, curva_gamma=0)
        fast_mod = StrokeWidthModulator(sensitivity=80, curva_gamma=0)
        for i in range(25):
            slow_p = slow_mod.update(100.0 + i * 0.8, 100.0, 0.6, timestamp=i * 0.01)   # 80 px/s
            fast_p = fast_mod.update(100.0 + i * 16.0, 100.0, 0.6, timestamp=i * 0.01)  # 1600 px/s
        self.assertTrue(slow_mod.has_real_pressure)
        self.assertTrue(fast_mod.has_real_pressure)
        self.assertLess(fast_p, slow_p)
        self.assertGreater(fast_p, slow_p * 0.72)

        # 3. Fallback suave quando driver no Windows reporta pressão constante 0.0 ou 1.0
        for const_p in (0.0, 1.0):
            slow_fb = StrokeWidthModulator(sensitivity=75, curva_gamma=0)
            fast_fb = StrokeWidthModulator(sensitivity=75, curva_gamma=0)
            for i in range(25):
                p_slow = slow_fb.update(50.0 + i * 0.6, 80.0, const_p, timestamp=i * 0.01)
                p_fast = fast_fb.update(50.0 + i * 18.0, 80.0, const_p, timestamp=i * 0.01)
            self.assertFalse(slow_fb.has_real_pressure)
            self.assertFalse(fast_fb.has_real_pressure)
            # Mesmo com 0.0 constante, o traço não colapsa para fio invisível e afina suavemente na velocidade
            self.assertGreater(p_slow, 0.75)
            self.assertLess(p_fast, p_slow * 0.85)
            self.assertGreater(p_fast, 0.45)

        # 4. Transição suave se o toque inicial vier com 0.0 e o movimento seguinte reportar pressão real
        trans = StrokeWidthModulator(sensitivity=80, curva_gamma=0)
        p0 = trans.update(10.0, 10.0, 0.0, timestamp=0.0)
        p1 = trans.update(14.0, 10.0, 0.5, timestamp=0.005)
        self.assertTrue(trans.has_real_pressure)
        self.assertGreater(p0, 0.5)
        self.assertLess(abs(p1 - p0), 0.35)

        # 5. Monoline e marca-texto mantêm pressão efetiva estritamente 1.0
        mono = StrokeWidthModulator(sensitivity=0, curva_gamma=0)
        hl = StrokeWidthModulator(sensitivity=100, curva_gamma=0, highlighter=True)
        for i in range(10):
            self.assertEqual(mono.update(i * 20.0, 0.0, 0.0, timestamp=i * 0.01), 1.0)
            self.assertEqual(hl.update(i * 20.0, 0.0, 0.2, timestamp=i * 0.01), 1.0)

        # 6. Curva Macia (-50): toques leves (0.01 e 0.05) entregam ~80-90% da espessura
        #    e mantêm piso mínimo mesmo em velocidade alta
        for light_p in (0.01, 0.05):
            soft_slow = StrokeWidthModulator(sensitivity=75, curva_gamma=-50)
            soft_fast = StrokeWidthModulator(sensitivity=100, curva_gamma=-50)
            for i in range(20):
                p_slow = soft_slow.update(10.0 + i * 0.5, 10.0, light_p, timestamp=i * 0.01)
                p_fast = soft_fast.update(10.0 + i * 22.0, 10.0, light_p, timestamp=i * 0.01)
            self.assertTrue(soft_slow.has_real_pressure)
            self.assertTrue(soft_fast.has_real_pressure)
            ratio_slow = segment_width_for_pressure(4.0, p_slow) / 4.0
            ratio_fast = segment_width_for_pressure(4.0, p_fast) / 4.0
            self.assertGreaterEqual(ratio_slow, 0.80)
            self.assertLessEqual(ratio_slow, 0.92)
            self.assertGreaterEqual(ratio_fast, 0.50)

    def test_high_freq_tablet_capture_and_stroke_item_cache_lifecycle(self) -> None:
        canvas = DrawingCanvas(use_opengl=False)
        canvas.resize(800, 600)
        canvas.show()
        canvas.reset_view()
        self._app.processEvents()
        try:
            # 1. Rastreamento de caneta ativo no canvas/viewport e compressão desativada
            self.assertTrue(canvas.testAttribute(Qt.WidgetAttribute.WA_TabletTracking))
            self.assertTrue(canvas.viewport().testAttribute(Qt.WidgetAttribute.WA_TabletTracking))
            self.assertFalse(QCoreApplication.testAttribute(Qt.ApplicationAttribute.AA_CompressTabletEvents))
            self.assertFalse(QCoreApplication.testAttribute(Qt.ApplicationAttribute.AA_CompressHighFrequencyEvents))

            # 2. Durante o desenho ativo o StrokeItem permanece em NoCache; ao finalizar ativa DeviceCoordinateCache
            canvas.begin_stroke(QPointF(100.0, 140.0), 0.5, timestamp=0.0)
            active = canvas._current
            self.assertIsNotNone(active)
            assert active is not None
            self.assertEqual(active.cacheMode(), QGraphicsItem.CacheMode.NoCache)
            for i in range(1, 10):
                canvas.extend_stroke(QPointF(100.0 + i * 16.0, 140.0 + i * 5.0), 0.5 + i * 0.03, timestamp=i * 0.005)
                self.assertEqual(active.cacheMode(), QGraphicsItem.CacheMode.NoCache)

            stroke = canvas.end_stroke()
            self.assertIsNotNone(stroke)
            assert stroke is not None
            item = canvas._items[stroke.id]
            self.assertEqual(item.cacheMode(), QGraphicsItem.CacheMode.DeviceCoordinateCache)

            # 3. Editar cor mantém DeviceCoordinateCache e atualiza a cor renderizada
            canvas.set_strokes_color({stroke.id: "blue"})
            self.assertEqual(item.stroke.color, "blue")
            self.assertEqual(item.cacheMode(), QGraphicsItem.CacheMode.DeviceCoordinateCache)
            self.assertFalse(canvas.grab().isNull())

            # 4. Redimensionar via laço desativa cache durante o arraste interativo e reativa ao concluir
            canvas.select_strokes([stroke.id])
            self.assertIsNotNone(canvas._selection_box)
            assert canvas._selection_box is not None
            br_scene = canvas._selection_box.mapToScene(canvas._selection_box.rect().bottomRight())
            canvas._begin_lasso_drag("br", br_scene)
            self.assertEqual(item.cacheMode(), QGraphicsItem.CacheMode.NoCache)
            canvas._do_lasso_drag(QPointF(br_scene.x() + 45.0, br_scene.y() + 30.0))
            canvas._end_lasso_drag()
            self.assertEqual(item.cacheMode(), QGraphicsItem.CacheMode.DeviceCoordinateCache)

            # 5. Soltar alça sem alterar escala também restaura DeviceCoordinateCache
            br_scene2 = canvas._selection_box.mapToScene(canvas._selection_box.rect().bottomRight())
            canvas._begin_lasso_drag("br", br_scene2)
            self.assertEqual(item.cacheMode(), QGraphicsItem.CacheMode.NoCache)
            canvas._end_lasso_drag()
            self.assertEqual(item.cacheMode(), QGraphicsItem.CacheMode.DeviceCoordinateCache)
        finally:
            canvas.close()
            canvas.deleteLater()
            self._app.processEvents()


class ShapeRecognitionPrecisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    @staticmethod
    def _sample_poly(verts: list[tuple[float, float]], steps_per_edge: int = 16, jitter: float = 0.0) -> list[tuple[float, float, float]]:
        pts: list[tuple[float, float, float]] = []
        n = len(verts)
        for i in range(n):
            a = verts[i]
            b = verts[(i + 1) % n]
            for s in range(steps_per_edge):
                t = s / steps_per_edge
                x = a[0] + t * (b[0] - a[0])
                y = a[1] + t * (b[1] - a[1])
                if jitter > 0.0:
                    x += jitter * math.sin((i * steps_per_edge + s) * 1.7)
                    y += jitter * math.cos((i * steps_per_edge + s) * 1.3)
                pts.append((x, y, 0.8))
        pts.append((verts[0][0], verts[0][1], 0.8))
        return pts

    def test_handdrawn_square_with_rounded_corners_never_snaps_to_circle(self) -> None:
        # Quadrado à mão livre com cantos levemente chanfrados/arredondados e pequeno tremor
        r = 14.0
        x0, y0, x1, y1 = 100.0, 100.0, 240.0, 240.0
        pts = self._sample_poly(
            [
                (x0 + r, y0),
                (x1 - r, y0),
                (x1, y0 + r),
                (x1, y1 - r),
                (x1 - r, y1),
                (x0 + r, y1),
                (x0, y1 - r),
                (x0, y0 + r),
            ],
            steps_per_edge=6,
            jitter=1.4,
        )
        shape = recognize_shape(pts)
        self.assertIsInstance(shape, PolygonShape)
        self.assertEqual(shape.kind, "square")

    def test_polsby_popper_separates_ellipse_from_square(self) -> None:
        sq_pts = [(x, y) for x, y, _ in self._sample_poly([(0, 0), (140, 0), (140, 140), (0, 140)])]
        sq_sampled = _resample_closed(sq_pts, count=64)
        sq_fit = _fit_ellipse(sq_sampled, 1.0)
        assert sq_fit is not None
        sq_circ = _normalized_polsby_popper(sq_sampled, sq_fit[0])
        self.assertLess(sq_circ, ELLIPSE_MIN_CIRCULARITY)

        # Elipse alongada 2.5:1 mantém circularidade normalizada > 0.82
        el_pts = [
            (200.0 + 150.0 * math.cos(2.0 * math.pi * i / 64), 200.0 + 60.0 * math.sin(2.0 * math.pi * i / 64), 0.8)
            for i in range(65)
        ]
        el_shape = recognize_shape(el_pts)
        self.assertIsInstance(el_shape, EllipseShape)
        self.assertEqual(el_shape.kind, "ellipse")

        circ_pts = [
            (200.0 + 80.0 * math.cos(2.0 * math.pi * i / 64), 200.0 + 80.0 * math.sin(2.0 * math.pi * i / 64), 0.8)
            for i in range(65)
        ]
        c_shape = recognize_shape(circ_pts)
        self.assertIsInstance(c_shape, EllipseShape)
        self.assertEqual(c_shape.kind, "circle")

    def test_draw_and_hold_uses_raw_points_under_high_smoothing(self) -> None:
        canvas = DrawingCanvas()
        canvas.set_pen_settings(PenSettings(suavizacao=100, ajuste_formas=True))
        snapped: list[str] = []
        canvas.shapeSnapped.connect(snapped.append)

        sq = self._sample_poly([(120.0, 120.0), (260.0, 120.0), (260.0, 260.0), (120.0, 260.0)], steps_per_edge=18)
        canvas.begin_stroke(QPointF(sq[0][0], sq[0][1]), 0.8, timestamp=0.0)
        for i, (x, y, p) in enumerate(sq[1:], start=1):
            canvas.extend_stroke(QPointF(x, y), p, timestamp=i * 0.01)

        # Dispara Draw-and-Hold com estabilização em 100%: raw_points preservam cantos de 90°
        canvas._on_hold_timeout()
        self.assertEqual(snapped, ["square"])
        canvas.end_stroke()
        canvas.close()
        canvas.deleteLater()


if __name__ == "__main__":
    unittest.main()
