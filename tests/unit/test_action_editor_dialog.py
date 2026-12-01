import os
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication

from thunar_action_hub.core.auditor import DependencyAuditor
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
    assert created.command == f"{expected_file} %F %n"
    assert DependencyAuditor().audit_action(created).is_ok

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
    assert edit_dialog.build_action().command == f"{expected_file} %F %n"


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


def test_editor_duplicate_managed_script_creates_separate_script_file(
    qapp: QApplication,
    xdg_data_home: Path,
) -> None:
    assert qapp is not None
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True)
    orig_script = scripts_dir / "convert_images.sh"
    orig_script.write_text("#!/usr/bin/env bash\necho original\n", encoding="utf-8")
    orig_script.chmod(0o755)

    original = Action(
        unique_id="1700000000000000-42",
        name="Convert Images",
        command=f"{orig_script} %F",
        action_types=["image-files"],
    )

    dup_dialog = ActionEditorDialog(original, duplicate_mode=True)
    assert dup_dialog.command_tab.is_managed_mode()
    assert dup_dialog.command_tab.script_editor.filename_edit.text() == "convert_images_copy.sh"
    assert "echo original" in dup_dialog.command_tab.script_editor.editor.toPlainText()

    dup_dialog.command_tab.script_editor.editor.setPlainText(
        "#!/usr/bin/env bash\necho duplicated\n"
    )
    dup_dialog.accept()
    assert dup_dialog.result() == 1

    duplicated = dup_dialog.build_action()
    copy_script = scripts_dir / "convert_images_copy.sh"
    assert copy_script.is_file()
    assert "echo duplicated" in copy_script.read_text(encoding="utf-8")
    assert "echo original" in orig_script.read_text(encoding="utf-8")
    assert duplicated.command == f"{copy_script} %F"


def test_editor_duplicate_managed_script_preserves_extension_when_renaming_action(
    qapp: QApplication,
    xdg_data_home: Path,
) -> None:
    assert qapp is not None
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True)
    orig_script = scripts_dir / "resize.sh"
    orig_script.write_text("#!/usr/bin/env bash\necho resize\n", encoding="utf-8")
    orig_script.chmod(0o755)

    original = Action(
        unique_id="1700000000000000-43",
        name="Resize",
        command=f"{orig_script} %F",
        action_types=["image-files"],
    )

    dup_dialog = ActionEditorDialog(original, duplicate_mode=True)
    assert dup_dialog.command_tab.script_editor.filename_edit.text() == "resize_copy.sh"
    dup_dialog.name_edit.setText("Resize WebP")
    assert dup_dialog.command_tab.script_editor.filename_edit.text() == "resize_copy.sh"
    dup_dialog.accept()
    assert dup_dialog.result() == 1
    assert dup_dialog.build_action().command == f"{scripts_dir / 'resize_copy.sh'} %F"


def test_editor_managed_script_prompts_on_overwrite_and_handles_decline(
    qapp: QApplication,
    xdg_data_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    existing_script = scripts_dir / "existing_tool.sh"
    existing_script.write_text("#!/bin/sh\necho original_v1\n", encoding="utf-8")
    existing_script.chmod(0o755)

    dialog = ActionEditorDialog()
    dialog.name_edit.setText("Action That Collides")
    dialog.command_tab.set_managed_mode(True)
    dialog.command_tab.script_editor.filename_edit.setText("existing_tool.sh")
    dialog.command_tab.script_editor.editor.setPlainText("#!/bin/sh\necho overwritten_v2\n")
    dialog.type_checkboxes["other-files"].setChecked(True)

    # 1. User declines overwrite -> dialog does not accept and file is unmodified.
    monkeypatch.setattr(dialog, "confirm_script_overwrite", lambda _p: False)
    dialog.accept()
    assert dialog.result() == 0
    assert "already exists" in dialog.validation_label.text().lower()
    assert existing_script.read_text(encoding="utf-8") == "#!/bin/sh\necho original_v1\n"

    # 2. User confirms overwrite -> dialog accepts and file is updated.
    monkeypatch.setattr(dialog, "confirm_script_overwrite", lambda _p: True)
    dialog.accept()
    assert dialog.result() == 1
    assert existing_script.read_text(encoding="utf-8") == "#!/bin/sh\necho overwritten_v2\n"


def test_editor_rejects_invalid_xml_control_characters(qapp: QApplication) -> None:
    assert qapp is not None
    dialog = ActionEditorDialog()
    dialog.name_edit.setText("ANSI Command")
    dialog.command_edit.setText("echo \x1b[31mred\x1b[0m")
    dialog.type_checkboxes["other-files"].setChecked(True)
    dialog.accept()
    assert dialog.result() == 0
    assert "invalid xml character" in dialog.validation_label.text().lower()

    dialog.command_edit.setText("echo clean")
    dialog.name_edit.setText("Bad\x00Name")
    dialog.accept()
    assert dialog.result() == 0
    assert "u+0000" in dialog.validation_label.text().lower()
