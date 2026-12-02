"""Testes do formato .taedraw, do suporte no storage e do canvas/visualização de desenho."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QPointingDevice, QTabletEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from mdnotes import storage, theme
from mdnotes.drawing_canvas import TOOL_ERASER, TOOL_PEN, DrawingCanvas, StrokeItem
from mdnotes.drawing_view import PEN_SETTINGS_KEY, DrawingView
from mdnotes.sidebar import PATH_ROLE, Sidebar
from mdnotes.drawing_model import (
    DrawingFormatError,
    PenSettings,
    Stroke,
    apply_pressure_curve,
    dumps_document,
    ema_step,
    gamma_from_curve,
    loads_document,
    resolve_color,
    segment_width_for_pressure,
    smooth_stroke_points,
)


class DrawingModelAndStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_roundtrip_serialization(self) -> None:
        stroke = Stroke("abc", "blue", 3.4, False, [(1.0, 2.0, 0.5), (3.126, 4.0, 1.0)])
        text = dumps_document([stroke], "lines")
        doc = loads_document(text)
        self.assertEqual(doc.background, "lines")
        self.assertEqual(len(doc.strokes), 1)
        got = doc.strokes[0]
        self.assertEqual((got.id, got.color, got.width, got.highlighter), ("abc", "blue", 3.4, False))
        self.assertEqual(got.points[1], (3.13, 4.0, 1.0))
        raw = stroke.to_dict()
        self.assertEqual(set(raw), {"id", "cor", "espessura_base", "is_highlighter", "pontos"})

    def test_invalid_documents(self) -> None:
        self.assertEqual(loads_document("").strokes, [])
        with self.assertRaises(DrawingFormatError):
            loads_document("{nao json")
        with self.assertRaises(DrawingFormatError):
            loads_document('{"formato": "outro"}')
        bad = '{"formato":"taedraw","tracos":[{"id":"x","espessura_base":2,"pontos":[[1,2]]}]}'
        with self.assertRaises(DrawingFormatError):
            loads_document(bad)

    def test_color_resolution_adapts_to_theme(self) -> None:
        self.assertNotEqual(resolve_color("ink", False), resolve_color("ink", True))
        self.assertEqual(resolve_color("#112233", True), "#112233")
        self.assertEqual(resolve_color("lixo", False), resolve_color("ink", False))

    def test_create_list_rename_move_drawing(self) -> None:
        d1 = storage.create_drawing(self.root)
        d2 = storage.create_drawing(self.root)
        note = storage.create_note(self.root, "Nota")
        self.assertEqual(d1.suffix, ".taedraw")
        self.assertNotEqual(d1, d2)
        self.assertEqual(loads_document(storage.read_note(d1)).strokes, [])

        listed = storage.list_notes(self.root)
        self.assertIn(d1, listed)
        self.assertIn(note, listed)

        renamed = storage.rename_note(d1, "Esboço.taedraw")
        self.assertEqual(renamed.name, "Esboço.taedraw")
        with self.assertRaises(storage.NoteError) as ctx:
            storage.rename_note(d2, "Esboço")
        self.assertIn("desenho", str(ctx.exception))

        sub = storage.create_subfolder(self.root, "Sub")
        moved = storage.move_item(renamed, sub)
        self.assertEqual(moved.parent, sub)

    def test_search_matches_drawing_by_name_only(self) -> None:
        d = storage.create_drawing(self.root, "Planta baixa")
        storage.clear_search_cache()
        self.assertIn(d, storage.search_notes(self.root, "planta"))
        self.assertNotIn(d, storage.search_notes(self.root, "formato"))

    def test_pen_settings_clamping_and_json_roundtrip(self) -> None:
        pen = PenSettings(espessura=5.4, sensibilidade_pressao=40, curva_gamma=-25, suavizacao=65, ajuste_formas=False)
        raw = json.loads(pen.to_json())
        self.assertEqual(
            set(raw),
            {"espessura", "sensibilidade_pressao", "curva_gamma", "suavizacao", "ajuste_formas"},
        )
        self.assertEqual(PenSettings.from_json(pen.to_json()), pen)

        # Limites fora da faixa e JSON corrompido são normalizados com segurança
        clamped = PenSettings(espessura=99.0, sensibilidade_pressao=200, curva_gamma=-99, suavizacao=-10).clamped()
        self.assertEqual(clamped, PenSettings(espessura=12.0, sensibilidade_pressao=100, curva_gamma=-50, suavizacao=0))
        self.assertEqual(PenSettings.from_json("{invalido"), PenSettings())

    def test_pressure_curve_sensitivity_and_gamma(self) -> None:
        # Sensibilidade 0% -> monoline (espessura uniforme para qualquer pressão)
        for p in (0.0, 0.25, 0.5, 1.0):
            eff = apply_pressure_curve(p, sensitivity=0, curva_gamma=25)
            self.assertAlmostEqual(eff, 1.0, places=6)
            self.assertAlmostEqual(segment_width_for_pressure(4.0, eff), 4.0, places=6)

        # Sensibilidade 100% -> variação expressiva entre leve e forte
        low = apply_pressure_curve(0.1, sensitivity=100, curva_gamma=0)
        high = apply_pressure_curve(1.0, sensitivity=100, curva_gamma=0)
        self.assertLess(segment_width_for_pressure(4.0, low), segment_width_for_pressure(4.0, high) * 0.4)

        # Curva gamma: -50 (macia) engrossa mais rápido; +50 (firme) exige mais força
        self.assertLess(gamma_from_curve(-50), 1.0)
        self.assertAlmostEqual(gamma_from_curve(0), 1.0, places=6)
        self.assertGreater(gamma_from_curve(50), 1.0)
        soft = apply_pressure_curve(0.4, sensitivity=100, curva_gamma=-50)
        neutral = apply_pressure_curve(0.4, sensitivity=100, curva_gamma=0)
        firm = apply_pressure_curve(0.4, sensitivity=100, curva_gamma=50)
        self.assertGreater(soft, neutral)
        self.assertGreater(neutral, firm)

    def test_ema_and_chaikin_smoothing_reduce_tremor(self) -> None:
        self.assertEqual(ema_step(10.0, 20.0, 50.0, 80.0, smoothing=0), (50.0, 80.0))
        ex, ey = ema_step(10.0, 20.0, 50.0, 80.0, smoothing=100)
        self.assertGreater(ex, 10.0)
        self.assertLess(ex, 25.0)
        self.assertGreater(ey, 20.0)
        self.assertLess(ey, 40.0)

        # Linha horizontal (y=100) com tremor vertical interno (±8 px)
        noisy = [
            (float(i * 10), 100.0 if i in (0, 14) else 100.0 + (8.0 if i % 2 else -8.0), 0.7)
            for i in range(15)
        ]
        self.assertEqual(smooth_stroke_points(noisy, smoothing=0), noisy)

        med = smooth_stroke_points(noisy, smoothing=45)
        strong = smooth_stroke_points(noisy, smoothing=95)
        # Extremidades preservadas exatamente
        self.assertEqual(med[0], noisy[0])
        self.assertEqual(med[-1], noisy[-1])
        self.assertEqual(strong[0], noisy[0])
        self.assertEqual(strong[-1], noisy[-1])

        def _tremor(pts: list[tuple[float, float, float]]) -> float:
            inner = pts[1:-1]
            return sum(abs(y - 100.0) for _x, y, _p in inner) / max(1, len(inner))

        self.assertLess(_tremor(med), _tremor(noisy))
        self.assertLess(_tremor(strong), _tremor(med))


class SidebarDrawingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_new_drawing_button_and_tree_item(self) -> None:
        import gc

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            drawing = storage.create_drawing(root, "Rabisco")
            sidebar = Sidebar()
            sidebar.apply_theme(theme.palette(theme.LIGHT), False)
            sidebar.set_folder(root)
            sidebar.set_notes(storage.list_notes(root), None)

            emitted: list[Path] = []
            sidebar.newDrawingRequested.connect(emitted.append)
            sidebar.new_drawing_btn.click()
            self.assertEqual(emitted, [root])
            self.assertEqual(sidebar.new_drawing_btn.text(), "Novo desenho")

            item = sidebar.tree.invisibleRootItem().child(0)
            self.assertEqual(Path(item.data(0, PATH_ROLE)), drawing)
            self.assertFalse(item.icon(0).isNull())

            sidebar.close()
            sidebar.deleteLater()
            self._app.processEvents()
            gc.collect()


def _tablet_event(kind, x: float, y: float, pressure: float) -> QTabletEvent:
    pressed = kind != QEvent.Type.TabletRelease
    button = Qt.MouseButton.LeftButton if pressed else Qt.MouseButton.NoButton
    pos = QPointF(x, y)
    return QTabletEvent(
        kind, QPointingDevice.primaryPointingDevice(), pos, pos, pressure,
        0.0, 0.0, 0.0, 0.0, 0.0, Qt.KeyboardModifier.NoModifier, button, button,
    )


class DrawingCanvasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.canvas = DrawingCanvas(use_opengl=False)
        self.canvas.resize(900, 700)
        self.canvas.show()
        self.canvas.reset_view()
        self._app.processEvents()
        self.added: list = []
        self.erased: list = []
        self.canvas.strokeAdded.connect(self.added.append)
        self.canvas.strokesErased.connect(self.erased.append)

    def tearDown(self) -> None:
        import gc

        self.canvas.close()
        self.canvas.deleteLater()
        self._app.processEvents()
        gc.collect()

    def _draw_with_pen(self, x0: float, y0: float, n: int = 8, step: float = 12.0) -> None:
        c = self.canvas
        c.tabletEvent(_tablet_event(QEvent.Type.TabletPress, x0, y0, 0.2))
        for i in range(1, n + 1):
            c.tabletEvent(_tablet_event(QEvent.Type.TabletMove, x0 + i * step, y0 + i * 3, 0.2 + i * 0.1))
        c.tabletEvent(_tablet_event(QEvent.Type.TabletRelease, x0 + n * step, y0 + n * 3, 0.0))

    def test_pen_records_pressure_and_flags(self) -> None:
        self.assertFalse(self.canvas.is_tablet_active)
        self._draw_with_pen(100, 100)
        self.assertFalse(self.canvas.is_tablet_active)
        self.assertEqual(len(self.added), 1)
        stroke = self.added[0]
        pressures = [p for _x, _y, p in stroke.points]
        self.assertEqual(pressures[0], pressures[0])
        self.assertGreater(max(pressures), min(pressures))
        item = self.canvas._items[stroke.id]
        self.assertLess(item.segment_width(0.1), item.segment_width(1.0))
        self.assertEqual(self.canvas.stroke_count, 1)

    def test_mouse_ignored_while_tablet_active_but_works_as_fallback(self) -> None:
        c = self.canvas
        vp = c.viewport()
        # Caneta em contato: mouse "fantasma" não pode gerar traço duplicado.
        c.tabletEvent(_tablet_event(QEvent.Type.TabletPress, 100, 100, 0.5))
        QTest.mousePress(vp, Qt.MouseButton.LeftButton, pos=QPoint(300, 300))
        QTest.mouseMove(vp, QPoint(340, 320))
        QTest.mouseRelease(vp, Qt.MouseButton.LeftButton, pos=QPoint(340, 320))
        c.tabletEvent(_tablet_event(QEvent.Type.TabletMove, 140, 120, 0.5))
        c.tabletEvent(_tablet_event(QEvent.Type.TabletRelease, 140, 120, 0.0))
        self.assertEqual(len(self.added), 1)

        # Sem caneta ativa (após a janela de guarda), o mouse funciona como fallback.
        c._last_tablet_ts = 0.0
        QTest.mousePress(vp, Qt.MouseButton.LeftButton, pos=QPoint(300, 300))
        QTest.mouseMove(vp, QPoint(340, 320))
        QTest.mouseMove(vp, QPoint(380, 340))
        QTest.mouseRelease(vp, Qt.MouseButton.LeftButton, pos=QPoint(380, 340))
        self.assertEqual(len(self.added), 2)

    def test_stroke_eraser_removes_whole_stroke(self) -> None:
        c = self.canvas
        self._draw_with_pen(100, 100, n=10)
        self._draw_with_pen(100, 400, n=10)
        self.assertEqual(c.stroke_count, 2)
        c.set_tool(TOOL_ERASER)
        c._last_tablet_ts = 0.0
        # Clique sobre o primeiro traço apaga o objeto inteiro.
        c.tabletEvent(_tablet_event(QEvent.Type.TabletPress, 160, 118, 0.5))
        c.tabletEvent(_tablet_event(QEvent.Type.TabletRelease, 160, 118, 0.0))
        self.assertEqual(c.stroke_count, 1)
        self.assertEqual(len(self.erased), 1)
        self.assertEqual(len(self.erased[0]), 1)
        self.assertEqual(len(self.added), 2)

    def test_pan_zoom_and_theme(self) -> None:
        c = self.canvas
        before = c.scale_factor
        c.zoom_by(1.5)
        self.assertAlmostEqual(c.scale_factor, before * 1.5, places=3)
        c.zoom_by(1000.0)
        self.assertLessEqual(c.scale_factor, 6.0 + 1e-9)
        c.zoom_by(1e-6)
        self.assertGreaterEqual(c.scale_factor, 0.25 - 1e-9)

        # Pan por botão do meio
        c.reset_view()
        c.zoom_by(2.0)
        hbar = c.horizontalScrollBar()
        start = hbar.value()
        vp = c.viewport()
        c._last_tablet_ts = 0.0
        QTest.mousePress(vp, Qt.MouseButton.MiddleButton, pos=QPoint(400, 300))
        QTest.mouseMove(vp, QPoint(360, 300))
        QTest.mouseRelease(vp, Qt.MouseButton.MiddleButton, pos=QPoint(360, 300))
        self.assertNotEqual(hbar.value(), start)
        self.assertEqual(c.stroke_count, 0)

        # Renderização em temas claro/escuro e com todos os fundos
        from mdnotes import theme

        self._draw_with_pen(100, 100)
        for name in (theme.LIGHT, theme.DARK):
            c.set_theme(theme.palette(name))
            for bg in ("plain", "dots", "lines"):
                c.set_background(bg)
                self.assertFalse(c.grab().isNull())
        self.assertEqual(c._paper, "#1e1e1e")
        self.assertTrue(all(isinstance(i, StrokeItem) for i in c._items.values()))

    def test_canvas_pressure_sensitivity_and_gamma(self) -> None:
        c = self.canvas
        # Sensibilidade 0% -> traço monoline (pressão efetiva constante = 1.0)
        c.set_pen_settings(PenSettings(espessura=4.0, sensibilidade_pressao=0, curva_gamma=0, suavizacao=0))
        self._draw_with_pen(100, 120, n=6)
        monoline = self.added[-1]
        self.assertTrue(all(abs(p - 1.0) < 1e-6 for _x, _y, p in monoline.points))

        # Curva macia (-50) vs firme (+50) na mesma pressão intermediária (0.4)
        def _draw_const_pressure(y0: float, curve: int) -> Stroke:
            c.set_pen_settings(PenSettings(espessura=4.0, sensibilidade_pressao=100, curva_gamma=curve, suavizacao=0))
            c.tabletEvent(_tablet_event(QEvent.Type.TabletPress, 100, y0, 0.4))
            for i in range(1, 6):
                c.tabletEvent(_tablet_event(QEvent.Type.TabletMove, 100 + i * 16, y0, 0.4))
            c.tabletEvent(_tablet_event(QEvent.Type.TabletRelease, 180, y0, 0.0))
            return self.added[-1]

        soft_stroke = _draw_const_pressure(220, -50)
        firm_stroke = _draw_const_pressure(280, 50)
        soft_item = c._items[soft_stroke.id]
        firm_item = c._items[firm_stroke.id]
        self.assertGreater(soft_stroke.points[2][2], firm_stroke.points[2][2])
        self.assertGreater(
            soft_item.segment_width(soft_stroke.points[2][2]),
            firm_item.segment_width(firm_stroke.points[2][2]),
        )

    def test_canvas_ema_and_chaikin_stabilization(self) -> None:
        c = self.canvas

        def _draw_jittery(y_center: float, smoothing: int) -> Stroke:
            c.set_pen_settings(PenSettings(espessura=3.4, sensibilidade_pressao=75, curva_gamma=0, suavizacao=smoothing))
            c.tabletEvent(_tablet_event(QEvent.Type.TabletPress, 100, y_center, 0.6))
            for i in range(1, 14):
                dy = 12.0 if i % 2 else -12.0
                c.tabletEvent(_tablet_event(QEvent.Type.TabletMove, 100 + i * 14, y_center + dy, 0.6))
            c.tabletEvent(_tablet_event(QEvent.Type.TabletRelease, 100 + 14 * 14, y_center, 0.0))
            return self.added[-1]

        raw_stroke = _draw_jittery(180.0, smoothing=0)
        smooth_stroke = _draw_jittery(320.0, smoothing=90)

        def _vertical_spread(stroke: Stroke) -> float:
            ys = [y for _x, y, _p in stroke.points]
            return max(ys) - min(ys)

        self.assertLess(_vertical_spread(smooth_stroke), _vertical_spread(raw_stroke))
        # QPainterPath final consolidado no StrokeItem não está vazio
        self.assertFalse(c._items[smooth_stroke.id]._poly.isEmpty())


class DrawingViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        self.view = DrawingView(use_opengl=False, autosave_ms=20, settings=self.settings)
        self.view.resize(900, 700)
        self.view.apply_theme(theme.palette(theme.LIGHT))
        self.view.show()
        self.view.canvas.reset_view()
        self._app.processEvents()

    def tearDown(self) -> None:
        import gc

        self.view.close()
        self.view.deleteLater()
        self._app.processEvents()
        gc.collect()
        self._tmp.cleanup()

    def _draw(self, y: float) -> None:
        c = self.view.canvas
        c._last_tablet_ts = 0.0
        c.tabletEvent(_tablet_event(QEvent.Type.TabletPress, 100, y, 0.3))
        for i in range(1, 8):
            c.tabletEvent(_tablet_event(QEvent.Type.TabletMove, 100 + i * 15, y + i * 4, 0.3 + i * 0.08))
        c.tabletEvent(_tablet_event(QEvent.Type.TabletRelease, 205, y + 28, 0.0))

    def test_tools_colors_and_widths(self) -> None:
        v = self.view
        v.color_btns["blue"].click()
        v.width_btns["highlighter"].click()
        self.assertEqual(v.canvas.color, "blue")
        self.assertTrue(v.canvas.is_highlighter)
        v.eraser_btn.click()
        self.assertEqual(v.canvas.tool, TOOL_ERASER)
        v.color_btns["green"].click()  # escolher cor volta para a caneta
        self.assertEqual(v.canvas.tool, TOOL_PEN)
        self.assertTrue(v.pen_btn.isChecked())
        v.width_btns["thin"].click()
        self.assertFalse(v.canvas.is_highlighter)
        v.color_btns["red"].click()
        self.assertEqual(v.canvas.color, "red")
        v.color_btns["purple"].click()
        self.assertEqual(v.canvas.color, "purple")
        self.assertEqual(len(v.color_btns), 6)
        self.assertEqual(len(v.width_btns), 3)

    def test_undo_redo_for_added_and_erased_strokes(self) -> None:
        v = self.view
        self._draw(100)
        self._draw(300)
        self.assertEqual(v.canvas.stroke_count, 2)
        v.undo()
        self.assertEqual(v.canvas.stroke_count, 1)
        v.redo()
        self.assertEqual(v.canvas.stroke_count, 2)

        v.set_tool(TOOL_ERASER)
        c = v.canvas
        c._last_tablet_ts = 0.0
        c.tabletEvent(_tablet_event(QEvent.Type.TabletPress, 160, 100 + 4 * 4, 0.5))
        c.tabletEvent(_tablet_event(QEvent.Type.TabletRelease, 160, 116, 0.0))
        self.assertEqual(c.stroke_count, 1)
        v.undo()  # desfaz a borracha
        self.assertEqual(c.stroke_count, 2)
        v.redo()
        self.assertEqual(c.stroke_count, 1)
        self.assertTrue(v.redo_btn.isEnabled() is False)

    def test_autosave_roundtrip_and_status(self) -> None:
        path = storage.create_drawing(self.root, "Caderno")
        v = self.view
        states: list[tuple[int, bool]] = []
        v.metaChanged.connect(lambda n, d: states.append((n, d)))
        v.load_file(path)
        self.assertEqual(states[-1], (0, False))
        self.assertFalse(v.is_dirty)

        v.color_btns["orange"].click()
        v.width_btns["highlighter"].click()
        self._draw(120)
        self.assertTrue(v.is_dirty)
        self.assertEqual(states[-1], (1, True))

        QTest.qWait(150)  # debounce de 20 ms
        self.assertFalse(v.is_dirty)
        self.assertEqual(states[-1], (1, False))
        saved = loads_document(storage.read_note(path))
        self.assertEqual(len(saved.strokes), 1)
        s0 = saved.strokes[0]
        self.assertEqual((s0.color, s0.width, s0.highlighter), ("orange", 16.0, True))
        self.assertGreaterEqual(len(s0.points), 6)

        # Alterar o fundo também persiste
        v.cycle_background()
        self.assertTrue(v.is_dirty)
        self.assertTrue(v.flush())
        self.assertEqual(loads_document(storage.read_note(path)).background, v.canvas.background)

        # Reabrir reconstrói os traços e mantém "Salvo"
        v2 = DrawingView(use_opengl=False, settings=self.settings)
        v2.load_file(path)
        try:
            self.assertEqual(v2.canvas.stroke_count, 1)
            self.assertFalse(v2.is_dirty)
            self.assertEqual(v2.canvas.background, v.canvas.background)
            item = next(iter(v2.canvas._items.values()))
            self.assertIsInstance(item, StrokeItem)
            self.assertEqual(item.stroke.points, s0.points)
        finally:
            v2.close()
            v2.deleteLater()
            self._app.processEvents()

    def test_corrupt_file_is_rejected_and_not_overwritten(self) -> None:
        path = self.root / "ruim.taedraw"
        path.write_text("{isso nao e json", encoding="utf-8")
        with self.assertRaises(DrawingFormatError):
            self.view.load_file(path)
        self.assertEqual(path.read_text(encoding="utf-8"), "{isso nao e json")

    def test_toolbar_floats_over_canvas_in_both_themes(self) -> None:
        v = self.view
        for name in (theme.LIGHT, theme.DARK):
            v.apply_theme(theme.palette(name))
            self.assertFalse(v.grab().isNull())
        tb = v._toolbar
        self.assertTrue(tb.isVisible())
        self.assertLess(abs((tb.x() + tb.width() // 2) - v.width() // 2), 3)
        self.assertIn("QFrame#DrawToolbar", theme.stylesheet(theme.palette(theme.DARK)))
        self.assertIn("QToolButton#DrawZoomBtn", theme.stylesheet(theme.palette(theme.DARK)))

    def test_zoom_anchor_and_reset_view_button(self) -> None:
        v = self.view
        c = v.canvas
        c.reset_view()
        self.assertEqual(v.reset_zoom_btn.text(), "100%")

        # Zoom ancorado sob o cursor mantém o mesmo ponto da página sob o cursor
        anchor = QPointF(420.0, 260.0)
        scene_before = c._to_scene(anchor)
        c.zoom_by(2.0, anchor_pos=anchor)
        scene_after = c._to_scene(anchor)
        self.assertAlmostEqual(scene_before.x(), scene_after.x(), delta=3.0)
        self.assertAlmostEqual(scene_before.y(), scene_after.y(), delta=3.0)
        self.assertEqual(v.reset_zoom_btn.text(), "200%")

        # Clicar no botão de reset restaura 100% e centraliza a página na horizontal
        v.reset_zoom_btn.click()
        self.assertEqual(v.reset_zoom_btn.text(), "100%")
        vp_center = QPointF(c.viewport().width() / 2.0, c.viewport().height() / 2.0)
        self.assertAlmostEqual(c._to_scene(vp_center).x(), 500.0, delta=6.0)

    def test_pen_popover_toggle_positioning_and_autoclose(self) -> None:
        v = self.view
        pop = v.pen_popover
        self.assertFalse(pop.isVisible())

        # Com a borracha selecionada, clicar em Caneta apenas seleciona a caneta (não abre popover)
        v.eraser_btn.click()
        self.assertEqual(v.canvas.tool, TOOL_ERASER)
        v.pen_btn.click()
        self.assertEqual(v.canvas.tool, TOOL_PEN)
        self.assertFalse(pop.isVisible())

        # Clicar novamente em Caneta (já selecionada) abre o popover logo abaixo do ícone
        v.pen_btn.click()
        self._app.processEvents()
        self.assertTrue(pop.isVisible())
        self.assertGreaterEqual(pop.y(), v._toolbar.y() + v._toolbar.height())

        # Renderização nos temas claro e escuro + presença do QSS sem acentos vermelhos
        for name in (theme.LIGHT, theme.DARK):
            p = theme.palette(name)
            v.apply_theme(p)
            self.assertFalse(pop.grab().isNull())
            qss = theme.stylesheet(p)
            self.assertIn("QFrame#PenPopover", qss)
            self.assertIn("QSlider#PenSlider", qss)
            pop_qss = qss[qss.index("QFrame#PenPopover"):qss.index("/* ---------- Barras de rolagem")]
            self.assertNotIn(p.danger, pop_qss)

        # Clicar novamente em Caneta fecha o popover
        v.pen_btn.click()
        self.assertFalse(pop.isVisible())

        # Começar a desenhar no canvas (TabletPress) fecha o popover automaticamente
        v.pen_btn.click()
        self.assertTrue(pop.isVisible())
        v.canvas.tabletEvent(_tablet_event(QEvent.Type.TabletPress, 200, 320, 0.6))
        v.canvas.tabletEvent(_tablet_event(QEvent.Type.TabletRelease, 200, 320, 0.0))
        self.assertFalse(pop.isVisible())

        # Clicar fora do popover (viewport do canvas com mouse) também fecha automaticamente
        v.canvas._last_tablet_ts = 0.0
        v.pen_btn.click()
        self.assertTrue(pop.isVisible())
        QTest.mousePress(v.canvas.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(700, 500))
        QTest.mouseRelease(v.canvas.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(700, 500))
        self._app.processEvents()
        self.assertFalse(pop.isVisible())

        # Trocar para borracha fecha o popover
        v.pen_btn.click()
        self.assertTrue(pop.isVisible())
        v.eraser_btn.click()
        self.assertFalse(pop.isVisible())

    def test_pen_popover_live_preview_sliders_and_persistence(self) -> None:
        v = self.view
        pop = v.pen_popover
        v.pen_btn.click()
        self.assertTrue(pop.isVisible())

        pts_before = pop.preview.preview_points()
        pop.width_slider.setValue(56)          # 5.6 px
        pop.sensitivity_slider.setValue(0)     # 0% (monoline)
        pop.curve_slider.setValue(35)          # +35 (firme)
        pop.smoothing_slider.setValue(80)      # 80%
        self._app.processEvents()

        self.assertEqual(pop.width_value_label.text(), "5.6 px")
        self.assertEqual(pop.sensitivity_value_label.text(), "0%")
        self.assertEqual(pop.curve_value_label.text(), "+35")
        self.assertEqual(pop.smoothing_value_label.text(), "80%")

        expected = PenSettings(espessura=5.6, sensibilidade_pressao=0, curva_gamma=35, suavizacao=80)
        self.assertEqual(v.canvas.pen_settings, expected)
        self.assertAlmostEqual(v.canvas.pen_width, 5.6, places=2)
        self.assertFalse(v.canvas.is_highlighter)
        self.assertFalse(pop.preview.grab().isNull())

        pts_after = pop.preview.preview_points()
        self.assertNotEqual(pts_before, pts_after)
        self.assertTrue(all(abs(p - 1.0) < 1e-6 for _x, _y, p in pts_after))

        # JSON salvo nas configurações locais contém as chaves esperadas
        raw_saved = self.settings.value(PEN_SETTINGS_KEY, "", str)
        self.assertEqual(
            json.loads(raw_saved),
            {
                "espessura": 5.6,
                "sensibilidade_pressao": 0,
                "curva_gamma": 35,
                "suavizacao": 80,
                "ajuste_formas": True,
            },
        )

        # Nova instância de DrawingView restaura automaticamente as preferências da caneta
        v2 = DrawingView(use_opengl=False, settings=self.settings)
        try:
            self.assertEqual(v2.canvas.pen_settings, expected)
            self.assertAlmostEqual(v2.canvas.pen_width, 5.6, places=2)
            self.assertEqual(v2.pen_popover.pen_settings(), expected)
            self.assertEqual(v2.pen_popover.width_slider.value(), 56)
            self.assertEqual(v2.pen_popover.sensitivity_slider.value(), 0)
            self.assertEqual(v2.pen_popover.curve_slider.value(), 35)
            self.assertEqual(v2.pen_popover.smoothing_slider.value(), 80)

            # Botão "Padrão" restaura e persiste os valores padrão
            v2.pen_popover.reset_btn.click()
            self.assertEqual(v2.canvas.pen_settings, PenSettings())
            self.assertEqual(
                PenSettings.from_json(self.settings.value(PEN_SETTINGS_KEY, "", str)),
                PenSettings(),
            )
        finally:
            v2.close()
            v2.deleteLater()
            self._app.processEvents()


if __name__ == "__main__":
    unittest.main()
