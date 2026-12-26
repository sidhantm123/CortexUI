"""Whole-recording spike detection with thresholds frozen from one window (no Qt)."""
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from core.export import iter_processed_chunks
from dsp.blanking import clean_windows
from dsp.spikes import MAD_TO_SIGMA, detect_crossings


def clean_sigma_windows(event_spans, duration: float, fs: float, n_samples: int,
                        n: int = 20, guard_s: float = 3.0, length_s: float = 1.0) -> List[Tuple[int, int]]:
    """
    Sample ranges of up to n 1 s stretches at least guard_s from every event, spread over the
    recording (as Advanced blanking measures its baseline): sigma there is free of stimulation.
    """
    return [
        (int(round(t * fs)), min(n_samples, int(round((t + length_s) * fs))))
        for t in clean_windows(event_spans, duration, n=n, guard_s=guard_s, length_s=length_s)
    ]


def freeze_sigma(reader, stream: str, channels: List[int], i0: int, i1: int, fs: float,
                 num_channels: int, blank_results=(), filters=None,
                 progress: Optional[Callable[[int], None]] = None,
                 cancelled: Optional[Callable[[], bool]] = None,
                 chunk_s: float = 5.0, pad_s: float = 1.0,
                 warnings: Optional[List[str]] = None,
                 windows: Optional[Sequence[Tuple[int, int]]] = None) -> Optional[np.ndarray]:
    """
    Sigma per channel = median(|x|)/0.6745 of samples [i0, i1) after blanking and filtering,
    blanked samples excluded (the same numbers the threshold line uses for that view). With
    windows, of all their samples together instead (i0, i1 unused).

    The view is processed in chunks, keeping only each channel's |x| as float32: as one chunk,
    a 10 s view of every channel (CAR) took ~3 GB. Returns None if cancelled.
    """
    spans = list(windows) if windows is not None else [(i0, i1)]
    kept: List[List[np.ndarray]] = [[] for _ in channels]
    for w, (a0, a1) in enumerate(spans):
        for k, n_chunks, _a, _b, data, mask in iter_processed_chunks(
            reader, stream, channels, a0, a1, fs, num_channels, blank_results, filters,
            chunk_s, pad_s, with_mask=True, warnings=warnings,
        ):
            if cancelled is not None and cancelled():
                return None
            for row, part in enumerate(kept):
                part.append(np.abs(data[row][~mask[row]]).astype(np.float32))
            del data, mask  # see iter_processed_chunks
            if progress is not None:
                progress(int(100 * (w + (k + 1) / n_chunks) / len(spans)))

    sigma = np.full(len(channels), np.nan)
    for row, parts in enumerate(kept):
        x = np.concatenate(parts) if parts else np.zeros(0, np.float32)
        kept[row] = None  # free each channel's samples once used
        median = np.median(x, overwrite_input=True) if x.size else 0.0
        if median > 0:  # NaN for no samples or a flat channel (see robust_sigma)
            sigma[row] = median / MAD_TO_SIGMA
    return sigma


def detect_spikes(
    reader,
    stream: str,
    channels: List[int],
    i_start: int,
    i_stop: int,
    fs: float,
    num_channels: int,
    thresholds: np.ndarray,
    polarity: str,
    refractory_ms: float,
    blank_results=(),
    filters=None,
    progress: Optional[Callable[[int], None]] = None,
    cancelled: Optional[Callable[[], bool]] = None,
    chunk_s: float = 5.0,
    pad_s: float = 1.0,
    warnings: Optional[List[str]] = None,
) -> Optional[Dict[int, np.ndarray]]:
    """
    Threshold crossings over [i_start, i_stop), processed in chunks (blanking -> filters).

    thresholds: positive magnitude per channel (k * sigma), NaN = skip channel.
    Returns {channel: spike times in seconds}, or None if cancelled.
    """
    refractory_n = int(round(refractory_ms * 1e-3 * fs))
    last: List[Optional[int]] = [None] * len(channels)  # global sample of each channel's last spike
    found: List[List[np.ndarray]] = [[] for _ in channels]

    for k, n_chunks, a, b, data, mask in iter_processed_chunks(
        reader, stream, channels, i_start, i_stop, fs, num_channels, blank_results, filters,
        chunk_s, pad_s, left_overlap=1, with_mask=True, warnings=warnings,
    ):
        if cancelled is not None and cancelled():
            return None
        offset = a - (data.shape[1] - (b - a))  # global sample index of column 0
        last_rel = [None if l is None else l - offset for l in last]
        for row, idx in enumerate(
            detect_crossings(data, thresholds, polarity, refractory_n, mask, last_rel)
        ):
            idx = idx[idx + offset >= a]  # the overlap column only supplies the previous sample
            if idx.size:
                g = idx + offset
                found[row].append(g)
                last[row] = int(g[-1])
        del data, mask  # see iter_processed_chunks
        if progress is not None:
            progress(int(100 * (k + 1) / n_chunks))

    return {
        ch: (np.concatenate(f) / fs if f else np.zeros(0))
        for ch, f in zip(channels, found)
    }


def run_detection(reader, stream: str, channels: List[int], fs: float, num_channels: int, n_samples: int,
                  settings, sigma_window=None, event_spans=(), blank_results=(), filters=None,
                  processing: str = "", progress: Optional[Callable[[int], None]] = None,
                  cancelled: Optional[Callable[[], bool]] = None):
    """
    Whole-recording detection: sigma per channel by settings.sigma_rule (the view sigma_window
    (start_s, end_s), or clean stretches away from event_spans), then crossings of k * sigma.
    Returns a SpikeResult, or None if cancelled.
    """
    from models.spikes import SIGMA_CLEAN, SpikeResult

    if settings.sigma_rule == SIGMA_CLEAN:
        windows = clean_sigma_windows(event_spans, n_samples / fs, fs, n_samples)
        if not windows:
            raise ValueError("No 1 s stretch at least 3 s from every event to measure σ on.")
    else:
        t0, t1 = sigma_window
        i0 = max(0, int(round(t0 * fs)))
        i1 = min(n_samples, max(i0 + 1, int(round(t1 * fs))))
        if i1 - i0 < 2:
            raise ValueError(
                f"The view σ is frozen from ({t0:.2f}–{t1:.2f} s) holds no data; show a real time range first"
            )
        windows = [(i0, i1)]

    def report(p):
        if progress is not None:
            progress(p)

    warnings: List[str] = []
    sigma = freeze_sigma(
        reader, stream, channels, 0, 0, fs, num_channels, blank_results, filters,
        progress=lambda p: report(int(0.1 * p)), cancelled=cancelled, warnings=warnings, windows=windows,
    )
    if sigma is None or (cancelled is not None and cancelled()):
        return None
    times = detect_spikes(
        reader, stream, channels, 0, n_samples, fs, num_channels,
        settings.k * sigma, settings.polarity, settings.refractory_ms, blank_results, filters,
        progress=lambda p: report(10 + int(0.9 * p)), cancelled=cancelled, warnings=warnings,
    )
    if times is None or (cancelled is not None and cancelled()):
        return None
    return SpikeResult(
        stream=stream,
        fs=fs,
        channels=list(channels),
        times=times,
        sigma={c: float(v) for c, v in zip(channels, sigma)},
        k=settings.k,
        polarity=settings.polarity,
        refractory_ms=settings.refractory_ms,
        sigma_window=(windows[0][0] / fs, windows[-1][1] / fs),
        processing=processing,
        duration=n_samples / fs,
        warnings=warnings,
        sigma_rule=settings.sigma_rule,
        sigma_windows=len(windows),
    )
