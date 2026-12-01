import hashlib
import logging
import os
import re
import stat
import tempfile
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from thunar_action_hub.config import (
    ConfigManager,
    get_local_backups_dir,
    get_uca_xml_path,
    validate_cloud_backup_dir,
)
from thunar_action_hub.core.disabled_store import (
    DisabledActionStore,
    DisabledStoreError,
    merge_actions,
    split_actions,
)
from thunar_action_hub.core.models import Action
from thunar_action_hub.core.uca_parser import UcaParseError, UcaParser
from thunar_action_hub.storage.packager import ActionPackager, PackageError

logger = logging.getLogger(__name__)

LOCAL_EMERGENCY_RETENTION = 10
CLOUD_BACKUP_PATTERN = re.compile(
    r"^uca\.backup\.(\d{8}-\d{6}-\d{6})\.uca\.tar\.gz$"
)


class ExternalModificationError(Exception):
    """Raised when uca.xml was modified externally since it was loaded."""


class BackupError(Exception):
    """Raised when workspace persistence, rollback, or cloud backup fails."""


@dataclass(frozen=True, slots=True)
class FileSnapshot:
    exists: bool
    size: int | None
    sha256: str | None


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _snapshot_file(path: Path) -> FileSnapshot:
    try:
        if not path.exists():
            return FileSnapshot(exists=False, size=None, sha256=None)
        stat_res = path.stat()
        sha256 = _hash_file(path)
    except OSError as exc:
        raise BackupError(f"Failed to inspect '{path}': {exc}") from exc
    return FileSnapshot(
        exists=True,
        size=stat_res.st_size,
        sha256=sha256,
    )


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    resolved = target.resolve(strict=False) if target.is_symlink() else target
    resolved.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        existing_mode: int | None = None
        if resolved.exists():
            existing_mode = stat.S_IMODE(resolved.stat().st_mode)
        fd, tmp_name = tempfile.mkstemp(
            dir=resolved.parent,
            prefix=f".tmp_{resolved.name}_",
        )
        tmp_path = Path(tmp_name)
        os.close(fd)
        with open(tmp_path, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, existing_mode if existing_mode is not None else 0o600)
        os.replace(tmp_path, resolved)
        tmp_path = None
    except OSError as exc:
        raise BackupError(f"Failed to write '{target}': {exc}") from exc
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


class BackupService:
    def __init__(
        self,
        *,
        uca_path: Path | None = None,
        disabled_store: DisabledActionStore | None = None,
        config: ConfigManager | None = None,
        packager: ActionPackager | None = None,
        local_backups_dir: Path | None = None,
    ) -> None:
        self._explicit_uca_path = uca_path
        self._disabled_store = disabled_store or DisabledActionStore()
        self._config = config
        self._packager = packager or ActionPackager()
        self._explicit_local_backups_dir = local_backups_dir
        self._parser = UcaParser()
        self._loaded_snapshot: FileSnapshot | None = None
        self._session_backup_done = False
        self._last_warning: str | None = None
        self._lock = threading.RLock()

    @property
    def uca_path(self) -> Path:
        if self._explicit_uca_path is not None:
            return self._explicit_uca_path
        return get_uca_xml_path()

    @property
    def local_backups_dir(self) -> Path:
        if self._explicit_local_backups_dir is not None:
            return self._explicit_local_backups_dir
        return get_local_backups_dir()

    @property
    def disabled_store(self) -> DisabledActionStore:
        return self._disabled_store

    @property
    def loaded_snapshot(self) -> FileSnapshot | None:
        with self._lock:
            return self._loaded_snapshot

    @property
    def session_backup_done(self) -> bool:
        with self._lock:
            return self._session_backup_done

    @property
    def last_warning(self) -> str | None:
        with self._lock:
            return self._last_warning

    def load_workspace(self) -> list[Action]:
        with self._lock:
            target = self.uca_path
            snapshot = _snapshot_file(target)
            parse_target = None if self._explicit_uca_path is None else target
            enabled = self._parser.parse_file(parse_target)
            disabled_records = self._disabled_store.load()
            self._loaded_snapshot = snapshot
            return merge_actions(enabled, disabled_records)

    def has_external_modification(self) -> bool:
        with self._lock:
            return self._has_external_modification_unlocked()

    def _has_external_modification_unlocked(self) -> bool:
        baseline = (
            self._loaded_snapshot
            if self._loaded_snapshot is not None
            else FileSnapshot(exists=False, size=None, sha256=None)
        )
        target = self.uca_path
        try:
            if not target.exists():
                return baseline.exists
            if not baseline.exists:
                return True
            stat_res = target.stat()
            if baseline.size is not None and stat_res.st_size != baseline.size:
                return True
            current_sha256 = _hash_file(target)
        except OSError as exc:
            raise BackupError(f"Failed to inspect '{target}': {exc}") from exc
        return current_sha256 != baseline.sha256

    def save_workspace(
        self,
        actions: Sequence[Action],
        *,
        force: bool = False,
        trigger_auto_backup: bool = True,
    ) -> None:
        with self._lock:
            self._save_workspace_unlocked(
                actions,
                force=force,
                trigger_auto_backup=trigger_auto_backup,
            )

    def _save_workspace_unlocked(
        self,
        actions: Sequence[Action],
        *,
        force: bool = False,
        trigger_auto_backup: bool = True,
    ) -> None:
        if not force and self.has_external_modification():
            raise ExternalModificationError(
                f"'{self.uca_path}' was modified externally since last load."
            )

        self._last_warning = None
        self._create_local_emergency_backup()

        enabled_actions, disabled_records = split_actions(actions)
        xml_bytes = self._parser.serialize(enabled_actions, include_disabled=False).encode("utf-8")

        uca_target = self.uca_path
        uca_bak = uca_target.with_name(f"{uca_target.name}.bak")
        try:
            uca_existed = uca_target.exists()
            if uca_existed:
                uca_disk_bytes = uca_target.read_bytes()
                should_update_bak = (
                    not uca_bak.exists()
                    or self._is_valid_uca_xml(uca_disk_bytes)
                    or not self._is_valid_uca_xml(uca_bak.read_bytes())
                )
                if should_update_bak:
                    _atomic_write_bytes(uca_bak, uca_disk_bytes)
        except OSError as exc:
            raise BackupError(f"Failed to snapshot '{uca_target}': {exc}") from exc

        disabled_target = self._disabled_store.path
        disabled_bak = disabled_target.with_name(f"{disabled_target.name}.bak")
        try:
            disabled_existed = disabled_target.exists()
            if disabled_existed:
                _atomic_write_bytes(disabled_bak, disabled_target.read_bytes())
        except OSError as exc:
            raise BackupError(f"Failed to snapshot '{disabled_target}': {exc}") from exc

        try:
            _atomic_write_bytes(uca_target, xml_bytes)
            self._disabled_store.save(disabled_records)
        except (BackupError, DisabledStoreError, OSError) as exc:
            rollback_errors: list[str] = []
            for rb_target, rb_bak, rb_existed in (
                (uca_target, uca_bak, uca_existed),
                (disabled_target, disabled_bak, disabled_existed),
            ):
                try:
                    self._rollback_file(rb_target, rb_bak, existed=rb_existed)
                except BackupError as rb_exc:
                    rollback_errors.append(str(rb_exc))
            if rollback_errors:
                raise BackupError(
                    f"Workspace save failed ({exc}) and rollback encountered errors: "
                    f"{'; '.join(rollback_errors)}"
                ) from exc
            raise BackupError(f"Workspace save failed and was rolled back: {exc}") from exc

        self._loaded_snapshot = FileSnapshot(
            exists=True,
            size=len(xml_bytes),
            sha256=hashlib.sha256(xml_bytes).hexdigest(),
        )
        if trigger_auto_backup:
            self.maybe_auto_backup(actions, clear_warning=False)

    def _is_valid_uca_xml(self, raw_bytes: bytes) -> bool:
        try:
            self._parser.parse_string(raw_bytes.decode("utf-8"))
            return True
        except (UnicodeDecodeError, UcaParseError):
            return False

    @staticmethod
    def _rollback_file(target: Path, bak_path: Path, *, existed: bool) -> None:
        try:
            if existed:
                if not bak_path.exists():
                    raise BackupError(
                        f"Missing backup file '{bak_path}' to restore '{target}'"
                    )
                _atomic_write_bytes(target, bak_path.read_bytes())
            elif target.is_symlink():
                target.resolve(strict=False).unlink(missing_ok=True)
            else:
                target.unlink(missing_ok=True)
        except (OSError, BackupError) as exc:
            logger.exception(
                "Rollback failed for '%s' (recovery backup: '%s')",
                target,
                bak_path,
            )
            raise BackupError(
                f"Failed to roll back '{target}' (recovery backup at '{bak_path}'): {exc}"
            ) from exc

    def _create_local_emergency_backup(self) -> Path | None:
        uca_target = self.uca_path
        disabled_target = self._disabled_store.path
        if not uca_target.exists() and not disabled_target.exists():
            return None

        local_dir = self.local_backups_dir
        try:
            local_dir.mkdir(parents=True, exist_ok=True)
            existing_enabled = (
                self._parser.parse_file(uca_target) if uca_target.exists() else []
            )
            existing_disabled = (
                self._disabled_store.load() if disabled_target.exists() else []
            )
            existing_actions = merge_actions(existing_enabled, existing_disabled)
            snapshot_path = self._next_timestamped_backup_path(local_dir)
            self._packager.export_bundle(
                existing_actions,
                snapshot_path,
                bundle_type="full_backup",
            )
            self.prune_cloud_backups(
                local_dir, LOCAL_EMERGENCY_RETENTION, preserve=snapshot_path
            )
            return snapshot_path
        except (UcaParseError, DisabledStoreError, PackageError, BackupError, OSError) as exc:
            logger.warning("Skipped local emergency backup: %s", exc)
            self._append_warning(f"Skipped local emergency backup: {exc}")
            return None

    def _append_warning(self, note: str) -> None:
        self._last_warning = f"{self._last_warning}; {note}" if self._last_warning else note

    def list_local_backups(self) -> list[Path]:
        return self.list_cloud_backups(self.local_backups_dir)

    def maybe_auto_backup(
        self,
        actions: Sequence[Action],
        *,
        clear_warning: bool = True,
    ) -> Path | None:
        with self._lock:
            return self._maybe_auto_backup_unlocked(
                actions,
                clear_warning=clear_warning,
            )

    def _maybe_auto_backup_unlocked(
        self,
        actions: Sequence[Action],
        *,
        clear_warning: bool = True,
    ) -> Path | None:
        if clear_warning:
            self._last_warning = None
        if self._config is None or not self._config.auto_backup_enabled:
            return None
        cloud_dir = self._config.cloud_backup_dir
        if cloud_dir is None:
            return None
        try:
            ok, reason = validate_cloud_backup_dir(cloud_dir)
        except OSError as exc:
            self._append_warning(f"Skipped cloud auto-backup: {exc}")
            return None
        if not ok:
            self._append_warning(f"Skipped cloud auto-backup: {reason}")
            return None
        try:
            snapshot_path = self.create_cloud_backup(
                actions,
                cloud_dir=cloud_dir,
                retention_count=self._config.backup_retention_count,
            )
        except BackupError as exc:
            self._append_warning(f"Skipped cloud auto-backup: {exc}")
            return None
        self._session_backup_done = True
        return snapshot_path

    def create_cloud_backup(
        self,
        actions: Sequence[Action],
        *,
        cloud_dir: Path | None = None,
        retention_count: int | None = None,
    ) -> Path:
        with self._lock:
            return self._create_cloud_backup_unlocked(
                actions,
                cloud_dir=cloud_dir,
                retention_count=retention_count,
            )

    def _create_cloud_backup_unlocked(
        self,
        actions: Sequence[Action],
        *,
        cloud_dir: Path | None = None,
        retention_count: int | None = None,
    ) -> Path:
        target_dir = (
            cloud_dir
            if cloud_dir is not None
            else (self._config.cloud_backup_dir if self._config is not None else None)
        )
        if target_dir is None:
            raise BackupError("Cloud backup directory is not configured.")
        try:
            ok, reason = validate_cloud_backup_dir(target_dir)
        except OSError as exc:
            raise BackupError(
                f"Failed to access cloud backup directory '{target_dir}': {exc}"
            ) from exc
        if not ok:
            raise BackupError(reason)

        keep_count = (
            retention_count
            if retention_count is not None
            else (self._config.backup_retention_count if self._config is not None else 10)
        )
        keep_count = max(1, keep_count)

        try:
            snapshot_path = self._next_timestamped_backup_path(target_dir)
            self._packager.export_bundle(
                actions,
                snapshot_path,
                bundle_type="full_backup",
            )
        except (PackageError, OSError) as exc:
            raise BackupError(f"Failed to create cloud backup: {exc}") from exc

        self.prune_cloud_backups(target_dir, keep_count, preserve=snapshot_path)
        return snapshot_path

    def _next_timestamped_backup_path(self, target_dir: Path) -> Path:
        while True:
            stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
            candidate = target_dir / f"uca.backup.{stamp}.uca.tar.gz"
            if not candidate.exists():
                return candidate
            time.sleep(0.000002)

    def list_cloud_backups(self, cloud_dir: Path | None = None) -> list[Path]:
        with self._lock:
            return self._list_cloud_backups_unlocked(cloud_dir)

    def _list_cloud_backups_unlocked(self, cloud_dir: Path | None = None) -> list[Path]:
        target_dir = (
            cloud_dir
            if cloud_dir is not None
            else (self._config.cloud_backup_dir if self._config is not None else None)
        )
        if target_dir is None:
            return []
        try:
            if not target_dir.is_dir():
                return []
            matches: list[tuple[str, Path]] = []
            for entry in target_dir.iterdir():
                if not entry.is_file():
                    continue
                matched = CLOUD_BACKUP_PATTERN.match(entry.name)
                if matched:
                    matches.append((matched.group(1), entry))
        except OSError as exc:
            raise BackupError(
                f"Failed to list backups in '{target_dir}': {exc}"
            ) from exc
        matches.sort(key=lambda item: item[0], reverse=True)
        return [item[1] for item in matches]

    def prune_cloud_backups(
        self,
        cloud_dir: Path,
        retention_count: int,
        *,
        preserve: Path | None = None,
    ) -> list[Path]:
        with self._lock:
            keep = max(1, retention_count)
            newest_first = self.list_cloud_backups(cloud_dir)
            if preserve is not None:
                preserve_resolved = preserve.resolve(strict=False)
                preserved = [
                    p for p in newest_first if p.resolve(strict=False) == preserve_resolved
                ]
                others = [
                    p for p in newest_first if p.resolve(strict=False) != preserve_resolved
                ]
                to_remove = (
                    others[max(0, keep - len(preserved)) :]
                    if preserved
                    else newest_first[keep:]
                )
            else:
                to_remove = newest_first[keep:]
            removed: list[Path] = []
            for stale in to_remove:
                try:
                    stale.unlink(missing_ok=True)
                    removed.append(stale)
                except OSError as exc:
                    raise BackupError(f"Failed to prune old backup '{stale}': {exc}") from exc
            return removed
