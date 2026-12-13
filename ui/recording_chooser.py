"""Asked when a Blackrock folder holds several recordings: load all of them, or the ones ticked."""
from typing import List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from blackrock_io import OpenCost, RecordingFiles, open_cost
from .theme import set_primary, set_role

# Warn when opening needs more than this share of the memory free right now. Only opening counts:
# the plot buffers are read after it, and a recording keeps ~1.5 MB once open (open_cost)
MEMORY_SHARE = 0.8
# Files with a timestamp per sample are read in full before they open: warn above this much
READ_WARN_BYTES = 20_000_000_000


def available_memory() -> Optional[int]:
    """Memory free for this app right now (bytes), or None if the system won't say."""
    try:
        import psutil
        return int(psutil.virtual_memory().available)
    except Exception:
        return None


def open_warning(n: int, cost: OpenCost, available: Optional[int]) -> str:
    """Why opening n recordings may be too much for this computer, or "" when it isn't."""
    problems = []
    if available is not None and cost.memory_bytes > MEMORY_SHARE * available:
        problems.append(
            f"Opening them needs about {format_size(cost.memory_bytes)} of memory, and this computer has "
            f"about {format_size(available)} free right now."
        )
    if cost.read_bytes > READ_WARN_BYTES:
        problems.append(
            f"{cost.n_timestamped} of them store a timestamp with every sample, so their files are read in "
            f"full before they open: {format_size(cost.read_bytes)}. That can take minutes, longer from an "
            "external or network drive."
        )
    if not problems:
        return ""
    which = "this recording" if n == 1 else f"these {n} recordings"
    return (f"Loading {which} may be too much for this computer.\n\n" + "\n\n".join(problems)
            + "\n\nCortexUI may become very slow or close.")


def format_size(n_bytes: int) -> str:
    if n_bytes >= 1e9:
        return f"{n_bytes / 1e9:.1f} GB"
    return f"{n_bytes / 1e6:.0f} MB" if n_bytes >= 1e6 else f"{n_bytes / 1e3:.0f} kB"


class RecordingChooserDialog(QDialog):
    """
    One row per recording (files that differ only in extension are one recording). A click
    anywhere on a row ticks or unticks it. After exec(): selected() is None for Load All, else
    the names ticked. A choice that may be too much for this computer (open_warning) asks first;
    Go Back returns here with the ticks kept.
    """

    def __init__(self, recordings: List[RecordingFiles], parent=None):
        super().__init__(parent)
        self._recordings = recordings
        self._load_all = False
        self.setWindowTitle("Choose Recordings")
        self.setMinimumSize(620, 320)

        layout = QVBoxLayout(self)
        text = QLabel(
            f"This folder holds {len(recordings)} recordings. Load all of them, or choose the ones to "
            "load below."
        )
        text.setWordWrap(True)
        layout.addWidget(text)

        self._table = QTableWidget(len(recordings), 3)
        self._table.setHorizontalHeaderLabels(["Recording", "Files", "Size"])
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._table.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # no focus frame: rows are ticked, not selected
        self._table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        for row, rec in enumerate(recordings):
            name = QTableWidgetItem(rec.name)
            # Not user-checkable: _toggle ticks it on a click anywhere on the row (also the box)
            name.setFlags(Qt.ItemFlag.ItemIsEnabled)
            name.setCheckState(Qt.CheckState.Unchecked)
            name.setToolTip(rec.name)
            self._table.setItem(row, 0, name)
            for col, value in ((1, rec.describe()), (2, format_size(rec.size_bytes))):
                item = QTableWidgetItem(value)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self._table.setItem(row, col, item)
        self._table.cellClicked.connect(self._toggle)
        layout.addWidget(self._table, 1)

        note = QLabel("You are warned first if your choice may be too much for this computer.")
        note.setWordWrap(True)
        set_role(note, "secondary")
        layout.addWidget(note)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self._load_selected_btn = buttons.addButton("Load Selected", QDialogButtonBox.ButtonRole.ActionRole)
        set_primary(self._load_selected_btn)
        self._load_selected_btn.setDefault(True)
        self._load_selected_btn.clicked.connect(lambda: self._load(load_all=False))
        load_all = buttons.addButton("Load All", QDialogButtonBox.ButtonRole.ActionRole)
        load_all.clicked.connect(lambda: self._load(load_all=True))
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._update_buttons()

    def _toggle(self, row: int, _col: int):
        item = self._table.item(row, 0)
        checked = item.checkState() == Qt.CheckState.Checked
        item.setCheckState(Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked)
        self._update_buttons()

    def _load(self, load_all: bool):
        names = set(self.checked())
        chosen = self._recordings if load_all else [r for r in self._recordings if r.name in names]
        warning = open_warning(len(chosen), open_cost(chosen), available_memory())
        if warning and not self._confirm(warning):
            return  # Go Back: the ticks stay
        self._load_all = load_all
        self.accept()

    def _confirm(self, warning: str) -> bool:
        box = QMessageBox(QMessageBox.Icon.Warning, "Large Selection", warning, parent=self)
        load = box.addButton("Load Anyway", QMessageBox.ButtonRole.AcceptRole)
        back = box.addButton("Go Back", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(back)
        box.exec()
        return box.clickedButton() is load

    def _update_buttons(self):
        self._load_selected_btn.setEnabled(bool(self.checked()))

    def checked(self) -> List[str]:
        return [
            rec.name for row, rec in enumerate(self._recordings)
            if self._table.item(row, 0).checkState() == Qt.CheckState.Checked
        ]

    def selected(self) -> Optional[List[str]]:
        """None: load all; else the names to load."""
        return None if self._load_all else self.checked()
