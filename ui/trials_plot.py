"""Trials tab: one electrode's spikes around every event of one modality (raster) and their PSTH."""
from typing import List, Optional, Sequence, Tuple

import numpy as np
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel, QVBoxLayout, QWidget

import pyqtgraph as pg

from . import theme
from .help_text import explain
from .plot_widget import LEFT_AXIS_WIDTH, EmptyStack

TICK_HALF_HEIGHT = 0.4  # trial rows are 1 unit apart
NO_TRIALS_HINT = "Detect events and spikes first\n(Analog Ch. → Detect Events, Spike Detection → Detect Spikes)"


def _spin(minimum: float, maximum: float, decimals: int, suffix: str, step: float) -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(minimum, maximum)
    spin.setDecimals(decimals)
    spin.setSingleStep(step)
    spin.setSuffix(suffix)
    spin.setKeyboardTracking(False)  # one redraw per value typed, not per digit
    return spin


class TrialsPlot(QWidget):
    """
    Trial raster (one row per event, trial 1 on top, spikes relative to its onset; the stimulus
    shaded in the modality's colour, blanked time grey) above the PSTH (spikes/s per bin,
    averaged over trials, blanked time left out). The two share the time axis.
    """

    settings_changed = Signal(str, float, float, float)  # modality, pre (s), post (s), bin (ms)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._loading = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QWidget()
        header.setObjectName("plotHeader")
        header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row = QHBoxLayout(header)
        row.setContentsMargins(12, 6, 12, 4)
        row.setSpacing(6)
        self._title = theme.ElidedLabel("", min_width=100)
        theme.set_role(self._title, "heading")
        row.addWidget(self._title, 1)
        modality_label = QLabel("Modality:")
        row.addWidget(modality_label)
        self._modality_combo = QComboBox()
        self._modality_combo.currentIndexChanged.connect(self._on_changed)
        row.addWidget(self._modality_combo)
        window_label = QLabel("Window:")
        row.addWidget(window_label)
        self._pre_spin = _spin(0.0, 60.0, 2, " s", 0.1)
        self._pre_spin.setPrefix("−")
        self._pre_spin.valueChanged.connect(self._on_changed)
        row.addWidget(self._pre_spin)
        row.addWidget(QLabel("to"))
        self._post_spin = _spin(0.01, 120.0, 2, " s", 0.1)
        self._post_spin.setPrefix("+")
        self._post_spin.valueChanged.connect(self._on_changed)
        row.addWidget(self._post_spin)
        bin_label = QLabel("Bin:")
        row.addWidget(bin_label)
        self._bin_spin = _spin(1.0, 5000.0, 0, " ms", 5.0)
        self._bin_spin.valueChanged.connect(self._on_changed)
        row.addWidget(self._bin_spin)
        explain("trials.modality", modality_label, self._modality_combo)
        explain("trials.window", window_label, self._pre_spin, self._post_spin)
        explain("trials.bin", bin_label, self._bin_spin)
        layout.addWidget(header)

        self._graphics = pg.GraphicsLayoutWidget()
        self._stack = EmptyStack(self._graphics, NO_TRIALS_HINT)
        layout.addWidget(self._stack, 1)

        self._raster = self._graphics.addPlot(row=0, col=0)
        theme.style_plot(self._raster, self._graphics)
        theme.axis_label(self._raster, "left", "Trial")
        self._raster.getAxis("left").setWidth(LEFT_AXIS_WIDTH)
        self._raster.getViewBox().invertY(True)  # trial 1 on top
        self._raster.setMouseEnabled(x=True, y=False)
        self._raster.hideButtons()
        self._psth = self._graphics.addPlot(row=1, col=0)
        theme.style_plot(self._psth, self._graphics)
        theme.axis_label(self._psth, "left", "Rate (spikes/s)")
        theme.axis_label(self._psth, "bottom", "Time from onset (s)")
        self._psth.getAxis("left").setWidth(LEFT_AXIS_WIDTH)
        self._psth.setMouseEnabled(x=True, y=False)
        self._psth.hideButtons()
        self._psth.setXLink(self._raster)
        self._graphics.ci.layout.setRowStretchFactor(0, 3)
        self._graphics.ci.layout.setRowStretchFactor(1, 2)

        self._stim = pg.BarGraphItem(x0=[], x1=[], y0=[], y1=[], pen=pg.mkPen(None))
        self._blank = pg.BarGraphItem(x0=[], x1=[], y0=[], y1=[], pen=pg.mkPen(None),
                                      brush=pg.mkBrush(theme.TEXT_SECONDARY + "40"))
        self._ticks = pg.PlotCurveItem(pen=pg.mkPen(theme.TEXT, width=1), connect="pairs")
        for item in (self._stim, self._blank, self._ticks):
            self._raster.addItem(item)
        for plot in (self._raster, self._psth):
            plot.addItem(pg.InfiniteLine(0.0, angle=90, pen=pg.mkPen(theme.TEXT_SECONDARY, style=Qt.PenStyle.DashLine)))
        # Bins with no unblanked time (NaN) are gaps, not zero: blanking isn't silence
        self._curve = pg.PlotDataItem(stepMode="center", connect="finite", pen=pg.mkPen(theme.ACCENT, width=1.5),
                                      fillLevel=0, brush=pg.mkBrush(theme.ACCENT + "40"))
        self._psth.addItem(self._curve)
        self._stale_text = pg.TextItem("", color=theme.ERROR, anchor=(1, 0))
        self._stale_text.setParentItem(self._raster.getViewBox())
        self._raster.getViewBox().sigResized.connect(self._place_stale_text)
        self.show_message(NO_TRIALS_HINT)

    # ------------------------------------------------------------- settings

    def set_settings(self, modalities: List[str], modality: str, pre_s: float, post_s: float, bin_ms: float):
        self._loading = True
        if [self._modality_combo.itemText(i) for i in range(self._modality_combo.count())] != modalities:
            self._modality_combo.clear()
            self._modality_combo.addItems(modalities)
        self._modality_combo.setCurrentText(modality)
        self._pre_spin.setValue(pre_s)
        self._post_spin.setValue(post_s)
        self._bin_spin.setValue(bin_ms)
        self._loading = False

    def _on_changed(self, *_):
        if not self._loading and self._modality_combo.currentText():
            self.settings_changed.emit(self._modality_combo.currentText(), self._pre_spin.value(),
                                       self._post_spin.value(), self._bin_spin.value())

    # ------------------------------------------------------------- drawing

    def show_message(self, text: str):
        """Nothing to draw: the hint instead of the plots."""
        self._stack.set_hint(text)
        self._stack.set_empty(True)
        self._title.set_full_text("")

    def show_trials(self, title: str, aligned: Sequence[np.ndarray], durations: Sequence[float],
                    blanked: Sequence[Sequence[Tuple[float, float]]], edges: np.ndarray, rate: np.ndarray,
                    color: str, pre_s: float, post_s: float, stale: bool = False, tooltip: str = ""):
        """Trial i (0-based) is drawn on row i + 1."""
        self._stack.set_empty(False)
        self._title.set_full_text(title)
        self._title.setToolTip(tooltip or title)
        n = len(aligned)
        rows = np.arange(1, n + 1, dtype=float)
        self._stim.setOpts(x0=np.zeros(n), x1=np.minimum(np.asarray(durations, float), post_s),
                           y0=rows - 0.45, y1=rows + 0.45, brush=pg.mkBrush(color + "50"))
        spans = [(r, s, e) for r, trial in zip(rows, blanked) for s, e in trial]
        self._blank.setOpts(x0=[s for _, s, _ in spans], x1=[e for *_, e in spans],
                            y0=[r - 0.5 for r, *_ in spans], y1=[r + 0.5 for r, *_ in spans])
        xs = np.concatenate([np.repeat(t, 2) for t in aligned]) if n else np.zeros(0)
        ys = np.concatenate([np.tile([r - TICK_HALF_HEIGHT, r + TICK_HALF_HEIGHT], len(t))
                             for r, t in zip(rows, aligned)]) if n else np.zeros(0)
        self._ticks.setData(xs, ys)
        axis = self._raster.getAxis("left")
        every = 1 if n <= 20 else (5 if n <= 100 else 20)
        axis.setTicks([[(r, str(int(r))) for r in rows if (r - 1) % every == 0 or r == n], []])
        self._raster.setYRange(0.5, max(n, 1) + 0.5, padding=0)
        self._raster.setXRange(-pre_s, post_s, padding=0)
        self._curve.setData(edges, rate)
        peak = float(np.nanmax(rate)) if np.isfinite(rate).any() else 0.0
        self._psth.setYRange(0, max(1.0, peak * 1.1), padding=0)
        self._stale_text.setText(
            "Out of date — blanking, filters or threshold changed. Detect again." if stale else ""
        )
        self._place_stale_text()

    def _place_stale_text(self, *_):
        self._stale_text.setPos(self._raster.getViewBox().width() - 6, 4)

    def drawn(self) -> Optional[Tuple[np.ndarray, np.ndarray]]:
        """The PSTH as drawn (edges, rates), or None when the hint shows (for tests)."""
        if self._stack.currentIndex() == 0:
            return None
        x, y = self._curve.getData()
        return x, y
