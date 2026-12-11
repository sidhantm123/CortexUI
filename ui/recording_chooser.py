"""Asked when a Blackrock folder holds several recordings: load all of them, or the ones ticked."""
from typing import List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from blackrock_io import RecordingFiles
from .theme import set_primary, set_role


def format_size(n_bytes: int) -> str:
    if n_bytes >= 1e9:
        return f"{n_bytes / 1e9:.1f} GB"
    return f"{n_bytes / 1e6:.0f} MB" if n_bytes >= 1e6 else f"{n_bytes / 1e3:.0f} kB"


class RecordingChooserDialog(QDialog):
    """
    One row per recording (files that differ only in extension are one recording). A click
    anywhere on a row ticks or unticks it. After exec(): selected() is None for Load All, else
    the names ticked.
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

        note = QLabel("Loading many large recordings at once takes longer and uses more memory.")
        note.setWordWrap(True)
        set_role(note, "secondary")
        layout.addWidget(note)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self._load_selected_btn = buttons.addButton("Load Selected", QDialogButtonBox.ButtonRole.AcceptRole)
        set_primary(self._load_selected_btn)
        self._load_selected_btn.setDefault(True)
        load_all = buttons.addButton("Load All", QDialogButtonBox.ButtonRole.ActionRole)
        load_all.clicked.connect(self._choose_all)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._update_buttons()

    def _toggle(self, row: int, _col: int):
        item = self._table.item(row, 0)
        checked = item.checkState() == Qt.CheckState.Checked
        item.setCheckState(Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked)
        self._update_buttons()

    def _choose_all(self):
        self._load_all = True
        self.accept()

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
