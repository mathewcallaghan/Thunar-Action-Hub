from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication, QDialogButtonBox

from thunar_action_hub import __version__
from thunar_action_hub.ui.views.about_dialog import AboutDialog


def test_about_dialog_renders_logo_metadata_and_closes(qapp: QApplication) -> None:
    assert qapp is not None
    dlg = AboutDialog()
    assert dlg.windowTitle() == "About Thunar Action Hub"
    pixmap = dlg.logo_label.pixmap()
    assert not pixmap.isNull()
    assert dlg.version_label.text() == f"Version {__version__}"
    assert "deterministic local desktop automation" in dlg.description_label.text()
    assert dlg.links_label.openExternalLinks()
    assert "GitHub Repository" in dlg.links_label.text()
    assert "Report Issue" in dlg.links_label.text()

    close_btn = dlg.button_box.button(QDialogButtonBox.StandardButton.Close)
    assert close_btn is not None
    close_btn.click()
    assert dlg.result() == 1


def test_about_dialog_falls_back_when_logo_missing(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    monkeypatch.setattr(
        "thunar_action_hub.ui.views.about_dialog.get_resource_path",
        lambda _rel: tmp_path / "missing.svg",
    )
    dlg = AboutDialog()
    assert dlg.logo_label.text() == "Thunar Action Hub"
