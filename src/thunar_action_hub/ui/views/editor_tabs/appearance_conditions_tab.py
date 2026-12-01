from collections.abc import Mapping
from typing import Any, TypedDict, cast

from PyQt6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QGroupBox,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from thunar_action_hub.core.models import ACTION_TYPES, Action


class AppearanceData(TypedDict):
    patterns: str
    range: str
    action_types: list[str]


class AppearanceConditionsTab(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(cast(Any, parent))
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.patterns_edit = QLineEdit(self)
        self.patterns_edit.setPlaceholderText("e.g. * or *.jpg;*.png")
        self.range_edit = QLineEdit(self)
        self.range_edit.setPlaceholderText("Optional: e.g. 1, 1-5, or *")
        form.addRow("File Pattern:", self.patterns_edit)
        form.addRow("Count / Range:", self.range_edit)
        layout.addLayout(form)

        types_group = QGroupBox("Appears if selection contains:", self)
        types_layout = QVBoxLayout(types_group)
        self.type_checkboxes: dict[str, QCheckBox] = {}
        for atype in ACTION_TYPES:
            cb = QCheckBox(atype, types_group)
            self.type_checkboxes[atype] = cb
            types_layout.addWidget(cb)
        layout.addWidget(types_group)
        layout.addStretch(1)

    def set_data(self, data: Action | Mapping[str, Any]) -> None:
        if isinstance(data, Action):
            self.patterns_edit.setText(data.patterns or "*")
            self.range_edit.setText(data.range)
            selected = set(data.action_types)
        else:
            patterns = str(data.get("patterns", "")).strip() or "*"
            self.patterns_edit.setText(patterns)
            self.range_edit.setText(str(data.get("range", "")))
            raw_types = data.get("action_types", [])
            selected = {str(item) for item in raw_types} if isinstance(raw_types, list) else set()

        for atype, cb in self.type_checkboxes.items():
            cb.setChecked(atype in selected)

    def get_data(self) -> AppearanceData:
        selected_types = [
            atype for atype in ACTION_TYPES if self.type_checkboxes[atype].isChecked()
        ]
        patterns = self.patterns_edit.text().strip() or "*"
        return AppearanceData(
            patterns=patterns,
            range=self.range_edit.text().strip(),
            action_types=selected_types,
        )

    def validate(self) -> str | None:
        if not any(cb.isChecked() for cb in self.type_checkboxes.values()):
            return "Select at least one selection type under Appearance Conditions."
        return None
