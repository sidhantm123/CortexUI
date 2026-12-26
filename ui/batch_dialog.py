"""File → Run Pipeline on Files: choose the pipeline, the recordings, the outputs and where results go."""
import os
from typing import Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from blackrock_io import OpenCost, list_recordings, open_cost
from core.batch import BatchItem, items_from_paths
from core.pipeline import PIPELINE_SUFFIX, Pipeline
from .help_text import explain
from .recording_chooser import available_memory, open_warning
from .theme import set_primary, set_role

OUTPUT_KINDS = (("raster", "Raster"), ("psth", "PSTH"))


class BatchDialog(QDialog):
    """After exec(): pipeline, items, outputs and out_dir describe the run."""

    def __init__(self, current: Optional[Pipeline], file_filter: str, start: str, out_dir: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Run Pipeline on Files")
        self.setMinimumSize(720, 560)
        self._current = current
        self._file_filter = file_filter
        self._start = start
        self.pipeline: Optional[Pipeline] = current
        self.items: List[BatchItem] = []
        self.outputs: Dict[str, List[str]] = {}
        self._output_checks: Dict[str, Dict[str, QCheckBox]] = {}

        layout = QVBoxLayout(self)

        pipe_group = QGroupBox("Pipeline")
        pipe_row = QHBoxLayout(pipe_group)
        self._pipe_combo = QComboBox()
        if current is not None:
            self._pipe_combo.addItem("The open recording's settings", "current")
        self._pipe_combo.addItem("A saved pipeline file…", "file")
        self._pipe_combo.currentIndexChanged.connect(self._on_pipeline_choice)
        pipe_row.addWidget(self._pipe_combo)
        self._pipe_file_btn = QPushButton("Choose File…")
        self._pipe_file_btn.clicked.connect(self._choose_pipeline_file)
        pipe_row.addWidget(self._pipe_file_btn)
        self._pipe_label = QLabel("")
        set_role(self._pipe_label, "secondary")
        pipe_row.addWidget(self._pipe_label, 1)
        explain("batch.pipeline", self._pipe_combo, self._pipe_file_btn)
        layout.addWidget(pipe_group)

        rec_group = QGroupBox("Recordings")
        rec_layout = QVBoxLayout(rec_group)
        self._table = QTableWidget(0, 3)
        self._table.setHorizontalHeaderLabels(["Recording", "Files", "Folder"])
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        rec_layout.addWidget(self._table, 1)
        buttons = QHBoxLayout()
        add_files = QPushButton("Add Files…")
        add_files.clicked.connect(self._add_files)
        add_folder = QPushButton("Add Folder…")
        add_folder.clicked.connect(self._add_folder)
        remove = QPushButton("Remove")
        remove.clicked.connect(self._remove)
        for b in (add_files, add_folder, remove):
            buttons.addWidget(b)
        buttons.addStretch()
        self._count_label = QLabel("")
        set_role(self._count_label, "secondary")
        buttons.addWidget(self._count_label)
        rec_layout.addLayout(buttons)
        explain("batch.recordings", add_files, add_folder, self._table)
        layout.addWidget(rec_group, 1)

        self._outputs_group = QGroupBox("Outputs to show per modality")
        self._outputs_grid = QGridLayout(self._outputs_group)
        layout.addWidget(self._outputs_group)

        out_form = QFormLayout()
        out_row = QHBoxLayout()
        self._out_edit = QLineEdit(out_dir)
        self._out_edit.textChanged.connect(self._update_run)
        out_row.addWidget(self._out_edit, 1)
        browse = QPushButton("Choose…")
        browse.clicked.connect(self._choose_out_dir)
        out_row.addWidget(browse)
        out_form.addRow("Results folder:", out_row)
        explain("batch.out_dir", self._out_edit, out_form.labelForField(out_row))
        layout.addLayout(out_form)

        note = QLabel("One recording at a time, in the background (about 2 minutes for 16 minutes of 128 channels). "
                      "σ is measured on clean stretches. Recordings already done with this pipeline are skipped.")
        note.setWordWrap(True)
        set_role(note, "secondary")
        layout.addWidget(note)

        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self._run_btn = box.addButton("Run", QDialogButtonBox.ButtonRole.ActionRole)
        set_primary(self._run_btn)
        self._run_btn.clicked.connect(self._run)
        box.rejected.connect(self.reject)
        layout.addWidget(box)
        self._on_pipeline_choice()

    # ------------------------------------------------------------- pipeline

    def _on_pipeline_choice(self, *_):
        from_file = self._pipe_combo.currentData() == "file"
        self._pipe_file_btn.setEnabled(from_file)
        if from_file:
            self.pipeline = self._file_pipeline if hasattr(self, "_file_pipeline") else None
            self._pipe_label.setText(self._file_text if self.pipeline else "Choose a saved pipeline.")
        else:
            self.pipeline = self._current
            self._pipe_label.setText(self._describe(self._current))
        self._rebuild_outputs()
        self._update_run()

    def _choose_pipeline_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Pipeline for the Batch", self._start,
                                              f"CortexUI pipelines (*{PIPELINE_SUFFIX});;JSON files (*.json)")
        if not path:
            return
        try:
            self.set_pipeline_file(path)
        except Exception as e:
            QMessageBox.warning(self, "Pipeline", f"Failed to read the pipeline:\n\n{e}")

    def set_pipeline_file(self, path: str):
        self._file_pipeline = Pipeline.load(path)
        self._file_text = f"{os.path.basename(path)}: {self._describe(self._file_pipeline)}"
        self._pipe_combo.setCurrentIndex(self._pipe_combo.findData("file"))
        self._on_pipeline_choice()

    @staticmethod
    def _describe(p: Optional[Pipeline]) -> str:
        if p is None:
            return ""
        modalities = ", ".join(m.modality + (" (blanked)" if m.blank else "") for m in p.modalities)
        return f"{p.stream} · {len(p.filters)} filters · {modalities or 'no event modalities'} · k = {p.spikes.k:g}"

    def _rebuild_outputs(self):
        while self._outputs_grid.count():
            w = self._outputs_grid.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self._output_checks = {}
        modalities = [m.modality for m in self.pipeline.modalities] if self.pipeline else []
        if not modalities:
            self._outputs_grid.addWidget(QLabel("The pipeline marks no events: only the spike raster."), 0, 0)
            return
        for row, m in enumerate(modalities):
            self._outputs_grid.addWidget(QLabel(f"{m}:"), row, 0)
            self._output_checks[m] = {}
            for col, (kind, text) in enumerate(OUTPUT_KINDS, start=1):
                check = QCheckBox(text)
                check.setChecked(True)
                explain("batch.outputs", check)
                self._outputs_grid.addWidget(check, row, col)
                self._output_checks[m][kind] = check
        self._outputs_grid.setColumnStretch(len(OUTPUT_KINDS) + 1, 1)

    # ------------------------------------------------------------- recordings

    def add_paths(self, paths: List[str]):
        items, notes = items_from_paths(paths)
        for item in items:
            if item not in self.items:
                self.items.append(item)
        self._refresh_table()
        if notes:
            QMessageBox.information(self, "Not Added", "\n".join(notes))

    def _add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Add Recording Files", self._start, self._file_filter)
        if paths:
            self._start = os.path.dirname(paths[0])
            self.add_paths(paths)

    def _add_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Add a Folder of Recordings", self._start)
        if path:
            self._start = path
            self.add_paths([path])

    def _remove(self):
        rows = sorted({i.row() for i in self._table.selectedIndexes()}, reverse=True)
        for r in rows:
            del self.items[r]
        self._refresh_table()

    def _refresh_table(self):
        self._table.setRowCount(len(self.items))
        files = {}
        for row, item in enumerate(self.items):
            if item.name is not None and item.folder not in files:
                files[item.folder] = {r.name: r.describe() for r in list_recordings(item.folder)}
            described = files.get(item.folder, {}).get(item.name, "TDT block") if item.name else "TDT block"
            for col, text in enumerate((item.label(), described, item.folder)):
                cell = QTableWidgetItem(text)
                cell.setToolTip(text)
                self._table.setItem(row, col, cell)
        self._count_label.setText(f"{len(self.items)} recording{'s' if len(self.items) != 1 else ''}")
        if self.items and not self._out_edit.text():
            self._out_edit.setText(os.path.join(self.items[0].folder, "CortexUI results"))
        self._update_run()

    def _choose_out_dir(self):
        path = QFileDialog.getExistingDirectory(self, "Results Folder", self._out_edit.text() or self._start)
        if path:
            self._out_edit.setText(path)

    def _update_run(self, *_):
        self._run_btn.setEnabled(self.pipeline is not None and bool(self.items) and bool(self._out_edit.text().strip()))

    # ------------------------------------------------------------- run

    @property
    def out_dir(self) -> str:
        return self._out_edit.text().strip()

    def _run(self):
        self.outputs = {m: [k for k, c in checks.items() if c.isChecked()] for m, checks in self._output_checks.items()}
        warning = self.cost_warning()
        if warning:
            box = QMessageBox(QMessageBox.Icon.Warning, "Large Batch", warning, parent=self)
            go = box.addButton("Run Anyway", QMessageBox.ButtonRole.AcceptRole)
            back = box.addButton("Go Back", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(back)
            box.exec()
            if box.clickedButton() is not go:
                return
        self.accept()

    def cost_warning(self) -> str:
        """Recordings open one at a time: the largest one's memory, and the reading of all of them."""
        memory, read, timestamped = 0, 0, 0
        for item in self.items:
            if item.name is None:
                continue
            rec = next((r for r in list_recordings(item.folder) if r.name == item.name), None)
            if rec is None:
                continue
            cost = open_cost([rec])
            memory, read, timestamped = max(memory, cost.memory_bytes), read + cost.read_bytes, timestamped + cost.n_timestamped
        return open_warning(len(self.items), OpenCost(memory, read, timestamped), available_memory())
