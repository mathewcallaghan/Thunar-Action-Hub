import os
from pathlib import Path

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
    assert not tab.icon_buttons["tah-pdf"].isHidden()
    assert tab.icon_buttons["tah-audio"].isHidden()

    tab.icon_filter_edit.setText("")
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
    assert resolved == "~/.local/share/thunar-action-hub/scripts/transcode.sh %f"
    assert (scripts_dir / "transcode.sh").is_file()

    # Reloading portable managed command activates Managed Script mode automatically.
    tab2 = CommandScriptTab(scripts_dir=scripts_dir)
    tab2.set_command(resolved)
    assert tab2.is_managed_mode()
    assert tab2.script_editor.filename_edit.text() == "transcode.sh"
    assert tab2.script_editor.params_edit.text() == "%f"
    assert "echo ok" in tab2.script_editor.editor.toPlainText()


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
