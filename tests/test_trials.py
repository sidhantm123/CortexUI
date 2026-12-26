"""Trials tab: spikes aligned to event onsets, the PSTH, and the tab in the window."""
import os
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])

from dsp.trials import align, bin_edges, psth, relative_spans  # noqa: E402


class TestTrialMath(unittest.TestCase):

    def test_align(self):
        trials = align(np.array([0.9, 1.05, 1.5, 2.1, 5.0]), [1.0, 2.0], pre=0.2, post=0.6)
        np.testing.assert_allclose(trials[0], [-0.1, 0.05, 0.5])
        np.testing.assert_allclose(trials[1], [0.1])

    def test_bins_cover_the_window(self):
        edges = bin_edges(0.5, 2.0, 0.05)
        self.assertEqual(len(edges), 51)
        self.assertAlmostEqual(edges[0], -0.5)
        self.assertAlmostEqual(edges[-1], 2.0)
        self.assertAlmostEqual(bin_edges(0.5, 1.0, 0.4)[-1], 1.1)  # 4 bins of 0.4 s: the last reaches past post

    def test_psth_is_spikes_per_second_per_trial(self):
        edges = bin_edges(0.0, 0.3, 0.1)
        trials = [np.array([0.01, 0.02, 0.15]), np.array([0.05])]
        np.testing.assert_allclose(psth(trials, edges), [3 / 0.2, 1 / 0.2, 0.0])

    def test_blanked_time_is_left_out_not_counted_as_silence(self):
        edges = bin_edges(0.0, 0.3, 0.1)
        trials = [np.array([0.15]), np.array([0.05, 0.15])]
        blanked = [[(0.0, 0.1)], []]  # trial 1 was blanked for the first bin
        rate = psth(trials, edges, blanked)
        self.assertAlmostEqual(rate[0], 1 / 0.1)  # only trial 2's time counts
        self.assertAlmostEqual(rate[1], 2 / 0.2)
        both = psth(trials, edges, [[(0.0, 0.1)], [(0.0, 0.1)]])
        self.assertTrue(np.isnan(both[0]))

    def test_relative_spans_are_clipped_to_the_window(self):
        spans = relative_spans([(0.9, 1.2), (3.0, 4.0)], [1.0, 3.5], pre=0.5, post=1.0)
        self.assertEqual(spans[0], [(-0.09999999999999998, 0.19999999999999996)])
        np.testing.assert_allclose(spans[1][0], (-0.5, 0.5))


class TestTrialsInWindow(unittest.TestCase):
    """The tab draws the selected electrode's trials and follows electrode and settings changes."""

    def test_tab_follows_electrode_and_settings(self):
        from unittest import mock
        from PySide6.QtCore import QSettings
        import ui.main_window as mw
        from models.analog import StimEvent
        from models.spikes import SpikeResult
        from tests import remove_dir
        from tests.test_blackrock import write_nsx_23

        tmp = tempfile.mkdtemp()
        self.addCleanup(remove_dir, tmp)
        write_nsx_23(os.path.join(tmp, "rec.ns5"), [(0, np.zeros((300000, 3), np.int16))])  # 10 s
        ini = os.path.join(tmp, "settings.ini")
        with mock.patch.object(mw, "QSettings", lambda *a: QSettings(ini, QSettings.Format.IniFormat)):
            window = mw.MainWindow()
        self.addCleanup(window.close)
        window._load_block(tmp, ask=False)
        state = window._app_state
        state.events = [StimEvent("ICMS", i + 1, 2.0 + 3 * i, 2.5 + 3 * i, "ns5", 2, "elec3") for i in range(3)]
        state.spike_results["ns5"] = SpikeResult(
            "ns5", 30000.0, [0, 1], {0: np.array([2.1, 5.1, 5.2, 8.3]), 1: np.array([2.9])},
            {0: 1e-5, 1: 1e-5}, 4.75, "negative", 2.0, (0.0, 10.0), duration=10.0,
        )
        window._update_spike_view()
        tabs, trials = window._plot_tabs, window._trials_plot
        self.assertTrue(tabs.isTabEnabled(window._trials_tab_index))
        tabs.setCurrentIndex(window._trials_tab_index)
        edges, rates = trials.drawn()
        self.assertIn("ICMS · 3 trials", trials._title.text())
        self.assertEqual(len(edges), len(bin_edges(0.5, 2.0, 0.05)))
        self.assertAlmostEqual(np.nansum(rates) * 0.05 * 3, 4)  # all 4 spikes fall in a window
        self.assertEqual(trials._title.text(), "Elec 1 · ICMS · 3 trials")

        window._app_state.get_current_state().selected_channel = 1
        window._on_channel_changed(1)
        self.assertIn("· ICMS ·", trials._title.text())
        _, rates = trials.drawn()
        self.assertAlmostEqual(np.nansum(rates) * 0.05 * 3, 1)

        trials._pre_spin.setValue(0.0)
        trials._post_spin.setValue(0.5)  # the one spike at +0.9 s leaves the window
        self.assertEqual(window._app_state.get_current_state().trial_post_s, 0.5)
        _, rates = trials.drawn()
        self.assertEqual(np.nansum(rates), 0)


if __name__ == "__main__":
    unittest.main()
