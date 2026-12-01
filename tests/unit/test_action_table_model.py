from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from thunar_action_hub.core.models import Action
from thunar_action_hub.ui.models.action_table_model import (
    COL_COMMAND,
    COL_NAME,
    COL_PATTERNS,
    ActionTableModel,
    _format_display_command,
)


def test_format_display_command_two_way_managed_vs_other(
    tmp_home: Path,
    xdg_data_home: Path,
) -> None:
    managed_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    managed_dir.mkdir(parents=True, exist_ok=True)
    bare_script = managed_dir / "bare_tool"
    bare_script.write_text("#!/bin/sh\necho bare\n", encoding="utf-8")

    # Managed script references strip directory prefix and prepend hammer/wrench badge.
    assert _format_display_command(f"{managed_dir}/spectrogram %F") == "🛠️ spectrogram %F"
    assert _format_display_command(f"{managed_dir}/spectrogram") == "🛠️ spectrogram"
    assert (
        _format_display_command(f"bash {managed_dir}/sub/helper.sh %f")
        == "🛠️ sub/helper.sh %f"
    )
    assert (
        _format_display_command("~/.local/share/thunar-action-hub/scripts/run.sh %F")
        == "🛠️ run.sh %F"
    )
    assert (
        _format_display_command("$HOME/.local/share/thunar-action-hub/scripts/run.sh %F")
        == "🛠️ run.sh %F"
    )
    assert (
        _format_display_command("${HOME}/.local/share/thunar-action-hub/scripts/run.sh %F")
        == "🛠️ run.sh %F"
    )
    assert _format_display_command("bare_tool %F") == "🛠️ bare_tool %F"

    custom_scripts = tmp_home / "custom_managed" / "scripts"
    assert (
        _format_display_command(
            "~/custom_managed/scripts/tool.py %f", scripts_dir=custom_scripts
        )
        == "🛠️ tool.py %f"
    )

    # Non-managed / system commands render verbatim as typed.
    assert _format_display_command("ffmpeg -i %f out.mp4") == "ffmpeg -i %f out.mp4"
    assert _format_display_command("~/bin/watermark %F") == "~/bin/watermark %F"
    assert _format_display_command(f"{managed_dir}_backup/other.sh %f") == (
        f"{managed_dir}_backup/other.sh %f"
    )
    assert _format_display_command("") == ""


def test_action_table_model_formats_managed_display_but_keeps_full_tooltip(
    qapp: QApplication,
    xdg_data_home: Path,
) -> None:
    assert qapp is not None
    managed_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    full_cmd = f"{managed_dir}/spectrogram %F"
    system_cmd = "ffmpeg -i %f out.mp4"

    model = ActionTableModel()
    model.set_actions(
        [
            Action(unique_id="1", name="Spectrogram", command=full_cmd),
            Action(unique_id="2", name="Transcode", command=system_cmd),
        ]
    )

    managed_idx = model.index(0, COL_COMMAND)
    assert model.data(managed_idx, Qt.ItemDataRole.DisplayRole) == "🛠️ spectrogram %F"
    assert model.data(managed_idx, Qt.ItemDataRole.ToolTipRole) == full_cmd

    system_idx = model.index(1, COL_COMMAND)
    assert model.data(system_idx, Qt.ItemDataRole.DisplayRole) == system_cmd
    assert model.data(system_idx, Qt.ItemDataRole.ToolTipRole) == system_cmd
    assert model.all_actions()[0].command == full_cmd


def test_action_table_model_existing_submenus_returns_sorted_unique(
    qapp: QApplication,
) -> None:
    assert qapp is not None
    model = ActionTableModel()
    model.set_actions(
        [
            Action(unique_id="1", name="A", command="echo a", submenu="Tools/Media"),
            Action(unique_id="2", name="B", command="echo b", submenu="Images"),
            Action(unique_id="3", name="C", command="echo c", submenu="Images"),
            Action(unique_id="4", name="D", command="echo d", submenu="   "),
        ]
    )
    assert model.existing_submenus() == ["Images", "Tools/Media"]


def test_action_table_model_batch_set_submenu_and_enabled(qapp: QApplication) -> None:
    assert qapp is not None
    model = ActionTableModel()
    model.set_actions(
        [
            Action(unique_id="1", name="One", command="echo 1", submenu="", enabled=True),
            Action(unique_id="2", name="Two", command="echo 2", submenu="Old", enabled=False),
            Action(unique_id="3", name="Three", command="echo 3", submenu="Keep", enabled=True),
        ]
    )

    model.batch_set_submenu([0, 1], "  Images/Batch/  ")
    assert [a.submenu for a in model.all_actions()] == ["Images/Batch", "Images/Batch", "Keep"]

    model.batch_set_enabled([0, 1], False)
    assert [a.enabled for a in model.all_actions()] == [False, False, True]

    model.batch_set_enabled([0, 1], True)
    assert [a.enabled for a in model.all_actions()] == [True, True, True]


def test_action_table_model_uses_monospace_font_for_command_and_patterns(
    qapp: QApplication,
) -> None:
    assert qapp is not None
    model = ActionTableModel()
    model.set_actions([Action(unique_id="1", name="Test", command="echo 1", patterns="*.txt")])

    cmd_font = model.data(model.index(0, COL_COMMAND), Qt.ItemDataRole.FontRole)
    pat_font = model.data(model.index(0, COL_PATTERNS), Qt.ItemDataRole.FontRole)
    name_font = model.data(model.index(0, COL_NAME), Qt.ItemDataRole.FontRole)
    assert cmd_font is not None and cmd_font.family() == "Monospace"
    assert pat_font is not None and pat_font.family() == "Monospace"
    assert name_font is None
