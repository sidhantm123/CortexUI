"""Batch runs: one pipeline over several recordings, each saved as results."""
import csv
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
from core.batch import (CANCELLED, DONE, FAILED, LOG_NAME, SKIPPED, SUMMARY_NAME, BatchItem,  # noqa: E402
                        BatchRun, items_from_paths, results_path)
from core.pipeline import Pipeline  # noqa: E402
from core.results import load_results  # noqa: E402
from models.analog import AnalogAssignment, DetectionSettings  # noqa: E402
from models.filter_config import FilterConfig, FilterType  # noqa: E402
from tests.test_blackrock import write_nsx_23  # noqa: E402

FS = 30000
SECONDS = 30
EVENTS_S = (5.0, 15.0)
SPIKES_S = (1.0, 3.3, 9.5, 11.0, 20.0, 24.5, 27.0)


def recording(folder, name, labels, nsx=5, seed=0):
    rng = np.random.default_rng(seed)
    data = rng.normal(0, 40, (SECONDS * FS, len(labels)))
    for i, label in enumerate(labels):
        if label.startswith("ainp"):
            data[:, i] = 0
            for t in EVENTS_S:
                data[int(t * FS): int((t + 0.1) * FS), i] = 1000
        else:
            for t in SPIKES_S:
                data[int(t * FS): int(t * FS) + 15, i] = -800
    write_nsx_23(os.path.join(folder, f"{name}.ns{nsx}"),
                 [(0, np.clip(data, -32000, 32000).astype(np.int16))],
                 labels=labels)


@unittest.skipUnless(NEO_AVAILABLE, "neo not installed")
class TestBatch(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.data = os.path.join(cls.tmp, "data")
        os.mkdir(cls.data)
        labels = ["elec1", "elec2", "elec3", "ainp1"]
        recording(cls.data, "day1", labels, seed=1)
        recording(cls.data, "day2", ["ainp1", "elec3", "elec1", "elec2"], seed=2)  # reordered: matched by label
        recording(cls.data, "day3", ["elec1", "elec2", "elec3"], seed=3)  # no analog line
        open(os.path.join(cls.data, "day1.nev"), "wb").write(b"x")
        other = os.path.join(cls.tmp, "other")
        os.mkdir(other)
        write_nsx_23(os.path.join(other, "lfp.ns2"), [(0, np.zeros((3000, 2), np.int16))], period=30)
        cls.other = other

        state = AppState()
        state.load_block(cls.data, recordings=["day1"])
        st = state.stream_states["ns5"]
        st.filters = [FilterConfig(FilterType.HIGHPASS, cutoff_low=300.0)]
        st.spike_settings.k = 6.0  # 5σ noise crossings: ~0.8 expected in 2.7 M samples
        state.set_assignment("ns5", 3, AnalogAssignment("ns5", 3, "ICMS", DetectionSettings(merge_gap_ms=20.0)))
        state.get_blanking_settings("ICMS").post_ms = 10.0
        cls.pipeline = Pipeline.from_app(state, "ns5")
        cls.pipeline.modalities[0].blank = True  # as if Apply Blanking had been clicked
        state.close()

    @classmethod
    def tearDownClass(cls):
        remove_dir(cls.tmp)

    def setUp(self):
        self.out = tempfile.mkdtemp(dir=self.tmp)

    def items(self):
        return [BatchItem(self.data, "day1"), BatchItem(self.data, "day2"), BatchItem(self.data, "day3"),
                BatchItem(self.other, "lfp")]

    def test_items_from_files_and_folders(self):
        items, notes = items_from_paths([os.path.join(self.data, "day1.nev"), self.data])
        self.assertEqual([i.name for i in items], ["day1", "day2", "day3"])  # day1 once
        self.assertEqual(notes, [])
        open(os.path.join(self.tmp, "lonely.nev"), "wb").write(b"x")
        items, notes = items_from_paths([os.path.join(self.tmp, "lonely.nev")])
        self.assertEqual(items, [])
        self.assertIn("no .ns1", notes[0])

    def test_run_skip_and_summary(self):
        done = []
        outcomes = BatchRun(self.items(), self.pipeline, self.out, {"ICMS": ["psth"]}).run(item_done=done.append)
        self.assertEqual([o.status for o in outcomes], [DONE, DONE, DONE, FAILED])
        self.assertEqual(len(done), 4)
        day1, day2, day3, lfp = outcomes
        self.assertEqual(day1.events, {"ICMS": 2})
        self.assertEqual(day2.events, {"ICMS": 2})  # ainp1 found by label in another position
        self.assertIn("ainp1", " ".join(day3.problems))
        self.assertIn("ns5", " ".join(lfp.problems))
        self.assertEqual(day1.spikes, 3 * len(SPIKES_S))

        viewed = AppState()
        meta = load_results(day2.results_path, viewed)
        res = viewed.spike_results["ns5"]
        self.assertEqual(res.sigma_rule, "clean")
        np.testing.assert_allclose(np.sort(res.times[2]), SPIKES_S, atol=2e-3)  # elec1 is channel 2 in day2
        self.assertEqual(meta["outputs"], {"ICMS": ["psth"]})
        self.assertEqual(len(viewed.events), 2)
        self.assertEqual(list(viewed.blanking_results), ["ICMS"])

        unblanked = Pipeline.from_dict(self.pipeline.to_dict())
        unblanked.modalities[0].blank = False
        other = tempfile.mkdtemp(dir=self.tmp)
        BatchRun(self.items()[:1], unblanked, other).run()
        viewed = AppState()
        load_results(results_path(self.items()[0], other), viewed)
        self.assertEqual(viewed.blanking_results, {})  # never applied on the source: not blanked

        with open(os.path.join(self.out, SUMMARY_NAME)) as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([r["status"] for r in rows], [DONE, DONE, DONE, FAILED])
        self.assertEqual(rows[0]["ICMS events"], "2")
        self.assertTrue(os.path.exists(os.path.join(self.out, LOG_NAME)))

        again = BatchRun(self.items()[:3], self.pipeline, self.out).run()
        self.assertEqual([o.status for o in again], [SKIPPED] * 3)  # same files, same pipeline
        changed = Pipeline.from_dict(self.pipeline.to_dict())
        changed.spikes.k = 6.5
        self.assertEqual(BatchRun(self.items()[:1], changed, self.out).run()[0].status, DONE)

    def test_cancel_stops_at_the_current_step(self):
        run = BatchRun(self.items()[:3], self.pipeline, self.out)

        def progress(index, stage, percent):
            if stage == "detecting spikes" and index == 1:
                run.cancel()

        outcomes = run.run(progress=progress)
        self.assertEqual([o.status for o in outcomes], [DONE, CANCELLED, CANCELLED])
        self.assertTrue(os.path.exists(results_path(self.items()[0], self.out)))
        self.assertFalse(os.path.exists(results_path(self.items()[1], self.out)))

    def test_dialog_collects_the_run(self):
        from ui.batch_dialog import BatchDialog
        dialog = BatchDialog(self.pipeline, "Recording files (*.ns5 *.nev)", self.data, "")
        self.assertFalse(dialog._run_btn.isEnabled())
        dialog.add_paths([os.path.join(self.data, "day2.ns5"), os.path.join(self.data, "day1.nev")])
        self.assertEqual([i.name for i in dialog.items], ["day2", "day1"])
        self.assertEqual(dialog.out_dir, os.path.join(self.data, "CortexUI results"))
        self.assertTrue(dialog._run_btn.isEnabled())
        self.assertEqual(dialog.cost_warning(), "")
        dialog._output_checks["ICMS"]["raster"].setChecked(False)
        dialog._run_btn.click()
        self.assertEqual(dialog.result(), dialog.DialogCode.Accepted)
        self.assertEqual(dialog.outputs, {"ICMS": ["psth"]})


if __name__ == "__main__":
    unittest.main()
