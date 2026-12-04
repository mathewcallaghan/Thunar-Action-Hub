import os
import subprocess
import urllib.parse
from pathlib import Path

import pytest
from PyQt6.QtCore import QItemSelectionModel, Qt, QUrl
from PyQt6.QtWidgets import (
    QApplication,
    QLabel,
    QMenu,
    QTableWidget,
    QToolButton,
)

from thunar_action_hub.config import ConfigManager
from thunar_action_hub.core.models import Action
from thunar_action_hub.core.uca_parser import UcaParser
from thunar_action_hub.storage.backup_service import BackupError, BackupService
from thunar_action_hub.storage.deployer import AssetDeployError
from thunar_action_hub.storage.packager import ActionPackager
from thunar_action_hub.ui.models.action_table_model import COL_ENABLED, COL_STATUS
from thunar_action_hub.ui.theme import is_dark_palette, status_colors
from thunar_action_hub.ui.views.about_dialog import AboutDialog
from thunar_action_hub.ui.views.action_editor_dialog import ActionEditorDialog
from thunar_action_hub.ui.views.main_window import MainWindow
from thunar_action_hub.ui.views.script_editor_dialog import ScriptEditorDialog
from thunar_action_hub.ui.views.settings_dialog import SettingsDialog
from thunar_action_hub.ui.views.transfer_dialog import DataTransferDialog


def _make_window(
    xdg_config_home: Path,
    actions: list[Action],
) -> tuple[MainWindow, ConfigManager]:
    cfg = ConfigManager(ini_path=xdg_config_home / "hub.ini")
    service = BackupService(config=cfg)
    service.save_workspace(actions)
    win = MainWindow(backup_service=service, config=cfg)
    win.wait_for_pending_tasks()
    return win, cfg


def test_search_filter_and_reorder_guard(
    qapp: QApplication,
    xdg_config_home: Path,
) -> None:
    assert qapp is not None
    win, cfg = _make_window(
        xdg_config_home,
        [
            Action(unique_id="1", name="Alpha", command="echo a", submenu="Tools"),
            Action(unique_id="2", name="Beta", command="ffmpeg -i %f", patterns="*.mp4"),
        ],
    )
    bar = win.statusBar()
    assert bar is not None
    initial_labels = bar.findChildren(QLabel)
    assert win.status_count_label in initial_labels
    assert win.model.rowCount() == 2
    assert win.status_count_label.text() == "2 Actions | 1 Submenu"

    win.table_view.selectRow(1)
    assert win.move_up_button.isEnabled()
    assert not win.move_down_button.isEnabled()

    win.search_edit.setText("ffmpeg")
    assert win.status_count_label.text() == "2 Actions | 1 Submenu | 1 Filtered"
    assert bar.findChildren(QLabel) == initial_labels
    assert win.model.rowCount() == 1

    win.search_edit.setText("")
    assert win.status_count_label.text() == "2 Actions | 1 Submenu"
    assert bar.findChildren(QLabel) == initial_labels

    win.show()
    qapp.processEvents()
    assert not win.status_count_label.isHidden()
    bar.showMessage("Saved test", 4000)
    assert win.status_count_label.isHidden()
    bar.clearMessage()
    assert not win.status_count_label.isHidden()
    win.search_edit.setText("ffmpeg")
    assert not win.move_up_button.isEnabled()
    assert not win.move_down_button.isEnabled()
    assert "filter" in win.move_up_button.toolTip().lower()
    assert not win.model.move_up(0)

    win.search_edit.setText("")
    assert win.model.rowCount() == 2

    win.table_view.selectRow(1)
    win.move_up_button.click()
    win.wait_for_pending_tasks()
    assert [a.unique_id for a in win.model.all_actions()] == ["2", "1"]

    win.table_view.selectRow(0)
    win.move_down_button.click()
    win.wait_for_pending_tasks()
    reloaded = MainWindow(config=cfg)
    reloaded.wait_for_pending_tasks()
    assert [a.unique_id for a in reloaded.model.all_actions()] == ["1", "2"]


def test_toggle_enable_keeps_row_in_place_and_persists(
    qapp: QApplication,
    xdg_config_home: Path,
) -> None:
    assert qapp is not None
    win, cfg = _make_window(
        xdg_config_home,
        [
            Action(unique_id="1", name="First", command="echo 1", enabled=True),
            Action(unique_id="2", name="Second", command="echo 2", enabled=True),
        ],
    )
    idx = win.model.index(0, COL_ENABLED)
    assert win.model.setData(idx, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
    win.wait_for_pending_tasks()
    assert win.model.rowCount() == 2
    toggled = win.model.action_at(0)
    assert toggled is not None
    assert toggled.enabled is False

    reloaded = MainWindow(config=cfg)
    reloaded.wait_for_pending_tasks()
    actions = reloaded.model.all_actions()
    assert [(a.unique_id, a.enabled) for a in actions] == [("1", False), ("2", True)]


def test_add_edit_duplicate_delete_and_inspector(
    qapp: QApplication,
    xdg_config_home: Path,
    tmp_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    script = tmp_home / "bin" / "ok.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    script.chmod(0o755)

    win, cfg = _make_window(
        xdg_config_home,
        [
            Action(
                unique_id="1",
                name="Script Action",
                command=f"{script} %f",
                localized_names={"fr": "Scripte"},
            )
        ],
    )
    assert not win.windowIcon().isNull()
    assert not win.windowIcon().pixmap(24, 24).isNull()
    assert not win.windowIcon().pixmap(128, 128).isNull()
    assert not any(lbl.text() == "Thunar Action Hub" for lbl in win.findChildren(QLabel))
    central = win.centralWidget()
    assert central is not None
    root_layout = central.layout()
    assert root_layout is not None
    top_item = root_layout.itemAt(0)
    assert top_item is not None
    header_layout = top_item.layout()
    assert header_layout is not None
    first_item = header_layout.itemAt(0)
    second_item = header_layout.itemAt(1)
    stretch_item = header_layout.itemAt(2)
    last_item = header_layout.itemAt(header_layout.count() - 1)
    assert first_item is not None and first_item.widget() is win.save_changes_button
    assert second_item is not None and second_item.widget() is win.reload_button
    assert stretch_item is not None and stretch_item.spacerItem() is not None
    assert last_item is not None and last_item.widget() is win.options_button
    assert not hasattr(win, "dependency_panel")
    assert win.findChildren(QTableWidget) == []
    vheader = win.table_view.verticalHeader()
    assert vheader is not None and not vheader.isVisible()

    vheader = win.table_view.verticalHeader()
    assert vheader is not None and vheader.defaultSectionSize() == 32
    assert win.table_view.itemDelegateForColumn(COL_STATUS) is not None
    assert win.search_edit.isClearButtonEnabled()

    win.show()
    qapp.processEvents()
    win.table_view.selectRow(0)
    inspector = win.inspector_text.toPlainText()
    assert "Unique ID" in inspector and "1" in inspector
    assert str(script) in inspector
    assert "[external (unbundled)]" in inspector
    assert "1 name(s)" in inspector
    assert "normalizes uca.xml structure" in inspector
    assert win.copy_command_button.isVisible()
    win.copy_command_button.click()
    clipboard = QApplication.clipboard()
    assert clipboard is not None and clipboard.text() == f"{script} %f"

    monkeypatch.setattr(
        win,
        "open_action_editor",
        lambda _a, duplicate_mode=False: Action(
            unique_id="2", name="Added", command="echo added"
        ),
    )
    win.add_button.click()
    win.wait_for_pending_tasks()
    assert [a.unique_id for a in win.model.all_actions()] == ["1", "2"]

    win.table_view.selectRow(1)
    monkeypatch.setattr(
        win,
        "open_action_editor",
        lambda a, duplicate_mode=False: Action(
            unique_id=a.unique_id if a else "2",
            name="Edited",
            command="echo edited",
        ),
    )
    win.edit_button.click()
    win.wait_for_pending_tasks()
    assert win.model.all_actions()[1].name == "Edited"

    win.table_view.selectRow(1)
    monkeypatch.setattr(
        win,
        "open_action_editor",
        lambda _a, duplicate_mode=False: Action(
            unique_id="3", name="Edited (Copy)", command="echo edited"
        ),
    )
    win.duplicate_button.click()
    win.wait_for_pending_tasks()
    assert [a.unique_id for a in win.model.all_actions()] == ["1", "2", "3"]

    win.table_view.selectRow(2)
    monkeypatch.setattr(win, "confirm_delete", lambda _a: False)
    win.delete_button.click()
    assert len(win.model.all_actions()) == 3

    monkeypatch.setattr(win, "confirm_delete", lambda _a: True)
    win.delete_button.click()
    win.wait_for_pending_tasks()
    reloaded = MainWindow(config=cfg)
    reloaded.wait_for_pending_tasks()
    assert [a.unique_id for a in reloaded.model.all_actions()] == ["1", "2"]
    reloaded.close()
    win.close()


def test_external_modification_prompt_reload_overwrite_and_cancel(
    qapp: QApplication,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    win, _cfg = _make_window(
        xdg_config_home,
        [Action(unique_id="1", name="Initial", command="echo 1")],
    )
    assert win.workspace_state == "saved"
    assert win.workspace_state_badge.text() == "🟢 Saved"
    assert not win.save_changes_button.isEnabled()

    uca_path = win.backup_service.uca_path
    uca_path.write_text(
        UcaParser().serialize([Action(unique_id="99", name="External", command="ls")]),
        encoding="utf-8",
    )

    # Cancel keeps pending local edits in the model and enables Save Changes recovery.
    monkeypatch.setattr(win, "prompt_external_modification", lambda: "cancel")
    idx = win.model.index(0, COL_ENABLED)
    win.model.setData(idx, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
    win.wait_for_pending_tasks()
    local_after_cancel = win.model.all_actions()
    assert [(a.unique_id, a.enabled) for a in local_after_cancel] == [("1", False)]
    assert win.workspace_state == "external_modification"
    assert win.workspace_state_badge.text() == "🔴 External Modification"
    assert win.save_changes_button.isEnabled()

    # Clicking Save Changes after Cancel lets the user commit via Overwrite.
    monkeypatch.setattr(win, "prompt_external_modification", lambda: "overwrite")
    win.save_changes_button.click()
    win.wait_for_pending_tasks()
    assert UcaParser().parse_file(uca_path) == []
    assert win.workspace_state == "saved"
    assert not win.save_changes_button.isEnabled()

    # Reload discards conflicting local edits and restores disk state.
    uca_path.write_text(
        UcaParser().serialize([Action(unique_id="100", name="External2", command="ls")]),
        encoding="utf-8",
    )
    monkeypatch.setattr(win, "prompt_external_modification", lambda: "reload")
    idx2 = win.model.index(0, COL_ENABLED)
    win.model.setData(idx2, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
    win.wait_for_pending_tasks()
    assert [(a.unique_id, a.enabled) for a in win.model.all_actions()] == [
        ("1", False),
        ("100", True),
    ]
    assert win.workspace_state == "saved"
    win.refresh_audit()
    win.wait_for_pending_tasks()


def test_workspace_badge_backup_warning_and_close_drains_workers(
    qapp: QApplication,
    tmp_path: Path,
    xdg_config_home: Path,
) -> None:
    assert qapp is not None
    cfg = ConfigManager(ini_path=xdg_config_home / "warn.ini")
    cfg.cloud_backup_dir = tmp_path / "unmounted_cloud"
    cfg.auto_backup_enabled = True
    service = BackupService(config=cfg)
    service.save_workspace([Action(unique_id="1", name="One", command="echo 1")])

    win = MainWindow(backup_service=service, config=cfg)
    win.wait_for_pending_tasks()
    idx = win.model.index(0, COL_ENABLED)
    win.model.setData(idx, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
    win.wait_for_pending_tasks()
    assert win.workspace_state == "backup_warning"
    assert win.workspace_state_badge.text() == "🟠 Backup Warning"
    win.close()


def test_main_window_surfaces_load_and_save_errors(
    qapp: QApplication,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    assert qapp is not None
    win, _cfg = _make_window(
        xdg_config_home,
        [Action(unique_id="1", name="One", command="echo 1")],
    )
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(win, "show_error", lambda title, msg: errors.append((title, msg)))

    monkeypatch.setattr(
        win.backup_service,
        "save_workspace",
        lambda *_a, **_kw: (_ for _ in ()).throw(BackupError("disk write error")),
    )
    idx = win.model.index(0, COL_ENABLED)
    win.model.setData(idx, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
    win.wait_for_pending_tasks()
    assert ("Save failed", "disk write error") in errors
    assert win.workspace_state == "modified"
    assert win.save_changes_button.isEnabled()
    assert win.model.all_actions()[0].enabled is False

    monkeypatch.setattr(
        win.backup_service,
        "load_workspace",
        lambda: (_ for _ in ()).throw(BackupError("corrupt uca.xml")),
    )
    win.load_actions()
    win.wait_for_pending_tasks()
    assert ("Failed to load actions", "corrupt uca.xml") in errors


def test_inspector_renders_dependency_warnings_inline_fix_and_status_alert(
    qapp: QApplication,
    tmp_home: Path,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    monkeypatch.setattr(
        "thunar_action_hub.core.auditor.shutil.which",
        lambda name: "/usr/bin/tar" if name == "tar" else None,
    )
    monkeypatch.setattr(
        "thunar_action_hub.core.auditor.os.access",
        lambda p, _m: Path(p).stat().st_mode & 0o111 != 0,
    )

    bin_dir = tmp_home / "bin"
    bin_dir.mkdir(parents=True)
    watermark = bin_dir / "watermark"
    watermark.write_text("#!/bin/sh\necho watermark\n", encoding="utf-8")
    watermark.chmod(0o644)

    win, _cfg = _make_window(
        xdg_config_home,
        [
            Action(unique_id="1", name="MissingBin", command="ffmpeg -i %f out.mp4"),
            Action(unique_id="2", name="NonExec", command="~/bin/watermark %f"),
            Action(unique_id="3", name="ValidTar", command="tar -cf out.tar %f"),
            Action(unique_id="4", name="Dynamic", command="$EDITOR %f"),
        ],
    )
    win.show()

    assert win.audit_alert_label.isVisible()
    assert win.audit_alert_label.text() == "⚠️ 2 Actions Need Attention"
    assert win.model.data(win.model.index(0, COL_STATUS)) == "⚠ Missing"
    assert win.model.data(win.model.index(1, COL_STATUS)) == "⚠ Not Executable"
    assert win.model.data(win.model.index(2, COL_STATUS)) == "OK"
    assert win.model.data(win.model.index(3, COL_STATUS)) == "⚠ Unverified"
    assert (
        win.model.data(win.model.index(0, COL_STATUS), Qt.ItemDataRole.DecorationRole)
        is not None
    )
    assert win.model.data(win.model.index(2, COL_STATUS), Qt.ItemDataRole.DecorationRole) is None

    # Selecting MissingBin renders missing binary warning box without fix button.
    win.table_view.selectRow(0)
    missing_plain = win.inspector_text.toPlainText()
    assert "Missing binary: ffmpeg" in missing_plain
    assert not win.fix_script_button.isVisible()

    # Selecting Dynamic renders unverified status without triggering attention alert.
    win.table_view.selectRow(3)
    assert "Unverified binary: $EDITOR" in win.inspector_text.toPlainText()

    # Selecting NonExec renders warning box + inline [ Fix Script (+x) ] button.
    win.table_view.selectRow(1)
    nonexec_plain = win.inspector_text.toPlainText()
    nonexec_html = win.inspector_text.toHtml()
    assert "Non-executable script: ~/bin/watermark" in nonexec_plain
    assert "[ Fix Script (+x) ]" in nonexec_plain
    assert "fix-script:" in nonexec_html
    assert win.fix_script_button.isVisible()

    # Clicking the inline repair link repairs permissions and updates alerts.
    win._on_inspector_anchor_clicked(QUrl(f"fix-script:{watermark}"))
    win.wait_for_pending_tasks()
    assert os.access(watermark, os.X_OK)
    assert win.model.data(win.model.index(1, COL_STATUS)) == "OK"
    assert not win.fix_script_button.isVisible()
    assert win.audit_alert_label.text() == "⚠️ 1 Action Needs Attention"

    # Fixing the remaining broken action clears the status bar alert.
    win.table_view.selectRow(0)
    monkeypatch.setattr(
        win,
        "open_action_editor",
        lambda a, duplicate_mode=False: Action(
            unique_id=a.unique_id if a else "1",
            name="FixedTar",
            command="tar -cf out.tar %f",
        ),
    )
    win.edit_button.click()
    win.wait_for_pending_tasks()
    assert not win.audit_alert_label.isVisible()

    # Repair error surfaces via show_error.
    errors: list[str] = []
    monkeypatch.setattr(win, "show_error", lambda _t, m: errors.append(m))
    monkeypatch.setattr(
        win._deployer,
        "repair_script_permissions",
        lambda _p: (_ for _ in ()).throw(AssetDeployError("chmod denied")),
    )
    win._on_repair_scripts_requested([watermark])
    win.wait_for_pending_tasks()
    assert errors == ["chmod denied"]
    win.close()


def test_script_editor_dialog_creates_validates_and_edits_managed_scripts(
    qapp: QApplication,
    xdg_data_home: Path,
) -> None:
    assert qapp is not None
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"

    dlg = ScriptEditorDialog(scripts_dir=scripts_dir, suggested_name="Image Resize")
    assert dlg.filename_edit.text() == "image_resize"
    assert dlg.editor.toPlainText().startswith("#!/usr/bin/env bash")

    # Switching to Python template updates shebang.
    dlg.template_combo.setCurrentIndex(1)
    assert dlg.editor.toPlainText().startswith("#!/usr/bin/env python3")

    expected_err = status_colors(dark=is_dark_palette(dlg))["missing"].name()
    assert expected_err in dlg.validation_label.styleSheet()

    # Rejects unsafe traversal names.
    dlg.filename_edit.setText("../evil.sh")
    dlg.accept()
    assert dlg.result() == 0
    assert dlg.validation_label.text() != ""

    # Auto-inserts shebang if omitted and writes with 0o755 permissions.
    dlg.filename_edit.setText("resize_tool.py")
    dlg.editor.setPlainText("print('hello')")
    dlg.accept()
    assert dlg.result() == 1
    saved = dlg.saved_path
    assert saved == scripts_dir / "resize_tool.py"
    assert saved is not None and saved.exists()
    assert os.access(saved, os.X_OK)
    content = saved.read_text(encoding="utf-8")
    assert content.startswith("#!/usr/bin/env python3\n")
    assert "print('hello')" in content

    # Re-opening in edit mode loads existing content and preserves filename.
    edit_dlg = ScriptEditorDialog(scripts_dir=scripts_dir, script_path=saved)
    assert edit_dlg.filename_edit.isReadOnly()
    assert edit_dlg.template_combo.currentIndex() == 1
    edit_dlg.editor.setPlainText("#!/usr/bin/env python3\nprint('updated')\n")
    edit_dlg.accept()
    assert edit_dlg.result() == 1
    assert "updated" in saved.read_text(encoding="utf-8")


def test_inspector_managed_script_create_edit_and_import_workflow(
    qapp: QApplication,
    tmp_home: Path,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    local_share = tmp_home / ".local" / "share"
    monkeypatch.setenv("XDG_DATA_HOME", str(local_share))

    ext_bin = tmp_home / "bin"
    ext_bin.mkdir(parents=True)
    ext_script = ext_bin / "watermark"
    ext_script.write_text("#!/bin/sh\necho external wm\n", encoding="utf-8")
    ext_script.chmod(0o755)

    scripts_dir = local_share / "thunar-action-hub" / "scripts"
    win, cfg = _make_window(
        xdg_config_home,
        [
            Action(
                unique_id="1",
                name="InlineCmd",
                command="echo %F",
                action_types=["other-files"],
            ),
            Action(
                unique_id="2",
                name="ExternalScript",
                command="~/bin/watermark %F",
                action_types=["other-files"],
            ),
        ],
    )
    win.show()
    assert not hasattr(win, "create_or_edit_script_button")

    # Row 0: no external $HOME script -> Import button hidden.
    win.table_view.selectRow(0)
    assert not win.import_script_button.isVisible()

    # Edit Row 0 via ActionEditorDialog in Managed Script mode and verify persistence.
    def _fake_exec_create(dlg: ActionEditorDialog) -> int:
        dlg.command_tab.set_managed_mode(True)
        dlg.command_tab.script_editor.editor.setPlainText("#!/usr/bin/env bash\necho ok\n")
        dlg.accept()
        return dlg.result()

    monkeypatch.setattr(ActionEditorDialog, "exec", _fake_exec_create)
    win.edit_button.click()
    win.wait_for_pending_tasks()

    created_script = scripts_dir / "inlinecmd"
    assert created_script.is_file() and os.access(created_script, os.X_OK)
    expected_managed_cmd = "~/.local/share/thunar-action-hub/scripts/inlinecmd %F"
    assert win.model.all_actions()[0].command == expected_managed_cmd
    assert "[managed]" in win.inspector_text.toPlainText()

    # Row 1: points to ~/bin/watermark -> Import to Managed is visible.
    win.table_view.selectRow(1)
    assert win.import_script_button.isVisible()
    assert "[external (unbundled)]" in win.inspector_text.toPlainText()

    win.import_script_button.click()
    win.wait_for_pending_tasks()
    imported_dest = scripts_dir / "watermark"
    assert imported_dest.exists() and os.access(imported_dest, os.X_OK)
    assert win.model.all_actions()[1].command == f"{imported_dest} %F"
    assert not win.import_script_button.isVisible()

    reloaded = MainWindow(config=cfg)
    reloaded.wait_for_pending_tasks()
    assert reloaded.model.all_actions()[0].command == expected_managed_cmd
    assert reloaded.model.all_actions()[1].command == f"{imported_dest} %F"
    reloaded.close()
    win.close()


def test_main_window_has_no_restart_button_and_shows_changes_saved_status(
    qapp: QApplication,
    xdg_config_home: Path,
) -> None:
    assert qapp is not None
    win, _cfg = _make_window(
        xdg_config_home,
        [Action(unique_id="1", name="Test", command="echo 1", enabled=True)],
    )
    assert not hasattr(win, "restart_thunar_btn")
    assert not hasattr(win, "thunar_hint_label")

    idx = win.model.index(0, COL_ENABLED)
    win.model.setData(idx, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
    win.wait_for_pending_tasks()

    bar = win.statusBar()
    assert bar is not None
    assert bar.currentMessage() == "Changes saved"
    win.close()


def test_restart_thunar_button_invokes_thunar_quit_safely(
    qapp: QApplication,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    win, _cfg = _make_window(
        xdg_config_home,
        [Action(unique_id="1", name="Test", command="echo 1")],
    )

    events: list[tuple[str, list[str], bool]] = []

    def _fake_run(
        cmd: list[str],
        *,
        check: bool = False,
        timeout: int | None = None,
    ) -> subprocess.CompletedProcess[str]:
        events.append(("run", list(cmd), check))
        return subprocess.CompletedProcess(cmd, 0)

    class _DummyPopen:
        def __init__(
            self,
            cmd: list[str],
            *,
            start_new_session: bool = False,
            cwd: Path | None = None,
            **_kwargs: object,
        ) -> None:
            events.append(("popen", list(cmd), start_new_session, cwd))

    wait_calls: list[int] = []
    monkeypatch.delenv("TAH_ORIG_LD_LIBRARY_PATH", raising=False)
    monkeypatch.setattr("thunar_action_hub.ui.views.main_window.shutil.which", lambda _n: None)
    monkeypatch.setattr(
        "thunar_action_hub.ui.views.main_window._wait_for_thunar_exit",
        lambda: wait_calls.append(len(events)) or True,
    )
    monkeypatch.setattr(
        "thunar_action_hub.ui.views.main_window.subprocess.run",
        _fake_run,
    )
    monkeypatch.setattr(
        "thunar_action_hub.ui.views.main_window.subprocess.Popen",
        _DummyPopen,
    )
    win.restart_thunar_action.trigger()
    assert events == []
    assert wait_calls == []
    bar = win.statusBar()
    assert bar is not None
    assert "not found" in bar.currentMessage().lower()

    monkeypatch.setattr(
        "thunar_action_hub.ui.views.main_window.shutil.which",
        lambda _n: "/usr/bin/thunar",
    )
    win.restart_thunar_action.trigger()
    win.wait_for_pending_tasks()
    assert events == [
        ("run", ["thunar", "-q"], False),
        ("popen", ["thunar"], True, Path.home()),
    ]
    assert wait_calls == [1]
    assert bar.currentMessage() == "Thunar restarted."

    # Verify AppImage environment sanitization when TAH_ORIG_LD_LIBRARY_PATH is present.
    seen_envs: list[dict[str, str] | None] = []

    def _env_run(
        _cmd: list[str],
        *,
        check: bool = False,
        timeout: int | None = None,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        seen_envs.append(env)
        return subprocess.CompletedProcess([], 0)

    class _EnvPopen:
        def __init__(
            self,
            _cmd: list[str],
            *,
            env: dict[str, str] | None = None,
            **_kwargs: object,
        ) -> None:
            seen_envs.append(env)

    monkeypatch.setattr("thunar_action_hub.ui.views.main_window.subprocess.run", _env_run)
    monkeypatch.setattr("thunar_action_hub.ui.views.main_window.subprocess.Popen", _EnvPopen)
    monkeypatch.setenv("TAH_ORIG_LD_LIBRARY_PATH", "/usr/lib/host")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/AppDir/usr/lib")
    monkeypatch.setenv("GIO_MODULE_DIR", "")
    monkeypatch.setenv("GIO_EXTRA_MODULES", "")
    monkeypatch.setenv("QT_NO_XDG_DESKTOP_PORTAL", "1")

    win.restart_thunar_action.trigger()
    win.wait_for_pending_tasks()
    assert len(seen_envs) == 2
    for child_env in seen_envs:
        assert child_env is not None
        assert child_env.get("LD_LIBRARY_PATH") == "/usr/lib/host"
        assert "TAH_ORIG_LD_LIBRARY_PATH" not in child_env
        assert "GIO_MODULE_DIR" not in child_env
        assert "GIO_EXTRA_MODULES" not in child_env
        assert "QT_NO_XDG_DESKTOP_PORTAL" not in child_env

    # Empty original LD_LIBRARY_PATH removes LD_LIBRARY_PATH override completely.
    seen_envs.clear()
    monkeypatch.setenv("TAH_ORIG_LD_LIBRARY_PATH", "")
    win.restart_thunar_action.trigger()
    win.wait_for_pending_tasks()
    assert seen_envs[0] is not None and "LD_LIBRARY_PATH" not in seen_envs[0]

    # Subprocess failure surfaces cleanly via show_error.
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(win, "show_error", lambda t, m: errors.append((t, m)))
    monkeypatch.setattr(
        "thunar_action_hub.ui.views.main_window.subprocess.run",
        lambda *_a, **_kw: (_ for _ in ()).throw(OSError("dbus timeout")),
    )
    win.restart_thunar_action.trigger()
    win.wait_for_pending_tasks()
    assert errors == [("Restart Thunar Failed", "dbus timeout")]
    win.close()


def test_wait_for_thunar_exit_polls_proc_and_handles_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from thunar_action_hub.ui.views.main_window import (
        _is_thunar_running,
        _wait_for_thunar_exit,
    )

    missing_proc = tmp_path / "missing_proc"
    assert _is_thunar_running(missing_proc) is False
    assert _wait_for_thunar_exit(proc_root=missing_proc) is True

    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    (proc_root / "self").mkdir()

    hub_pid = proc_root / "101"
    hub_pid.mkdir()
    (hub_pid / "cmdline").write_bytes(b"/usr/bin/thunar-action-hub\x00")

    zombie_pid = proc_root / "102"
    zombie_pid.mkdir()
    (zombie_pid / "cmdline").write_bytes(b"")

    vanished_pid = proc_root / "103"
    vanished_pid.mkdir()

    assert _is_thunar_running(proc_root) is False
    assert _wait_for_thunar_exit(proc_root=proc_root) is True

    thunar_pid = proc_root / "202"
    thunar_pid.mkdir()
    (thunar_pid / "cmdline").write_bytes(b"/usr/bin/thunar\x00--daemon\x00")
    assert _is_thunar_running(proc_root) is True

    # Different UID processes must be ignored without breaking proc_root.is_dir().
    real_stat = Path.stat

    class _FakeStat:
        def __init__(self, orig: os.stat_result, uid: int) -> None:
            self._orig = orig
            self.st_uid = uid

        def __getattr__(self, name: str) -> object:
            return getattr(self._orig, name)

    def _fake_stat(self_path: Path, *, follow_symlinks: bool = True) -> object:
        orig = real_stat(self_path, follow_symlinks=follow_symlinks)
        if self_path.parent == proc_root:
            return _FakeStat(orig, os.getuid() + 1)
        return orig

    monkeypatch.setattr(Path, "stat", _fake_stat)
    assert _is_thunar_running(proc_root) is False
    monkeypatch.setattr(Path, "stat", real_stat)

    # Unreadable /proc directory fails safely as not running.
    real_iterdir = Path.iterdir
    monkeypatch.setattr(
        Path,
        "iterdir",
        lambda self_path: (_ for _ in ()).throw(OSError("denied"))
        if self_path == proc_root
        else real_iterdir(self_path),
    )
    assert _is_thunar_running(proc_root) is False
    monkeypatch.setattr(Path, "iterdir", real_iterdir)

    # Polls until the thunar process exits.
    sleep_calls = 0

    def _fake_sleep(_dt: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls >= 2:
            (thunar_pid / "cmdline").unlink()

    monkeypatch.setattr("thunar_action_hub.ui.views.main_window.time.sleep", _fake_sleep)
    assert _wait_for_thunar_exit(timeout_s=1.0, poll_interval_s=0.01, proc_root=proc_root) is True
    assert sleep_calls == 2

    # Timeout returns False cleanly if thunar never exits.
    (thunar_pid / "cmdline").write_bytes(b"thunar\x00")
    fake_clock = [0.0]

    def _fake_monotonic() -> float:
        val = fake_clock[0]
        fake_clock[0] += 0.03
        return val

    monkeypatch.setattr("thunar_action_hub.ui.views.main_window.time.monotonic", _fake_monotonic)
    monkeypatch.setattr("thunar_action_hub.ui.views.main_window.time.sleep", lambda _dt: None)
    assert _wait_for_thunar_exit(timeout_s=0.05, poll_interval_s=0.01, proc_root=proc_root) is False


def test_options_menu_wires_settings_transfer_restart_and_about(
    qapp: QApplication,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    win, _cfg = _make_window(
        xdg_config_home,
        [Action(unique_id="1", name="Test", command="echo 1")],
    )

    assert not hasattr(win, "settings_button")
    assert not hasattr(win, "transfer_button")
    assert not hasattr(win, "restart_thunar_button")
    assert win.options_button.popupMode() == QToolButton.ToolButtonPopupMode.InstantPopup

    menu = win.options_button.menu()
    assert menu is not None
    actions_by_text = {act.text(): act for act in menu.actions() if not act.isSeparator()}
    assert "⚙️ Settings..." in actions_by_text
    assert "📦 Backup & Transfer..." in actions_by_text
    assert "🔄 Restart Thunar" in actions_by_text
    assert "ℹ️ About Thunar Action Hub" in actions_by_text

    opened: list[str] = []
    monkeypatch.setattr(
        SettingsDialog,
        "exec",
        lambda self_dlg: opened.append("settings") or 0,
    )
    monkeypatch.setattr(
        DataTransferDialog,
        "exec",
        lambda self_dlg: opened.append("transfer") or 0,
    )
    monkeypatch.setattr(
        AboutDialog,
        "exec",
        lambda self_dlg: opened.append(f"about:{self_dlg.windowTitle()}") or 0,
    )

    actions_by_text["⚙️ Settings..."].trigger()
    actions_by_text["📦 Backup & Transfer..."].trigger()
    actions_by_text["ℹ️ About Thunar Action Hub"].trigger()
    assert opened == ["settings", "transfer", "about:About Thunar Action Hub"]
    win.close()


def test_startup_and_load_actions_never_terminate_or_spawn_thunar(
    qapp: QApplication,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    cfg = ConfigManager(ini_path=xdg_config_home / "startup_audit.ini")
    service = BackupService(config=cfg)
    service.save_workspace([Action(unique_id="1", name="One", command="echo 1")])

    process_calls: list[tuple[str, object]] = []

    def _forbidden_run(*args: object, **_kwargs: object) -> object:
        process_calls.append(("run", args))
        raise AssertionError("subprocess.run must not be called during startup/load")

    def _forbidden_popen(*args: object, **_kwargs: object) -> object:
        process_calls.append(("popen", args))
        raise AssertionError("subprocess.Popen must not be called during startup/load")

    def _forbidden_system(*args: object, **_kwargs: object) -> int:
        process_calls.append(("system", args))
        raise AssertionError("os.system must not be called during startup/load")

    monkeypatch.setattr("thunar_action_hub.ui.views.main_window.subprocess.run", _forbidden_run)
    monkeypatch.setattr("thunar_action_hub.ui.views.main_window.subprocess.Popen", _forbidden_popen)
    monkeypatch.setattr("os.system", _forbidden_system)

    win = MainWindow(backup_service=service, config=cfg)
    win.wait_for_pending_tasks()
    win.load_actions()
    win.wait_for_pending_tasks()

    assert process_calls == []
    assert len(win.model.all_actions()) == 1

    src_root = Path(__file__).resolve().parents[2] / "src" / "thunar_action_hub"
    for py_file in src_root.rglob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        assert "os.system" not in text
        if "subprocess" in text:
            assert py_file.name == "main_window.py"
    win.close()


def test_saving_bundled_icon_deploys_svg_and_writes_absolute_path_to_uca_xml(
    qapp: QApplication,
    xdg_config_home: Path,
    xdg_data_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    win, _cfg = _make_window(xdg_config_home, [])

    monkeypatch.setattr(
        win,
        "open_action_editor",
        lambda _a, duplicate_mode=False: Action(
            unique_id="icon-1",
            name="Terminal Tool",
            icon="tah-terminal",
            command="echo hi",
            action_types=["other-files"],
        ),
    )
    win.add_button.click()
    win.wait_for_pending_tasks()

    expected_icon = xdg_data_home / "thunar-action-hub" / "icons" / "tah-terminal.svg"
    assert expected_icon.is_file()
    assert win.model.all_actions()[0].icon == str(expected_icon)
    disk_actions = UcaParser().parse_file(win.backup_service.uca_path)
    assert disk_actions[0].icon == str(expected_icon)
    win.close()


def _select_rows(win: MainWindow, rows: list[int]) -> None:
    sel_model = win.table_view.selectionModel()
    assert sel_model is not None
    sel_model.clearSelection()
    for row in rows:
        idx = win.model.index(row, 0)
        sel_model.select(
            idx,
            QItemSelectionModel.SelectionFlag.Select
            | QItemSelectionModel.SelectionFlag.Rows,
        )


def test_context_menu_batch_submenu_toggle_export_and_multi_actions(
    qapp: QApplication,
    tmp_path: Path,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    win, cfg = _make_window(
        xdg_config_home,
        [
            Action(unique_id="1", name="One", command="echo 1", submenu="", enabled=True),
            Action(unique_id="2", name="Two", command="echo 2", submenu="Old", enabled=False),
            Action(unique_id="3", name="Three", command="echo 3", submenu="Keep", enabled=True),
        ],
    )

    # Single-row selection keeps Edit Action enabled.
    win.table_view.selectRow(0)
    single_menu = win._build_table_context_menu([0])
    single_labels = {act.text(): act for act in single_menu.actions() if not act.isSeparator()}
    assert single_labels["✏️ Edit Action"].isEnabled()

    # Multi-row selection disables Edit Action and preserves both rows on context menu.
    _select_rows(win, [0, 1])
    assert win._selected_visible_rows() == [0, 1]
    assert not win.edit_button.isEnabled()

    captured_menus: list[list[str]] = []
    monkeypatch.setattr(
        QMenu,
        "exec",
        lambda self_menu, _pos: captured_menus.append(
            [a.text() for a in self_menu.actions() if not a.isSeparator()]
        )
        or None,
    )
    row1_rect = win.table_view.visualRect(win.model.index(1, 0))
    win._show_table_context_menu(row1_rect.center())
    assert len(captured_menus) == 1
    assert "📁 Set Submenu..." in captured_menus[0]
    assert "📦 Export Selected to Archive..." in captured_menus[0]

    multi_menu = win._build_table_context_menu([0, 1])
    multi_labels = {act.text(): act for act in multi_menu.actions() if not act.isSeparator()}
    assert not multi_labels["✏️ Edit Action"].isEnabled()
    assert multi_labels["⚡ Enable Selected"].isEnabled()
    assert multi_labels["⏸️ Disable Selected"].isEnabled()

    # Batch submenu assignment persists to disk.
    monkeypatch.setattr(win, "prompt_batch_submenu", lambda _subs: "Media/Batch/")
    multi_labels["📁 Set Submenu..."].trigger()
    win.wait_for_pending_tasks()
    assert [a.submenu for a in win.model.all_actions()] == ["Media/Batch", "Media/Batch", "Keep"]

    # Batch enable / disable persists to disk.
    win._on_batch_toggle_enabled_clicked([0, 1], enabled=True)
    win.wait_for_pending_tasks()
    assert [a.enabled for a in win.model.all_actions()] == [True, True, True]

    win._on_batch_toggle_enabled_clicked([0, 1])
    win.wait_for_pending_tasks()
    assert [a.enabled for a in win.model.all_actions()] == [False, False, True]

    # Batch selective export creates a valid .uca.tar.gz bundle with only selected actions.
    export_target = tmp_path / "batch_export"
    monkeypatch.setattr(win, "_choose_batch_export_path", lambda: str(export_target))
    multi_labels["📦 Export Selected to Archive..."].trigger()
    win.wait_for_pending_tasks()
    archive_path = tmp_path / "batch_export.uca.tar.gz"
    assert archive_path.is_file()
    loaded = ActionPackager().inspect_archive(archive_path)
    assert [r.action.unique_id for r in loaded.bundle.disabled_records] == ["1", "2"]
    assert loaded.bundle.actions == []

    # Batch duplicate and batch delete update workspace cleanly.
    win._duplicate_selected_rows([0, 1])
    win.wait_for_pending_tasks()
    assert len(win.model.all_actions()) == 5

    monkeypatch.setattr(win, "confirm_delete_multiple", lambda _acts: True)
    win._delete_selected_rows([3, 4])
    win.wait_for_pending_tasks()

    reloaded = MainWindow(config=cfg)
    reloaded.wait_for_pending_tasks()
    assert [(a.unique_id, a.submenu, a.enabled) for a in reloaded.model.all_actions()] == [
        ("1", "Media/Batch", False),
        ("2", "Media/Batch", False),
        ("3", "Keep", True),
    ]
    reloaded.close()
    win.close()


def test_editing_existing_managed_script_triggers_workspace_save_and_backup(
    qapp: QApplication,
    tmp_path: Path,
    tmp_home: Path,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    local_share = tmp_home / ".local" / "share"
    monkeypatch.setenv("XDG_DATA_HOME", str(local_share))

    scripts_dir = local_share / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    managed_script = scripts_dir / "managed_tool"
    managed_script.write_text("#!/usr/bin/env bash\necho v1\n", encoding="utf-8")
    managed_script.chmod(0o755)

    cloud_dir = tmp_path / "cloud_backups"
    cloud_dir.mkdir()
    cfg = ConfigManager(ini_path=xdg_config_home / "hub_script_edit.ini")
    cfg.cloud_backup_dir = cloud_dir
    cfg.auto_backup_enabled = True

    service = BackupService(config=cfg)
    action = Action(
        unique_id="edit-1",
        name="Managed Action",
        command="~/.local/share/thunar-action-hub/scripts/managed_tool %F",
        action_types=["other-files"],
        enabled=True,
    )
    service.save_workspace([action], trigger_auto_backup=False)

    win = MainWindow(backup_service=service, config=cfg)
    win.wait_for_pending_tasks()
    win.table_view.selectRow(0)

    save_calls: list[list[Action]] = []
    real_save = service.save_workspace

    def _spy_save(
        actions: list[Action],
        *,
        force: bool = False,
        trigger_auto_backup: bool = True,
    ) -> None:
        save_calls.append(list(actions))
        real_save(actions, force=force, trigger_auto_backup=trigger_auto_backup)

    monkeypatch.setattr(service, "save_workspace", _spy_save)

    updated_payload = "#!/usr/bin/env bash\necho v2_updated\n"

    def _fake_exec_edit(dlg: ActionEditorDialog) -> int:
        assert dlg.command_tab.is_managed_mode()
        assert dlg.command_tab.script_editor.filename_edit.text() == "managed_tool"
        dlg.command_tab.script_editor.editor.setPlainText(updated_payload)
        dlg.accept()
        return dlg.result()

    monkeypatch.setattr(ActionEditorDialog, "exec", _fake_exec_edit)

    win.edit_button.click()
    win.wait_for_pending_tasks()

    assert len(save_calls) == 1
    assert win.workspace_state == "saved"

    cloud_snaps = service.list_cloud_backups()
    assert len(cloud_snaps) == 1
    loaded_cloud = ActionPackager().inspect_archive(cloud_snaps[0])
    assert loaded_cloud.script_payloads["scripts/managed_tool"] == updated_payload.encode("utf-8")

    local_snaps = service.list_local_backups()
    assert len(local_snaps) == 1
    loaded_local = ActionPackager().inspect_archive(local_snaps[0])
    assert loaded_local.script_payloads["scripts/managed_tool"] == updated_payload.encode("utf-8")
    win.close()


def test_main_window_passes_scripts_dir_to_transfer_dialog(
    qapp: QApplication,
    tmp_path: Path,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    custom_scripts = tmp_path / "custom_scripts"
    custom_scripts.mkdir()
    cfg = ConfigManager(ini_path=xdg_config_home / "hub_custom_scripts.ini")
    service = BackupService(config=cfg)
    service.save_workspace([])

    win = MainWindow(backup_service=service, config=cfg, scripts_dir=custom_scripts)
    win.wait_for_pending_tasks()

    seen_dirs: list[Path] = []
    monkeypatch.setattr(
        DataTransferDialog,
        "exec",
        lambda self_dlg: seen_dirs.append(self_dlg._packager.scripts_dir) or 0,
    )
    win.transfer_action.trigger()
    assert seen_dirs == [custom_scripts]
    win.close()


def test_inspector_fix_script_preserves_percent_and_hash_in_path(
    qapp: QApplication,
    tmp_home: Path,
    xdg_config_home: Path,
) -> None:
    assert qapp is not None
    bin_dir = tmp_home / "bin"
    bin_dir.mkdir(parents=True)
    special_script = bin_dir / "fix%20me#1.sh"
    special_script.write_text("#!/bin/sh\necho special\n", encoding="utf-8")
    special_script.chmod(0o644)

    win, _cfg = _make_window(
        xdg_config_home,
        [Action(unique_id="1", name="Special", command=f'"{special_script}" %f')],
    )
    win.table_view.selectRow(0)
    encoded = urllib.parse.quote(str(special_script), safe="/")
    win._on_inspector_anchor_clicked(QUrl(f"fix-script:{encoded}"))
    win.wait_for_pending_tasks()
    assert os.access(special_script, os.X_OK)
    win.close()


def test_import_external_script_quotes_managed_path_with_spaces(
    qapp: QApplication,
    tmp_path: Path,
    tmp_home: Path,
    xdg_config_home: Path,
) -> None:
    assert qapp is not None
    ext_bin = tmp_home / "bin"
    ext_bin.mkdir(parents=True)
    ext_script = ext_bin / "wm"
    ext_script.write_text("#!/bin/sh\necho wm\n", encoding="utf-8")
    ext_script.chmod(0o755)

    spaced_scripts = tmp_path / "my scripts dir"
    cfg = ConfigManager(ini_path=xdg_config_home / "hub_spaced.ini")
    service = BackupService(config=cfg)
    service.save_workspace([Action(unique_id="1", name="WM", command="~/bin/wm %F")])

    win = MainWindow(backup_service=service, config=cfg, scripts_dir=spaced_scripts)
    win.wait_for_pending_tasks()
    win.show()
    win.table_view.selectRow(0)
    assert win.import_script_button.isVisible()

    win.import_script_button.click()
    win.wait_for_pending_tasks()

    expected_dest = spaced_scripts / "wm"
    assert expected_dest.is_file()
    assert win.model.all_actions()[0].command == f"'{expected_dest}' %F"
    win.close()


def test_import_external_script_handles_backslash_escaped_spaces(
    qapp: QApplication,
    tmp_path: Path,
    tmp_home: Path,
    xdg_config_home: Path,
) -> None:
    assert qapp is not None
    ext_dir = tmp_home / "my scripts"
    ext_dir.mkdir(parents=True)
    ext_script = ext_dir / "wm tool"
    ext_script.write_text("#!/bin/sh\necho wm\n", encoding="utf-8")
    ext_script.chmod(0o755)

    managed_scripts = tmp_path / "managed_scripts"
    cfg = ConfigManager(ini_path=xdg_config_home / "hub_escaped.ini")
    service = BackupService(config=cfg)
    service.save_workspace(
        [Action(unique_id="1", name="Escaped", command=r"~/my\ scripts/wm\ tool %F")]
    )

    win = MainWindow(backup_service=service, config=cfg, scripts_dir=managed_scripts)
    win.wait_for_pending_tasks()
    win.show()
    win.table_view.selectRow(0)
    assert win.import_script_button.isVisible()

    win.import_script_button.click()
    win.wait_for_pending_tasks()

    expected_dest = managed_scripts / "wm tool"
    assert expected_dest.is_file()
    assert win.model.all_actions()[0].command == f"'{expected_dest}' %F"
    win.close()


def test_main_window_row_buttons_start_disabled_before_load_completes(
    qapp: QApplication,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    cfg = ConfigManager(ini_path=xdg_config_home / "hub_init_buttons.ini")
    service = BackupService(config=cfg)
    service.save_workspace([Action(unique_id="1", name="One", command="echo 1")])

    monkeypatch.setattr(MainWindow, "load_actions", lambda _self: None)
    win = MainWindow(backup_service=service, config=cfg)

    assert not win.edit_button.isEnabled()
    assert not win.duplicate_button.isEnabled()
    assert not win.delete_button.isEnabled()
    assert not win.move_up_button.isEnabled()
    assert not win.move_down_button.isEnabled()
    win.close()


def test_main_window_forwards_scripts_dir_to_backup_service_and_handles_uca_parse_error(
    qapp: QApplication,
    tmp_path: Path,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    custom_scripts = tmp_path / "custom_scripts"
    custom_scripts.mkdir()
    cfg = ConfigManager(ini_path=xdg_config_home / "hub_stage3.ini")

    win = MainWindow(config=cfg, scripts_dir=custom_scripts)
    win.wait_for_pending_tasks()
    assert win.backup_service._packager.scripts_dir == custom_scripts

    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(win, "show_error", lambda t, m: errors.append((t, m)))

    win._enqueue_save(
        [Action(unique_id="bad-1", name="Bad Extra", command="echo 1", extra_elements=["<bad>"])],
        force=False,
    )
    assert win.wait_for_pending_tasks(timeout_ms=2000)
    assert any(t == "Save failed" and "Malformed extra XML" in m for t, m in errors)
    win.close()


def test_main_window_disables_add_and_reload_while_loading(
    qapp: QApplication,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    import threading

    cfg = ConfigManager(ini_path=xdg_config_home / "hub_loading_gate.ini")
    service = BackupService(config=cfg)
    service.save_workspace([Action(unique_id="1", name="One", command="echo 1")])

    entered = threading.Event()
    release = threading.Event()
    real_load = service.load_workspace

    def _blocking_load() -> list[Action]:
        entered.set()
        release.wait(timeout=2.0)
        return real_load()

    monkeypatch.setattr(service, "load_workspace", _blocking_load)
    win = MainWindow(backup_service=service, config=cfg)
    assert entered.wait(timeout=2.0)
    assert not win.add_button.isEnabled()
    assert not win.reload_button.isEnabled()

    release.set()
    win.wait_for_pending_tasks()
    assert win.add_button.isEnabled()
    assert win.reload_button.isEnabled()
    win.close()


def test_edit_action_preserves_selection_under_active_filter(
    qapp: QApplication,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    win, _cfg = _make_window(
        xdg_config_home,
        [
            Action(unique_id="1", name="Alpha", command="echo a"),
            Action(unique_id="2", name="Beta", command="echo b"),
        ],
    )
    win.show()
    win.search_edit.setText("alpha")
    assert win.model.rowCount() == 1

    win.table_view.selectRow(0)
    assert win._selected_visible_row() == 0
    assert "Alpha" in win.inspector_text.toPlainText()

    monkeypatch.setattr(
        win,
        "open_action_editor",
        lambda existing, duplicate_mode=False: Action(
            unique_id=existing.unique_id,
            name="Alpha Renamed",
            command=existing.command,
        ),
    )
    win.edit_button.click()
    win.wait_for_pending_tasks()

    assert win.model.rowCount() == 1
    assert win._selected_visible_row() == 0
    assert "Alpha Renamed" in win.inspector_text.toPlainText()
    assert win.edit_button.isEnabled()
    win.close()


def test_main_window_worker_unexpected_exception_recovers_ui_state(
    qapp: QApplication,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    win, _cfg = _make_window(
        xdg_config_home,
        [Action(unique_id="1", name="One", command="echo 1")],
    )
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(win, "show_error", lambda t, m: errors.append((t, m)))

    monkeypatch.setattr(
        win.backup_service,
        "load_workspace",
        lambda: (_ for _ in ()).throw(RuntimeError("unexpected load boom")),
    )
    win.load_actions()
    assert win.wait_for_pending_tasks(timeout_ms=2000)
    assert win.add_button.isEnabled()
    assert win.reload_button.isEnabled()
    assert ("Failed to load actions", "unexpected load boom") in errors

    monkeypatch.setattr(
        win.backup_service,
        "save_workspace",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("unexpected save boom")),
    )
    win._enqueue_save(win.model.all_actions(), force=False)
    assert win.wait_for_pending_tasks(timeout_ms=2000)
    assert ("Save failed", "unexpected save boom") in errors
    win.close()


def test_import_script_updates_status_even_if_save_is_cancelled_on_external_mod(
    qapp: QApplication,
    tmp_home: Path,
    xdg_config_home: Path,
    xdg_data_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    ext_bin = tmp_home / "bin"
    ext_bin.mkdir(parents=True)
    ext_script = ext_bin / "ext_tool"
    ext_script.write_text("#!/bin/sh\necho ext\n", encoding="utf-8")
    ext_script.chmod(0o755)

    win, _cfg = _make_window(
        xdg_config_home,
        [Action(unique_id="1", name="Ext", command="~/bin/ext_tool %F")],
    )
    win.show()
    win.table_view.selectRow(0)
    assert win.import_script_button.isVisible()

    # Simulate external modification before importing script, and user cancels overwrite.
    win.backup_service.uca_path.write_text(
        UcaParser().serialize([Action(unique_id="99", name="Other", command="ls")]),
        encoding="utf-8",
    )
    monkeypatch.setattr(win, "prompt_external_modification", lambda: "cancel")

    win.import_script_button.click()
    assert win.wait_for_pending_tasks(timeout_ms=2000)

    managed_dest = xdg_data_home / "thunar-action-hub" / "scripts" / "ext_tool"
    assert managed_dest.is_file()
    assert not win.import_script_button.isVisible()
    assert "[managed]" in win.inspector_text.toPlainText()
    assert "[external (unbundled)]" not in win.inspector_text.toPlainText()
    win.close()


def test_import_script_avoids_existing_directory_collision(
    qapp: QApplication,
    tmp_path: Path,
    tmp_home: Path,
    xdg_config_home: Path,
) -> None:
    assert qapp is not None
    ext_bin = tmp_home / "bin"
    ext_bin.mkdir(parents=True)
    ext_script = ext_bin / "helper"
    ext_script.write_text("#!/bin/sh\necho helper\n", encoding="utf-8")
    ext_script.chmod(0o755)

    managed_scripts = tmp_path / "managed_scripts"
    (managed_scripts / "helper").mkdir(parents=True)

    cfg = ConfigManager(ini_path=xdg_config_home / "hub_dir_collision.ini")
    service = BackupService(config=cfg)
    service.save_workspace([Action(unique_id="1", name="Helper", command="~/bin/helper %F")])

    win = MainWindow(backup_service=service, config=cfg, scripts_dir=managed_scripts)
    win.wait_for_pending_tasks()
    win.show()
    win.table_view.selectRow(0)
    assert win.import_script_button.isVisible()

    win.import_script_button.click()
    win.wait_for_pending_tasks()

    expected_dest = managed_scripts / "helper_1"
    assert expected_dest.is_file() and os.access(expected_dest, os.X_OK)
    assert (managed_scripts / "helper").is_dir()
    assert win.model.all_actions()[0].command == f"{expected_dest} %F"
    win.close()


def test_multi_row_duplicate_copies_managed_script_and_batch_export_surfaces_errors(
    qapp: QApplication,
    tmp_path: Path,
    tmp_home: Path,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    local_share = tmp_home / ".local" / "share"
    monkeypatch.setenv("XDG_DATA_HOME", str(local_share))
    scripts_dir = local_share / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True)
    orig_script = scripts_dir / "tool.sh"
    orig_script.write_text("#!/bin/sh\necho original\n", encoding="utf-8")
    orig_script.chmod(0o755)

    cfg = ConfigManager(ini_path=xdg_config_home / "hub_multi_dup.ini")
    service = BackupService(config=cfg)
    service.save_workspace(
        [
            Action(
                unique_id="1",
                name="Managed",
                command="~/.local/share/thunar-action-hub/scripts/tool.sh %F",
            ),
            Action(unique_id="2", name="Plain", command="echo plain %F"),
        ]
    )

    win = MainWindow(backup_service=service, config=cfg, scripts_dir=scripts_dir)
    win.wait_for_pending_tasks()

    win._duplicate_selected_rows([0, 1])
    win.wait_for_pending_tasks()

    actions = win.model.all_actions()
    assert len(actions) == 4
    copy_script = scripts_dir / "tool_copy.sh"
    assert copy_script.is_file() and os.access(copy_script, os.X_OK)
    assert copy_script.read_text(encoding="utf-8") == "#!/bin/sh\necho original\n"
    assert actions[0].command == "~/.local/share/thunar-action-hub/scripts/tool.sh %F"
    assert actions[2].command == f"{copy_script} %F"
    assert actions[3].command == "echo plain %F"

    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(win, "show_error", lambda t, m: errors.append((t, m)))
    monkeypatch.setattr(win, "_choose_batch_export_path", lambda: str(tmp_path / "fail_export"))
    from thunar_action_hub.storage.packager import PackageError

    monkeypatch.setattr(
        "thunar_action_hub.ui.views.main_window.ActionPackager.export_bundle",
        lambda *_a, **_kw: (_ for _ in ()).throw(PackageError("disk full")),
    )
    win._on_batch_export_clicked([0, 1])
    win.wait_for_pending_tasks()
    assert ("Export Failed", "disk full") in errors
    win.close()


def test_import_external_bare_script_rewrites_command_position_only(
    qapp: QApplication,
    tmp_path: Path,
    tmp_home: Path,
    xdg_config_home: Path,
) -> None:
    assert qapp is not None
    ext_bin = tmp_home / "bin"
    ext_bin.mkdir(parents=True)
    ext_script = ext_bin / "watermark"
    ext_script.write_text("#!/bin/sh\necho wm\n", encoding="utf-8")
    ext_script.chmod(0o755)
    ext_nested = ext_bin / "resize_ext"
    ext_nested.write_text("#!/bin/sh\necho resize\n", encoding="utf-8")
    ext_nested.chmod(0o755)

    managed_scripts = tmp_path / "managed_scripts"
    cfg = ConfigManager(ini_path=xdg_config_home / "hub_bare_import.ini")
    service = BackupService(config=cfg)
    service.save_workspace(
        [
            Action(
                unique_id="1",
                name="WM Bare",
                command="watermark %F && echo watermark",
            ),
            Action(
                unique_id="2",
                name="Resize Nested",
                command='bash -c "resize_ext %f && echo resize_ext"',
            ),
        ]
    )

    win = MainWindow(backup_service=service, config=cfg, scripts_dir=managed_scripts)
    win.wait_for_pending_tasks()
    win.show()

    expected_dest = managed_scripts / "watermark"
    expected_nested = managed_scripts / "resize_ext"

    win.table_view.selectRow(0)
    assert win.import_script_button.isVisible()
    win.import_script_button.click()
    win.wait_for_pending_tasks()

    assert expected_dest.is_file() and os.access(expected_dest, os.X_OK)
    assert win.model.all_actions()[0].command == f"{expected_dest} %F && echo watermark"

    win.table_view.selectRow(1)
    assert win.import_script_button.isVisible()
    win.import_script_button.click()
    win.wait_for_pending_tasks()

    assert expected_nested.is_file() and os.access(expected_nested, os.X_OK)
    assert (
        win.model.all_actions()[1].command
        == f'bash -c "{expected_nested} %f && echo resize_ext"'
    )
    win.close()


def test_main_window_disables_table_during_load_and_does_not_wedge_on_superseded_load(
    qapp: QApplication,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    import threading

    cfg = ConfigManager(ini_path=xdg_config_home / "hub_load_lock.ini")
    service = BackupService(config=cfg)
    service.save_workspace([Action(unique_id="1", name="One", command="echo 1")])

    win = MainWindow(backup_service=service, config=cfg)
    win.wait_for_pending_tasks()

    entered = threading.Event()
    release = threading.Event()
    real_load = service.load_workspace

    def _blocking_load() -> list[Action]:
        entered.set()
        release.wait(timeout=2.0)
        return real_load()

    monkeypatch.setattr(service, "load_workspace", _blocking_load)
    win.load_actions()
    assert entered.wait(timeout=2.0)

    assert not win.table_view.isEnabled()
    assert not win.add_button.isEnabled()
    assert not win.reload_button.isEnabled()

    # UI event handlers must ignore mutations while workspace is loading.
    gen_during_load = win._workspace_generation
    win._on_action_toggled(0)
    win._on_edit_clicked()
    assert win._workspace_generation == gen_during_load

    # Even if a save supersedes the in-flight load, the UI must not remain wedged.
    win._enqueue_save([Action(unique_id="2", name="Newer", command="echo 2")], force=True)
    release.set()
    assert win.wait_for_pending_tasks(timeout_ms=2000)

    assert not win._loading_workspace
    assert win.table_view.isEnabled()
    assert win.add_button.isEnabled()
    assert win.reload_button.isEnabled()
    assert [a.unique_id for a in win.model.all_actions()] == ["1"]
    assert [a.unique_id for a in service.load_workspace()] == ["2"]
    win.close()


def test_import_script_button_not_visible_for_data_files(
    qapp: QApplication,
    tmp_home: Path,
    xdg_config_home: Path,
) -> None:
    assert qapp is not None
    docs_dir = tmp_home / "Documents"
    docs_dir.mkdir(parents=True, exist_ok=True)
    template = docs_dir / "template.txt"
    template.write_text("Hello template", encoding="utf-8")

    pics_dir = tmp_home / "Pictures"
    pics_dir.mkdir(parents=True, exist_ok=True)
    sample_img = pics_dir / "sample.png"
    sample_img.write_bytes(b"PNG_DATA")

    cfg = ConfigManager(ini_path=xdg_config_home / "hub_data_files.ini")
    service = BackupService(config=cfg)
    service.save_workspace(
        [
            Action(unique_id="1", name="Copy Data", command=f"cp %f {template}"),
            Action(unique_id="2", name="View Image", command=f"echo %f {sample_img}"),
        ]
    )

    win = MainWindow(backup_service=service, config=cfg)
    win.wait_for_pending_tasks()
    win.show()

    win.table_view.selectRow(0)
    assert not win.import_script_button.isVisible()

    win.table_view.selectRow(1)
    assert not win.import_script_button.isVisible()
    win.close()


def test_import_script_avoids_symlink_overwrite_and_writes_atomically(
    qapp: QApplication,
    tmp_path: Path,
    tmp_home: Path,
    xdg_config_home: Path,
) -> None:
    assert qapp is not None
    ext_bin = tmp_home / "bin"
    ext_bin.mkdir(parents=True, exist_ok=True)
    source_script = ext_bin / "link_tool.sh"
    source_script.write_text("#!/bin/sh\necho payload\n", encoding="utf-8")
    source_script.chmod(0o755)

    outside_target = tmp_path / "outside_target.txt"
    outside_target.write_text("#!/bin/sh\necho payload\n", encoding="utf-8")
    outside_target.chmod(0o644)

    managed_scripts = tmp_path / "managed_scripts"
    managed_scripts.mkdir(parents=True, exist_ok=True)
    symlink_file = managed_scripts / "link_tool.sh"
    symlink_file.symlink_to(outside_target)

    cfg = ConfigManager(ini_path=xdg_config_home / "hub_symlink_import.ini")
    service = BackupService(config=cfg)
    service.save_workspace(
        [Action(unique_id="1", name="Link Action", command="~/bin/link_tool.sh %F")]
    )

    win = MainWindow(backup_service=service, config=cfg, scripts_dir=managed_scripts)
    win.wait_for_pending_tasks()
    win.show()
    win.table_view.selectRow(0)
    assert win.import_script_button.isVisible()

    win.import_script_button.click()
    win.wait_for_pending_tasks()

    assert outside_target.read_text(encoding="utf-8") == "#!/bin/sh\necho payload\n"
    assert (outside_target.stat().st_mode & 0o777) == 0o644
    assert symlink_file.is_symlink()

    created_dest = managed_scripts / "link_tool_1.sh"
    assert created_dest.is_file() and not created_dest.is_symlink()
    assert (created_dest.stat().st_mode & 0o777) == 0o755
    assert win.model.all_actions()[0].command == f"{created_dest} %F"
    win.close()
