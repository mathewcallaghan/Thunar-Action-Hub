from pathlib import Path

import pytest
from PyQt6.QtCore import QSettings

from thunar_action_hub.config import (
    DEFAULT_BACKUP_RETENTION,
    ConfigManager,
    get_custom_icons_dir,
    get_disabled_actions_path,
    get_local_backups_dir,
    get_managed_scripts_dir,
    get_system_uca_xml_candidates,
    get_uca_xml_path,
    get_xdg_config_home,
    get_xdg_data_home,
    validate_cloud_backup_dir,
)


def test_xdg_helpers_respect_env_vars(
    monkeypatch: pytest.MonkeyPatch,
    tmp_home: Path,
    xdg_config_home: Path,
    xdg_data_home: Path,
) -> None:
    assert get_xdg_config_home() == xdg_config_home
    assert get_xdg_data_home() == xdg_data_home
    assert get_uca_xml_path() == xdg_config_home / "Thunar" / "uca.xml"
    assert (
        get_disabled_actions_path()
        == xdg_data_home / "thunar-action-hub" / "disabled_actions.json"
    )
    assert get_custom_icons_dir() == xdg_data_home / "thunar-action-hub" / "icons"
    assert get_local_backups_dir() == xdg_data_home / "thunar-action-hub" / "backups"
    assert get_managed_scripts_dir() == xdg_data_home / "thunar-action-hub" / "scripts"

    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.delenv("XDG_DATA_HOME")
    assert get_xdg_config_home() == tmp_home / ".config"
    assert get_xdg_data_home() == tmp_home / ".local" / "share"


def test_get_system_uca_xml_candidates_respects_xdg_config_dirs_and_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    dir_a = tmp_path / "sys_a"
    dir_b = tmp_path / "sys_b"
    missing_dir = tmp_path / "missing"
    (dir_a / "Thunar").mkdir(parents=True)
    (dir_b / "Thunar").mkdir(parents=True)

    uca_a = dir_a / "Thunar" / "uca.xml"
    uca_b = dir_b / "Thunar" / "uca.xml"
    uca_a.write_text("<actions/>", encoding="utf-8")
    uca_b.write_text("<actions/>", encoding="utf-8")

    monkeypatch.setenv("XDG_CONFIG_DIRS", f"{missing_dir}:{dir_b}:{dir_a}:{dir_b}")
    candidates = get_system_uca_xml_candidates()
    assert candidates[:2] == [uca_b, uca_a]
    assert missing_dir / "Thunar" / "uca.xml" not in candidates

    monkeypatch.delenv("XDG_CONFIG_DIRS", raising=False)
    etc_uca = Path("/etc/xdg/Thunar/uca.xml")
    usr_uca = Path("/usr/share/Thunar/uca.xml")
    fake_existing = {etc_uca, usr_uca}
    monkeypatch.setattr(Path, "is_file", lambda self: self in fake_existing)
    assert get_system_uca_xml_candidates() == [etc_uca, usr_uca]

    fake_existing.clear()
    assert get_system_uca_xml_candidates() == []


def test_config_manager_defaults_and_ini_persistence(
    xdg_config_home: Path,
    tmp_home: Path,
) -> None:
    cfg = ConfigManager()
    expected_ini = xdg_config_home / "thunar-action-hub" / "settings.ini"
    assert expected_ini.parent.exists()
    assert cfg.cloud_backup_dir is None
    assert cfg.auto_backup_enabled is True
    assert cfg.backup_retention_count == DEFAULT_BACKUP_RETENTION

    cloud_dir = tmp_home / "Nextcloud" / "Thunar"
    cloud_dir.mkdir(parents=True)
    cfg.cloud_backup_dir = "~/Nextcloud/Thunar"
    cfg.auto_backup_enabled = False
    cfg.backup_retention_count = 5

    reloaded = ConfigManager(ini_path=expected_ini)
    assert reloaded.settings is not None
    assert reloaded.cloud_backup_dir == cloud_dir
    assert reloaded.auto_backup_enabled is False
    assert reloaded.backup_retention_count == 5

    reloaded.set_cloud_backup_dir(None)
    assert reloaded.cloud_backup_dir is None


def test_config_manager_injected_qsettings_and_edge_cases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ini_path = tmp_path / "custom.ini"
    qsettings = QSettings(str(ini_path), QSettings.Format.IniFormat)
    cfg = ConfigManager(settings=qsettings)

    with pytest.raises(ValueError):
        cfg.backup_retention_count = 0

    missing_dir = tmp_path / "missing"
    with pytest.raises(ValueError):
        cfg.set_cloud_backup_dir(missing_dir, validate=True)

    assert validate_cloud_backup_dir("")[0] is False
    file_target = tmp_path / "file.txt"
    file_target.write_text("x", encoding="utf-8")
    assert validate_cloud_backup_dir(file_target)[0] is False

    valid_dir = tmp_path / "cloud"
    valid_dir.mkdir()
    assert validate_cloud_backup_dir(valid_dir) == (True, "")
    assert cfg.set_cloud_backup_dir(valid_dir, validate=True) == valid_dir

    monkeypatch.setattr("thunar_action_hub.config.os.access", lambda *_args: False)
    assert validate_cloud_backup_dir(valid_dir)[0] is False

    # Corrupt INI values fall back safely.
    qsettings.setValue(ConfigManager.KEY_AUTO_BACKUP, "garbage")
    assert cfg.auto_backup_enabled is True
    qsettings.setValue(ConfigManager.KEY_AUTO_BACKUP, 0)
    assert cfg.auto_backup_enabled is False
    qsettings.setValue(ConfigManager.KEY_AUTO_BACKUP, True)
    assert cfg.auto_backup_enabled is True
    qsettings.setValue(ConfigManager.KEY_RETENTION_COUNT, "nan")
    assert cfg.backup_retention_count == DEFAULT_BACKUP_RETENTION
    qsettings.setValue(ConfigManager.KEY_RETENTION_COUNT, True)
    assert cfg.backup_retention_count == DEFAULT_BACKUP_RETENTION
    qsettings.setValue(ConfigManager.KEY_RETENTION_COUNT, -3)
    assert cfg.backup_retention_count == 1
    qsettings.setValue(ConfigManager.KEY_RETENTION_COUNT, None)
    assert cfg.backup_retention_count == DEFAULT_BACKUP_RETENTION


def test_config_upgrade_migration_removes_legacy_keys_without_subprocesses(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ini_path = tmp_path / "upgrade.ini"
    qsettings = QSettings(str(ini_path), QSettings.Format.IniFormat)
    qsettings.setValue(ConfigManager.KEY_APP_VERSION, "0.0.1")
    qsettings.setValue(ConfigManager.KEY_LEGACY_AUTO_RESTART_THUNAR, True)
    qsettings.sync()

    def _forbidden(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("Upgrade migration must not execute external processes")

    monkeypatch.setattr("subprocess.run", _forbidden)
    monkeypatch.setattr("subprocess.Popen", _forbidden)
    monkeypatch.setattr("os.system", _forbidden)

    cfg = ConfigManager(ini_path=ini_path)
    assert cfg.stored_version == "0.0.1"
    assert cfg.migrate_on_upgrade("0.1.0") is True
    assert cfg.stored_version == "0.1.0"
    assert not cfg.settings.contains(ConfigManager.KEY_LEGACY_AUTO_RESTART_THUNAR)

    # Subsequent launches skip migration cleanly.
    assert cfg.migrate_on_upgrade("0.1.0") is False
