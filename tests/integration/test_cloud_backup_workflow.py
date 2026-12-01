import os
from pathlib import Path

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from thunar_action_hub.config import ConfigManager
from thunar_action_hub.core.models import Action, AssetConflictPolicy, ConflictPolicy
from thunar_action_hub.storage.backup_service import BackupError, BackupService
from thunar_action_hub.storage.deployer import AssetDeployer
from thunar_action_hub.storage.packager import ActionPackager
from thunar_action_hub.ui.views.settings_dialog import SettingsDialog
from thunar_action_hub.ui.views.transfer_dialog import (
    ConflictResolutionDialog,
    DataTransferDialog,
)


def test_settings_dialog_validation_and_persistence(
    qapp: QApplication,
    tmp_path: Path,
    xdg_config_home: Path,
) -> None:
    assert qapp is not None
    cfg = ConfigManager(ini_path=xdg_config_home / "settings.ini")
    dlg = SettingsDialog(cfg)

    dlg.cloud_dir_edit.setText(str(tmp_path / "missing_folder"))
    dlg.accept()
    assert dlg.result() == 0
    assert "does not exist" in dlg.validation_label.text()

    cloud_dir = tmp_path / "Nextcloud"
    cloud_dir.mkdir()
    dlg.cloud_dir_edit.setText(str(cloud_dir))
    dlg.auto_backup_checkbox.setChecked(False)
    dlg.retention_spin.setValue(4)
    dlg.accept()
    assert dlg.result() == 1

    reloaded = ConfigManager(ini_path=xdg_config_home / "settings.ini")
    assert reloaded.cloud_backup_dir == cloud_dir
    assert reloaded.auto_backup_enabled is False
    assert reloaded.backup_retention_count == 4


def test_e2e_selective_export_cross_home_and_disaster_recovery(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    # Machine A (Alice)
    alice_home = tmp_path / "alice_home"
    alice_cfg_dir = tmp_path / "alice_cfg"
    alice_data_dir = tmp_path / "alice_data"
    alice_scripts = alice_data_dir / "thunar-action-hub" / "scripts"
    alice_scripts.mkdir(parents=True)
    (alice_home / "Pictures").mkdir(parents=True)
    alice_cfg_dir.mkdir()
    monkeypatch.setenv("HOME", str(alice_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(alice_cfg_dir))
    monkeypatch.setenv("XDG_DATA_HOME", str(alice_data_dir))

    script = alice_scripts / "alice_tool.sh"
    script.write_text("#!/bin/sh\necho alice\n", encoding="utf-8")
    script.chmod(0o755)
    icon = alice_home / "Pictures" / "alice.png"
    icon.write_bytes(b"ALICE-ICON")

    cloud_dir = tmp_path / "CloudSync"
    cloud_dir.mkdir()

    alice_cfg = ConfigManager()
    alice_cfg.cloud_backup_dir = cloud_dir
    alice_cfg.backup_retention_count = 3
    alice_service = BackupService(config=alice_cfg)

    alice_actions = [
        Action(
            unique_id="10-1",
            name="Alice Tool",
            icon=str(icon),
            command=f"{script} %f",
            localized_names={"de": "Alice Werkzeug"},
            extra_elements=["<upper>-1</upper>"],
            enabled=True,
        ),
        Action(
            unique_id="10-2",
            name="Alice Disabled",
            command="echo hidden",
            enabled=False,
        ),
    ]
    alice_service.save_workspace(alice_actions)

    alice_dlg = DataTransferDialog(
        current_actions=alice_actions,
        backup_service=alice_service,
        config=alice_cfg,
    )
    snap = alice_dlg.create_backup()
    assert snap is not None and snap.exists()

    selective_bundle = tmp_path / "selective.uca.tar.gz"
    # Export only action 10-1 selectively.
    item_1 = alice_dlg.export_list.item(1)
    assert item_1 is not None
    item_1.setCheckState(Qt.CheckState.Unchecked)
    assert alice_dlg.export_selected(selective_bundle)

    # Wipe Alice's local files completely and restore from cloud snapshot.
    alice_service.uca_path.unlink()
    alice_service.disabled_store.path.unlink()
    script.unlink()
    icon.unlink()

    monkeypatch.setattr(
        DataTransferDialog,
        "confirm_full_restore",
        lambda _self, _path: True,
    )
    monkeypatch.setattr(
        DataTransferDialog,
        "confirm_executable_bundle_import",
        lambda _self, _loaded: True,
    )
    wiped_dlg = DataTransferDialog(
        current_actions=[],
        backup_service=BackupService(config=alice_cfg),
        config=alice_cfg,
    )
    assert wiped_dlg.restore_snapshot(snap)
    restored = BackupService(config=alice_cfg).load_workspace()
    assert [a.unique_id for a in restored] == ["10-1", "10-2"]
    assert restored[0].localized_names == {"de": "Alice Werkzeug"}
    assert restored[0].extra_elements == ["<upper>-1</upper>"]
    assert restored[1].enabled is False
    assert script.exists() and os.access(script, os.X_OK)
    assert Path(restored[0].icon).read_bytes() == b"ALICE-ICON"

    # Machine B (Bob): import Alice's selective bundle into a different $HOME.
    bob_home = tmp_path / "bob_home"
    bob_cfg_dir = tmp_path / "bob_cfg"
    bob_data_dir = tmp_path / "bob_data"
    bob_home.mkdir()
    bob_cfg_dir.mkdir()
    bob_data_dir.mkdir()
    monkeypatch.setenv("HOME", str(bob_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(bob_cfg_dir))
    monkeypatch.setenv("XDG_DATA_HOME", str(bob_data_dir))

    bob_cfg = ConfigManager()
    bob_service = BackupService(config=bob_cfg)
    bob_dlg = DataTransferDialog(
        current_actions=[],
        backup_service=bob_service,
        config=bob_cfg,
    )
    assert bob_dlg.load_import_preview(selective_bundle)
    assert bob_dlg.execute_import()

    bob_loaded = BackupService(config=bob_cfg).load_workspace()
    assert len(bob_loaded) == 1
    expected_bob_script = bob_data_dir / "thunar-action-hub" / "scripts" / "alice_tool.sh"
    expected_bob_icon = bob_data_dir / "thunar-action-hub" / "icons" / "alice.png"
    assert bob_loaded[0].command == f"{expected_bob_script} %f"
    assert bob_loaded[0].icon == str(expected_bob_icon)
    assert expected_bob_script.exists() and os.access(expected_bob_script, os.X_OK)
    assert expected_bob_icon.read_bytes() == b"ALICE-ICON"


def test_e2e_action_and_asset_collision_policies(
    qapp: QApplication,
    tmp_path: Path,
    tmp_home: Path,
    xdg_config_home: Path,
    xdg_data_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True)
    script = scripts_dir / "shared.sh"
    script.write_text("#!/bin/sh\necho incoming\n", encoding="utf-8")
    script.chmod(0o755)
    icon_src = tmp_home / "shared.png"
    icon_src.write_bytes(b"INCOMING-PNG")

    archive = tmp_path / "incoming.uca.tar.gz"
    ActionPackager().export_bundle(
        [
            Action(
                unique_id="in-1",
                name="Shared Name",
                icon=str(icon_src),
                command=f"{script} %f",
                description="Incoming Desc",
            )
        ],
        archive,
    )

    # Create conflicting local files & an existing action matching by name (different UID).
    script.write_text("#!/bin/sh\necho existing\n", encoding="utf-8")
    existing_icon = xdg_data_home / "thunar-action-hub" / "icons" / "shared.png"
    existing_icon.parent.mkdir(parents=True)
    existing_icon.write_bytes(b"EXISTING-PNG")

    existing_action = Action(
        unique_id="existing-shortcut-id",
        name="Shared Name",
        command="echo original",
        description="Original Desc",
    )

    cfg = ConfigManager(ini_path=xdg_config_home / "test.ini")
    service = BackupService(config=cfg)
    service.save_workspace([existing_action])

    def _run_import(
        action_policy: ConflictPolicy,
        asset_policy: AssetConflictPolicy,
    ) -> list[Action]:
        dlg = DataTransferDialog(
            current_actions=service.load_workspace(),
            backup_service=service,
            config=cfg,
            packager=ActionPackager(),
            deployer=AssetDeployer(),
        )
        assert dlg.load_import_preview(archive)
        monkeypatch.setattr(
            dlg,
            "confirm_executable_bundle_import",
            lambda _loaded: True,
        )
        monkeypatch.setattr(
            dlg,
            "resolve_action_conflicts",
            lambda collisions: {c.incoming.unique_id: action_policy for c in collisions},
        )
        monkeypatch.setattr(
            dlg,
            "resolve_asset_conflicts",
            lambda sc, ic: (
                {c.archive_path: asset_policy for c in sc},
                {c.archive_path: asset_policy for c in ic},
            ),
        )
        assert dlg.execute_import()
        return service.load_workspace()

    # 1. SKIP preserves existing action and files.
    after_skip = _run_import(ConflictPolicy.SKIP, AssetConflictPolicy.KEEP_EXISTING)
    assert [(a.unique_id, a.description) for a in after_skip] == [
        ("existing-shortcut-id", "Original Desc")
    ]
    assert script.read_text(encoding="utf-8").endswith("existing\n")

    # 2. IMPORT_AS_COPY + RENAME creates fresh UID and renamed script/icon with rewritten command.
    after_copy = _run_import(ConflictPolicy.IMPORT_AS_COPY, AssetConflictPolicy.RENAME)
    assert len(after_copy) == 2
    assert after_copy[0].unique_id == "existing-shortcut-id"
    assert after_copy[1].unique_id != "in-1"
    assert after_copy[1].unique_id != "existing-shortcut-id"
    assert str(scripts_dir / "shared_1.sh") in after_copy[1].command
    assert after_copy[1].icon == str(existing_icon.with_name("shared_1.png"))

    # Reset to single existing action and test OVERWRITE preserving existing unique_id.
    service.save_workspace([existing_action])
    after_overwrite = _run_import(ConflictPolicy.OVERWRITE, AssetConflictPolicy.OVERWRITE)
    assert len(after_overwrite) == 1
    assert after_overwrite[0].unique_id == "existing-shortcut-id"
    assert after_overwrite[0].description == "Incoming Desc"
    assert script.read_text(encoding="utf-8").endswith("incoming\n")
    assert existing_icon.read_bytes() == b"INCOMING-PNG"


def test_conflict_resolution_dialog_apply_all(qapp: QApplication) -> None:
    assert qapp is not None
    dlg = ConflictResolutionDialog(
        title="Action Conflict",
        summary="Conflict details",
        options=[
            ("Overwrite", ConflictPolicy.OVERWRITE.value),
            ("Skip", ConflictPolicy.SKIP.value),
        ],
    )
    dlg.policy_combo.setCurrentIndex(1)
    dlg.apply_all_checkbox.setChecked(True)
    dlg.accept()
    assert dlg.result() == 1
    assert dlg.selected_value == ConflictPolicy.SKIP.value
    assert dlg.apply_to_all is True


def test_import_and_restore_rollback_deployed_assets_on_save_failure(
    qapp: QApplication,
    tmp_path: Path,
    tmp_home: Path,
    xdg_config_home: Path,
    xdg_data_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True)
    script = scripts_dir / "rollback_target.sh"
    script.write_text("#!/bin/sh\necho incoming\n", encoding="utf-8")
    script.chmod(0o755)
    icon_src = tmp_home / "rb_icon.png"
    icon_src.write_bytes(b"INCOMING-ICON")

    archive = tmp_path / "tx.uca.tar.gz"
    ActionPackager().export_bundle(
        [
            Action(
                unique_id="tx-1",
                name="TX Action",
                icon=str(icon_src),
                command=f"{script} %f",
            )
        ],
        archive,
        bundle_type="full_backup",
    )

    # Restore pre-existing local script and omit the icon so rollback tests both overwrite + unlink.
    script.write_text("#!/bin/sh\necho original\n", encoding="utf-8")
    icons_dir = xdg_data_home / "thunar-action-hub" / "icons"
    deployed_icon = icons_dir / "rb_icon.png"
    assert not deployed_icon.exists()

    cfg = ConfigManager(ini_path=xdg_config_home / "tx.ini")
    service = BackupService(config=cfg)
    service.save_workspace([Action(unique_id="orig-1", name="Original", command="echo orig")])

    monkeypatch.setattr(
        service,
        "save_workspace",
        lambda *_a, **_kw: (_ for _ in ()).throw(BackupError("simulated uca save failure")),
    )

    dlg = DataTransferDialog(
        current_actions=service.load_workspace(),
        backup_service=service,
        config=cfg,
        packager=ActionPackager(),
        deployer=AssetDeployer(),
    )
    errors: list[str] = []
    monkeypatch.setattr(dlg, "confirm_executable_bundle_import", lambda _loaded: True)
    monkeypatch.setattr(dlg, "show_error", lambda _t, m: errors.append(m))
    monkeypatch.setattr(
        dlg,
        "resolve_asset_conflicts",
        lambda sc, ic: (
            {c.archive_path: AssetConflictPolicy.OVERWRITE for c in sc},
            {c.archive_path: AssetConflictPolicy.OVERWRITE for c in ic},
        ),
    )

    assert dlg.load_import_preview(archive)
    assert dlg.execute_import() is False
    assert script.read_text(encoding="utf-8") == "#!/bin/sh\necho original\n"
    assert not deployed_icon.exists()
    assert errors and "simulated uca save failure" in errors[-1]

    assert dlg.restore_snapshot(archive) is False
    assert script.read_text(encoding="utf-8") == "#!/bin/sh\necho original\n"
    assert not deployed_icon.exists()


def test_transfer_dialog_async_ui_clicks_and_error_paths(
    qapp: QApplication,
    tmp_path: Path,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    cloud_dir = tmp_path / "CloudUI"
    cloud_dir.mkdir()
    cfg = ConfigManager(ini_path=xdg_config_home / "ui_transfer.ini")
    cfg.cloud_backup_dir = cloud_dir
    service = BackupService(config=cfg)
    actions = [Action(unique_id="ui-1", name="UI Action", command="echo ui")]
    service.save_workspace(actions)

    dlg = DataTransferDialog(
        current_actions=actions,
        backup_service=service,
        config=cfg,
    )
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(dlg, "show_error", lambda t, m: errors.append((t, m)))

    # Async cloud backup button click.
    before_count = dlg.backups_list.count()
    dlg.create_backup_btn.click()
    dlg.wait_for_pending_tasks()
    assert dlg.backups_list.count() == before_count + 1

    # Async export button click.
    export_target = tmp_path / "ui_export"
    monkeypatch.setattr(dlg, "_choose_export_path", lambda: str(export_target))
    dlg.export_btn.click()
    dlg.wait_for_pending_tasks()
    exported_archive = Path(f"{export_target}.uca.tar.gz")
    assert exported_archive.exists()

    # Empty export selection error path.
    dlg.clear_export_btn.click()
    assert dlg.export_selected(tmp_path / "empty.uca.tar.gz") is False
    assert any(t == "Nothing Selected" for t, _ in errors)

    # Preview invalid bundle error path + valid preview via click.
    assert dlg.load_import_preview(tmp_path / "nonexistent.uca.tar.gz") is False
    assert any(t == "Invalid Bundle" for t, _ in errors)

    dlg.import_path_edit.setText(str(exported_archive))
    dlg.preview_import_btn.click()
    dlg.wait_for_pending_tasks()
    assert dlg.apply_import_btn.isEnabled()

    # Apply import via click (overwrite existing action).
    monkeypatch.setattr(dlg, "confirm_executable_bundle_import", lambda _loaded: True)
    monkeypatch.setattr(
        dlg,
        "resolve_action_conflicts",
        lambda cols: {c.incoming.unique_id: ConflictPolicy.OVERWRITE for c in cols},
    )
    dlg.apply_import_btn.click()
    dlg.wait_for_pending_tasks()
    assert "Imported" in dlg.status_label.text()

    # Restore via click.
    dlg.backups_list.setCurrentRow(0)
    monkeypatch.setattr(dlg, "confirm_full_restore", lambda _p: True)
    dlg.restore_backup_btn.click()
    dlg.wait_for_pending_tasks()
    assert "Restored" in dlg.status_label.text()

    dlg.reject()
