from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication

from thunar_action_hub.config import ConfigManager
from thunar_action_hub.ui.views.settings_dialog import SettingsDialog


def test_settings_dialog_omits_auto_restart_and_persists_backup_settings(
    qapp: QApplication,
    xdg_config_home: Path,
) -> None:
    assert qapp is not None
    ini_path = xdg_config_home / "settings_backup.ini"
    cfg = ConfigManager(ini_path=ini_path)
    dlg = SettingsDialog(cfg)
    assert not hasattr(dlg, "auto_restart_thunar_checkbox")

    dlg.auto_backup_checkbox.setChecked(False)
    dlg.retention_spin.setValue(7)
    dlg.reject()
    assert cfg.auto_backup_enabled is True

    dlg2 = SettingsDialog(cfg)
    dlg2.auto_backup_checkbox.setChecked(False)
    dlg2.retention_spin.setValue(7)
    dlg2.accept()
    assert dlg2.result() == 1

    reloaded = ConfigManager(ini_path=ini_path)
    assert reloaded.auto_backup_enabled is False
    assert reloaded.backup_retention_count == 7


def test_settings_dialog_security_notice_and_browse_dir(
    qapp: QApplication,
    tmp_path: Path,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    cfg = ConfigManager(ini_path=xdg_config_home / "settings_notice.ini")
    dlg = SettingsDialog(cfg)
    assert "on workspace save" in dlg.auto_backup_checkbox.text()
    assert (
        dlg.security_notice_label.text()
        == "Notice: Cloud backups contain local shell scripts unencrypted."
    )
    assert "normalizes `uca.xml` structure" in dlg.xml_notice_label.text()

    chosen_dir = tmp_path / "CloudFolder"
    chosen_dir.mkdir()
    monkeypatch.setattr(dlg, "_choose_directory", lambda: str(chosen_dir))
    dlg.browse_dir_btn.click()
    assert dlg.cloud_dir_edit.text() == str(chosen_dir)
