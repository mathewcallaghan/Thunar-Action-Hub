import shutil
from pathlib import Path

import pytest
from PyQt6.QtCore import QUrl
from PyQt6.QtWidgets import QApplication

from thunar_action_hub.config import ConfigManager
from thunar_action_hub.core.models import Action
from thunar_action_hub.core.uca_parser import UcaParser
from thunar_action_hub.storage.backup_service import BackupService
from thunar_action_hub.ui.models.action_table_model import COL_STATUS
from thunar_action_hub.ui.views.main_window import MainWindow


def test_inspector_panel_migrates_missing_exo_open_and_xfce4_terminal(
    qapp: QApplication,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    present = {"xdg-open", "x-terminal-emulator", "bash", "htop"}
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in present else None,
    )

    cfg = ConfigManager(ini_path=xdg_config_home / "inspector_migrate.ini")
    service = BackupService(config=cfg)
    service.save_workspace(
        [
            Action(unique_id="1", name="Open Default", command="exo-open %f"),
            Action(
                unique_id="2",
                name="System Monitor",
                command='xfce4-terminal -e "htop"',
            ),
            Action(unique_id="3", name="Other Missing", command="missing-tool %f"),
        ]
    )

    win = MainWindow(backup_service=service, config=cfg)
    win.wait_for_pending_tasks()
    win.show()

    assert win.audit_alert_label.isVisible()
    assert win.audit_alert_label.text() == "⚠️ 3 Actions Need Attention"

    # Row 0: missing exo-open -> shows migration hint + Migrate button.
    win.table_view.selectRow(0)
    assert win.migrate_action_button.isVisible()
    assert win.migrate_action_button.text() == "Migrate to Cross-Desktop Action"
    inspector_plain = win.inspector_text.toPlainText()
    assert "xdg-open" in inspector_plain
    assert "[ Migrate to Cross-Desktop Action ]" in inspector_plain
    assert "migrate-legacy:" in win.inspector_text.toHtml()

    win.migrate_action_button.click()
    win.wait_for_pending_tasks()

    assert win.model.all_actions()[0].command == "xdg-open %f"
    assert win.model.data(win.model.index(0, COL_STATUS)) == "OK"
    assert not win.migrate_action_button.isVisible()
    assert win.audit_alert_label.text() == "⚠️ 2 Actions Need Attention"

    # Row 1: missing xfce4-terminal -> inline migrate link also converts and clears warning.
    win.table_view.selectRow(1)
    assert win.migrate_action_button.isVisible()
    assert "x-terminal-emulator" in win.inspector_text.toPlainText()

    win._on_inspector_anchor_clicked(QUrl("migrate-legacy:"))
    win.wait_for_pending_tasks()

    assert win.model.all_actions()[1].command == "x-terminal-emulator -e htop"
    assert win.model.data(win.model.index(1, COL_STATUS)) == "OK"
    assert not win.migrate_action_button.isVisible()
    assert win.audit_alert_label.text() == "⚠️ 1 Action Needs Attention"

    # Row 2: unrelated missing binary does not show cross-desktop migrate button.
    win.table_view.selectRow(2)
    assert not win.migrate_action_button.isVisible()

    persisted = UcaParser().parse_file(service.uca_path)
    assert [a.command for a in persisted] == [
        "xdg-open %f",
        "x-terminal-emulator -e htop",
        "missing-tool %f",
    ]
    win.close()
