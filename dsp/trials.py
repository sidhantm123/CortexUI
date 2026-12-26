"""Trial-aligned spikes: per-trial rasters and peri-stimulus time histograms (no Qt)."""
from typing import List, Optional, Sequence, Tuple

import numpy as np

Span = Tuple[float, float]


def align(spike_times: np.ndarray, onsets: Sequence[float], pre: float, post: float) -> List[np.ndarray]:
    """Per trial, the spike times relative to its onset that fall in [-pre, post]."""
    t = np.asarray(spike_times, dtype=float)
    out = []
    for onset in onsets:
        a = int(np.searchsorted(t, onset - pre, side="left"))
        b = int(np.searchsorted(t, onset + post, side="right"))
        out.append(t[a:b] - onset)
    return out


def relative_spans(spans: Sequence[Span], onsets: Sequence[float], pre: float, post: float) -> List[List[Span]]:
    """Per trial, the spans (absolute times) overlapping its window, relative to its onset and clipped to it."""
    out = []
    for onset in onsets:
        lo, hi = onset - pre, onset + post
        out.append([(max(s, lo) - onset, min(e, hi) - onset) for s, e in spans if e > lo and s < hi])
    return out


def bin_edges(pre: float, post: float, bin_s: float) -> np.ndarray:
    """Bins of bin_s from -pre; the last one ends at or just past post."""
    n = max(1, int(np.ceil((pre + post) / bin_s - 1e-9)))
    return -pre + bin_s * np.arange(n + 1)


def psth(aligned: List[np.ndarray], edges: np.ndarray,
         blanked: Optional[List[List[Span]]] = None) -> np.ndarray:
    """
    Spikes per second in each bin, averaged over trials. Time a trial spent blanked carries no
    spikes (detection skips it), so it is left out of that bin's time too: blanking doesn't read
    as silence. NaN where no trial has any unblanked time in a bin.
    """
    widths = np.diff(edges)
    counts = np.zeros(widths.size)
    exposure = np.full(widths.size, widths * len(aligned), dtype=float)
    for trial in aligned:
        counts += np.histogram(trial, edges)[0]
    for spans in blanked or []:
        for s, e in spans:
            exposure -= np.clip(np.minimum(edges[1:], e) - np.maximum(edges[:-1], s), 0.0, None)
    with np.errstate(invalid="ignore", divide="ignore"):
        rate = counts / exposure
    rate[exposure <= 1e-12] = np.nan
    return rate
