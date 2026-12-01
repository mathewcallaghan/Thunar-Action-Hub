import os
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication

from thunar_action_hub.core.auditor import DependencyAuditor
from thunar_action_hub.core.models import Action
from thunar_action_hub.storage.deployer import AssetDeployer
from thunar_action_hub.ui.views.dependency_panel import (
    _COL_HINT,
    _COL_STATUS,
    _COL_TARGET,
    DependencyPanel,
)


def _row_map(panel: DependencyPanel) -> dict[str, tuple[str, str]]:
    result: dict[str, tuple[str, str]] = {}
    for row in range(panel.table.rowCount()):
        target_item = panel.table.item(row, _COL_TARGET)
        status_item = panel.table.item(row, _COL_STATUS)
        hint_item = panel.table.item(row, _COL_HINT)
        if target_item is not None and status_item is not None and hint_item is not None:
            result[target_item.text()] = (status_item.text(), hint_item.text())
    return result


def test_dependency_panel_badges_hints_and_permission_repair(
    qapp: QApplication,
    tmp_home: Path,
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
    script = bin_dir / "fixme.sh"
    script.write_text("#!/bin/sh\necho fixed\n", encoding="utf-8")
    script.chmod(0o644)

    actions = [
        Action(unique_id="1", name="Tar OK", command="tar -cf out.tar %f"),
        Action(unique_id="2", name="NonExec", command=f"{script} %f"),
        Action(unique_id="3", name="Missing", command="ffmpeg -i %f out.mp4"),
        Action(unique_id="4", name="BadSyntax", command='echo "unclosed'),
        Action(unique_id="5", name="Dynamic", command="$EDITOR %f"),
    ]
    auditor = DependencyAuditor()
    deployer = AssetDeployer()

    panel = DependencyPanel()
    panel.set_audit_results(actions, auditor.audit_actions(actions))
    rows = _row_map(panel)

    assert rows["tar"][0] == "✓ OK"
    assert rows[str(script)][0] == "⚠ Not Executable"
    assert rows["ffmpeg"][0] == "✗ Missing"
    assert "FFmpeg" in rows["ffmpeg"][1]
    assert rows['echo "unclosed'][0] == "✗ Syntax Error"
    assert rows["$EDITOR"][0] == "? Unverified"
    assert panel.repair_all_btn.isEnabled()
    assert not panel.repair_selected_btn.isEnabled()

    panel.issues_only_checkbox.setChecked(True)
    assert "tar" not in _row_map(panel)
    panel.issues_only_checkbox.setChecked(False)

    repaired: list[Path] = []
    panel.repair_requested.connect(repaired.extend)
    for r in range(panel.table.rowCount()):
        item = panel.table.item(r, _COL_TARGET)
        if item is not None and item.text() == str(script):
            panel.table.selectRow(r)
            break
    assert panel.repair_selected_btn.isEnabled()
    panel.repair_selected_btn.click()
    assert repaired == [script]

    for path in repaired:
        deployer.repair_script_permissions(path)
    panel.set_audit_results(actions, auditor.audit_actions(actions))
    assert os.access(script, os.X_OK)
    assert _row_map(panel)[str(script)][0] == "✓ OK"
    assert not panel.repair_all_btn.isEnabled()
