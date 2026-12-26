"""Pipelines: saved from one recording, set up on another by channel label."""
import os
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests import remove_dir  # noqa: E402

from blackrock_io.blackrock_reader import NEO_AVAILABLE
from core.app_state import AppState
from core.pipeline import Pipeline, channel_keys, stream_kind
from models.analog import AnalogAssignment, DetectionSettings
from models.blanking import ADVANCED, CUBIC
from models.filter_config import FilterConfig, FilterType
from models.spikes import SIGMA_CLEAN
from tests.test_blackrock import write_nsx_23


def recording(folder, name, labels):
    os.makedirs(folder, exist_ok=True)
    data = np.zeros((3000, len(labels)), dtype=np.int16)
    write_nsx_23(os.path.join(folder, name + ".ns5"), [(0, data)], labels=labels)
    app = AppState()
    app.load_block(folder)
    return app


@unittest.skipUnless(NEO_AVAILABLE, "neo not installed")
class TestPipeline(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.a = recording(os.path.join(self.tmp, "a"), "a", ["elec1", "elec2", "elec3", "elec4", "ainp1", "ainp2"])
        st = self.a.stream_states["ns5"]
        st.filters = [
            FilterConfig(FilterType.BANDPASS, cutoff_low=250.0, cutoff_high=5000.0),
            FilterConfig(FilterType.CAR, channel_groups=[[0, 1], [2, 3]]),
        ]
        st.spike_settings.k = 5.5
        st.spike_settings.sigma_rule = SIGMA_CLEAN
        self.a.set_assignment("ns5", 5, AnalogAssignment("ns5", 5, "ICMS", DetectionSettings(merge_gap_ms=333.0)))
        blank = self.a.get_blanking_settings("ICMS")
        blank.mode, blank.interpolation, blank.excluded_trials = ADVANCED, CUBIC, [2, 3]
        self.pipeline = Pipeline.from_app(self.a, "ns5")

    def tearDown(self):
        remove_dir(self.tmp)

    def test_kinds_and_keys(self):
        self.assertEqual([stream_kind(s) for s in ("ns5", "rec_b.ns5", "ns5_seg2", "rec.ns2_seg1", "Wav1")],
                         ["ns5", "ns5", "ns5", "ns2", "Wav1"])
        self.assertEqual(channel_keys(self.a.stream_states["ns5"])[5], "ainp2")

    def test_file_round_trip_drops_trial_choices(self):
        path = os.path.join(self.tmp, "p.cortexpipeline.json")
        self.pipeline.save(path)
        back = Pipeline.load(path)
        self.assertEqual(back.to_dict(), self.pipeline.to_dict())
        self.assertEqual(back.filters[1]["channel_groups"], [["elec1", "elec2"], ["elec3", "elec4"]])
        self.assertEqual(back.modalities[0].analog_channel, "ainp2")
        self.assertEqual(back.modalities[0].blanking.excluded_trials, [])
        self.assertEqual(back.spikes.sigma_rule, SIGMA_CLEAN)
        self.assertFalse(back.modalities[0].blank)  # ICMS blanking was set up but never applied
        with open(path, "w") as f:
            f.write('{"format": "something else"}')
        with self.assertRaises(ValueError):
            Pipeline.load(path)

    def test_applies_by_label_to_a_reordered_recording(self):
        b = recording(os.path.join(self.tmp, "b"), "b", ["ainp2", "elec3", "elec1", "elec2", "elec4", "elec5", "ainp1"])
        problems = self.pipeline.apply(b, "ns5")
        st = b.stream_states["ns5"]
        self.assertEqual([f.filter_type for f in st.filters], [FilterType.BANDPASS, FilterType.CAR])
        self.assertEqual(st.filters[1].channel_groups, [[2, 3], [1, 4]])  # elec1,2 and elec3,4 by label
        self.assertEqual(list(b.analog_assignments), [("ns5", 0)])  # ainp2 is channel 0 here
        self.assertEqual(b.analog_assignments[("ns5", 0)].settings.merge_gap_ms, 333.0)
        blank = b.get_blanking_settings("ICMS")
        self.assertEqual((blank.mode, blank.interpolation, blank.excluded_trials), (ADVANCED, CUBIC, []))
        self.assertEqual((st.spike_settings.k, st.spike_settings.sigma_rule), (5.5, SIGMA_CLEAN))
        self.assertEqual(len(problems), 1)  # elec5 is in no CAR group
        self.assertIn("1 electrode", problems[0])

    def test_missing_labels_are_reported_not_guessed(self):
        c = recording(os.path.join(self.tmp, "c"), "c", ["elec1", "elec2", "elec3", "ainp1"])
        problems = self.pipeline.apply(c, "ns5")
        st = c.stream_states["ns5"]
        self.assertEqual(st.filters[1].channel_groups, [[0, 1]])  # elec3 alone can't be a group
        self.assertEqual(c.analog_assignments, {})
        text = " ".join(problems)
        self.assertIn("elec4", text)
        self.assertIn("ainp2", text)


if __name__ == "__main__":
    unittest.main()
