"""Visible standalone dialogs follow a live theme change."""
import pytest

from config import APP_CONFIG
from ui.widgets.confirm_dialog import ConfirmDialog
from ui.widgets.download_dialog import DownloadUpdateDialog


@pytest.mark.parametrize("kind", ["confirm", "download"])
def test_open_dialog_follows_a_theme_change(tray, qtbot, kind):
    tray._gallery_commit_theme("dark")
    dialog = (ConfirmDialog(None, "Question", "Message") if kind == "confirm"
              else DownloadUpdateDialog("1.2.3"))
    qtbot.addWidget(dialog)
    dialog.show()
    tray._gallery_commit_theme("catppuccin_latte")
    assert APP_CONFIG.get_current_palette()["TEXT_COLOR"] in dialog.message_label.styleSheet()
