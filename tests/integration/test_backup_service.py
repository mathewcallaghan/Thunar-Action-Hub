import os
from pathlib import Path

import pytest

from thunar_action_hub.config import ConfigManager
from thunar_action_hub.core.disabled_store import DisabledActionStore, DisabledStoreError
from thunar_action_hub.core.models import Action
from thunar_action_hub.core.uca_parser import UcaParser
from thunar_action_hub.storage.backup_service import (
    CLOUD_BACKUP_PATTERN,
    BackupError,
    BackupService,
    ExternalModificationError,
)
from thunar_action_hub.storage.packager import ActionPackager


def test_atomic_backup_rollback(
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uca_path = xdg_config_home / "Thunar" / "uca.xml"
    store = DisabledActionStore()
    service = BackupService(uca_path=uca_path, disabled_store=store)

    initial = [
        Action(unique_id="1-1", name="Original Enabled", command="echo one", enabled=True),
        Action(unique_id="1-2", name="Original Disabled", command="echo two", enabled=False),
    ]
    service.save_workspace(initial)
    assert uca_path.exists()
    assert store.path.exists()

    def _fail_save(_records: object) -> None:
        raise DisabledStoreError("simulated disk error")

    monkeypatch.setattr(store, "save", _fail_save)

    modified = [
        Action(unique_id="2-1", name="New Enabled", command="echo new", enabled=True),
        Action(unique_id="2-2", name="New Disabled", command="echo new2", enabled=False),
    ]
    with pytest.raises(BackupError):
        service.save_workspace(modified)

    restored_enabled = UcaParser().parse_file(uca_path)
    restored_disabled = DisabledActionStore(store.path).load()
    assert [a.unique_id for a in restored_enabled] == ["1-1"]
    assert [r.action.unique_id for r in restored_disabled] == ["1-2"]

    # Also test rollback when uca.xml did not exist prior to the failed write.
    uca_path.unlink()
    store.path.unlink()
    fresh_service = BackupService(uca_path=uca_path, disabled_store=store)
    assert fresh_service.load_workspace() == []
    with pytest.raises(BackupError):
        fresh_service.save_workspace(modified)
    assert not uca_path.exists()
    assert not store.path.exists()


def test_external_modification_conflict(xdg_config_home: Path) -> None:
    uca_path = xdg_config_home / "Thunar" / "uca.xml"
    service = BackupService(uca_path=uca_path)
    service.save_workspace([Action(unique_id="1-1", name="Initial", command="echo 1")])

    loaded = service.load_workspace()
    assert len(loaded) == 1
    assert not service.has_external_modification()

    # Timestamp-only touch or identical-bytes rewrite must not trigger false alarm.
    stat_before = uca_path.stat()
    os.utime(
        uca_path,
        ns=(stat_before.st_atime_ns + 5_000_000_000, stat_before.st_mtime_ns + 5_000_000_000),
    )
    assert not service.has_external_modification()
    uca_path.write_bytes(uca_path.read_bytes())
    assert not service.has_external_modification()

    # Same-size content modification triggers external modification detection.
    same_size_xml = UcaParser().serialize(
        [Action(unique_id="1-1", name="InitiaX", command="echo 1")]
    )
    uca_path.write_text(same_size_xml, encoding="utf-8")
    assert service.has_external_modification()

    # Simulate external Thunar edit on disk.
    uca_path.write_text(
        UcaParser().serialize([Action(unique_id="9-9", name="Thunar Edit", command="ls")]),
        encoding="utf-8",
    )
    assert service.has_external_modification()

    with pytest.raises(ExternalModificationError):
        service.save_workspace([Action(unique_id="1-1", name="Overwrite?", command="echo x")])
    assert UcaParser().parse_file(uca_path)[0].unique_id == "9-9"

    # Force save updates snapshot so subsequent normal saves succeed.
    service.save_workspace(
        [Action(unique_id="1-1", name="Forced", command="echo forced")],
        force=True,
    )
    assert not service.has_external_modification()
    service.save_workspace([Action(unique_id="1-1", name="Next Save", command="echo ok")])
    assert UcaParser().parse_file(uca_path)[0].name == "Next Save"

    # External deletion also raises ExternalModificationError.
    uca_path.unlink()
    with pytest.raises(ExternalModificationError):
        service.save_workspace([Action(unique_id="1-1", name="After Delete", command="echo y")])


def test_cloud_backups_timestamped_pruning_session_and_unmounted(
    tmp_path: Path,
    xdg_config_home: Path,
) -> None:
    cloud_dir = tmp_path / "Nextcloud" / "ThunarBackups"
    cloud_dir.mkdir(parents=True)

    cfg = ConfigManager(ini_path=xdg_config_home / "test_settings.ini")
    cfg.cloud_backup_dir = cloud_dir
    cfg.auto_backup_enabled = True
    cfg.backup_retention_count = 3

    service = BackupService(config=cfg)
    actions = [Action(unique_id="1-1", name="One", command="echo 1", enabled=True)]

    # Auto-backup triggers on every save when enabled.
    service.save_workspace(actions)
    assert service.session_backup_done is True
    assert len(service.list_cloud_backups()) == 1

    service.save_workspace(actions)
    assert len(service.list_cloud_backups()) == 2

    # Explicit backups create immutable timestamped archives and prune to retention=3.
    created_paths: list[Path] = []
    for _ in range(4):
        snap = service.create_cloud_backup(actions)
        assert CLOUD_BACKUP_PATTERN.match(snap.name)
        created_paths.append(snap)

    remaining = service.list_cloud_backups()
    assert len(remaining) == 3
    assert remaining == list(reversed(created_paths[-3:]))
    loaded = ActionPackager().inspect_archive(remaining[0])
    assert loaded.bundle.bundle_type == "full_backup"

    # Unmounted/missing cloud directory skips auto-backup cleanly without failing local save.
    unmounted_dir = tmp_path / "UnmountedDrive"
    cfg.cloud_backup_dir = unmounted_dir
    fresh_service = BackupService(config=cfg)
    fresh_service.load_workspace()
    fresh_service.save_workspace(actions)
    assert fresh_service.last_warning is not None
    assert "Skipped cloud auto-backup" in fresh_service.last_warning
    assert fresh_service.uca_path.exists()

    with pytest.raises(BackupError):
        fresh_service.create_cloud_backup(actions)


def test_symlinks_permissions_and_dangling_rollback_preserved(
    tmp_path: Path,
    xdg_config_home: Path,
    xdg_data_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    real_uca = dotfiles / "uca.xml"
    real_uca.write_text(
        UcaParser().serialize([Action(unique_id="1", name="Initial", command="echo 1")]),
        encoding="utf-8",
    )
    real_uca.chmod(0o640)

    uca_link = xdg_config_home / "Thunar" / "uca.xml"
    uca_link.parent.mkdir(parents=True)
    uca_link.symlink_to(real_uca)

    dangling_disabled_target = dotfiles / "disabled.json"
    disabled_link = xdg_data_home / "thunar-action-hub" / "disabled_actions.json"
    disabled_link.parent.mkdir(parents=True)
    disabled_link.symlink_to(dangling_disabled_target)

    store = DisabledActionStore(path=disabled_link)
    service = BackupService(uca_path=uca_link, disabled_store=store)
    service.load_workspace()

    service.save_workspace(
        [
            Action(unique_id="1", name="Updated", command="echo 2", enabled=True),
            Action(unique_id="2", name="Hidden", command="echo h", enabled=False),
        ]
    )
    assert uca_link.is_symlink()
    assert disabled_link.is_symlink()
    assert (real_uca.stat().st_mode & 0o777) == 0o640
    assert dangling_disabled_target.exists()
    assert UcaParser().parse_file(real_uca)[0].name == "Updated"

    # Dangling symlink must NOT be unlinked when a write fails and rolls back.
    dangling_uca_target = dotfiles / "dangling_uca.xml"
    dangling_uca_link = xdg_config_home / "Thunar" / "dangling_uca.xml"
    dangling_uca_link.symlink_to(dangling_uca_target)
    dangling_disabled = dotfiles / "dangling_disabled2.json"
    dangling_disabled_link = xdg_data_home / "thunar-action-hub" / "dangling2.json"
    dangling_disabled_link.symlink_to(dangling_disabled)

    fail_store = DisabledActionStore(path=dangling_disabled_link)
    monkeypatch.setattr(
        fail_store,
        "save",
        lambda _r: (_ for _ in ()).throw(DisabledStoreError("write blocked")),
    )
    fail_service = BackupService(uca_path=dangling_uca_link, disabled_store=fail_store)
    fail_service.load_workspace()
    with pytest.raises(BackupError):
        fail_service.save_workspace([Action(unique_id="9", name="Fail", command="echo 9")])
    assert dangling_uca_link.is_symlink()
    assert not dangling_uca_target.exists()


def test_local_emergency_backups_rolling_retention_and_rollback_error_surfacing(
    tmp_path: Path,
    xdg_config_home: Path,
    xdg_data_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = ConfigManager(ini_path=xdg_config_home / "hub.ini")
    cfg.auto_backup_enabled = False
    cfg.cloud_backup_dir = None

    service = BackupService(config=cfg)
    local_dir = xdg_data_home / "thunar-action-hub" / "backups"
    assert service.local_backups_dir == local_dir

    # First save creates uca.xml (no pre-existing workspace yet).
    service.save_workspace([Action(unique_id="0", name="Seed", command="echo 0")])
    assert service.list_local_backups() == []

    # Subsequent 12 saves create 12 pre-write snapshots pruned down to latest 10.
    for idx in range(1, 13):
        service.save_workspace(
            [Action(unique_id=str(idx), name=f"Action {idx}", command=f"echo {idx}")]
        )
    local_snaps = service.list_local_backups()
    assert len(local_snaps) == 10
    oldest_kept = ActionPackager().inspect_archive(local_snaps[-1])
    assert oldest_kept.bundle.actions[0].unique_id == "2"
    newest_kept = ActionPackager().inspect_archive(local_snaps[0])
    assert newest_kept.bundle.actions[0].unique_id == "11"

    # Rollback errors are surfaced with exact target path and .bak recovery location.
    monkeypatch.setattr(
        service.disabled_store,
        "save",
        lambda _r: (_ for _ in ()).throw(DisabledStoreError("disk full")),
    )
    monkeypatch.setattr(
        service,
        "_rollback_file",
        lambda target, bak, existed: (_ for _ in ()).throw(
            BackupError(f"Failed to roll back '{target}' (recovery backup at '{bak}'): denied")
        ),
    )
    with pytest.raises(BackupError) as exc_info:
        service.save_workspace([Action(unique_id="99", name="Boom", command="echo boom")])
    msg = str(exc_info.value)
    assert str(service.uca_path) in msg
    assert f"{service.uca_path.name}.bak" in msg


def test_workspace_loads_system_default_uca_and_initializes_user_file_on_save(
    tmp_path: Path,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sys_cfg = tmp_path / "sys_etc_xdg"
    (sys_cfg / "Thunar").mkdir(parents=True)
    sys_uca = sys_cfg / "Thunar" / "uca.xml"
    sys_xml = UcaParser().serialize(
        [Action(unique_id="sys-term", name="Open Terminal Here", command="exo-open %f")]
    )
    sys_uca.write_text(sys_xml, encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_DIRS", str(sys_cfg))

    cfg = ConfigManager(ini_path=xdg_config_home / "fresh.ini")
    service = BackupService(config=cfg)
    user_uca = xdg_config_home / "Thunar" / "uca.xml"
    assert not user_uca.exists()

    loaded = service.load_workspace()
    assert [a.unique_id for a in loaded] == ["sys-term"]
    assert not user_uca.exists()
    assert not user_uca.parent.exists()

    loaded.append(Action(unique_id="user-1", name="Custom", command="echo ok"))
    service.save_workspace(loaded)
    assert user_uca.is_file()
    assert [a.unique_id for a in UcaParser().parse_file(user_uca)] == [
        "sys-term",
        "user-1",
    ]
    assert sys_uca.read_text(encoding="utf-8") == sys_xml


def test_failed_save_rollback_does_not_upload_cloud_backup(
    tmp_path: Path,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cloud_dir = tmp_path / "CloudSync"
    cloud_dir.mkdir()
    cfg = ConfigManager(ini_path=xdg_config_home / "cloud_rb.ini")
    cfg.cloud_backup_dir = cloud_dir
    cfg.auto_backup_enabled = True

    uca_path = xdg_config_home / "Thunar" / "uca.xml"
    store = DisabledActionStore()
    service = BackupService(uca_path=uca_path, disabled_store=store, config=cfg)

    service.save_workspace(
        [Action(unique_id="1", name="Initial", command="echo 1")],
        trigger_auto_backup=False,
    )
    assert service.list_cloud_backups() == []

    monkeypatch.setattr(
        store,
        "save",
        lambda _records: (_ for _ in ()).throw(DisabledStoreError("disk full")),
    )
    with pytest.raises(BackupError):
        service.save_workspace(
            [Action(unique_id="2", name="Failed", command="echo 2", enabled=False)]
        )

    assert service.list_cloud_backups() == []


def test_list_cloud_backups_wraps_oserror_and_degrades_auto_backup(
    tmp_path: Path,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cloud_dir = tmp_path / "UnreadableCloud"
    cloud_dir.mkdir()
    cfg = ConfigManager(ini_path=xdg_config_home / "unreadable_cloud.ini")
    cfg.cloud_backup_dir = cloud_dir
    cfg.auto_backup_enabled = True

    service = BackupService(config=cfg)

    def _deny_iterdir(self_path: Path) -> object:
        if self_path == cloud_dir:
            raise PermissionError("cannot list directory")
        raise AssertionError(f"Unexpected iterdir on {self_path}")

    monkeypatch.setattr(Path, "iterdir", _deny_iterdir)
    with pytest.raises(BackupError, match="Failed to list backups"):
        service.list_cloud_backups(cloud_dir)

    actions = [Action(unique_id="1", name="Test", command="echo 1")]
    assert service.maybe_auto_backup(actions) is None
    assert service.last_warning is not None
    assert "Skipped cloud auto-backup" in service.last_warning


def test_backup_service_serializes_concurrent_load_and_save_threads(
    xdg_config_home: Path,
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    cfg = ConfigManager(ini_path=xdg_config_home / "concurrent_service.ini")
    service = BackupService(config=cfg)
    service.save_workspace([Action(unique_id="0", name="Seed", command="echo 0")])

    def _worker(idx: int) -> None:
        actions = [
            Action(unique_id=f"w-{idx}", name=f"Worker {idx}", command=f"echo {idx}", enabled=True),
            Action(
                unique_id=f"d-{idx}",
                name=f"Disabled {idx}",
                command=f"echo d{idx}",
                enabled=False,
            ),
        ]
        service.save_workspace(actions, force=True)
        loaded = service.load_workspace()
        assert len(loaded) == 2
        assert loaded[0].unique_id.split("-")[1] == loaded[1].unique_id.split("-")[1]

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(_worker, range(8)))


def test_backup_service_private_modes_in_memory_snapshot_and_bak_preservation(
    tmp_path: Path,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cloud_dir = tmp_path / "private_cloud"
    cloud_dir.mkdir()
    cfg = ConfigManager(ini_path=xdg_config_home / "modes.ini")
    cfg.cloud_backup_dir = cloud_dir
    cfg.auto_backup_enabled = True
    cfg.backup_retention_count = 2

    service = BackupService(config=cfg)
    service.save_workspace(
        [
            Action(unique_id="1", name="One", command="echo 1", enabled=True),
            Action(unique_id="2", name="Two", command="echo 2", enabled=False),
        ]
    )

    assert (service.uca_path.stat().st_mode & 0o777) == 0o600
    assert (service.disabled_store.path.stat().st_mode & 0o777) == 0o600
    cloud_snaps = service.list_cloud_backups()
    assert len(cloud_snaps) == 1
    assert (cloud_snaps[0].stat().st_mode & 0o777) == 0o600

    # Post-write snapshot uses xml_bytes directly without calling _snapshot_file again.
    monkeypatch.setattr(
        "thunar_action_hub.storage.backup_service._snapshot_file",
        lambda _p: (_ for _ in ()).throw(BackupError("post-write stat failed")),
    )
    service.save_workspace(
        [Action(unique_id="1", name="Updated", command="echo updated", enabled=True)]
    )
    assert service.loaded_snapshot is not None
    assert service.loaded_snapshot.exists is True
    assert (service.uca_path.with_name("uca.xml.bak").stat().st_mode & 0o777) == 0o600

    # Corrupting uca.xml on disk must not overwrite an existing valid uca.xml.bak.
    valid_bak_bytes = service.uca_path.with_name("uca.xml.bak").read_bytes()
    service.uca_path.write_text("<broken", encoding="utf-8")
    service.save_workspace(
        [Action(unique_id="3", name="Recovered", command="echo 3", enabled=True)],
        force=True,
    )
    assert service.uca_path.with_name("uca.xml.bak").read_bytes() == valid_bak_bytes


def test_backup_pruning_preserves_new_snapshot_under_backward_clock_skew(
    tmp_path: Path,
    xdg_config_home: Path,
) -> None:
    cloud_dir = tmp_path / "skew_cloud"
    cloud_dir.mkdir()
    future_1 = cloud_dir / "uca.backup.20990101-000001-000001.uca.tar.gz"
    future_2 = cloud_dir / "uca.backup.20990101-000002-000001.uca.tar.gz"
    future_1.write_bytes(b"old-future-1")
    future_2.write_bytes(b"old-future-2")

    cfg = ConfigManager(ini_path=xdg_config_home / "skew.ini")
    cfg.cloud_backup_dir = cloud_dir
    cfg.backup_retention_count = 2
    service = BackupService(config=cfg)

    created = service.create_cloud_backup(
        [Action(unique_id="1", name="Current", command="echo now")]
    )
    assert created.exists()
    remaining = set(service.list_cloud_backups())
    assert remaining == {future_2, created}
    assert not future_1.exists()
