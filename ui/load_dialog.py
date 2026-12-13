"""File → Load Data: one dialog that picks a recording folder or a single recording file."""
import os
import sys

from PySide6.QtWidgets import QDialog, QFileDialog

TITLE = "Load Data: choose a recording folder or file"


class FileOrFolderDialog(QFileDialog):
    """
    Qt's own dialog in Directory mode with the files shown, whose Choose also takes a selected
    file (Windows' and Linux's native dialogs pick files or folders, never either).
    """

    def accept(self):
        files = self.selectedFiles()
        if files and os.path.isfile(files[0]):
            QDialog.accept(self)  # QFileDialog's own accept() takes folders only in this mode
            return
        super().accept()


def make_load_dialog(parent, start: str, name_filter: str) -> QFileDialog:
    if sys.platform == "darwin":
        # The native Finder panel: AnyFile makes Qt allow choosing files and folders
        # (canChooseFiles and canChooseDirectories); a double-click still opens a folder
        dialog = QFileDialog(parent, TITLE, start, name_filter)
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptOpen)
        dialog.setFileMode(QFileDialog.FileMode.AnyFile)
    else:
        dialog = FileOrFolderDialog(parent, TITLE, start, name_filter)
        dialog.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        dialog.setFileMode(QFileDialog.FileMode.Directory)
        dialog.setOption(QFileDialog.Option.ShowDirsOnly, False)
    return dialog


def choose_file_or_folder(parent, start: str, name_filter: str) -> str:
    """The folder or file chosen, or "" when cancelled."""
    dialog = make_load_dialog(parent, start, name_filter)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return ""
    files = dialog.selectedFiles()
    return os.path.normpath(files[0]) if files else ""  # Qt gives "/" separators on Windows too
