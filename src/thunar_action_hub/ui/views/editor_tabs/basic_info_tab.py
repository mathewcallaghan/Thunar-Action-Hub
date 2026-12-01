import logging
from collections.abc import Mapping, Sequence
from typing import Any, TypedDict, cast

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from thunar_action_hub.core.models import Action
from thunar_action_hub.resources import list_bundled_icons


class BasicInfoData(TypedDict):
    name: str
    description: str
    submenu: str
    icon: str
    startup_notify: bool
    enabled: bool


_BUNDLED_ICON_TAGS: dict[str, str] = {
    "tah-image": "image photo picture convert media",
    "tah-video": "video movie film media ffmpeg",
    "tah-audio": "audio music sound mp3 flac media",
    "tah-document": "document text file note",
    "tah-pdf": "pdf document convert page",
    "tah-archive": "archive zip tar compress extract",
    "tah-terminal": "terminal shell console cli",
    "tah-script": "script code bash python sh",
    "tah-tools": "tools wrench utility settings",
    "tah-folder": "folder directory path",
    "tah-sync": "sync backup cloud refresh",
    "tah-magic": "magic transform convert batch",
}

logger = logging.getLogger(__name__)


class BasicInfoTab(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(cast(Any, parent))
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QFormLayout(self)

        self.name_edit = QLineEdit(self)
        self.description_edit = QLineEdit(self)
        self.submenu_edit = QComboBox(self)
        self.submenu_edit.setEditable(True)
        submenu_line = self.submenu_edit.lineEdit()
        if submenu_line is not None:
            submenu_line.setPlaceholderText("Optional: e.g. Images/Convert")

        icon_row = QHBoxLayout()
        self.icon_edit = QLineEdit(self)
        self.icon_edit.setPlaceholderText("Theme icon name, tah-* key, or image file path")
        self.icon_picker_toggle = QToolButton(self)
        self.icon_picker_toggle.setText("🎨 Choose Icon ▾")
        self.icon_picker_toggle.setToolTip("Show or hide the built-in and theme icon picker.")
        self.icon_picker_toggle.clicked.connect(self._on_toggle_icon_drawer)
        self.browse_icon_btn = QPushButton("Browse...", self)
        self.browse_icon_btn.clicked.connect(self._on_browse_icon)
        icon_row.addWidget(self.icon_edit, stretch=1)
        icon_row.addWidget(self.icon_picker_toggle)
        icon_row.addWidget(self.browse_icon_btn)

        self.icon_drawer = self._build_icon_drawer()
        self.icon_drawer.setVisible(False)

        self.startup_notify_checkbox = QCheckBox("Use startup notification", self)
        self.enabled_checkbox = QCheckBox("Enabled in Thunar (uca.xml)", self)

        layout.addRow("Name*:", self.name_edit)
        layout.addRow("Description:", self.description_edit)
        layout.addRow("Submenu:", self.submenu_edit)
        layout.addRow("Icon:", icon_row)
        layout.addRow("", self.icon_drawer)
        layout.addRow("", self.startup_notify_checkbox)
        layout.addRow("", self.enabled_checkbox)

    def _build_icon_drawer(self) -> QFrame:
        drawer = QFrame(self)
        drawer.setFrameShape(QFrame.Shape.StyledPanel)
        drawer_layout = QVBoxLayout(drawer)
        drawer_layout.setContentsMargins(8, 8, 8, 8)
        drawer_layout.setSpacing(6)

        self.icon_filter_edit = QLineEdit(drawer)
        self.icon_filter_edit.setPlaceholderText("Filter icons by name or tag (e.g. pdf, video)...")
        self.icon_filter_edit.setClearButtonEnabled(True)
        self.icon_filter_edit.textChanged.connect(self._filter_icon_grid)
        drawer_layout.addWidget(self.icon_filter_edit)

        scroll = QScrollArea(drawer)
        scroll.setWidgetResizable(True)
        scroll.setMinimumHeight(140)
        scroll.setMaximumHeight(190)
        container = QWidget(scroll)
        self.icon_grid = QGridLayout(container)
        self.icon_grid.setContentsMargins(2, 2, 2, 2)
        self.icon_grid.setSpacing(6)
        scroll.setWidget(container)
        drawer_layout.addWidget(scroll)

        self._icon_catalog: list[tuple[str, str]] = []
        self.icon_buttons: dict[str, QToolButton] = {}

        for idx, (key, svg_path) in enumerate(list_bundled_icons()):
            tags = _BUNDLED_ICON_TAGS.get(key, key.replace("-", " "))
            self._icon_catalog.append((key, f"{key} {tags}"))
            btn = QToolButton(container)
            btn.setText(key.removeprefix("tah-"))
            btn.setToolTip(key)
            btn.setIconSize(QSize(24, 24))
            icon = QIcon(str(svg_path))
            if icon.isNull():
                logger.warning("Bundled icon '%s' failed to load from '%s'.", key, svg_path)
            else:
                btn.setIcon(icon)
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            btn.setMinimumWidth(88)
            btn.clicked.connect(lambda _checked=False, chosen=key: self._on_icon_chosen(chosen))
            self.icon_buttons[key] = btn
            self.icon_grid.addWidget(btn, idx // 4, idx % 4)

        return drawer

    def _on_toggle_icon_drawer(self) -> None:
        show_drawer = self.icon_drawer.isHidden()
        self.icon_drawer.setVisible(show_drawer)
        self.icon_picker_toggle.setText(
            "🎨 Choose Icon ▴" if show_drawer else "🎨 Choose Icon ▾"
        )

    def _filter_icon_grid(self, text: str) -> None:
        needle = text.strip().lower()
        while self.icon_grid.count() > 0:
            self.icon_grid.takeAt(0)
        visible_pos = 0
        for key, search_blob in self._icon_catalog:
            btn = self.icon_buttons[key]
            matches = not needle or needle in search_blob.lower()
            btn.setVisible(matches)
            if matches:
                self.icon_grid.addWidget(btn, visible_pos // 4, visible_pos % 4)
                visible_pos += 1

    def _on_icon_chosen(self, icon_key: str) -> None:
        self.icon_edit.setText(icon_key)
        self.icon_drawer.setVisible(False)
        self.icon_picker_toggle.setText("🎨 Choose Icon ▾")

    def _choose_icon_file(self) -> str:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Select Icon Image",
            "",
            "Images (*.png *.svg *.xpm *.jpg);;All Files (*)",
        )
        return chosen

    def _on_browse_icon(self) -> None:
        chosen = self._choose_icon_file()
        if chosen:
            self.icon_edit.setText(chosen)

    def set_available_submenus(self, submenus: Sequence[str]) -> None:
        current = self.submenu_edit.currentText()
        seen: set[str] = set()
        unique: list[str] = []
        for item in submenus:
            cleaned = item.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                unique.append(cleaned)
        self.submenu_edit.clear()
        self.submenu_edit.addItems(unique)
        self.submenu_edit.setCurrentText(current)

    def set_data(self, data: Action | Mapping[str, Any]) -> None:
        if isinstance(data, Action):
            self.name_edit.setText(data.name)
            self.description_edit.setText(data.description)
            self.submenu_edit.setCurrentText(data.submenu)
            self.icon_edit.setText(data.icon)
            self.startup_notify_checkbox.setChecked(data.startup_notify)
            self.enabled_checkbox.setChecked(data.enabled)
            return

        self.name_edit.setText(str(data.get("name", "")))
        self.description_edit.setText(str(data.get("description", "")))
        self.submenu_edit.setCurrentText(str(data.get("submenu", "")))
        self.icon_edit.setText(str(data.get("icon", "")))
        self.startup_notify_checkbox.setChecked(bool(data.get("startup_notify", False)))
        self.enabled_checkbox.setChecked(bool(data.get("enabled", True)))

    def get_data(self) -> BasicInfoData:
        return BasicInfoData(
            name=self.name_edit.text().strip(),
            description=self.description_edit.text().strip(),
            submenu=self.submenu_edit.currentText().strip().rstrip("/"),
            icon=self.icon_edit.text().strip(),
            startup_notify=self.startup_notify_checkbox.isChecked(),
            enabled=self.enabled_checkbox.isChecked(),
        )

    def validate(self) -> str | None:
        if not self.name_edit.text().strip():
            return "Action name is required."
        return None
