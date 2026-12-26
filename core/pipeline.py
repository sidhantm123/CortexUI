"""
A processing pipeline that can be saved from one recording and applied to others: the stream's
filters (CAR/CMR groups included), analog lines and their event detection per modality, blanking
per modality, and spike detection settings.

Channels are named by label (e.g. "elec1-10", "ainp2"), never by index: other recordings may order
or count them differently. A label a recording lacks is reported, and that part left out.
"""
import copy
import json
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from models.analog import AnalogAssignment, DetectionSettings
from models.blanking import BlankingSettings
from models.filter_config import FilterConfig, FilterType
from models.spikes import SpikeSettings

PIPELINE_FORMAT = "cortexui-pipeline"
PIPELINE_VERSION = 1
PIPELINE_SUFFIX = ".cortexpipeline.json"


def stream_kind(name: str) -> str:
    """The kind of a stream, the same across recordings: "rec_b.ns5" and "ns5_seg2" are "ns5"."""
    name = re.sub(r"_seg\d+$", "", name)
    return name.rsplit(".", 1)[-1]


def channel_keys(state) -> List[str]:
    """
    A name for each channel of a stream that is the same in another recording: its label, when
    every channel has a label of its own; else its 1-based position ("#5").
    """
    labels = [str(l).strip() for l in (state.channel_labels or [])]
    if len(labels) == state.num_channels and all(labels) and len(set(labels)) == len(labels):
        return labels
    return [f"#{i + 1}" for i in range(state.num_channels)]


@dataclass
class ModalityStep:
    """How one modality's events are found and blanked."""

    modality: str
    analog_stream: str  # stream kind of the analog line
    analog_channel: str  # its channel key (label)
    detection: DetectionSettings
    blanking: BlankingSettings
    blank: bool = True  # blanking was applied for this modality (a batch blanks only these)

    def to_dict(self) -> dict:
        blanking = self.blanking.to_dict()
        blanking.pop("excluded_trials", None)  # trial numbers differ per recording
        return {
            "modality": self.modality,
            "analog_stream": self.analog_stream,
            "analog_channel": self.analog_channel,
            "detection": self.detection.to_dict(),
            "blanking": blanking,
            "blank": self.blank,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ModalityStep":
        return cls(
            modality=data["modality"],
            analog_stream=data["analog_stream"],
            analog_channel=data["analog_channel"],
            detection=DetectionSettings.from_dict(data.get("detection", {})),
            blanking=BlankingSettings.from_dict(dict(data.get("blanking", {}), excluded_trials=[])),
            blank=bool(data.get("blank", True)),
        )


@dataclass
class Pipeline:
    stream: str  # stream kind the filters and spike detection apply to
    filters: List[dict] = field(default_factory=list)  # FilterConfig dicts; CAR/CMR groups as channel keys
    global_bypass: bool = False
    spikes: SpikeSettings = field(default_factory=SpikeSettings)
    modalities: List[ModalityStep] = field(default_factory=list)
    analog_channels: Optional[List[str]] = None  # the stream's analog list when edited by hand, else None
    made_from: str = ""  # the recording it was saved from (shown, not used)

    # ------------------------------------------------------------- files

    def to_dict(self) -> dict:
        from version import APP_VERSION
        spikes = self.spikes.to_dict()
        spikes.pop("show_everywhere", None)  # a display preference, not processing
        return {
            "format": PIPELINE_FORMAT,
            "version": PIPELINE_VERSION,
            "app_version": APP_VERSION,
            "made_from": self.made_from,
            "stream": self.stream,
            "analog_channels": self.analog_channels,
            "filters": self.filters,
            "global_bypass": self.global_bypass,
            "spike_settings": spikes,
            "modalities": [m.to_dict() for m in self.modalities],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Pipeline":
        if data.get("format") != PIPELINE_FORMAT:
            raise ValueError("This is not a CortexUI pipeline file.")
        if int(data.get("version", 0)) > PIPELINE_VERSION:
            raise ValueError("This pipeline was saved by a newer CortexUI; update to use it.")
        return cls(
            stream=data["stream"],
            filters=list(data.get("filters", [])),
            global_bypass=bool(data.get("global_bypass", False)),
            spikes=SpikeSettings.from_dict(data.get("spike_settings", {})),
            modalities=[ModalityStep.from_dict(m) for m in data.get("modalities", [])],
            analog_channels=data.get("analog_channels"),
            made_from=data.get("made_from", ""),
        )

    def save(self, path: str):
        """Write atomically (a failed save leaves the previous file)."""
        tmp = path + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(self.to_dict(), f, indent=2)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    @classmethod
    def load(cls, path: str) -> "Pipeline":
        with open(path) as f:
            return cls.from_dict(json.load(f))

    # ------------------------------------------------------------- from / to a recording

    @classmethod
    def from_app(cls, app_state, stream: str) -> "Pipeline":
        """The pipeline set up for this stream of the open recording."""
        state = app_state.stream_states[stream]
        keys = channel_keys(state)
        filters = []
        for f in state.filters:
            d = f.to_dict()
            d.pop("uid", None)
            if f.channel_groups:
                d["channel_groups"] = [[keys[c] for c in g] for g in f.channel_groups]
            filters.append(d)
        info = app_state.block.streams.get(stream) if app_state.block else None
        edited = info is not None and sorted(info.analog_channels) != sorted(state.analog_channels)
        modalities = []
        for a in app_state.analog_assignments.values():
            a_state = app_state.stream_states.get(a.stream)
            if a_state is None:
                continue
            modalities.append(ModalityStep(
                modality=a.modality,
                analog_stream=stream_kind(a.stream),
                analog_channel=channel_keys(a_state)[a.channel],
                detection=copy.deepcopy(a.settings),
                blanking=_without_trial_choices(app_state.get_blanking_settings(a.modality)),
                blank=a.modality in app_state.blanking_results,
            ))
        return cls(
            stream=stream_kind(stream),
            filters=filters,
            global_bypass=state.global_bypass,
            spikes=copy.deepcopy(state.spike_settings),
            modalities=modalities,
            analog_channels=[keys[c] for c in state.analog_channels] if edited else None,
            made_from=app_state.block.name if app_state.block else "",
        )

    def target_stream(self, app_state, preferred: Optional[str] = None) -> Optional[str]:
        """The stream of the open recording this pipeline applies to: preferred if it is of the right kind."""
        streams = list(app_state.stream_states)
        if preferred in streams and stream_kind(preferred) == self.stream:
            return preferred
        return next((s for s in streams if stream_kind(s) == self.stream), None)

    def apply(self, app_state, stream: str) -> List[str]:
        """
        Set this pipeline up on a stream of the open recording; returns what couldn't be applied.
        Replaces the stream's filters, its analog assignments and their blanking and spike settings;
        events of an assignment that changes are dropped (detect events again).
        """
        problems: List[str] = []
        state = app_state.stream_states[stream]
        index = {k: i for i, k in enumerate(channel_keys(state))}
        if stream_kind(stream) != self.stream:
            problems.append(f"The pipeline was made for {self.stream} streams; applied to {stream}.")

        if self.analog_channels is not None:
            found = [index[k] for k in self.analog_channels if k in index]
            missing = [k for k in self.analog_channels if k not in index]
            if missing:
                problems.append(f"Analog list: {_names(missing)} not in this recording.")
            app_state.set_analog_channels(stream, found)

        analog = set(state.analog_channels)
        neural = [c for c in range(state.num_channels) if c not in analog]
        filters = []
        for d in self.filters:
            d = dict(d)
            kind = d.get("filter_type")
            if kind in (FilterType.CAR.value, FilterType.CMR.value):
                groups, missing = [], set()
                for g in d.get("channel_groups") or []:
                    chans = [index[k] for k in g if k in index and index[k] not in analog]
                    missing.update(k for k in g if k not in index)
                    if len(chans) >= 2:
                        groups.append(chans)
                if missing:
                    problems.append(f"{kind.upper()}: {_names(sorted(missing))} not in this recording.")
                if not groups:
                    problems.append(f"{kind.upper()} left out: no group of 2 or more electrodes is in this recording.")
                    continue
                grouped = {c for g in groups for c in g}
                left = [c for c in neural if c not in grouped]
                if left:
                    problems.append(f"{kind.upper()}: {len(left)} electrode{'s' if len(left) != 1 else ''} of this "
                                    "recording are in no group (not re-referenced).")
                d["channel_groups"] = groups
            try:
                filters.append(FilterConfig.from_dict(d))
            except (KeyError, TypeError, ValueError) as e:
                problems.append(f"A {kind or '?'} filter couldn't be used ({e}).")
        state.filters = filters
        state.global_bypass = self.global_bypass

        show = state.spike_settings.show_everywhere
        state.spike_settings = copy.deepcopy(self.spikes)
        state.spike_settings.show_everywhere = show

        wanted: Dict[tuple, AnalogAssignment] = {}
        for m in self.modalities:
            a_stream = (stream if stream_kind(stream) == m.analog_stream
                        else next((s for s in app_state.stream_states if stream_kind(s) == m.analog_stream), None))
            if a_stream is None:
                problems.append(f"{m.modality}: no {m.analog_stream} stream in this recording.")
                continue
            a_state = app_state.stream_states[a_stream]
            a_index = {k: i for i, k in enumerate(channel_keys(a_state))}
            ch = a_index.get(m.analog_channel)
            if ch is None:
                problems.append(f"{m.modality}: analog line {m.analog_channel} not in this recording.")
                continue
            if ch not in a_state.analog_channels:
                app_state.set_analog_channels(a_stream, sorted(set(a_state.analog_channels) | {ch}))
            wanted[(a_stream, ch)] = AnalogAssignment(a_stream, ch, m.modality, copy.deepcopy(m.detection))
            app_state.blanking_settings[m.modality] = _without_trial_choices(m.blanking)

        for key in list(app_state.analog_assignments):
            new = wanted.get(key)
            old = app_state.analog_assignments[key]
            if new is None or new.modality != old.modality or new.settings != old.settings:
                app_state.set_assignment(*key, None)  # drops its events
        for key, a in wanted.items():
            app_state.set_assignment(*key, a)
        app_state.mark_blanking_stale()
        app_state.mark_spikes_stale(stream)
        return problems


def _without_trial_choices(settings: BlankingSettings) -> BlankingSettings:
    """A copy that blanks every trial: trial numbers differ from one recording to the next."""
    settings = copy.deepcopy(settings)
    settings.excluded_trials = []
    return settings


def _names(keys: List[str], most: int = 5) -> str:
    shown = ", ".join(keys[:most])
    return shown + (f" and {len(keys) - most} more" if len(keys) > most else "")
