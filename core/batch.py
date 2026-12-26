"""
Batch runs: one pipeline over many recordings, one recording at a time (memory), each saved as a
results file. A recording that fails is recorded and the run goes on; one whose results are up to
date (same files, same pipeline) is skipped. Every run writes batch-summary.csv and appends to
batch-log.txt in the output folder.

The steps are the app's own: the pipeline is set up on the recording (core.pipeline), events are
detected and blanking computed with the same workers the window uses (run here, synchronously,
in the batch's thread), then spikes with sigma from clean stretches (core.spike_detect).
"""
import copy
import csv
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from blackrock_io import BlackrockReader, list_recordings
from core.app_state import AppState
from core.pipeline import Pipeline
from core.results import RESULTS_SUFFIX, results_up_to_date, save_results
from models.analog import number_events
from models.blanking import ADVANCED
from models.spikes import SIGMA_CLEAN
from tdt_io import TDTReader

SUMMARY_NAME = "batch-summary.csv"
LOG_NAME = "batch-log.txt"
BLACKROCK_FILES = BlackrockReader.NSX_EXTENSIONS | {".nev", ".ccf"}

DONE, SKIPPED, FAILED, CANCELLED = "done", "up to date", "failed", "cancelled"


@dataclass(frozen=True)
class BatchItem:
    folder: str
    name: Optional[str]  # a Blackrock recording (files sharing this name); None = the whole folder (TDT block)

    def label(self) -> str:
        return self.name or os.path.basename(os.path.normpath(self.folder))


@dataclass
class BatchOutcome:
    item: BatchItem
    status: str
    results_path: str = ""
    events: Dict[str, int] = field(default_factory=dict)
    spikes: int = 0
    sigma_median_uv: float = float("nan")
    problems: List[str] = field(default_factory=list)
    seconds: float = 0.0


class Cancelled(Exception):
    pass


def items_from_paths(paths: Sequence[str]) -> Tuple[List[BatchItem], List[str]]:
    """
    The recordings for chosen files and folders: a Blackrock file adds the recording of its name
    (every file sharing it), a folder every recording in it, a TDT file or folder its block.
    Returns (recordings, without duplicates; notes about paths that hold none).
    """
    items: List[BatchItem] = []
    notes: List[str] = []

    def add(item):
        if item not in items:
            items.append(item)

    for path in paths:
        path = os.path.normpath(path)
        name = os.path.basename(path)
        if os.path.isdir(path):
            if BlackrockReader.is_blackrock_folder(path):
                for rec in list_recordings(path):
                    add(BatchItem(path, rec.name))
            elif any(os.path.splitext(f)[1].lower() in TDTReader.TDT_EXTENSIONS for f in os.listdir(path)):
                add(BatchItem(path, None))
            else:
                notes.append(f"{name}: no recording in this folder.")
            continue
        folder, suffix = os.path.dirname(path), os.path.splitext(path)[1].lower()
        stem = os.path.splitext(name)[0]
        if suffix in BLACKROCK_FILES:
            if any(r.name == stem for r in list_recordings(folder)):
                add(BatchItem(folder, stem))
            else:
                notes.append(f"{name}: no .ns1–.ns6 file named {stem} next to it.")
        elif suffix in TDTReader.TDT_EXTENSIONS:
            add(BatchItem(folder, None))
        else:
            notes.append(f"{name}: not a recording file.")
    return items, notes


def results_path(item: BatchItem, out_dir: str) -> str:
    return os.path.join(out_dir, item.label() + RESULTS_SUFFIX)


def processing_text(blank_results, filters) -> str:
    """The same description the window gives a detection."""
    return "; ".join(filter(None, [
        ("Blanking: " + ", ".join(r.modality for r in blank_results)) if blank_results else "",
        ("Filters: " + ", ".join(f.get_display_name() for f in filters)) if filters else "",
    ])) or "raw (no blanking, no filters)"


class BatchRun:
    """
    Runs on whatever thread calls run(); cancel() may come from another (it reaches the step
    under way, which stops within a chunk).
    """

    def __init__(self, items: Sequence[BatchItem], pipeline: Pipeline, out_dir: str,
                 outputs: Optional[Dict[str, List[str]]] = None):
        self.items = list(items)
        self.pipeline = pipeline
        self.out_dir = out_dir
        self.outputs = outputs or {}
        self._cancelled = False
        self._step = None  # the worker under way

    def cancel(self):
        self._cancelled = True
        step = self._step
        if step is not None:
            step.cancel()

    def is_cancelled(self) -> bool:
        return self._cancelled

    # ------------------------------------------------------------- running

    def run(self, progress: Optional[Callable[[int, str, int], None]] = None,
            item_done: Optional[Callable[[BatchOutcome], None]] = None) -> List[BatchOutcome]:
        """
        progress(index, stage, percent) as it goes; item_done(outcome) after each recording.
        Returns one outcome per recording (the ones not reached after Cancel: cancelled).
        """
        os.makedirs(self.out_dir, exist_ok=True)
        outcomes: List[BatchOutcome] = []
        self._log(f"Batch of {len(self.items)} recordings, pipeline for {self.pipeline.stream}"
                  f" (made from {self.pipeline.made_from or '?'})")
        for index, item in enumerate(self.items):
            if self._cancelled:
                outcome = BatchOutcome(item, CANCELLED)
            else:
                started = time.monotonic()
                try:
                    outcome = self._run_item(item, lambda stage, p: progress and progress(index, stage, p))
                except Cancelled:
                    outcome = BatchOutcome(item, CANCELLED)
                except Exception as e:  # recorded; the batch goes on
                    outcome = BatchOutcome(item, FAILED, problems=[str(e)])
                outcome.seconds = time.monotonic() - started
                self._log(f"{item.label()}: {outcome.status}" + (f" — {'; '.join(outcome.problems)}"
                                                                 if outcome.problems else ""))
            outcomes.append(outcome)
            if item_done is not None:
                item_done(outcome)
        self.write_summary(outcomes)
        return outcomes

    def _run_item(self, item: BatchItem, report: Callable[[str, int], None]) -> BatchOutcome:
        from core.spike_detect import run_detection
        from core.workers import BlankingWorker, EventDetectWorker
        from dsp.blanking import basic_result

        report("opening", 0)
        app = AppState()
        try:
            app.load_block(item.folder, recordings=[item.name] if item.name else None)
            stream = self.pipeline.target_stream(app)
            if stream is None:
                raise ValueError(f"No {self.pipeline.stream} stream in this recording.")
            path = results_path(item, self.out_dir)
            wanted = self.pipeline.to_dict()
            if results_up_to_date(path, app.block, wanted):
                return BatchOutcome(item, SKIPPED, path)
            problems = self.pipeline.apply(app, stream)
            st = app.stream_states[stream]

            assignments = list(app.analog_assignments.values())
            if assignments:
                report("detecting events", 0)
                streams = {a.stream for a in assignments}
                labels = {(a.stream, a.channel): app.stream_states[a.stream].channel_labels[a.channel]
                          if app.stream_states[a.stream].channel_labels else f"Ch {a.channel + 1}"
                          for a in assignments}
                found = self._step_result(EventDetectWorker(
                    app.reader, assignments,
                    {s: (app.stream_states[s].sample_rate, app.stream_states[s].duration) for s in streams}, labels,
                ), lambda p: report("detecting events", p))
                app.events = number_events(found["events"])

            counts = {m.modality: sum(e.modality == m.modality for e in app.events) for m in self.pipeline.modalities}
            blanked = {m.modality for m in self.pipeline.modalities if m.blank}
            for modality, n in counts.items():
                if n == 0 and any((a.modality == modality) for a in assignments):
                    problems.append(f"{modality}: no events found.")
                events = [e for e in app.events if e.modality == modality]
                if not events or modality not in blanked:
                    continue
                settings = app.get_blanking_settings(modality)
                if settings.mode == ADVANCED:
                    report(f"blanking {modality}", 0)
                    app.blanking_results[modality] = self._step_result(BlankingWorker(
                        app.reader, stream, st.sample_rate, st.duration, st.neural_channels(), modality,
                        events, app.events, copy.deepcopy(settings),
                    ), lambda p, m=modality: report(f"blanking {m}", p))
                else:
                    app.blanking_results[modality] = basic_result(modality, stream, events, st.neural_channels(),
                                                                  settings)

            if self._cancelled:
                raise Cancelled()
            settings = copy.deepcopy(st.spike_settings)
            settings.sigma_rule = SIGMA_CLEAN  # no view in a batch
            blank_results = app.active_blanking(stream)
            filters = [] if st.global_bypass else [f for f in st.filters if not f.bypassed]
            report("detecting spikes", 0)
            result = run_detection(
                app.reader, stream, st.ordered_neural_channels(), st.sample_rate, st.num_channels,
                int(round(st.duration * st.sample_rate)), settings,
                event_spans=[(e.onset, e.offset) for e in app.events], blank_results=blank_results,
                filters=filters, processing=processing_text(blank_results, filters),
                progress=lambda p: report("detecting spikes", p), cancelled=self.is_cancelled,
            )
            if result is None:
                raise Cancelled()
            app.spike_results[stream] = result
            st.spike_settings.sigma_rule = SIGMA_CLEAN
            report("saving", 100)
            save_results(path, app, stream, self.outputs, pipeline=wanted)
            sigmas = [s for s in result.sigma.values() if np.isfinite(s)]
            return BatchOutcome(
                item, DONE, path, events=counts, spikes=result.total(),
                sigma_median_uv=float(np.median(sigmas) * 1e6) if sigmas else float("nan"),
                problems=problems + list(result.warnings),
            )
        finally:
            app.close()

    def _step_result(self, worker, progress: Callable[[int], None]):
        """Run one of the window's workers here and now; its result, or raise its error / Cancelled."""
        got = {}
        worker.signals.result.connect(lambda r: got.update(result=r))
        worker.signals.error.connect(lambda e: got.update(error=e))
        worker.signals.cancelled.connect(lambda: got.update(cancelled=True))
        worker.signals.progress.connect(progress)
        if self._cancelled:
            raise Cancelled()
        self._step = worker
        try:
            worker.run()
        finally:
            self._step = None
        if "error" in got:
            raise ValueError(got["error"])
        if got.get("cancelled") or self._cancelled or "result" not in got:
            raise Cancelled()
        return got["result"]

    # ------------------------------------------------------------- records

    def write_summary(self, outcomes: List[BatchOutcome]):
        modalities = [m.modality for m in self.pipeline.modalities]
        with open(os.path.join(self.out_dir, SUMMARY_NAME), "w", newline="") as f:
            out = csv.writer(f)
            out.writerow(["recording", "folder", "status"] + [f"{m} events" for m in modalities]
                         + ["spikes", "median sigma (uV)", "seconds", "results file", "notes"])
            for o in outcomes:
                out.writerow([o.item.label(), o.item.folder, o.status]
                             + [o.events.get(m, "") for m in modalities]
                             + [o.spikes if o.status == DONE else "",
                                f"{o.sigma_median_uv:.2f}" if np.isfinite(o.sigma_median_uv) else "",
                                f"{o.seconds:.0f}", os.path.basename(o.results_path), " | ".join(o.problems)])

    def _log(self, text: str):
        try:
            with open(os.path.join(self.out_dir, LOG_NAME), "a") as f:
                f.write(f"{datetime.now().isoformat(timespec='seconds')}  {text}\n")
        except OSError:
            pass
