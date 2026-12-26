"""A bar above the plots while a batch runs (and its summary once it ends); the window stays usable."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QPushButton, QWidget

from . import theme


class BatchStatusBar(QWidget):
    cancel_requested = Signal()
    open_folder_requested = Signal()
    open_results_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("plotHeader")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 4, 8, 4)
        row.setSpacing(8)
        self._label = theme.ElidedLabel("", min_width=120)
        row.addWidget(self._label, 1)
        self._bar = QProgressBar()
        self._bar.setRange(0, 100)
        self._bar.setTextVisible(False)
        self._bar.setFixedWidth(160)
        self._bar.setFixedHeight(4)
        row.addWidget(self._bar)
        self._cancel = QPushButton("Cancel Batch")
        self._cancel.clicked.connect(self.cancel_requested.emit)
        row.addWidget(self._cancel)
        self._open_folder = QPushButton("Open Results Folder")
        self._open_folder.clicked.connect(self.open_folder_requested.emit)
        row.addWidget(self._open_folder)
        self._open_results = QPushButton("Open Results…")
        self._open_results.clicked.connect(self.open_results_requested.emit)
        row.addWidget(self._open_results)
        self._close = QPushButton("Hide")
        self._close.clicked.connect(self.hide)
        row.addWidget(self._close)
        self.hide()

    def show_running(self, text: str, percent: float):
        self._label.set_full_text(text)
        theme.set_role(self._label, "secondary")
        self._bar.setValue(int(percent))
        for w, running in ((self._bar, True), (self._cancel, True), (self._open_folder, False),
                           (self._open_results, False), (self._close, False)):
            w.setVisible(running)
        self._cancel.setEnabled(True)
        self.show()

    def show_stopping(self):
        self._label.set_full_text("Stopping the batch after the current step…")
        self._cancel.setEnabled(False)

    def show_done(self, text: str, failed: bool):
        self._label.set_full_text(text)
        theme.set_role(self._label, "warning" if failed else "success")
        for w, visible in ((self._bar, False), (self._cancel, False), (self._open_folder, True),
                           (self._open_results, True), (self._close, True)):
            w.setVisible(visible)
        self.show()
