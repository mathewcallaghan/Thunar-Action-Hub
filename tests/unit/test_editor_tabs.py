import os
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication

from thunar_action_hub.core.models import Action
from thunar_action_hub.ui.views.editor_tabs import (
    AppearanceConditionsTab,
    BasicInfoTab,
    CommandScriptTab,
    ScriptEditorWidget,
)


def test_basic_info_tab_get_set_and_validate(qapp: QApplication) -> None:
    assert qapp is not None
    tab = BasicInfoTab()
    assert tab.validate() == "Action name is required."

    action = Action(
        unique_id="1-1",
        name="Resize",
        description="Resize images",
        submenu="Images",
        icon="image-x-generic",
        startup_notify=True,
        enabled=False,
    )
    tab.set_data(action)
    assert tab.validate() is None
    data = tab.get_data()
    assert data == {
        "name": "Resize",
        "description": "Resize images",
        "submenu": "Images",
        "icon": "image-x-generic",
        "startup_notify": True,
        "enabled": False,
    }


def test_basic_info_tab_editable_submenu_dropdown_selection_and_custom_text(
    qapp: QApplication,
) -> None:
    assert qapp is not None
    tab = BasicInfoTab()
    assert tab.submenu_edit.isEditable()

    tab.set_available_submenus(["Audio", "Images", "Images", "  "])
    items = [tab.submenu_edit.itemText(i) for i in range(tab.submenu_edit.count())]
    assert items == ["Audio", "Images"]

    tab.name_edit.setText("Normalize")
    tab.submenu_edit.setCurrentIndex(0)
    assert tab.get_data()["submenu"] == "Audio"

    tab.submenu_edit.setCurrentText("  Tools/Custom  ")
    assert tab.get_data()["submenu"] == "Tools/Custom"


def test_basic_info_tab_icon_drawer_toggle_filter_and_selection(
    qapp: QApplication,
) -> None:
    assert qapp is not None
    tab = BasicInfoTab()
    tab.show()
    assert tab.icon_drawer.isHidden()
    assert not tab.icon_drawer.isVisible()

    tab.icon_picker_toggle.click()
    assert not tab.icon_drawer.isHidden()
    assert tab.icon_drawer.isVisible()

    tab.icon_filter_edit.setText("pdf")
    assert tab.icon_grid.count() == 1
    assert not tab.icon_buttons["tah-pdf"].isHidden()
    assert tab.icon_buttons["tah-audio"].isHidden()

    tab.icon_filter_edit.setText("")
    assert tab.icon_grid.count() == len(tab.icon_buttons)
    tab.icon_buttons["tah-terminal"].click()
    assert tab.icon_edit.text() == "tah-terminal"
    assert tab.icon_drawer.isHidden()

    # Drawer populates strictly from bundled TAH SVGs with non-null 24x24 QIcons.
    from thunar_action_hub.resources import list_bundled_icons

    bundled = list_bundled_icons()
    assert len(bundled) >= 12
    assert set(tab.icon_buttons.keys()) == {key for key, _path in bundled}
    assert "utilities-terminal" not in tab.icon_buttons
    assert "document-edit" not in tab.icon_buttons
    for key, svg_path in bundled:
        svg_text = svg_path.read_text(encoding="utf-8")
        assert 'viewBox="0 0 24 24"' in svg_text
        btn = tab.icon_buttons[key]
        assert btn.toolTip() == key
        assert not btn.icon().isNull()
        assert btn.iconSize().width() == 24
        assert btn.iconSize().height() == 24

    # Subsequent toggle expands and collapses cleanly.
    tab.icon_picker_toggle.click()
    assert not tab.icon_drawer.isHidden()
    tab.icon_picker_toggle.click()
    assert tab.icon_drawer.isHidden()
    tab.close()


def test_script_editor_widget_params_shebang_validation_and_save(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    assert qapp is not None
    scripts_dir = tmp_path / "scripts"
    widget = ScriptEditorWidget()
    widget.set_suggested_name("My Helper")
    assert widget.filename_edit.text() == "my_helper"

    widget.params_edit.setText("")
    widget.insert_param("%F")
    widget.insert_param("%d")
    assert widget.command_params() == "%F %d"

    widget.template_combo.setCurrentIndex(1)
    assert widget.editor.toPlainText().startswith("#!/usr/bin/env python3")

    widget.filename_edit.setText("../escape.py")
    _, err = widget.validate(scripts_dir)
    assert err is not None

    widget.filename_edit.setText("sub/helper.py")
    widget.editor.setPlainText("print('ok')")
    saved = widget.save_script(scripts_dir)
    assert saved == scripts_dir / "sub" / "helper.py"
    assert saved.is_file()
    assert os.access(saved, os.X_OK)
    assert saved.read_text(encoding="utf-8").startswith("#!/usr/bin/env python3\n")


def test_command_script_tab_switches_modes_and_resolves_commands(
    qapp: QApplication,
    xdg_data_home: Path,
) -> None:
    assert qapp is not None
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    tab = CommandScriptTab(scripts_dir=scripts_dir)

    tab.set_command("ffmpeg -i %f out.mp4", suggested_name="Transcode")
    assert not tab.is_managed_mode()
    assert tab.mode_stack.currentIndex() == 0
    assert tab.validate() is None
    assert tab.resolve_command_and_save_script() == "ffmpeg -i %f out.mp4"

    tab.set_managed_mode(True)
    assert tab.is_managed_mode()
    assert tab.mode_stack.currentWidget() is tab.script_editor
    tab.script_editor.filename_edit.setText("transcode.sh")
    tab.script_editor.params_edit.setText("%f")
    tab.script_editor.editor.setPlainText("#!/usr/bin/env bash\necho ok\n")
    assert tab.validate() is None
    resolved = tab.resolve_command_and_save_script()
    assert resolved == f"{scripts_dir / 'transcode.sh'} %f"
    assert (scripts_dir / "transcode.sh").is_file()

    # Reloading managed command activates Managed Script mode automatically.
    tab2 = CommandScriptTab(scripts_dir=scripts_dir)
    tab2.set_command(resolved)
    assert tab2.is_managed_mode()
    assert tab2.script_editor.filename_edit.text() == "transcode.sh"
    assert tab2.script_editor.params_edit.text() == "%f"
    assert "echo ok" in tab2.script_editor.editor.toPlainText()


def test_command_script_tab_contracts_home_prefix_and_preserves_wrapped_commands(
    qapp: QApplication,
    tmp_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    home_scripts = tmp_home / ".local" / "share" / "thunar-action-hub" / "scripts"
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_home / ".local" / "share"))

    tab = CommandScriptTab()
    tab.set_managed_mode(True)
    tab.script_editor.filename_edit.setText("tool.sh")
    tab.script_editor.params_edit.setText("%F")
    tab.script_editor.editor.setPlainText("#!/usr/bin/env bash\necho ok\n")
    resolved = tab.resolve_command_and_save_script()
    assert resolved == "~/.local/share/thunar-action-hub/scripts/tool.sh %F"
    assert (home_scripts / "tool.sh").is_file()

    # Direct interpreter invocation enters Managed mode cleanly.
    tab.set_command(f"bash {home_scripts / 'tool.sh'} %F")
    assert tab.is_managed_mode()

    # Prefixed or chained commands stay in External mode so prefixes/chains are not stripped.
    for wrapped_cmd in (
        f"pkexec {home_scripts / 'tool.sh'} %F",
        f"env FOO=1 {home_scripts / 'tool.sh'} %F",
        f"python3 -u {home_scripts / 'tool.sh'} %F",
        f"{home_scripts / 'tool.sh'} %F && notify-send Done",
        f"{home_scripts / 'tool.sh'} %F; echo done",
        f"{home_scripts / 'tool.sh'} %F 2>&1",
        f"{home_scripts / 'tool.sh'} %F >&2",
        f"{home_scripts / 'tool.sh'} %F &>/dev/null",
        f"{home_scripts / 'tool.sh'} %F &>> /tmp/out.log",
        'echo "unclosed',
    ):
        tab.set_command(wrapped_cmd)
        assert not tab.is_managed_mode(), f"Expected External mode for {wrapped_cmd!r}"
        assert tab.command_edit.text() == wrapped_cmd


def test_command_script_tab_loads_portable_script_under_custom_xdg_data_home(
    qapp: QApplication,
    tmp_path: Path,
    tmp_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    portable_scripts = tmp_home / ".local" / "share" / "thunar-action-hub" / "scripts"
    portable_scripts.mkdir(parents=True)
    portable_file = portable_scripts / "portable.sh"
    portable_file.write_text("#!/usr/bin/env bash\necho from_portable\n", encoding="utf-8")

    custom_xdg = tmp_path / "custom_xdg_data"
    custom_xdg.mkdir()
    monkeypatch.setenv("XDG_DATA_HOME", str(custom_xdg))

    tab = CommandScriptTab()
    tab.set_command("~/.local/share/thunar-action-hub/scripts/portable.sh %F")
    assert tab.is_managed_mode()
    assert "echo from_portable" in tab.script_editor.editor.toPlainText()


def test_command_script_tab_avoids_quoted_tilde_when_home_scripts_have_spaces(
    qapp: QApplication,
    tmp_home: Path,
) -> None:
    assert qapp is not None
    spaced_scripts = tmp_home / "my scripts"
    tab = CommandScriptTab(scripts_dir=spaced_scripts)
    tab.set_managed_mode(True)
    tab.script_editor.filename_edit.setText("run tool.sh")
    tab.script_editor.params_edit.setText("%F")
    tab.script_editor.editor.setPlainText("#!/usr/bin/env bash\necho ok\n")

    resolved = tab.resolve_command_and_save_script()
    assert resolved == '"$HOME/my scripts/run tool.sh" %F'
    assert '"~/' not in resolved

    tab_reload = CommandScriptTab(scripts_dir=spaced_scripts)
    tab_reload.set_command(resolved)
    assert tab_reload.is_managed_mode()
    assert tab_reload.script_editor.filename_edit.text() == "run tool.sh"


def test_command_script_tab_blocks_dotdot_traversal_and_preserves_arg_quoting(
    qapp: QApplication,
    tmp_home: Path,
    xdg_data_home: Path,
) -> None:
    assert qapp is not None
    outside = tmp_home / ".bashrc"
    outside.write_text("SECRET_RC\n", encoding="utf-8")

    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    tool = scripts_dir / "notify.sh"
    tool.write_text("#!/usr/bin/env bash\necho \"$1\"\n", encoding="utf-8")
    tool.chmod(0o755)

    tab = CommandScriptTab(scripts_dir=scripts_dir)
    traversal_cmd = f"{scripts_dir}/../../home/.bashrc %f"
    tab.set_command(traversal_cmd)
    assert not tab.is_managed_mode()
    assert "SECRET_RC" not in tab.script_editor.editor.toPlainText()

    tab.set_command(f"{tool} \"Hello World\" %F")
    assert tab.is_managed_mode()
    assert tab.script_editor.params_edit.text() == "'Hello World' %F"


def test_appearance_conditions_tab_get_set_and_validate(qapp: QApplication) -> None:
    assert qapp is not None
    tab = AppearanceConditionsTab()
    assert all(not cb.isChecked() for cb in tab.type_checkboxes.values())
    assert tab.get_data()["action_types"] == []
    assert tab.validate() is not None

    tab.set_data(Action(name="New"))
    assert all(not cb.isChecked() for cb in tab.type_checkboxes.values())
    assert tab.get_data()["action_types"] == []

    action = Action(
        unique_id="1-2",
        name="Check",
        patterns="*.png;*.jpg",
        range="1-3",
        action_types=["image-files", "directories"],
    )
    tab.set_data(action)
    assert tab.validate() is None
    assert tab.get_data() == {
        "patterns": "*.png;*.jpg",
        "range": "1-3",
        "action_types": ["directories", "image-files"],
    }


def test_command_script_tab_quotes_shell_metacharacters_and_round_trips(
    qapp: QApplication,
    tmp_path: Path,
    tmp_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_home / ".local" / "share"))

    tab = CommandScriptTab()
    tab.set_managed_mode(True)
    tab.script_editor.params_edit.setText("%F")
    tab.script_editor.editor.setPlainText("#!/usr/bin/env bash\necho ok\n")

    for filename, expected_prefix in (
        ("my&tool.sh", '"$HOME/.local/share/thunar-action-hub/scripts/my&tool.sh"'),
        ("tool(1).sh", '"$HOME/.local/share/thunar-action-hub/scripts/tool(1).sh"'),
        ("it's.sh", '"$HOME/.local/share/thunar-action-hub/scripts/it\'s.sh"'),
        ("cost$1.sh", "~/'.local/share/thunar-action-hub/scripts/cost$1.sh'"),
    ):
        tab.script_editor.filename_edit.setText(filename)
        resolved = tab.resolve_command_and_save_script()
        assert resolved == f"{expected_prefix} %F"

        reload_tab = CommandScriptTab()
        reload_tab.set_command(resolved)
        assert reload_tab.is_managed_mode()
        assert reload_tab.script_editor.filename_edit.text() == filename

    # External (non-HOME) scripts_dir with metacharacters also quotes and round-trips.
    ext_scripts = tmp_path / "ext&scripts"
    ext_tab = CommandScriptTab(scripts_dir=ext_scripts)
    ext_tab.set_managed_mode(True)
    ext_tab.script_editor.filename_edit.setText("run;1.sh")
    ext_tab.script_editor.params_edit.setText("%f")
    ext_tab.script_editor.editor.setPlainText("#!/bin/sh\necho ok\n")
    ext_resolved = ext_tab.resolve_command_and_save_script()
    assert ext_resolved == f"'{ext_scripts / 'run;1.sh'}' %f"

    ext_reload = CommandScriptTab(scripts_dir=ext_scripts)
    ext_reload.set_command(ext_resolved)
    assert ext_reload.is_managed_mode()
    assert ext_reload.script_editor.filename_edit.text() == "run;1.sh"


def test_basic_info_tab_strips_trailing_slash_from_submenu(qapp: QApplication) -> None:
    assert qapp is not None
    tab = BasicInfoTab()
    tab.name_edit.setText("Test")
    tab.submenu_edit.setCurrentText("  Images/Convert/  ")
    assert tab.get_data()["submenu"] == "Images/Convert"


def test_command_script_tab_preserves_double_quoted_dollar_variables_in_params(
    qapp: QApplication,
    xdg_data_home: Path,
) -> None:
    assert qapp is not None
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    tool = scripts_dir / "env_tool.sh"
    tool.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    tool.chmod(0o755)

    tab = CommandScriptTab(scripts_dir=scripts_dir)
    cmd = f'{tool} "$HOME/out" "$VAR/test" "Hello World" %F'
    tab.set_command(cmd)

    assert tab.is_managed_mode() is True
    assert tab.script_editor.params_edit.text() == '"$HOME/out" "$VAR/test" \'Hello World\' %F'

    resolved = tab.resolve_command_and_save_script()
    assert '"$HOME/out" "$VAR/test" \'Hello World\' %F' in resolved
