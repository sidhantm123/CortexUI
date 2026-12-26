"""
Results files: what spike detection found on one stream of a recording (spike times, events,
blanking, sigma, the pipeline used), saved so they can be viewed later without the raw data.

One `.cortexresults.npz` per recording: the spike samples as arrays, everything else as one JSON
document. Opening one gives a results-only AppState: its reader holds no samples.
"""
import json
import os
from datetime import datetime
from typing import Dict, List, Optional

import numpy as np

from models import StreamState
from models.analog import AnalogAssignment, StimEvent
from models.blanking import BlankingSettings, BlankResult
from models.recording import RecordingBlock, StreamInfo
from models.spikes import SpikeResult

RESULTS_FORMAT = "cortexui-results"
RESULTS_VERSION = 1
RESULTS_SUFFIX = ".cortexresults.npz"
RAW_NOT_LOADED = "Raw data not loaded: these are saved results."


class ResultsOnlyReader:
    """Stands in for a reader when only results are open: there are no samples to read."""

    def get_stream_data(self, *args, **kwargs):
        raise ValueError(RAW_NOT_LOADED)

    def close(self):
        pass


def source_files(block: RecordingBlock) -> List[dict]:
    """The recording's data files with size and modification time (to tell when results are out of date)."""
    folder = block.path
    names = (block.metadata or {}).get("files") or []
    files = []
    for name in names:
        path = os.path.join(folder, name)
        try:
            st = os.stat(path)
            files.append({"name": name, "size": st.st_size, "mtime": st.st_mtime})
        except OSError:
            files.append({"name": name, "size": None, "mtime": None})
    return files


def save_results(path: str, app_state, stream: str, outputs: Optional[Dict[str, List[str]]] = None,
                 pipeline: Optional[dict] = None):
    """
    Write the stream's detection (it must exist) with everything needed to view it. outputs:
    modality -> plots to show ("raster", "psth"); pipeline: the pipeline dict used (default: the
    open setup's). Written to a temporary file first.
    """
    from core.pipeline import Pipeline
    from version import APP_VERSION

    block = app_state.block
    state = app_state.stream_states[stream]
    res = app_state.spike_results[stream]
    info = block.streams[stream]
    channels = list(res.channels)
    samples = [np.rint(np.asarray(res.times.get(c, ())) * res.fs).astype(np.int64) for c in channels]
    offsets = np.concatenate([[0], np.cumsum([len(s) for s in samples])]).astype(np.int64)
    spike = res.to_dict()
    spike.pop("samples")
    meta = {
        "format": RESULTS_FORMAT,
        "version": RESULTS_VERSION,
        "app_version": APP_VERSION,
        "created": datetime.now().isoformat(timespec="seconds"),
        "recording": {
            "name": block.name,
            "path": block.path,
            "source": block.source,
            "recordings": (block.metadata or {}).get("recordings"),
            "files": source_files(block),
            "duration": block.duration,
        },
        "stream": {
            "name": stream,
            "num_channels": info.num_channels,
            "sample_rate": info.sample_rate,
            "duration": info.duration,
            "num_samples": info.num_samples,
            "dtype": info.dtype,
            "channel_labels": info.channel_labels,
            "analog_channels": info.analog_channels,
        },
        "stream_state": state.to_dict(),
        "spikes": spike,
        "events": [e.to_dict() for e in app_state.events],
        "analog_assignments": [a.to_dict() for a in app_state.analog_assignments.values()],
        "custom_modalities": list(app_state.custom_modalities),
        "blanking_settings": {m: b.to_dict() for m, b in app_state.blanking_settings.items()},
        "blanking_results": [r.to_dict() for r in app_state.active_blanking(stream)],
        "pipeline": pipeline if pipeline is not None else Pipeline.from_app(app_state, stream).to_dict(),
        "outputs": outputs or {},
    }
    tmp = path + ".tmp.npz"  # np.savez adds .npz to names without it
    try:
        np.savez_compressed(
            tmp,
            meta=np.array(json.dumps(meta)),
            spike_channels=np.asarray(channels, dtype=np.int32),
            spike_offsets=offsets,
            spike_samples=np.concatenate(samples) if samples else np.zeros(0, np.int64),
        )
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def read_meta(path: str) -> dict:
    """The JSON part of a results file (checked to be one)."""
    with np.load(path, allow_pickle=False) as data:
        meta = json.loads(str(data["meta"]))
    if meta.get("format") != RESULTS_FORMAT:
        raise ValueError("This is not a CortexUI results file.")
    if int(meta.get("version", 0)) > RESULTS_VERSION:
        raise ValueError("These results were saved by a newer CortexUI; update to open them.")
    return meta


def load_results(path: str, app_state) -> dict:
    """
    Replace app_state with a results-only recording from a results file; returns its JSON
    part. Everything is read and checked first, so a file that can't be used changes nothing.
    """
    meta = read_meta(path)
    with np.load(path, allow_pickle=False) as data:
        channels = data["spike_channels"].tolist()
        offsets = data["spike_offsets"]
        samples = data["spike_samples"]
    spike = dict(meta["spikes"], samples={})
    result = SpikeResult.from_dict(spike)
    result.times = {c: samples[offsets[i]:offsets[i + 1]] / result.fs for i, c in enumerate(channels)}
    s = meta["stream"]
    info = StreamInfo(s["name"], s["num_channels"], s["sample_rate"], s["duration"], s["num_samples"],
                      s["dtype"], s["channel_labels"], list(s["analog_channels"]))
    rec = meta["recording"]
    block = RecordingBlock(
        path=rec["path"], name=rec["name"], start_time=0.0, stop_time=rec["duration"], duration=rec["duration"],
        streams={info.name: info}, source="results",
        metadata={"recordings": rec.get("recordings"), "files": [f["name"] for f in rec.get("files", [])],
                  "results_path": path, "raw_source": rec.get("source"), "notes": []},
    )
    state = StreamState(info.name, info.num_channels, info.sample_rate, info.duration,
                        channel_labels=info.channel_labels, analog_channels=list(info.analog_channels))
    saved = StreamState.from_dict(meta["stream_state"])
    state.set_analog_channels(saved.analog_channels)
    state.channel_mode, state.selected_channel = saved.channel_mode, saved.selected_channel
    state.overlay_channels = saved.overlay_channels
    state.filters, state.spike_settings = saved.filters, saved.spike_settings
    state.trial_modality, state.trial_pre_s = saved.trial_modality, saved.trial_pre_s
    state.trial_post_s, state.trial_bin_ms = saved.trial_post_s, saved.trial_bin_ms
    events = [StimEvent.from_dict(d) for d in meta["events"]]
    assignments = [AnalogAssignment.from_dict(d) for d in meta["analog_assignments"]]
    blanking = {m: BlankingSettings.from_dict(d) for m, d in meta["blanking_settings"].items()}
    blank_results = [BlankResult.from_dict(d) for d in meta["blanking_results"]]

    probe = app_state.probe
    app_state.close()
    app_state.reader, app_state.block, app_state.probe = ResultsOnlyReader(), block, probe
    app_state.stream_states[info.name] = state
    app_state.current_stream = info.name
    app_state.custom_modalities = list(meta.get("custom_modalities", []))
    app_state.analog_assignments = {(a.stream, a.channel): a for a in assignments}
    app_state.events = events
    app_state.blanking_settings = blanking
    app_state.blanking_results = {r.modality: r for r in blank_results}
    app_state.spike_results = {info.name: result}
    return meta


def is_results_only(app_state) -> bool:
    return isinstance(app_state.reader, ResultsOnlyReader)


def results_up_to_date(path: str, block: RecordingBlock, pipeline: dict) -> bool:
    """A results file made from these same files with this same pipeline (a batch can skip the recording)."""
    try:
        meta = read_meta(path)
    except Exception:
        return False
    saved = dict(meta.get("pipeline") or {})
    wanted = dict(pipeline)
    for d in (saved, wanted):
        d.pop("app_version", None)
        d.pop("made_from", None)
    return saved == wanted and meta["recording"].get("files") == source_files(block)
