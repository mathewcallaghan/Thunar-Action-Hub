import shutil
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication

from thunar_action_hub.config import ConfigManager
from thunar_action_hub.core.models import Action
from thunar_action_hub.core.uca_parser import UcaParser
from thunar_action_hub.storage.backup_service import BackupService
from thunar_action_hub.ui.models.action_table_model import COL_STATUS
from thunar_action_hub.ui.views.action_editor_dialog import ActionEditorDialog
from thunar_action_hub.ui.views.main_window import MainWindow


def test_e2e_cross_desktop_managed_script_terminal_pause_admin_round_trip(
    qapp: QApplication,
    xdg_config_home: Path,
    xdg_data_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    present = {"x-terminal-emulator", "bash", "pkexec", "xdg-open"}
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in present else None,
    )

    cfg = ConfigManager(ini_path=xdg_config_home / "e2e_exec.ini")
    service = BackupService(config=cfg)
    service.save_workspace([])

    win = MainWindow(backup_service=service, config=cfg)
    win.wait_for_pending_tasks()

    def _create_exec(dlg: ActionEditorDialog) -> int:
        dlg.name_edit.setText("System Check")
        dlg.command_tab.set_managed_mode(True)
        dlg.command_tab.script_editor.editor.setPlainText(
            "#!/usr/bin/env bash\necho checking\n"
        )
        dlg.command_tab.script_editor.set_execution_options(
            run_in_terminal=True,
            pause_after_finish=True,
            require_admin=True,
        )
        dlg.type_checkboxes["other-files"].setChecked(True)
        dlg.accept()
        return dlg.result()

    monkeypatch.setattr(ActionEditorDialog, "exec", _create_exec)
    win.add_button.click()
    win.wait_for_pending_tasks()

    actions = win.model.all_actions()
    assert len(actions) == 1
    saved_cmd = actions[0].command
    assert saved_cmd.startswith("x-terminal-emulator -e bash -c 'pkexec ")
    assert 'read -n 1 -s -r -p "Press any key to close..."' in saved_cmd
    assert "exo-open" not in saved_cmd
    assert win.model.data(win.model.index(0, COL_STATUS)) == "OK"
    assert not win.audit_alert_label.isVisible()

    expected_script = xdg_data_home / "thunar-action-hub" / "scripts" / "system_check"
    assert expected_script.is_file()
    win.close()

    reloaded = MainWindow(config=cfg)
    reloaded.wait_for_pending_tasks()
    disk_actions = UcaParser().parse_file(service.uca_path)
    assert len(disk_actions) == 1
    assert disk_actions[0].command == saved_cmd

    reopen_dlg = ActionEditorDialog(
        reloaded.model.action_at(0),
        scripts_dir=reloaded.managed_scripts_dir,
    )
    assert reopen_dlg.command_tab.is_managed_mode() is True
    assert reopen_dlg.command_tab.script_editor.relative_script_name() == "system_check"
    assert reopen_dlg.command_tab.script_editor.execution_options() == (True, True, True)
    reopen_dlg.reject()
    reloaded.close()


def test_e2e_legacy_xfce_actions_migrate_and_persist_in_non_xfce_env(
    qapp: QApplication,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    present = {"x-terminal-emulator", "xdg-open", "bash"}
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in present else None,
    )

    cfg = ConfigManager(ini_path=xdg_config_home / "e2e_migrate.ini")
    service = BackupService(config=cfg)
    service.save_workspace(
        [
            Action(unique_id="leg-1", name="Open File", command="exo-open %f"),
            Action(
                unique_id="leg-2",
                name="Legacy Pause",
                command=(
                    'xfce4-terminal -e "bash -c \'echo hi; '
                    'echo; read -n 1 -s -r -p \\"Press...\\"\'"'
                ),
            ),
        ]
    )

    win = MainWindow(backup_service=service, config=cfg)
    win.wait_for_pending_tasks()
    win.show()

    assert win.audit_alert_label.isVisible()
    assert win.audit_alert_label.text() == "⚠️ 2 Actions Need Attention"

    win.table_view.selectRow(0)
    assert win.migrate_action_button.isVisible()
    win.migrate_action_button.click()
    win.wait_for_pending_tasks()

    win.table_view.selectRow(1)
    assert win.migrate_action_button.isVisible()
    win.migrate_action_button.click()
    win.wait_for_pending_tasks()

    assert not win.audit_alert_label.isVisible()
    assert win.model.data(win.model.index(0, COL_STATUS)) == "OK"
    assert win.model.data(win.model.index(1, COL_STATUS)) == "OK"

    persisted = UcaParser().parse_file(service.uca_path)
    assert [a.command for a in persisted] == [
        "xdg-open %f",
        (
            "x-terminal-emulator -e bash -c "
            '\'echo hi; echo; read -n 1 -s -r -p "Press any key to close..."\''
        ),
    ]
    win.close()
