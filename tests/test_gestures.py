"""Mouse / trackpad gestures on the time plots (offscreen Qt)."""
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QNativeGestureEvent, QPointingDevice, QWheelEvent
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])

from ui.plot_widget import TimeSeriesPlot  # noqa: E402  (needs the QApplication)


class TestTimePlotGestures(unittest.TestCase):

    def setUp(self):
        self.plot = TimeSeriesPlot()
        self.plot.resize(900, 500)
        self.plot.set_empty(False)
        self.plot.show()
        t = np.arange(300000) / 30000.0
        self.plot.set_data(np.zeros((1, t.size)), t, [0])
        self.plot.set_view_range(2.0, 4.0)
        app.processEvents()
        self.vb = self.plot.plot_item().getViewBox()
        self.view = self.plot._graphics_widget.viewport()
        self.hits = []
        self.vb.sigMaxSpanHit.connect(lambda: self.hits.append(1))

    def tearDown(self):
        self.plot.close()

    def _x(self):
        return self.vb.viewRange()[0]

    def _wheel(self, pixel, angle, modifiers=Qt.KeyboardModifier.NoModifier):
        c = QPointF(self.view.rect().center())
        ev = QWheelEvent(c, QPointF(self.view.mapToGlobal(c.toPoint())), QPoint(*pixel), QPoint(*angle),
                         Qt.MouseButton.NoButton, modifiers, Qt.ScrollPhase.ScrollUpdate, False)
        QApplication.sendEvent(self.view, ev)
        app.processEvents()

    def _pinch(self, value):
        c = QPointF(self.view.rect().center())
        ev = QNativeGestureEvent(Qt.NativeGestureType.ZoomNativeGesture, QPointingDevice.primaryPointingDevice(),
                                 2, c, c, QPointF(self.view.mapToGlobal(c.toPoint())), value, QPointF(), 0)
        QApplication.sendEvent(self.view, ev)
        app.processEvents()

    def test_horizontal_swipe_pans_without_zooming(self):
        x0, x1 = self._x()
        for _ in range(5):
            self._wheel((-20, 0), (-60, 0))  # trackpad: fingers move left
        y0, y1 = self._x()
        self.assertAlmostEqual(y1 - y0, x1 - x0, places=9)
        self.assertGreater(y0, x0)  # content moved left: later times come into view

    def test_vertical_swipe_and_wheel_zoom(self):
        span = np.diff(self._x())[0]
        self._wheel((0, -10), (0, -30))  # trackpad swipe down
        self.assertGreater(np.diff(self._x())[0], span)
        span = np.diff(self._x())[0]
        self._wheel((0, 0), (0, 120))  # mouse wheel notch up
        self.assertLess(np.diff(self._x())[0], span)

    def test_zoom_out_stops_at_the_cap_for_every_input(self):
        self.vb.set_max_span(5.0)
        for _ in range(20):
            self._wheel((0, 0), (0, -120))
        self.assertAlmostEqual(np.diff(self._x())[0], 5.0, places=6)
        self.assertTrue(self.hits)
        self.plot.set_view_range(2.0, 4.0)
        app.processEvents()
        for _ in range(60):
            self._wheel((0, -10), (0, -30))
        self.assertAlmostEqual(np.diff(self._x())[0], 5.0, places=6)
        self.plot.set_view_range(2.0, 4.0)
        app.processEvents()
        for _ in range(40):
            self._pinch(-0.1)
        self.assertAlmostEqual(np.diff(self._x())[0], 5.0, places=6)

    def test_pinch_zooms_in(self):
        span = np.diff(self._x())[0]
        for _ in range(5):
            self._pinch(0.1)
        self.assertLess(np.diff(self._x())[0], span)

    def test_command_scroll_zooms_amplitude_only(self):
        x = list(self._x())
        y = list(self.vb.viewRange()[1])
        self._wheel((0, 0), (0, 120), Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(list(self._x()), x)
        self.assertNotEqual(list(self.vb.viewRange()[1]), y)


class TestThresholdInView(unittest.TestCase):
    """The y auto-fit keeps the spike threshold lines in view, also when no sample reaches them."""

    def test_auto_fit_includes_the_lines(self):
        plot = TimeSeriesPlot()
        plot.resize(900, 500)
        plot.set_empty(False)
        plot.show()
        t = np.arange(3000) / 30000.0
        plot.set_data(np.sin(2 * np.pi * 50 * t)[None, :] * 20e-6, t, [0])  # ±20 µV
        plot.set_view_range(0.0, 0.1)
        vb = plot.plot_item().getViewBox()
        app.processEvents()
        self.assertLess(vb.viewRange()[1][0], -19e-6)
        plot.set_threshold_lines([-45e-6])
        app.processEvents()
        lo, hi = vb.viewRange()[1]
        self.assertLess(lo, -45e-6)
        self.assertLess(hi, 25e-6)  # the top still fits the data
        plot.set_threshold_lines([])
        app.processEvents()
        self.assertGreater(vb.viewRange()[1][0], -25e-6)  # hidden: back to the data alone
        plot.close()


class TestRangeMenuUnits(unittest.TestCase):
    """The right-click y range uses the axis' units (µV, mV), not the data's volts."""

    def test_time_series_menu_in_microvolts(self):
        from ui.plot_widget import ScaledViewBoxMenu
        plot = TimeSeriesPlot()
        vb = plot.plot_item().getViewBox()
        self.assertIsInstance(vb.menu, ScaledViewBoxMenu)
        vb.setYRange(-120e-6, 80e-6, padding=0)
        vb.menu.updateState()
        y = vb.menu.ctrl[1]
        self.assertEqual((y.minText.text(), y.maxText.text()), ("-120", "80"))
        self.assertTrue(any(a.text() == "Y axis (µV)" for a in vb.menu.actions()))
        y.minText.setText("-50")
        y.maxText.setText("not a number")  # keeps the current maximum
        vb.menu.yRangeTextChanged()
        lo, hi = vb.viewRange()[1]
        self.assertAlmostEqual(lo, -50e-6)
        self.assertAlmostEqual(hi, 80e-6)
        x = vb.menu.ctrl[0]  # time stays in seconds
        vb.setXRange(2.0, 4.0, padding=0)
        vb.menu.updateState()
        self.assertEqual(x.minText.text(), "2")
        plot.close()

    def test_analog_menu_in_millivolts(self):
        from ui.analog_plot import AnalogPlot
        plot = AnalogPlot()
        vb = plot._plot.getViewBox()
        vb.setYRange(-0.002, 0.005, padding=0)
        vb.menu.updateState()
        self.assertEqual((vb.menu.ctrl[1].minText.text(), vb.menu.ctrl[1].maxText.text()), ("-2", "5"))
        plot.close()


if __name__ == "__main__":
    unittest.main()
