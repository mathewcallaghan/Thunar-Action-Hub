import os
from pathlib import Path

from PyQt6.QtCore import QSettings

from thunar_action_hub import __version__

DEFAULT_BACKUP_RETENTION = 10


def get_xdg_config_home() -> Path:
    raw = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".config"


def get_xdg_data_home() -> Path:
    raw = os.environ.get("XDG_DATA_HOME", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".local" / "share"


def get_uca_xml_path() -> Path:
    return get_xdg_config_home() / "Thunar" / "uca.xml"


def get_system_uca_xml_candidates() -> list[Path]:
    raw_dirs = os.environ.get("XDG_CONFIG_DIRS", "").strip()
    config_dirs = [entry.strip() for entry in raw_dirs.split(os.pathsep) if entry.strip()]
    if not config_dirs:
        config_dirs = ["/etc/xdg"]

    candidates: list[Path] = []
    seen: set[Path] = set()
    for base in config_dirs:
        candidate = Path(base).expanduser() / "Thunar" / "uca.xml"
        if candidate not in seen:
            seen.add(candidate)
            candidates.append(candidate)

    for fallback in (
        Path("/etc/xdg/Thunar/uca.xml"),
        Path("/usr/share/Thunar/uca.xml"),
    ):
        if fallback not in seen:
            seen.add(fallback)
            candidates.append(fallback)

    return [path for path in candidates if path.is_file()]


def get_disabled_actions_path() -> Path:
    return get_xdg_data_home() / "thunar-action-hub" / "disabled_actions.json"


def get_custom_icons_dir() -> Path:
    return get_xdg_data_home() / "thunar-action-hub" / "icons"


def get_local_backups_dir() -> Path:
    return get_xdg_data_home() / "thunar-action-hub" / "backups"


def get_managed_scripts_dir() -> Path:
    return get_xdg_data_home() / "thunar-action-hub" / "scripts"


def get_default_settings_path() -> Path:
    return get_xdg_config_home() / "thunar-action-hub" / "settings.ini"


def expand_user_path(raw: Path | str) -> Path:
    return Path(os.path.expandvars(str(raw))).expanduser()


def expand_user_path_token(raw_token: str, home_dir: Path | None = None) -> Path:
    home = home_dir if home_dir is not None else Path.home()
    if raw_token == "~":
        return home
    if raw_token.startswith("~/"):
        return home / raw_token[2:]
    if raw_token.startswith("$HOME/"):
        return home / raw_token[6:]
    if raw_token.startswith("${HOME}/"):
        return home / raw_token[8:]
    if raw_token.startswith("$XDG_DATA_HOME/"):
        raw_xdg = os.environ.get("XDG_DATA_HOME", "").strip()
        base = Path(raw_xdg).expanduser() if raw_xdg else home / ".local" / "share"
        return base / raw_token[15:]
    if raw_token.startswith("${XDG_DATA_HOME}/"):
        raw_xdg = os.environ.get("XDG_DATA_HOME", "").strip()
        base = Path(raw_xdg).expanduser() if raw_xdg else home / ".local" / "share"
        return base / raw_token[17:]
    return Path(os.path.expandvars(raw_token)).expanduser()


def validate_cloud_backup_dir(raw: Path | str) -> tuple[bool, str]:
    text = str(raw).strip()
    if not text:
        return False, "Cloud backup directory path is empty."
    candidate = expand_user_path(text)
    if not candidate.exists():
        return False, f"Directory does not exist: {candidate}"
    if not candidate.is_dir():
        return False, f"Path is not a directory: {candidate}"
    if not os.access(candidate, os.W_OK | os.X_OK):
        return False, f"Directory is not writable: {candidate}"
    return True, ""


def _parse_bool_setting(raw: object, *, default: bool) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int):
        return bool(raw)
    if isinstance(raw, str):
        normalized = raw.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off"}:
            return False
    return default


class ConfigManager:
    KEY_APP_VERSION = "app/version"
    KEY_LEGACY_AUTO_RESTART_THUNAR = "system/auto_restart_thunar"
    KEY_CLOUD_BACKUP_DIR = "sync/cloud_backup_dir"
    KEY_AUTO_BACKUP = "sync/auto_backup_enabled"
    KEY_RETENTION_COUNT = "sync/backup_retention_count"

    def __init__(
        self,
        settings: QSettings | None = None,
        ini_path: Path | None = None,
    ) -> None:
        if settings is not None:
            self._settings = settings
        else:
            target = ini_path if ini_path is not None else get_default_settings_path()
            target.parent.mkdir(parents=True, exist_ok=True)
            self._settings = QSettings(str(target), QSettings.Format.IniFormat)

    @property
    def settings(self) -> QSettings:
        return self._settings

    @property
    def stored_version(self) -> str:
        raw: object = self._settings.value(self.KEY_APP_VERSION, "")
        return str(raw).strip() if raw is not None else ""

    def migrate_on_upgrade(self, current_version: str = __version__) -> bool:
        if self.stored_version == current_version:
            return False
        if self._settings.contains(self.KEY_LEGACY_AUTO_RESTART_THUNAR):
            self._settings.remove(self.KEY_LEGACY_AUTO_RESTART_THUNAR)
        self._settings.setValue(self.KEY_APP_VERSION, current_version)
        self._settings.sync()
        return True

    @property
    def cloud_backup_dir(self) -> Path | None:
        raw: object = self._settings.value(self.KEY_CLOUD_BACKUP_DIR, "")
        if raw is None:
            return None
        text = str(raw).strip()
        if not text:
            return None
        return expand_user_path(text)

    @cloud_backup_dir.setter
    def cloud_backup_dir(self, value: Path | str | None) -> None:
        self.set_cloud_backup_dir(value, validate=False)

    def set_cloud_backup_dir(
        self,
        value: Path | str | None,
        *,
        validate: bool = False,
    ) -> Path | None:
        if value is None or not str(value).strip():
            self._settings.setValue(self.KEY_CLOUD_BACKUP_DIR, "")
            self._settings.sync()
            return None
        if validate:
            ok, reason = validate_cloud_backup_dir(value)
            if not ok:
                raise ValueError(reason)
        expanded = expand_user_path(str(value).strip())
        self._settings.setValue(self.KEY_CLOUD_BACKUP_DIR, str(expanded))
        self._settings.sync()
        return expanded

    @property
    def auto_backup_enabled(self) -> bool:
        raw: object = self._settings.value(self.KEY_AUTO_BACKUP, True)
        return _parse_bool_setting(raw, default=True)

    @auto_backup_enabled.setter
    def auto_backup_enabled(self, enabled: bool) -> None:
        self._settings.setValue(self.KEY_AUTO_BACKUP, bool(enabled))
        self._settings.sync()

    @property
    def backup_retention_count(self) -> int:
        raw: object = self._settings.value(self.KEY_RETENTION_COUNT, DEFAULT_BACKUP_RETENTION)
        if isinstance(raw, bool):
            return DEFAULT_BACKUP_RETENTION
        if isinstance(raw, int):
            return max(1, raw)
        if isinstance(raw, str):
            try:
                return max(1, int(raw.strip()))
            except ValueError:
                return DEFAULT_BACKUP_RETENTION
        return DEFAULT_BACKUP_RETENTION

    @backup_retention_count.setter
    def backup_retention_count(self, count: int) -> None:
        if count < 1:
            raise ValueError("backup_retention_count must be at least 1")
        self._settings.setValue(self.KEY_RETENTION_COUNT, int(count))
        self._settings.sync()
