from pathlib import Path

from thunar_action_hub.config import ConfigManager
from thunar_action_hub.core.models import Action
from thunar_action_hub.storage.backup_service import BackupService
from thunar_action_hub.storage.packager import ActionPackager


def test_consecutive_saves_create_updated_backups_in_same_session(
    tmp_path: Path,
    xdg_config_home: Path,
) -> None:
    cloud_dir = tmp_path / "cloud_backups"
    cloud_dir.mkdir()

    cfg = ConfigManager(ini_path=xdg_config_home / "unit_backup.ini")
    cfg.cloud_backup_dir = cloud_dir
    cfg.auto_backup_enabled = True
    cfg.backup_retention_count = 5

    service = BackupService(config=cfg)

    save_1 = [Action(unique_id="1", name="First", command="echo first", enabled=True)]
    save_2 = [
        Action(unique_id="1", name="First", command="echo first", enabled=True),
        Action(unique_id="2", name="Second", command="echo second", enabled=True),
    ]
    save_3 = [
        Action(unique_id="1", name="First Updated", command="echo updated", enabled=True),
        Action(unique_id="2", name="Second", command="echo second", enabled=False),
    ]

    service.save_workspace(save_1)
    service.save_workspace(save_2)
    service.save_workspace(save_3)

    backups = service.list_cloud_backups()
    assert len(backups) == 3

    newest = ActionPackager().inspect_archive(backups[0])
    assert [(a.unique_id, a.name, a.command) for a in newest.bundle.actions] == [
        ("1", "First Updated", "echo updated")
    ]
    assert [
        (rec.action.unique_id, rec.action.enabled) for rec in newest.bundle.disabled_records
    ] == [("2", False)]

    # Retention pruning applies across consecutive auto-backups too.
    cfg.backup_retention_count = 2
    save_4 = [Action(unique_id="4", name="Fourth", command="echo fourth", enabled=True)]
    service.save_workspace(save_4)

    pruned_backups = service.list_cloud_backups()
    assert len(pruned_backups) == 2
    latest = ActionPackager().inspect_archive(pruned_backups[0])
    assert [a.unique_id for a in latest.bundle.actions] == ["4"]
