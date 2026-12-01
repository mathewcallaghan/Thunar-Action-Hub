import os
from pathlib import Path

from PyQt6.QtWidgets import QApplication

from thunar_action_hub.core.models import Action
from thunar_action_hub.ui.views.action_editor_dialog import ActionEditorDialog


def test_editor_validates_required_fields_without_closing(qapp: QApplication) -> None:
    assert qapp is not None
    dialog = ActionEditorDialog()
    assert all(not cb.isChecked() for cb in dialog.type_checkboxes.values())
    assert dialog.build_action().action_types == []

    dialog.name_edit.setText("")
    dialog.accept()
    assert dialog.result() == 0
    assert "name" in dialog.validation_label.text().lower()

    dialog.name_edit.setText("My Action")
    dialog.command_edit.setText("   ")
    dialog.accept()
    assert dialog.result() == 0
    assert "command" in dialog.validation_label.text().lower()

    dialog.command_edit.setText("echo %f")
    dialog.accept()
    assert dialog.result() == 0
    assert "selection type" in dialog.validation_label.text().lower()


def test_editor_preserves_localized_and_extra_elements_on_edit(
    qapp: QApplication,
) -> None:
    assert qapp is not None
    original = Action(
        unique_id="1700000000000000-7",
        name="Convert",
        icon="image-x-generic",
        command="magick %f %n.png",
        description="Make PNG",
        patterns="*.jpg",
        action_types=["image-files"],
        submenu="Images",
        range="1-3",
        startup_notify=True,
        localized_names={"de": "Konvertieren"},
        localized_descriptions={"de": "PNG erstellen"},
        extra_elements=["<upper>-1</upper>"],
        enabled=True,
    )

    dialog = ActionEditorDialog(original)
    dialog.name_edit.setText("Convert Updated")
    dialog.enabled_checkbox.setChecked(False)
    dialog.type_checkboxes["other-files"].setChecked(True)
    dialog.accept()
    assert dialog.result() == 1

    updated = dialog.build_action()
    assert updated.unique_id == original.unique_id
    assert updated.name == "Convert Updated"
    assert updated.enabled is False
    assert updated.localized_names == {"de": "Konvertieren"}
    assert updated.localized_descriptions == {"de": "PNG erstellen"}
    assert updated.extra_elements == ["<upper>-1</upper>"]
    assert updated.action_types == ["image-files", "other-files"]


def test_editor_duplicate_mode_creates_new_uid_and_param_hint(
    qapp: QApplication,
) -> None:
    assert qapp is not None
    original = Action(
        unique_id="1700000000000000-9",
        name="Archive",
        command="tar -cf out.tar",
        action_types=["other-files"],
        extra_elements=["<custom>1</custom>"],
    )
    dialog = ActionEditorDialog(original, duplicate_mode=True)
    assert dialog.name_edit.text() == "Archive (Copy)"
    dialog._insert_param(" %F")
    assert dialog.command_edit.text().endswith("%F")

    dialog.command_edit.setText('echo "unclosed')
    assert "Warning:" in dialog.command_hint_label.text()

    dialog.command_edit.setText("tar -cf out.tar %F")
    assert dialog.command_hint_label.text() == ""
    dialog.accept()
    assert dialog.result() == 1

    copied = dialog.build_action()
    assert copied.unique_id != original.unique_id
    assert copied.extra_elements == ["<custom>1</custom>"]


def test_editor_managed_script_mode_creates_and_updates_script_on_save(
    qapp: QApplication,
    xdg_data_home: Path,
) -> None:
    assert qapp is not None
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    dialog = ActionEditorDialog()
    dialog.name_edit.setText("Convert Images")
    dialog.command_tab.set_managed_mode(True)

    script_widget = dialog.command_tab.script_editor
    assert script_widget.filename_edit.text() == "convert_images"
    script_widget.editor.setPlainText("")
    dialog.accept()
    assert dialog.result() == 0
    assert "empty" in dialog.validation_label.text().lower()

    script_widget.editor.setPlainText("#!/usr/bin/env bash\necho create\n")
    script_widget.params_edit.setText("%F %n")
    dialog.type_checkboxes["other-files"].setChecked(True)
    dialog.accept()
    assert dialog.result() == 1

    created = dialog.build_action()
    expected_file = scripts_dir / "convert_images"
    assert expected_file.is_file()
    assert os.access(expected_file, os.X_OK)
    assert "echo create" in expected_file.read_text(encoding="utf-8")
    assert created.command == "~/.local/share/thunar-action-hub/scripts/convert_images %F %n"

    # Re-opening in edit mode selects Managed Script automatically and loads disk content.
    edit_dialog = ActionEditorDialog(created)
    assert edit_dialog.command_tab.is_managed_mode()
    assert edit_dialog.command_tab.script_editor.filename_edit.text() == "convert_images"
    assert edit_dialog.command_tab.script_editor.params_edit.text() == "%F %n"
    assert "echo create" in edit_dialog.command_tab.script_editor.editor.toPlainText()

    edit_dialog.command_tab.script_editor.editor.setPlainText("#!/usr/bin/env bash\necho v2\n")
    edit_dialog.accept()
    assert edit_dialog.result() == 1
    assert "echo v2" in expected_file.read_text(encoding="utf-8")
    assert (
        edit_dialog.build_action().command
        == "~/.local/share/thunar-action-hub/scripts/convert_images %F %n"
    )


def test_editor_populates_existing_submenus_in_combo(qapp: QApplication) -> None:
    assert qapp is not None
    dialog = ActionEditorDialog(existing_submenus=["Audio", "Images/Convert"])
    options = [dialog.submenu_edit.itemText(i) for i in range(dialog.submenu_edit.count())]
    assert options == ["Audio", "Images/Convert"]
    dialog.name_edit.setText("Sample")
    dialog.command_edit.setText("echo %f")
    dialog.submenu_edit.setCurrentIndex(1)
    dialog.type_checkboxes["other-files"].setChecked(True)
    dialog.accept()
    assert dialog.result() == 1
    assert dialog.build_action().submenu == "Images/Convert"
