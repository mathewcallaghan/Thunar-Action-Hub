from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QMessageBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from thunar_action_hub.core.models import Action, generate_unique_id
from thunar_action_hub.core.uca_parser import find_invalid_xml_char
from thunar_action_hub.ui.theme import is_dark_palette, status_colors
from thunar_action_hub.ui.views.editor_tabs import (
    AppearanceConditionsTab,
    BasicInfoTab,
    CommandScriptTab,
)


class ActionEditorDialog(QDialog):
    def __init__(
        self,
        action: Action | None = None,
        *,
        duplicate_mode: bool = False,
        scripts_dir: Path | None = None,
        existing_submenus: Sequence[str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._duplicate_mode = duplicate_mode
        self._scripts_dir = scripts_dir
        self._existing_submenus = list(existing_submenus) if existing_submenus is not None else []
        self._resolved_command: str | None = None

        if action is None:
            self._source = Action(
                unique_id=generate_unique_id(),
                patterns="*",
                action_types=[],
                enabled=True,
            )
            self.setWindowTitle("Add Custom Action")
        elif duplicate_mode:
            suggested_name = f"{action.name} (Copy)" if action.name else ""
            self._source = replace(
                action,
                unique_id=generate_unique_id(),
                name=suggested_name,
                action_types=list(action.action_types),
                localized_names=dict(action.localized_names),
                localized_descriptions=dict(action.localized_descriptions),
                extra_elements=list(action.extra_elements),
            )
            self.setWindowTitle("Duplicate Custom Action")
        else:
            self._source = replace(
                action,
                action_types=list(action.action_types),
                localized_names=dict(action.localized_names),
                localized_descriptions=dict(action.localized_descriptions),
                extra_elements=list(action.extra_elements),
            )
            self.setWindowTitle("Edit Custom Action")

        self.resize(620, 500)
        self._build_ui()
        self._populate_fields()

    @property
    def managed_scripts_dir(self) -> Path:
        return self.command_tab.managed_scripts_dir

    @property
    def name_edit(self) -> QLineEdit:
        return self.basic_tab.name_edit

    @property
    def description_edit(self) -> QLineEdit:
        return self.basic_tab.description_edit

    @property
    def submenu_edit(self) -> QComboBox:
        return self.basic_tab.submenu_edit

    @property
    def icon_edit(self) -> QLineEdit:
        return self.basic_tab.icon_edit

    @property
    def startup_notify_checkbox(self) -> QCheckBox:
        return self.basic_tab.startup_notify_checkbox

    @property
    def enabled_checkbox(self) -> QCheckBox:
        return self.basic_tab.enabled_checkbox

    @property
    def command_edit(self) -> QLineEdit:
        return self.command_tab.command_edit

    @property
    def command_hint_label(self) -> QLabel:
        return self.command_tab.command_hint_label

    @property
    def patterns_edit(self) -> QLineEdit:
        return self.appearance_tab.patterns_edit

    @property
    def range_edit(self) -> QLineEdit:
        return self.appearance_tab.range_edit

    @property
    def type_checkboxes(self) -> dict[str, QCheckBox]:
        return self.appearance_tab.type_checkboxes

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        self.tabs = QTabWidget(self)
        root.addWidget(self.tabs, stretch=1)

        self.basic_tab = BasicInfoTab(self.tabs)
        self.command_tab = CommandScriptTab(scripts_dir=self._scripts_dir, parent=self.tabs)
        self.appearance_tab = AppearanceConditionsTab(self.tabs)

        self.tabs.addTab(self.basic_tab, "Basic")
        self.tabs.addTab(self.command_tab, "Command / Script")
        self.tabs.addTab(self.appearance_tab, "Appearance Conditions")

        self.basic_tab.name_edit.textChanged.connect(self.command_tab.set_suggested_name)

        err_color = status_colors(dark=is_dark_palette(self))["missing"].name()
        self.validation_label = QLabel("", self)
        self.validation_label.setStyleSheet(f"color: {err_color};")
        self.validation_label.setWordWrap(True)
        root.addWidget(self.validation_label)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setProperty("primary", True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _populate_fields(self) -> None:
        self.basic_tab.set_available_submenus(self._existing_submenus)
        self.basic_tab.set_data(self._source)
        self.command_tab.set_command(
            self._source.command,
            suggested_name=self._source.name,
            duplicate_mode=self._duplicate_mode,
        )
        self.appearance_tab.set_data(self._source)

    def _insert_param(self, token: str) -> None:
        self.command_tab.insert_param(token)

    def validate(self) -> str | None:
        for tab_error in (
            self.basic_tab.validate(),
            self.command_tab.validate(),
            self.appearance_tab.validate(),
        ):
            if tab_error is not None:
                return tab_error
        basic = self.basic_tab.get_data()
        appear = self.appearance_tab.get_data()
        command = (
            self.command_tab.format_managed_command()
            if self.command_tab.is_managed_mode()
            else self.command_tab.command_edit.text().strip()
        )
        for label, value in (
            ("Name", basic["name"]),
            ("Description", basic["description"]),
            ("Submenu", basic["submenu"]),
            ("Icon", basic["icon"]),
            ("Command", command),
            ("File Pattern", appear["patterns"]),
            ("Count / Range", appear["range"]),
        ):
            bad_char = find_invalid_xml_char(value)
            if bad_char is not None:
                return (
                    f"{label} contains an invalid XML character "
                    f"(U+{ord(bad_char):04X})."
                )
        return None

    def confirm_script_overwrite(self, script_path: Path) -> bool:
        reply = QMessageBox.question(
            self,
            "Overwrite Existing Script",
            (
                f"A managed script named '{script_path.name}' already exists.\n"
                "Do you want to overwrite it?"
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def accept(self) -> None:
        error = self.validate()
        if error is not None:
            self.validation_label.setText(error)
            return
        if self.command_tab.is_managed_mode():
            overwrite_target = self.command_tab.would_overwrite_existing_script()
            if overwrite_target is not None and not self.confirm_script_overwrite(overwrite_target):
                self.validation_label.setText(
                    f"Script '{overwrite_target.name}' already exists. Choose a different filename."
                )
                return
        try:
            self._resolved_command = self.command_tab.resolve_command_and_save_script()
        except (OSError, ValueError) as exc:
            self.validation_label.setText(f"Failed to save managed script: {exc}")
            return
        self.validation_label.setText("")
        super().accept()

    def build_action(self) -> Action:
        basic = self.basic_tab.get_data()
        appear = self.appearance_tab.get_data()
        if self._resolved_command is not None:
            command = self._resolved_command
        elif self.command_tab.is_managed_mode():
            command = self.command_tab.format_managed_command()
        else:
            command = self.command_tab.command_edit.text().strip()

        return Action(
            unique_id=self._source.unique_id,
            name=basic["name"],
            icon=basic["icon"],
            command=command,
            description=basic["description"],
            patterns=appear["patterns"],
            action_types=appear["action_types"],
            submenu=basic["submenu"],
            range=appear["range"],
            startup_notify=basic["startup_notify"],
            localized_names=dict(self._source.localized_names),
            localized_descriptions=dict(self._source.localized_descriptions),
            extra_elements=list(self._source.extra_elements),
            enabled=basic["enabled"],
        )
