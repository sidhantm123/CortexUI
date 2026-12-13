"""Tests for Blackrock (.nsX / .ccf) reading."""
import sys
import os
import tempfile
import unittest
from pathlib import Path
import numpy as np

# Add parent to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests import remove_dir  # noqa: E402

from blackrock_io import BlackrockReader, list_recordings, open_cost, read_ccf
from blackrock_io.blackrock_reader import OPEN_BYTES_PER_RECORDING, PTP_BYTES_PER_SAMPLE, ptp_samples
from blackrock_io.blackrock_reader import NEO_AVAILABLE
from core.reader_factory import open_reader
from models import StreamState


def write_nsx_23(path, data_blocks, period=1, labels=None, units=None):
    """
    Write a minimal NSx file spec 2.3.

    data_blocks: list of (timestamp, int16 array of shape (n_samples, n_channels)).
    Channels are scaled so 1 count = 0.25 units (digital ±1000 -> analog ±250).
    """
    with open(path, "wb") as f:
        f.write(_nsx_headers(data_blocks[0][1].shape[1], period, labels, units))
        for timestamp, samples in data_blocks:
            header = np.zeros(1, dtype=[("flag", "u1"), ("ts", "<u4"), ("n", "<u4")])
            header["flag"], header["ts"], header["n"] = 1, timestamp, samples.shape[0]
            f.write(header.tobytes())
            f.write(samples.astype("<i2").tobytes())


def write_nsx_30_ptp(path, samples, period=1, labels=None, units=None):
    """
    Write a minimal NSx file spec 3.0 with PTP timestamps (Gemini): one packet per sample, each
    with its own nanosecond timestamp. samples: int16 (n_samples, n_channels), no gaps.
    """
    n, n_ch = samples.shape
    packets = np.zeros(n, dtype=[("reserved", "u1"), ("ts", "<u8"), ("n", "<u4"), ("samples", "<i2", (n_ch,))])
    packets["ts"] = np.arange(n, dtype=np.uint64) * np.uint64(1_000_000_000 * period // 30000)
    packets["n"] = 1
    packets["samples"] = samples
    with open(path, "wb") as f:
        f.write(_nsx_headers(n_ch, period, labels, units, file_id=b"BRSMPGRP", version=(3, 0),
                             timestamp_resolution=1_000_000_000))
        f.write(packets.tobytes())


def _nsx_headers(n_ch, period=1, labels=None, units=None, file_id=b"NEURALCD", version=(2, 3),
                 timestamp_resolution=30000) -> bytes:
    labels = labels or [f"elec{i + 1}" for i in range(n_ch)]
    units = units or ["uV"] * n_ch

    basic = np.zeros(1, dtype=[
        ("file_id", "S8"), ("ver_major", "u1"), ("ver_minor", "u1"),
        ("bytes_in_headers", "<u4"), ("label", "S16"), ("comment", "S256"),
        ("period", "<u4"), ("timestamp_resolution", "<u4"),
        ("time", "<u2", (8,)), ("channel_count", "<u4"),
    ])
    ext = np.zeros(n_ch, dtype=[
        ("type", "S2"), ("electrode_id", "<u2"), ("electrode_label", "S16"),
        ("physical_connector", "u1"), ("connector_pin", "u1"),
        ("min_digital_val", "<i2"), ("max_digital_val", "<i2"),
        ("min_analog_val", "<i2"), ("max_analog_val", "<i2"),
        ("units", "S16"),
        ("hi_freq_corner", "<u4"), ("hi_freq_order", "<u4"), ("hi_freq_type", "<u2"),
        ("lo_freq_corner", "<u4"), ("lo_freq_order", "<u4"), ("lo_freq_type", "<u2"),
    ])
    basic["file_id"] = file_id
    basic["ver_major"], basic["ver_minor"] = version
    basic["bytes_in_headers"] = basic.itemsize + ext.itemsize * n_ch
    basic["label"] = b"test"
    basic["period"] = period
    basic["timestamp_resolution"] = timestamp_resolution
    basic["channel_count"] = n_ch

    ext["type"] = b"CC"
    ext["electrode_id"] = np.arange(1, n_ch + 1)
    ext["electrode_label"] = [l.encode() for l in labels]
    ext["min_digital_val"], ext["max_digital_val"] = -1000, 1000
    ext["min_analog_val"], ext["max_analog_val"] = -250, 250
    ext["units"] = [u.encode() for u in units]
    return basic.tobytes() + ext.tobytes()


CCF_XML = """<?xml version="1.0" encoding="UTF-8"?>
<CCF Version="12">
  <ChanInfo>
    <ChanInfo_item Type="cbPKT_CHANINFO" label="M1-a">
      <chan Type="UINT32">1</chan>
      <scale>
        <physcalin Type="cbSCALING"><anagain Type="INT32">1</anagain><anaunit Type="cstring">uV</anaunit></physcalin>
      </scale>
      <filterdesc>
        <phyfiltin Type="cbFILTDESC"><label Type="cstring">Front End</label><hpfreq Type="UINT32">300</hpfreq></phyfiltin>
      </filterdesc>
      <label Type="cstring">M1-a</label>
      <sample><filter Type="UINT32">0</filter><group Type="UINT32">5</group></sample>
      <spike><threshold><level Type="INT32">-65</level></threshold></spike>
    </ChanInfo_item>
    <ChanInfo_item Type="cbPKT_CHANINFO" label="M1-b">
      <chan Type="UINT32">2</chan>
      <label Type="cstring">M1-b</label>
      <sample><group Type="UINT32">5</group></sample>
    </ChanInfo_item>
  </ChanInfo>
</CCF>
"""


@unittest.skipUnless(NEO_AVAILABLE, "neo not installed")
class TestBlackrockReader(unittest.TestCase):
    """Test reading synthetic .nsX files."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.n_samples = 3000
        rng = np.random.default_rng(0)
        self.counts = rng.integers(-1000, 1000, size=(self.n_samples, 3), dtype=np.int16)
        write_nsx_23(
            self.tmp / "rec001.ns5",
            [(0, self.counts)],
            units=["uV", "uV", "mV"],
        )

    def tearDown(self):
        remove_dir(self.tmp)

    def test_unreadable_files_are_skipped_with_a_note(self):
        (self.tmp / "rec001.ns2").write_bytes(b"NEURALCD" + b"\x00" * 20)  # truncated header
        (self.tmp / "rec001.ccf").write_text('<?xml version="1.0" encoding="no-such-codec"?><CCF/>')  # LookupError
        block = BlackrockReader().load_block(str(self.tmp))
        self.assertEqual(list(block.streams), ["ns5"])
        notes = block.metadata["notes"]
        self.assertEqual(len(notes), 2)
        self.assertTrue(any("rec001.ns2" in n for n in notes))
        self.assertTrue(any("rec001.ccf" in n for n in notes))

    def test_folder_with_nothing_readable_fails(self):
        (self.tmp / "rec001.ns5").write_bytes(b"NEURALCD")
        with self.assertRaises(ValueError) as cm:
            BlackrockReader().load_block(str(self.tmp))
        self.assertIn("rec001.ns5", str(cm.exception))

    def test_reading_to_the_end_keeps_the_last_sample(self):
        fs = 30000.0
        n = next(n for n in range(1000, 100000) if int(n / fs * fs) != n)  # n/fs*fs rounds below n
        write_nsx_23(self.tmp / "rec001.ns5", [(0, self.counts[:1].repeat(n, axis=0))])
        reader = BlackrockReader()
        reader.load_block(str(self.tmp))
        data, _ = reader.get_stream_data("ns5", [0], 0.0, n / fs)
        self.assertEqual(data.shape[1], n)

    def test_detects_folder(self):
        self.assertTrue(BlackrockReader.is_blackrock_folder(str(self.tmp)))
        self.assertIsInstance(open_reader(str(self.tmp)), BlackrockReader)

    def test_load_block_metadata(self):
        reader = BlackrockReader()
        block = reader.load_block(str(self.tmp))

        self.assertEqual(block.source, "blackrock")
        self.assertEqual(block.name, "rec001")
        self.assertEqual(list(block.streams), ["ns5"])
        info = block.streams["ns5"]
        self.assertEqual(info.num_channels, 3)
        self.assertEqual(info.sample_rate, 30000.0)
        self.assertEqual(info.num_samples, self.n_samples)
        self.assertAlmostEqual(info.duration, 0.1)
        self.assertEqual(info.channel_labels, ["elec1", "elec2", "elec3"])
        self.assertIsNone(block.metadata["ccf"])

    def test_windowed_read_in_volts(self):
        reader = BlackrockReader()
        reader.load_block(str(self.tmp))

        data, t = reader.get_stream_data("ns5", channels=[0, 2], start_time=0.01, end_time=0.02)

        self.assertEqual(data.shape, (2, 300))
        np.testing.assert_allclose(t, (300 + np.arange(300)) / 30000.0)
        # 1 count = 0.25 uV on ch 0, 0.25 mV on ch 2
        np.testing.assert_allclose(data[0], self.counts[300:600, 0] * 0.25e-6)
        np.testing.assert_allclose(data[1], self.counts[300:600, 2] * 0.25e-3)

    def test_read_clamps_to_stream_end(self):
        reader = BlackrockReader()
        reader.load_block(str(self.tmp))

        data, _ = reader.get_stream_data("ns5", channels=[1], start_time=0.09, end_time=5.0)
        self.assertEqual(data.shape, (1, 300))

    def test_paused_recording_splits_into_segments(self):
        counts = np.zeros((100, 2), dtype=np.int16)
        write_nsx_23(self.tmp / "rec001.ns2", [(0, counts), (90000, counts)], period=30)

        block = BlackrockReader().load_block(str(self.tmp))

        self.assertIn("ns2_seg1", block.streams)
        self.assertIn("ns2_seg2", block.streams)
        self.assertEqual(block.streams["ns2_seg1"].sample_rate, 1000.0)

    def test_ccf_labels_override_nsx_labels(self):
        (self.tmp / "rec001.ccf").write_text(CCF_XML)

        block = BlackrockReader().load_block(str(self.tmp))

        self.assertEqual(block.streams["ns5"].channel_labels, ["M1-a", "M1-b", "elec3"])
        self.assertEqual(len(block.metadata["ccf"]["channels"]), 2)


@unittest.skipUnless(NEO_AVAILABLE, "neo not installed")
class TestRecordingChoice(unittest.TestCase):
    """A folder with several recordings: files sharing a name are one recording."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        counts = np.zeros((300, 2), dtype=np.int16)
        write_nsx_23(self.tmp / "rec_a.ns5", [(0, counts)])
        (self.tmp / "rec_a.ccf").write_text(CCF_XML)
        (self.tmp / "rec_a.nev").write_bytes(b"x" * 10)
        write_nsx_23(self.tmp / "rec_b.ns5", [(0, counts)])
        write_nsx_23(self.tmp / "rec_b.ns2", [(0, counts[:10])], period=30)
        (self.tmp / "rec_c.nev").write_bytes(b"x")  # no continuous data: not a recording
        (self.tmp / "notes.txt").write_text("hi")

    def tearDown(self):
        remove_dir(self.tmp)

    def test_list_groups_files_by_name(self):
        recs = list_recordings(self.tmp)
        self.assertEqual([r.name for r in recs], ["rec_a", "rec_b"])
        a, b = recs
        self.assertEqual(a.describe(), "ns5 · nev · ccf")
        self.assertEqual(b.nsx, [2, 5])
        self.assertEqual(b.describe(), "ns2 + ns5")
        self.assertEqual(a.size_bytes, sum((self.tmp / f"rec_a{e}").stat().st_size for e in (".ns5", ".ccf", ".nev")))

    def test_one_recording_loads_like_a_folder_of_one(self):
        block = BlackrockReader().load_block(str(self.tmp), recordings=["rec_b"])
        self.assertEqual(block.name, "rec_b")
        self.assertEqual(sorted(block.streams), ["ns2", "ns5"])
        # rec_a.ccf belongs to rec_a: rec_b keeps its own header labels
        self.assertEqual(block.streams["ns5"].channel_labels, ["elec1", "elec2"])
        self.assertEqual(block.metadata["recordings"], ["rec_b"])

    def test_several_recordings_keep_their_own_labels(self):
        block = BlackrockReader().load_block(str(self.tmp), recordings=["rec_a", "rec_b"])
        self.assertEqual(block.name, self.tmp.name)
        self.assertEqual(sorted(block.streams), ["rec_a.ns5", "rec_b.ns2", "rec_b.ns5"])
        self.assertEqual(block.streams["rec_a.ns5"].channel_labels, ["M1-a", "M1-b"])
        self.assertEqual(block.streams["rec_b.ns5"].channel_labels, ["elec1", "elec2"])

    def test_default_loads_all(self):
        block = BlackrockReader().load_block(str(self.tmp))
        self.assertEqual(len(block.streams), 3)
        self.assertIsNone(block.metadata["recordings"])

    def test_a_name_without_nsx_fails(self):
        with self.assertRaises(ValueError) as cm:
            BlackrockReader().load_block(str(self.tmp), recordings=["rec_c"])
        self.assertIn("rec_c", str(cm.exception))

    def test_a_ccf_named_after_no_recording_is_used_when_it_is_the_only_one(self):
        (self.tmp / "settings.ccf").write_text(CCF_XML)
        block = BlackrockReader().load_block(str(self.tmp), recordings=["rec_b"])
        self.assertEqual(block.streams["ns5"].channel_labels, ["M1-a", "M1-b"])
        (self.tmp / "other.ccf").write_text(CCF_XML)  # two candidates: neither is used
        block = BlackrockReader().load_block(str(self.tmp), recordings=["rec_b"])
        self.assertEqual(block.streams["ns5"].channel_labels, ["elec1", "elec2"])


@unittest.skipUnless(NEO_AVAILABLE, "neo not installed")
class TestOpenCost(unittest.TestCase):
    """Files with a timestamp per sample (spec 3.0 PTP) are read in full when opened; others aren't."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.counts = np.random.default_rng(0).integers(-1000, 1000, size=(3000, 4), dtype=np.int16)
        write_nsx_30_ptp(self.tmp / "gemini.ns5", self.counts)
        write_nsx_23(self.tmp / "classic.ns5", [(0, self.counts)])

    def tearDown(self):
        remove_dir(self.tmp)

    def test_ptp_file_reads_like_any_other(self):
        reader = BlackrockReader()
        block = reader.load_block(str(self.tmp), recordings=["gemini"])
        self.assertEqual(block.streams["ns5"].num_samples, 3000)
        data, _ = reader.get_stream_data("ns5", [2], 0.0, 0.05)
        np.testing.assert_allclose(data[0], self.counts[:1500, 2] * 0.25e-6)

    def test_samples_from_the_header(self):
        self.assertEqual(ptp_samples(self.tmp / "gemini.ns5"), 3000)
        self.assertEqual(ptp_samples(self.tmp / "classic.ns5"), 0)
        self.assertEqual(ptp_samples(self.tmp / "missing.ns5"), 0)

    def test_cost(self):
        recs = {r.name: r for r in list_recordings(self.tmp)}
        classic = open_cost([recs["classic"]])
        self.assertEqual((classic.memory_bytes, classic.read_bytes, classic.n_timestamped),
                         (OPEN_BYTES_PER_RECORDING, 0, 0))
        both = open_cost([recs["classic"], recs["gemini"]])
        self.assertEqual(both.memory_bytes, 2 * OPEN_BYTES_PER_RECORDING + 3000 * PTP_BYTES_PER_SAMPLE)
        self.assertEqual(both.read_bytes, (self.tmp / "gemini.ns5").stat().st_size)
        self.assertEqual(both.n_timestamped, 1)


class TestCcfReader(unittest.TestCase):
    """Test .ccf parsing."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        remove_dir(self.tmp)

    def test_xml_ccf(self):
        path = self.tmp / "a.ccf"
        path.write_text(CCF_XML)

        ccf = read_ccf(str(path))

        self.assertIsNone(ccf["error"])
        self.assertEqual(ccf["format"], "xml")
        self.assertEqual(ccf["version"], "12")
        self.assertEqual([c["chan"] for c in ccf["channels"]], [1, 2])
        first = ccf["channels"][0]
        self.assertEqual(first["label"], "M1-a")
        self.assertEqual(first["fields"]["spike/threshold/level"], "-65")
        self.assertEqual(first["fields"]["scale/physcalin/anaunit"], "uV")
        # The nested filter label must not shadow the channel label
        self.assertEqual(first["fields"]["filterdesc/phyfiltin/label"], "Front End")

    def test_binary_ccf_reports_error(self):
        path = self.tmp / "old.ccf"
        path.write_bytes(b"cbCCF\x00\x01\x02" + bytes(200))

        ccf = read_ccf(str(path))

        self.assertEqual(ccf["format"], "binary")
        self.assertIn("binary", ccf["error"])
        self.assertEqual(ccf["channels"], [])

    def test_malformed_xml_reports_error(self):
        path = self.tmp / "bad.ccf"
        path.write_text("<CCF><ChanInfo>")

        ccf = read_ccf(str(path))

        self.assertIsNotNone(ccf["error"])


class TestChannelLabel(unittest.TestCase):
    """Test StreamState channel display names."""

    def test_label_formatting(self):
        state = StreamState("ns5", 3, 30000.0, 1.0, channel_labels=["elec1", "", "Ch 3"])
        self.assertEqual(state.channel_label(0), "Ch 1 (elec1)")
        self.assertEqual(state.channel_label(1), "Ch 2")
        self.assertEqual(state.channel_label(2), "Ch 3")
        self.assertEqual(state.channel_label(0, "Channel"), "Channel 1 (elec1)")

    def test_no_labels(self):
        state = StreamState("Wav1", 2, 24000.0, 1.0)
        self.assertEqual(state.channel_label(1), "Ch 2")


class TestReaderFactory(unittest.TestCase):
    """Test format detection."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        remove_dir(self.tmp)

    def test_tdt_folder(self):
        from tdt_io import TDTReader
        (self.tmp / "block.tev").write_bytes(b"")
        self.assertIsInstance(open_reader(str(self.tmp)), TDTReader)

    def test_unknown_folder(self):
        (self.tmp / "notes.txt").write_text("hi")
        with self.assertRaises(ValueError):
            open_reader(str(self.tmp))


if __name__ == "__main__":
    unittest.main()
