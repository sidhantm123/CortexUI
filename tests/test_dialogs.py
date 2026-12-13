"""Dialog behaviour (offscreen Qt): probe Table Editor, CAR/CMR filter validation."""
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

app = QApplication.instance() or QApplication([])

from models.filter_config import FilterConfig, FilterType  # noqa: E402
from ui.filter_panel import EXCLUDED, ChannelGroupWidget, FilterEditDialog  # noqa: E402
from ui.probe_import_dialog import ProbeImportDialog  # noqa: E402
from ui.spectrum_panel import SpectrumPanel  # noqa: E402
from models import StreamState  # noqa: E402
from blackrock_io import RecordingFiles  # noqa: E402
from ui.recording_chooser import RecordingChooserDialog  # noqa: E402


class TestBlankingModeHeight(unittest.TestCase):
    """Basic blanking's few settings don't take the Advanced page's height (Apply stays in view)."""

    def test_mode_tabs_follow_the_current_page(self):
        from core.app_state import AppState
        from models.analog import StimEvent
        from ui.blanking_panel import ModalityBlankingPage
        state = AppState()
        state.events = [StimEvent("ICMS", i + 1, 1.0 + i, 1.5 + i, "ns5", 3, "ainp1") for i in range(5)]
        page = ModalityBlankingPage(state, "ICMS")
        tabs = page._mode_tabs
        tabs.setCurrentIndex(1)
        advanced = tabs.sizeHint().height(), tabs.heightForWidth(300)
        tabs.setCurrentIndex(0)
        basic = tabs.sizeHint().height(), tabs.heightForWidth(300)
        self.assertLess(basic[0], advanced[0] - 150)
        self.assertLess(basic[1], advanced[1] - 150)
        page.resize(320, 700)
        page.show()
        app.processEvents()
        self.assertLess(page._apply_btn.geometry().bottom(), 350)  # right under the padding settings
        page.close()

    def test_fill_choice_is_shared_by_both_modes(self):
        from core.app_state import AppState
        from models.analog import StimEvent
        from models.blanking import ZERO, BASIC
        from ui.blanking_panel import ModalityBlankingPage
        state = AppState()
        state.events = [StimEvent("ICMS", 1, 1.0, 1.5, "ns5", 3, "ainp1")]
        page = ModalityBlankingPage(state, "ICMS")
        page._fill_radios[ZERO].click()
        settings = state.get_blanking_settings("ICMS")
        self.assertEqual((settings.mode, settings.interpolation), (BASIC, ZERO))
        page._mode_tabs.setCurrentIndex(1)
        self.assertEqual(settings.interpolation, ZERO)  # the same choice in Advanced
        self.assertTrue(page._fill_radios[ZERO].isChecked())


class TestLoadData(unittest.TestCase):
    """File → Load Data: one item, one dialog for a folder or a file."""

    def test_qts_own_dialog_takes_a_file_or_a_folder(self):
        import tempfile
        from PySide6.QtWidgets import QDialog, QFileDialog
        from tests import remove_dir
        from ui.load_dialog import FileOrFolderDialog
        tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(remove_dir, tmp)
        rec = os.path.join(tmp, "rec")
        os.mkdir(rec)
        ns5 = os.path.join(rec, "a.ns5")
        open(ns5, "wb").close()
        for target in (ns5, rec):
            dialog = FileOrFolderDialog(None, "Load Data", os.path.dirname(target))
            dialog.setOption(QFileDialog.Option.DontUseNativeDialog, True)
            dialog.setFileMode(QFileDialog.FileMode.Directory)
            dialog.setOption(QFileDialog.Option.ShowDirsOnly, False)
            dialog.selectFile(target)
            dialog.accept()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
            self.assertEqual([os.path.normpath(f) for f in dialog.selectedFiles()], [target])  # Qt: "/" on Windows

    def test_macos_uses_the_native_panel_for_files_and_folders(self):
        from unittest import mock
        from PySide6.QtWidgets import QFileDialog
        from ui import load_dialog
        with mock.patch.object(load_dialog.sys, "platform", "darwin"):
            dialog = load_dialog.make_load_dialog(None, "", "")
        self.assertEqual(dialog.fileMode(), QFileDialog.FileMode.AnyFile)  # Qt: canChooseFiles + canChooseDirectories
        self.assertFalse(dialog.testOption(QFileDialog.Option.DontUseNativeDialog))
        with mock.patch.object(load_dialog.sys, "platform", "win32"):
            dialog = load_dialog.make_load_dialog(None, "", "")
        self.assertIsInstance(dialog, load_dialog.FileOrFolderDialog)

    def test_one_load_data_item(self):
        import tempfile
        from unittest import mock
        from PySide6.QtCore import QSettings
        import ui.main_window as mw
        ini = os.path.join(tempfile.mkdtemp(), "settings.ini")
        with mock.patch.object(mw, "QSettings", lambda *a: QSettings(ini, QSettings.Format.IniFormat)):
            window = mw.MainWindow()
        menus = window.menuBar().actions()  # keep the wrappers alive while reading them
        items = menus[0].menu().actions()
        texts = [a.text() for a in items if a.text()]
        self.assertEqual(texts[0], "Load Data...")
        self.assertFalse(any("Open Recording" in t for t in texts))
        self.assertEqual(items[0].shortcut().toString(), "Ctrl+O")
        window.close()


class TestStartFolder(unittest.TestCase):
    """File dialogs open at the last recording's folder, or the nearest folder above it that exists."""

    def test_saved_parent_and_fallbacks(self):
        import tempfile
        from tests import remove_dir
        from ui.main_window import start_dir
        tmp = tempfile.mkdtemp()
        self.addCleanup(remove_dir, tmp)
        rec = os.path.join(tmp, "data", "rec1")
        os.makedirs(rec)
        self.assertEqual(start_dir(rec), rec)
        self.assertEqual(start_dir(rec, parent=True), os.path.join(tmp, "data"))
        self.assertEqual(start_dir(os.path.join(tmp, "data", "gone", "rec9")), os.path.join(tmp, "data"))
        self.assertEqual(start_dir(""), "")


class TestRecordingChooser(unittest.TestCase):

    def setUp(self):
        self.dialog = RecordingChooserDialog([
            RecordingFiles("a", [5], True, True, 8_100_000_000),
            RecordingFiles("b", [2, 5], False, False, 40_000_000),
            RecordingFiles("c", [5], True, False, 900),
        ])
        buttons = {b.text(): b for b in self.dialog.findChildren(QPushButton)}
        self.load_selected, self.load_all = buttons["Load Selected"], buttons["Load All"]

    def test_rows_describe_each_recording_once(self):
        table = self.dialog._table
        self.assertEqual(table.rowCount(), 3)
        self.assertEqual([table.item(r, 1).text() for r in range(3)], ["ns5 · nev · ccf", "ns2 + ns5", "ns5 · nev"])
        self.assertEqual([table.item(r, 2).text() for r in range(3)], ["8.1 GB", "40 MB", "1 kB"])

    def test_a_click_anywhere_on_a_row_ticks_it(self):
        self.assertFalse(self.load_selected.isEnabled())
        self.dialog._table.cellClicked.emit(1, 2)
        self.dialog._table.cellClicked.emit(2, 0)
        self.assertEqual(self.dialog.checked(), ["b", "c"])
        self.assertTrue(self.load_selected.isEnabled())
        self.dialog._table.cellClicked.emit(1, 1)
        self.dialog._table.cellClicked.emit(2, 0)
        self.assertFalse(self.load_selected.isEnabled())

    def test_warning_rule(self):
        from blackrock_io import OpenCost
        from ui.recording_chooser import open_warning
        small = OpenCost(memory_bytes=20_000_000, read_bytes=0, n_timestamped=0)
        self.assertEqual(open_warning(10, small, available=2_000_000_000), "")
        self.assertEqual(open_warning(10, small, available=None), "")  # unknown: no memory warning
        big = OpenCost(memory_bytes=3_000_000_000, read_bytes=0, n_timestamped=1)
        text = open_warning(2, big, available=2_500_000_000)
        self.assertIn("these 2 recordings", text)
        self.assertIn("3.0 GB of memory", text)
        self.assertIn("2.5 GB free", text)
        slow = OpenCost(memory_bytes=50_000_000, read_bytes=96_000_000_000, n_timestamped=12)
        text = open_warning(12, slow, available=8_000_000_000)
        self.assertIn("12 of them store a timestamp", text)
        self.assertIn("96.0 GB", text)
        self.assertNotIn("of memory", text)

    def test_go_back_keeps_the_ticks_and_load_anyway_loads(self):
        from unittest import mock
        import ui.recording_chooser as rc
        asked = []
        self.dialog._table.cellClicked.emit(0, 0)
        with mock.patch.object(rc, "available_memory", return_value=1_000_000), \
                mock.patch.object(rc.RecordingChooserDialog, "_confirm", side_effect=lambda w: asked.append(w) or False):
            self.load_selected.click()
        self.assertEqual(len(asked), 1)
        self.assertNotEqual(self.dialog.result(), self.dialog.DialogCode.Accepted)
        self.assertEqual(self.dialog.checked(), ["a"])
        with mock.patch.object(rc, "available_memory", return_value=1_000_000), \
                mock.patch.object(rc.RecordingChooserDialog, "_confirm", return_value=True):
            self.load_all.click()
        self.assertEqual(self.dialog.result(), self.dialog.DialogCode.Accepted)
        self.assertIsNone(self.dialog.selected())

    def test_load_selected_and_load_all(self):
        self.dialog._table.cellClicked.emit(0, 0)
        self.load_selected.click()
        self.assertEqual(self.dialog.result(), self.dialog.DialogCode.Accepted)
        self.assertEqual(self.dialog.selected(), ["a"])
        self.load_all.click()
        self.assertIsNone(self.dialog.selected())


class TestProbeTableEditor(unittest.TestCase):

    def test_add_row_and_accept_from_the_table(self):
        dialog = ProbeImportDialog()
        ok = dialog._ok_btn
        self.assertFalse(ok.isEnabled())  # JSON tab, nothing loaded
        dialog._tabs.setCurrentIndex(1)
        self.assertFalse(ok.isEnabled())  # empty table
        add = next(b for b in dialog.findChildren(QPushButton) if b.text() == "+ Add Row")
        add.click()  # used to pass clicked(False) into append_row: TypeError
        add.click()
        self.assertEqual(dialog._edit_table.rowCount(), 2)
        self.assertTrue(ok.isEnabled())
        dialog._edit_table.item(1, 1).setText("50.0")  # x of the second contact
        ok.click()
        geo = dialog.geometry()
        self.assertEqual(len(geo.contacts), 2)
        dialog._tabs.setCurrentIndex(0)
        self.assertTrue(ok.isEnabled())  # a geometry now exists


class TestFilterDialog(unittest.TestCase):

    def setUp(self):
        self.warnings = []
        self._orig = QMessageBox.warning
        QMessageBox.warning = staticmethod(lambda *a, **k: self.warnings.append(a[2]))

    def tearDown(self):
        QMessageBox.warning = self._orig

    def test_car_with_single_channel_groups_is_refused(self):
        config = FilterConfig(FilterType.CAR, channel_groups=[[0, 1, 2]])
        dialog = FilterEditDialog(filter_config=config, sample_rate=30000.0, channels=[0, 1, 2])
        dialog._group_widget.reset()
        dialog._group_widget.set_channel_groups([[0], [1], [2]])  # every channel assigned, no group of 2
        dialog.accept()
        self.assertEqual(dialog.result(), 0)  # still open
        self.assertEqual(len(self.warnings), 1)
        dialog._group_widget.reset()
        dialog._group_widget.set_channel_groups([[0, 1], [2]])
        dialog.accept()
        self.assertEqual(dialog.result(), 1)
        self.assertEqual(dialog.get_config().channel_groups, [[0, 1], [2]])


class TestFrequencyRange(unittest.TestCase):

    def test_band_follows_the_boxes_and_refuses_min_above_max(self):
        state = StreamState("ns5", 4, 30000.0, 10.0)
        panel = SpectrumPanel()
        bands = []
        panel.band_changed.connect(lambda a, b: bands.append((a, b)))
        panel.set_state(state)
        self.assertEqual(bands[-1], (0.0, 15000.0))  # full range by default
        self.assertEqual((state.fft_fmin, state.fft_fmax), (None, None))
        panel._fmin_spin.setValue(250.0)
        panel._fmax_spin.setValue(5000.0)
        self.assertEqual(bands[-1], (250.0, 5000.0))
        self.assertEqual((state.fft_fmin, state.fft_fmax), (250.0, 5000.0))
        n = len(bands)
        panel._fmin_spin.setValue(6000.0)  # above max
        self.assertEqual(len(bands), n)
        self.assertFalse(panel._analyze_btn.isEnabled())
        self.assertIsNone(panel.band())
        panel._fmin_spin.setValue(300.0)
        self.assertTrue(panel._analyze_btn.isEnabled())
        panel.set_state(state)  # e.g. switching back to this stream
        self.assertEqual(panel.band(), (300.0, 5000.0))


class TestChannelGroupDrag(unittest.TestCase):
    """Click and drag over the CAR/CMR electrode grid (electrodes 1-64, 8 per row)."""

    def setUp(self):
        self.w = ChannelGroupWidget(list(range(64)), {c: c + 1 for c in range(64)})
        self.w.resize(450, 400)
        self.w.show()
        app.processEvents()
        self.grid = self.w._grid
        self.changes = []
        self.w.assignment_changed.connect(lambda: self.changes.append(1))

    def tearDown(self):
        self.w.close()

    def _at(self, electrode) -> QPointF:
        return QPointF(self.w._channel_buttons[electrode - 1].geometry().center())

    def _send(self, kind, point, button, buttons):
        QApplication.sendEvent(self.grid, QMouseEvent(kind, QPointF(point), QPointF(self.grid.mapToGlobal(point.toPoint())),
                                                      button, buttons, Qt.KeyboardModifier.NoModifier))

    def _drag(self, *electrodes):
        """Press on the first, move straight to each next one, release on the last."""
        left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
        self._send(QEvent.Type.MouseButtonPress, self._at(electrodes[0]), left, left)
        for e in electrodes[1:]:
            self._send(QEvent.Type.MouseMove, self._at(e), none, left)
        self._send(QEvent.Type.MouseButtonRelease, self._at(electrodes[-1]), left, none)

    def _group(self, sg):
        return sorted(c + 1 for c, v in self.w._assignments.items() if v == sg)

    def test_diagonal_drag_takes_the_run_between(self):
        self.w._on_add_subgroup()
        self._drag(1, 32)  # row 1 col 1 -> row 4 col 8, nothing in between touched
        self.assertEqual(self._group(0), list(range(1, 33)))
        self._drag(48, 60)  # a second drag adds to the same group
        self.assertEqual(self._group(0), list(range(1, 33)) + list(range(48, 61)))
        self.assertEqual(len(self.changes), 2)

    def test_new_group_takes_electrodes_over(self):
        self.w._on_add_subgroup()
        self._drag(1, 32)
        self._drag(48, 60)
        self.w._on_add_subgroup()
        self._drag(40, 20)  # backwards works too
        self.assertEqual(self._group(1), list(range(20, 41)))
        self.assertEqual(self._group(0), list(range(1, 20)) + list(range(48, 61)))
        self.assertEqual(self.w.get_channel_groups(),
                         [[c - 1 for c in list(range(1, 20)) + list(range(48, 61))], list(range(19, 40))])

    def test_dragging_back_shrinks_the_run(self):
        self.w._on_add_subgroup()
        self._drag(5, 6)
        self._drag(10, 30, 12)  # out to 30, back to 12
        self.assertEqual(self._group(0), [5, 6] + list(range(10, 13)))

    def test_click_still_toggles(self):
        self.w._on_add_subgroup()
        self._drag(7)
        self.assertEqual(self._group(0), [7])
        self._drag(7)
        self.assertEqual(self._group(0), [])

    def test_exclude_brush(self):
        self.w._on_add_subgroup()
        self._drag(1, 64)
        self.w._set_brush(EXCLUDED)
        self._drag(10)  # e.g. the stimulation electrode
        self._drag(62, 64)
        self.assertEqual(self._group(EXCLUDED), [10, 62, 63, 64])
        self.assertTrue(self.w.all_assigned())
        groups = self.w.get_channel_groups()
        self.assertEqual(len(groups), 1)
        self.assertNotIn(9, groups[0])
        self.assertIn("4 excluded", self.w._status_label.text())

    def _two_groups(self):
        """SG 1 = electrodes 1-10, SG 2 = 11-64; SG 2 selected."""
        self.w._on_add_subgroup()
        self._drag(1, 10)
        self.w._on_add_subgroup()
        self._drag(11, 64)

    def test_drag_from_a_member_removes(self):
        self._two_groups()
        self.w._on_subgroup_clicked(0)
        self._drag(5, 9)  # starts on 5, already in SG 1
        self.assertEqual(self._group(0), [1, 2, 3, 4, 10])
        self.assertEqual(self._group(None), [5, 6, 7, 8, 9])
        self._drag(3, 15)  # removes SG 1's 3, 4 and 10; 11-15 stay in SG 2
        self.assertEqual(self._group(0), [1, 2])
        self.assertEqual(self._group(1), list(range(11, 65)))
        self.w._on_subgroup_clicked(1)
        self._drag(20, 30)
        self.assertEqual(self._group(1), list(range(11, 20)) + list(range(31, 65)))
        self._drag(5, 9)  # starts outside SG 2: assigns, as before
        self.assertEqual(self._group(1)[:5], [5, 6, 7, 8, 9])

    def test_removing_drag_shrinks_back(self):
        self._two_groups()
        self._drag(20, 40, 25)  # out to 40, back to 25
        self.assertEqual(self._group(None), list(range(20, 26)))

    def test_exclude_brush_removes_too(self):
        self._two_groups()
        self.w._set_brush(EXCLUDED)
        self._drag(30, 40)
        self._drag(35, 38)  # starts on an excluded electrode: un-excludes
        self.assertEqual(self._group(EXCLUDED), [30, 31, 32, 33, 34, 39, 40])
        self.assertEqual(self._group(None), [35, 36, 37, 38])

    def test_deselect_all(self):
        self._two_groups()
        self.w._set_brush(EXCLUDED)
        self._drag(64)
        n = len(self.changes)
        self.w._deselect_all_btn.click()
        self.assertEqual(self._group(None), list(range(1, 65)))
        self.assertEqual(self.w._subgroups, ["SG 1", "SG 2"])  # the groups stay
        self.assertFalse(self.w.all_assigned())
        self.assertEqual(len(self.changes), n + 1)

    def test_gaps_and_edges_map_to_the_nearest_electrode(self):
        b1, b2 = (self.w._channel_buttons[i].geometry() for i in (0, 1))
        gap = QPoint((b1.right() + b2.left()) // 2, b1.center().y())
        self.assertIn(self.grid.position_at(gap), (0, 1))
        past_right = QPoint(self.w._channel_buttons[7].geometry().right() + 200, b1.center().y())
        self.assertEqual(self.grid.position_at(past_right), 7)  # electrode 8, end of row 1

    def test_nothing_happens_without_a_brush(self):
        self._drag(1, 10)
        self.assertEqual(self._group(0), [])
        self.assertIn("first", self.w._status_label.text())


class TestAutoGroupByArray(unittest.TestCase):

    def _dialog(self, labels, numbering="electrode"):
        config = None
        d = FilterEditDialog(sample_rate=30000.0, channels=list(range(16)), labels=labels, numbering=numbering)
        d._type_combo.setCurrentIndex(d._type_combo.findData(FilterType.CMR))
        return d

    def test_one_named_subgroup_per_array_keeping_exclusions(self):
        labels = {c: f"elec{1 + c // 8}-{1 + c % 8}" for c in range(16)}
        d = self._dialog(labels)
        w = d._group_widget
        self.assertTrue(d._auto_array_btn.isEnabled())
        w.exclude([3])  # e.g. the stimulation electrode, excluded first
        d._auto_array_btn.click()
        self.assertEqual(w._subgroups, ["elec1", "elec2"])
        self.assertEqual(w.get_channel_groups(), [[0, 1, 2, 4, 5, 6, 7], list(range(8, 16))])
        self.assertEqual(w.excluded(), [3])
        self.assertTrue(d._button_box.button(d._button_box.StandardButton.Ok).isEnabled())
        self.assertEqual(d._describe_channel(3), "elec1-4 · Ch 4")

    def test_disabled_without_arrays(self):
        self.assertFalse(self._dialog({})._auto_array_btn.isEnabled())
        unique = {c: f"{chr(65 + c)}{c}" for c in range(16)}  # A0, B1, ...: one per name
        self.assertFalse(self._dialog(unique)._auto_array_btn.isEnabled())

    def test_numbering_note(self):
        from PySide6.QtWidgets import QLabel
        texts = lambda d: " ".join(l.text() for l in d._group_widget.findChildren(QLabel))
        self.assertIn("electrode numbers", texts(self._dialog({}, "electrode")))
        self.assertIn("channel numbers", texts(self._dialog({}, "channel")))


class TestEditingCarKeepsExclusions(unittest.TestCase):

    def test_electrodes_outside_the_saved_groups_show_as_excluded(self):
        config = FilterConfig(FilterType.CAR, channel_groups=[[c for c in range(16) if c != 9]])
        dialog = FilterEditDialog(filter_config=config, sample_rate=30000.0, channels=list(range(16)))
        widget = dialog._group_widget
        self.assertEqual(widget._assignments[9], EXCLUDED)
        self.assertTrue(dialog._button_box.button(dialog._button_box.StandardButton.Ok).isEnabled())
        self.assertEqual(widget.get_channel_groups(), config.channel_groups)


if __name__ == "__main__":
    unittest.main()
