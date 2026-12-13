"""Blackrock (.nsX) file reading with windowed loading support."""
import os
import struct
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple
import numpy as np

from models.analog import is_analog_label
from models.recording import StreamInfo, RecordingBlock
from .ccf_reader import read_ccf, ccf_labels, find_ccf

try:
    from neo.rawio import BlackrockRawIO
    NEO_AVAILABLE = True
except ImportError:
    NEO_AVAILABLE = False


# Multipliers that convert Blackrock's per-channel units to volts
_UNIT_TO_VOLTS = {"uv": 1e-6, "µv": 1e-6, "μv": 1e-6, "mv": 1e-3, "v": 1.0, "nv": 1e-9}

# Timestamp gaps larger than this split a recording into separate segments
# (only applies to PTP-timestamped files; older files mark pauses explicitly)
GAP_TOLERANCE_MS = 1.0


NSX_EXTENSIONS = {f".ns{i}" for i in range(1, 7)}


# What opening a recording costs (neo 0.14.5, measured on REF and synthetic files; CLAUDE.md §1
# item 48). Samples are never read at open, so a recording keeps ~1.5 MB once open, whatever its
# size. Files with a timestamp per sample (spec 3.0 PTP, Gemini systems) are read in full while
# opening and need ~17 bytes per sample meanwhile; that is freed before the next file opens, so the
# largest such file sets the peak.
OPEN_BYTES_PER_RECORDING = 2_000_000
PTP_BYTES_PER_SAMPLE = 20


@dataclass
class RecordingFiles:
    """One recording in a folder: the files that share its name (x.ns5, x.ns2, x.nev, x.ccf)."""

    name: str
    nsx: List[int]  # the .nsX numbers present, ascending
    has_nev: bool
    has_ccf: bool
    size_bytes: int  # all of its files
    folder: str = ""

    def describe(self) -> str:
        """'ns2 + ns5 · nev · ccf'"""
        parts = [" + ".join(f"ns{n}" for n in self.nsx)]
        parts += [ext for ext, present in (("nev", self.has_nev), ("ccf", self.has_ccf)) if present]
        return " · ".join(parts)


def list_recordings(folder_path) -> List[RecordingFiles]:
    """
    The recordings in a folder, by name: files that differ only in extension are one recording.
    Only names with at least one .nsX file count (a .nev or .ccf alone has no continuous data).
    """
    by_name: Dict[str, List[Path]] = defaultdict(list)
    for f in Path(folder_path).iterdir():
        if f.suffix.lower() in NSX_EXTENSIONS | {".nev", ".ccf"} and f.is_file():
            by_name[f.stem].append(f)
    recordings = []
    for name in sorted(by_name):
        files = by_name[name]
        nsx = sorted(int(f.suffix[-1]) for f in files if f.suffix.lower() in NSX_EXTENSIONS)
        if not nsx:
            continue
        suffixes = {f.suffix.lower() for f in files}
        recordings.append(RecordingFiles(
            name, nsx, ".nev" in suffixes, ".ccf" in suffixes, sum(f.stat().st_size for f in files),
            str(folder_path),
        ))
    return recordings


@dataclass
class OpenCost:
    """What opening some recordings takes: memory at the peak, and bytes read from disk first."""

    memory_bytes: int
    read_bytes: int  # files with a timestamp per sample, read in full
    n_timestamped: int  # recordings with such a file


def ptp_samples(path) -> int:
    """
    Samples in an .nsX file with a timestamp per sample (spec 3.0 PTP: nanosecond timestamp
    resolution, one packet per sample), else 0. From its first 314 bytes: bytes_in_headers @10,
    timestamp_resolution @290, channel_count @310 (as neo tells PTP files apart).
    """
    try:
        with open(path, "rb") as f:
            head = f.read(314)
        size = os.path.getsize(path)
    except OSError:
        return 0
    if len(head) < 314 or head[:8] not in (b"NEURALCD", b"BRSMPGRP"):
        return 0
    header_bytes, = struct.unpack_from("<I", head, 10)
    resolution, = struct.unpack_from("<I", head, 290)
    channels, = struct.unpack_from("<I", head, 310)
    if resolution != 1_000_000_000:
        return 0
    return max(0, size - header_bytes) // (13 + 2 * channels)  # reserved u1, timestamp u8, count u4, samples


def open_cost(recordings: Sequence[RecordingFiles]) -> OpenCost:
    """What opening these recordings (one after another, as load_block does) takes."""
    peak, read, timestamped = 0, 0, 0
    for rec in recordings:
        paths = [Path(rec.folder) / f"{rec.name}.ns{nb}" for nb in rec.nsx]
        samples = [ptp_samples(p) for p in paths]
        if any(samples):
            timestamped += 1
        for path, n in zip(paths, samples):
            if n:
                peak = max(peak, n * PTP_BYTES_PER_SAMPLE)
                read += path.stat().st_size
    return OpenCost(OPEN_BYTES_PER_RECORDING * len(recordings) + peak, read, timestamped)


# Direct reads go through the file in blocks of about this many bytes (all channels of a
# block are read, then the requested ones kept), so temporaries stay small
_READ_BLOCK_BYTES = 16 * 1024 * 1024


class _NsxStream:
    """One continuous segment of one .nsX file."""

    def __init__(self, rawio, seg_index: int, sample_rate: float, num_samples: int, to_volts: np.ndarray,
                 nsx_nb: int):
        self.rawio = rawio
        self.seg_index = seg_index
        self.sample_rate = sample_rate
        self.num_samples = num_samples
        self.to_volts = to_volts
        self.nsx_nb = nsx_nb
        self._layout = None  # (filename, byte offset of sample 0, bytes per sample row), or False

    def file_layout(self):
        """
        Where this segment's samples sit in the file, when they are one plain block of int16
        rows (samples x all channels): (filename, offset, row_bytes). None otherwise (e.g.
        per-sample timestamped files), in which case neo's memory map is used.

        Reading that block with ordinary file reads is ~7x faster on a cold disk than
        neo's memory map (which takes a page fault per 16 KB): the reference recording, 20 s of one channel,
        1.16 s → 0.16 s.
        """
        if self._layout is None:
            self._layout = False
            try:
                arr = self.rawio.nsx_datas[self.nsx_nb][self.seg_index]
                mm = arr
                while mm is not None and not isinstance(mm, np.memmap):
                    mm = getattr(mm, "base", None)
                if (
                    mm is not None and mm.filename
                    and arr.dtype == np.dtype("<i2") and arr.ndim == 2
                    and arr.strides == (arr.shape[1] * 2, 2)
                ):
                    offset = mm.offset + (arr.__array_interface__["data"][0] - mm.__array_interface__["data"][0])
                    self._layout = (str(mm.filename), int(offset), arr.shape[1] * 2)
            except Exception:
                self._layout = False
        return self._layout or None

    def read_counts(self, i_start: int, i_stop: int, channels: List[int]) -> np.ndarray:
        """Raw int16 samples [i_start, i_stop) x channels, read straight from the file."""
        filename, offset, row_bytes = self.file_layout()
        n_all = row_bytes // 2
        n = i_stop - i_start
        out = np.empty((n, len(channels)), dtype=np.int16)
        cols = np.asarray(channels)
        block = max(1, _READ_BLOCK_BYTES // row_bytes)
        with open(filename, "rb") as f:
            f.seek(offset + i_start * row_bytes)
            for a in range(0, n, block):
                b = min(n, a + block)
                rows = np.fromfile(f, dtype="<i2", count=(b - a) * n_all)
                got = rows.size // n_all
                out[a: a + got] = rows[: got * n_all].reshape(got, n_all)[:, cols]
                if got < b - a:  # file shorter than its header says
                    return out[: a + got]
        return out


class BlackrockReader:
    """Reader for Blackrock continuous (.ns1-.ns6) recordings with windowed loading."""

    NSX_EXTENSIONS = NSX_EXTENSIONS

    def __init__(self):
        self._block_path: Optional[str] = None
        self._block_info: Optional[RecordingBlock] = None
        self._streams: Dict[str, _NsxStream] = {}

    @staticmethod
    def is_blackrock_folder(folder_path: str) -> bool:
        """Check if folder contains Blackrock continuous data files."""
        folder = Path(folder_path)
        if not folder.is_dir():
            return False

        return any(
            f.suffix.lower() in BlackrockReader.NSX_EXTENSIONS for f in folder.iterdir()
        )

    def load_block(self, folder_path: str, headers_only: bool = True,
                   recordings: Optional[Sequence[str]] = None) -> RecordingBlock:
        """
        Load the recordings in a folder: the named ones (a recording is the files sharing a
        name, see list_recordings), or all of them when recordings is None.

        Data is memory-mapped, so headers_only is accepted for interface
        compatibility with TDTReader but has no effect.

        Each .nsX file becomes a stream named "ns5", or "<basename>.ns5" when
        several recordings are loaded. Recordings with pauses are split into one
        stream per segment ("ns5_seg2"). Each recording takes its channel labels
        from its own .ccf (find_ccf).

        A .ccf or .nsX file that can't be read is skipped and described in
        metadata["notes"]; the folder fails only when no .nsX file is readable.

        Raises:
            ImportError: If neo package not available
            FileNotFoundError: If folder doesn't exist
            ValueError: If no readable .nsX data found
        """
        if not NEO_AVAILABLE:
            raise ImportError(
                "neo package not installed. Install with: pip install neo"
            )

        folder = Path(folder_path)
        if not folder.exists():
            raise FileNotFoundError(f"Folder not found: {folder_path}")

        self.close()

        # The .nsX numbers of each recording to load: {"rec001": [2, 5], ...}
        everything = list_recordings(folder)
        found = everything
        if recordings is not None:
            missing = sorted(set(recordings) - {r.name for r in everything})
            if missing:
                raise ValueError(f"No .ns1-.ns6 file named {', '.join(missing)} in {folder}.")
            found = [r for r in everything if r.name in set(recordings)]
        nsx_by_base: Dict[str, List[int]] = {r.name: r.nsx for r in found}

        if not nsx_by_base:
            raise ValueError("No .ns1-.ns6 files found in folder.")

        multiple_bases = len(nsx_by_base) > 1
        main_base = next(iter(nsx_by_base))
        all_names = [r.name for r in everything]

        notes: List[str] = []  # files that could not be used (shown after Open)
        main_ccf = None

        streams: Dict[str, StreamInfo] = {}
        t_starts: List[float] = []
        t_stops: List[float] = []

        for base, nsx_numbers in nsx_by_base.items():
            # Channel labels from the recording's .ccf override the .nsX header labels
            ccf_path = find_ccf(folder, base, [n for n in all_names if n != base])
            ccf = None
            if ccf_path:
                try:
                    ccf = read_ccf(str(ccf_path))
                except Exception as e:
                    notes.append(f"{ccf_path.name} could not be read ({e}); channel labels come from the .nsX headers.")
            if base == main_base:
                main_ccf = ccf
            ccf_label_map = ccf_labels(ccf) if ccf else {}

            # Highest nsX first so the raw/broadband stream (ns5/ns6) is selected by default
            for nb in sorted(nsx_numbers, reverse=True):
                file_label = f"{base}.ns{nb}"
                try:
                    rawio = BlackrockRawIO(
                        filename=str(folder / base),
                        nsx_to_load=[nb],
                        load_nev=False,
                        gap_tolerance_ms=GAP_TOLERANCE_MS,
                    )
                    _only_nsx(rawio, nb)
                    rawio.parse_header()
                except Exception as e:
                    notes.append(f"{file_label} could not be read and was skipped ({e}).")
                    continue

                if rawio.signal_streams_count() == 0:
                    continue

                channels = rawio.header["signal_channels"]
                labels = [
                    ccf_label_map.get(_int_or_none(ch_id), name) or name
                    for name, ch_id in zip(channels["name"], channels["id"])
                ]
                analog = [
                    i for i, (label, ch_id) in enumerate(zip(labels, channels["id"]))
                    if is_analog_label(label, _int_or_none(ch_id))
                ]
                to_volts = np.array(
                    [_UNIT_TO_VOLTS.get(str(u).strip().lower(), 1.0) for u in channels["units"]]
                )
                fs = float(rawio.get_signal_sampling_rate(0))
                stream_base = file_label if multiple_bases else f"ns{nb}"
                n_segments = rawio.segment_count(0)

                for seg in range(n_segments):
                    n_samples = int(rawio.get_signal_size(0, seg, 0))
                    if n_samples < 1:
                        continue

                    name = stream_base if n_segments == 1 else f"{stream_base}_seg{seg + 1}"
                    self._streams[name] = _NsxStream(rawio, seg, fs, n_samples, to_volts, nb)

                    duration = n_samples / fs
                    t_start = float(rawio.get_signal_t_start(0, seg, 0))
                    t_starts.append(t_start)
                    t_stops.append(t_start + duration)

                    streams[name] = StreamInfo(
                        name=name,
                        num_channels=len(channels),
                        sample_rate=fs,
                        duration=duration,
                        num_samples=n_samples,
                        dtype="int16",
                        channel_labels=list(labels),
                        analog_channels=list(analog),
                    )

        if not streams:
            raise ValueError(
                "No continuous data found in the .nsX files. "
                "Ensure the folder contains valid Blackrock recording data."
                + ("\n\n" + "\n".join(notes) if notes else "")
            )

        start_time = min(t_starts)
        stop_time = max(t_stops)

        self._block_path = str(folder)
        self._block_info = RecordingBlock(
            path=str(folder),
            name=folder.name if multiple_bases else main_base,
            start_time=start_time,
            stop_time=stop_time,
            duration=max(s.duration for s in streams.values()),
            streams=streams,
            source="blackrock",
            metadata={
                "ccf": main_ccf,
                "files": [f"{b}.ns{nb}" for b, nbs in nsx_by_base.items() for nb in nbs],
                "notes": notes,
                "recordings": list(recordings) if recordings is not None else None,  # None: all
            },
        )

        return self._block_info

    def get_stream_data(
        self,
        stream_name: str,
        channels: Optional[List[int]] = None,
        start_time: Optional[float] = None,
        end_time: Optional[float] = None,
        dtype=np.float64,
    ) -> Tuple[np.ndarray, np.ndarray]:
        """
        Get stream data for specified channels and time range.

        Args:
            stream_name: Name of the stream
            channels: List of channel indices (0-based). None = all channels.
            start_time: Start time in seconds from the stream start. None = beginning.
            end_time: End time in seconds. None = end.
            dtype: float64 (default) or float32 (plot buffers: half the memory; the
                   int16 samples are still represented exactly enough).

        Returns:
            Tuple of (data, time_axis) where:
                data: ndarray of shape (n_channels, n_samples), in volts
                time_axis: ndarray of time values in seconds
        """
        if self._block_path is None:
            raise ValueError("No block loaded. Call load_block first.")

        if stream_name not in self._streams:
            raise ValueError(f"Stream '{stream_name}' not found in block")

        stream = self._streams[stream_name]
        fs = stream.sample_rate
        n_channels = len(stream.to_volts)

        if start_time is None:
            start_time = 0.0
        if end_time is None:
            end_time = stream.num_samples / fs

        i_start = min(max(0, _sample_index(start_time, fs)), stream.num_samples)
        i_stop = min(max(i_start, _sample_index(end_time, fs)), stream.num_samples)

        if channels is None:
            valid_channels = list(range(n_channels))
        else:
            valid_channels = [c for c in channels if 0 <= c < n_channels]
            if not valid_channels:
                raise ValueError(f"No valid channels in selection: {channels}")

        try:
            if stream.file_layout() is not None:
                raw = stream.read_counts(i_start, i_stop, valid_channels)
            else:
                raw = stream.rawio.get_analogsignal_chunk(
                    block_index=0,
                    seg_index=stream.seg_index,
                    i_start=i_start,
                    i_stop=i_stop,
                    stream_index=0,
                    channel_indexes=valid_channels,
                )
            data = stream.rawio.rescale_signal_raw_to_float(
                raw, dtype=np.dtype(dtype).name, stream_index=0, channel_indexes=valid_channels
            )
        except Exception as e:
            raise ValueError(f"Failed to read stream data: {e}")

        # neo returns a fresh float64 (samples, channels) array in the file's units; scale it
        # in place, then make the (channels, samples) transpose contiguous (one copy, not two)
        data *= stream.to_volts[valid_channels]
        data = np.ascontiguousarray(data.T)
        time_axis = (i_start + np.arange(data.shape[1])) / fs

        return data, time_axis

    def get_block_info(self) -> Optional[RecordingBlock]:
        """Return current block info."""
        return self._block_info

    def close(self):
        """Release file handles and clear cached data."""
        self._streams.clear()
        self._block_path = None
        self._block_info = None


def _only_nsx(rawio, nb: int):
    """
    Make neo parse only the .nsX file being opened. Its parse_header() reads the headers and
    data packets of every .nsX of the recording whatever nsx_to_load says, so one damaged file
    made all of them unreadable (and each was parsed once per stream). Uses neo 0.14 internals
    (set in __init__), left alone if they are missing.
    """
    if isinstance(getattr(rawio, "_avail_nsx", None), list) and isinstance(getattr(rawio, "_avail_files", None), dict):
        rawio._avail_nsx = [nb]
        for ext in rawio._avail_files:
            if ext.startswith("ns") and ext != f"ns{nb}":
                rawio._avail_files[ext] = False


def _sample_index(t: float, fs: float) -> int:
    """First sample at or after time t: floor(t * fs), allowing for rounding in t (n / fs * fs
    can come out just below n). Callers that pass (i + 0.5) / fs get exactly i."""
    return int(np.floor(t * fs + 1e-6))


def _int_or_none(value) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
