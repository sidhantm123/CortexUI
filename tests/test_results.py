"""Results files: saved detection viewed without the recording, and reopened with it."""
import os
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])

from tests import remove_dir  # noqa: E402

from blackrock_io.blackrock_reader import NEO_AVAILABLE  # noqa: E402
from core.app_state import AppState  # noqa: E402
from core.results import (RESULTS_SUFFIX, is_results_only, load_results, read_meta,  # noqa: E402
                          results_up_to_date, save_results)
from dsp.blanking import basic_result  # noqa: E402
from models.analog import AnalogAssignment, StimEvent  # noqa: E402
from models.filter_config import FilterConfig, FilterType  # noqa: E402
from models.spikes import SpikeResult  # noqa: E402
from tests.test_blackrock import write_nsx_23  # noqa: E402


def set_up(folder):
    write_nsx_23(os.path.join(folder, "rec.ns5"), [(0, np.zeros((300000, 4), np.int16))],
                 labels=["elec1", "elec2", "elec3", "ainp1"])  # 10 s
    state = AppState()
    state.load_block(folder)
    st = state.stream_states["ns5"]
    st.filters = [FilterConfig(FilterType.BANDPASS, cutoff_low=250.0, cutoff_high=5000.0)]
    st.trial_pre_s, st.trial_bin_ms = 0.25, 20.0
    state.set_assignment("ns5", 3, AnalogAssignment("ns5", 3, "ICMS"))
    state.events = [StimEvent("ICMS", i + 1, 2.0 + 3 * i, 2.5 + 3 * i, "ns5", 3, "ainp1") for i in range(3)]
    state.blanking_results["ICMS"] = basic_result("ICMS", "ns5", state.events, [0, 1, 2],
                                                  state.get_blanking_settings("ICMS"))
    state.spike_results["ns5"] = SpikeResult(
        "ns5", 30000.0, [0, 1, 2], {0: np.array([2.1, 5.1, 5.2, 8.3]), 1: np.array([2.9]), 2: np.zeros(0)},
        {0: 1e-5, 1: 2e-5, 2: float("nan")}, 4.75, "negative", 2.0, (0.0, 10.0), "BP", 10.0,
    )
    return state


@unittest.skipUnless(NEO_AVAILABLE, "neo not installed")
class TestResultsFiles(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.rec = os.path.join(self.tmp, "rec")
        os.mkdir(self.rec)
        self.state = set_up(self.rec)
        self.path = os.path.join(self.tmp, "rec" + RESULTS_SUFFIX)
        save_results(self.path, self.state, "ns5", outputs={"ICMS": ["raster", "psth"]})

    def tearDown(self):
        remove_dir(self.tmp)

    def test_round_trip_without_the_recording(self):
        viewed = AppState()
        meta = load_results(self.path, viewed)
        self.assertTrue(is_results_only(viewed))
        with self.assertRaises(ValueError):
            viewed.reader.get_stream_data("ns5", [0], 0.0, 1.0)  # no samples
        res = viewed.spike_results["ns5"]
        for c, t in self.state.spike_results["ns5"].times.items():
            np.testing.assert_allclose(res.times[c], t)
        self.assertTrue(np.isnan(res.sigma[2]))
        self.assertEqual([(e.number, e.onset) for e in viewed.events], [(e.number, e.onset) for e in self.state.events])
        np.testing.assert_allclose(viewed.blanking_results["ICMS"].end_s, self.state.blanking_results["ICMS"].end_s)
        st = viewed.stream_states["ns5"]
        self.assertEqual((st.trial_pre_s, st.trial_bin_ms), (0.25, 20.0))
        self.assertEqual(st.ordered_neural_channels(), [0, 1, 2])
        self.assertEqual(meta["outputs"], {"ICMS": ["raster", "psth"]})
        self.assertEqual(meta["pipeline"]["modalities"][0]["analog_channel"], "ainp1")

    def test_not_a_results_file(self):
        np.savez(os.path.join(self.tmp, "x.npz"), meta=np.array('{"format": "other"}'))
        with self.assertRaises(ValueError):
            read_meta(os.path.join(self.tmp, "x.npz"))
        before = self.state.block
        with self.assertRaises(Exception):
            load_results(os.path.join(self.tmp, "x.npz"), self.state)
        self.assertIs(self.state.block, before)  # a bad file changes nothing

    def test_up_to_date_needs_the_same_files_and_pipeline(self):
        pipeline = read_meta(self.path)["pipeline"]
        self.assertTrue(results_up_to_date(self.path, self.state.block, pipeline))
        self.assertFalse(results_up_to_date(self.path, self.state.block, dict(pipeline, stream="ns2")))
        os.utime(os.path.join(self.rec, "rec.ns5"), (1, 1))  # the recording changed
        self.assertFalse(results_up_to_date(self.path, self.state.block, pipeline))
        self.assertFalse(results_up_to_date(os.path.join(self.tmp, "missing" + RESULTS_SUFFIX), self.state.block, pipeline))

    def test_window_views_results_then_loads_the_recording(self):
        from unittest import mock
        from PySide6.QtCore import QSettings
        import ui.main_window as mw
        ini = os.path.join(self.tmp, "settings.ini")
        with mock.patch.object(mw, "QSettings", lambda *a: QSettings(ini, QSettings.Format.IniFormat)):
            window = mw.MainWindow()
        self.addCleanup(window.close)
        window.open_path(self.path)
        self.assertTrue(is_results_only(window._app_state))
        self.assertEqual(window._plot_tabs.currentIndex(), window._trials_tab_index)
        self.assertIsNotNone(window._trials_plot.drawn())
        self.assertFalse(window._plot_tabs.isTabEnabled(window._spectrum_tab_index))
        disabled = [window._control_tabs.tabText(i) for i in range(window._control_tabs.count())
                    if not window._control_tabs.isTabEnabled(i)]
        self.assertEqual(disabled, ["Blanking", "Filters", "Spike Detection", "Analysis"])

        window._on_open_results_recording()
        self.assertFalse(is_results_only(window._app_state))
        self.assertEqual(window._app_state.spike_results["ns5"].total(), 5)  # kept with the recording
        self.assertEqual(len(window._app_state.events), 3)
        self.assertEqual(window._app_state.stream_states["ns5"].filters[0].filter_type, FilterType.BANDPASS)
        self.assertTrue(window._plot_tabs.isTabEnabled(window._spectrum_tab_index))


if __name__ == "__main__":
    unittest.main()
