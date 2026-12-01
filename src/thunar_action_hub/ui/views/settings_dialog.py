from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from thunar_action_hub.config import ConfigManager, expand_user_path, validate_cloud_backup_dir
from thunar_action_hub.ui.theme import is_dark_palette, status_colors


class SettingsDialog(QDialog):
    def __init__(
        self,
        config: ConfigManager,
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self.setWindowTitle("Sync & Backup Settings")
        self.resize(540, 285)
        self._build_ui()
        self._load_from_config()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        form = QFormLayout()

        dir_row = QHBoxLayout()
        self.cloud_dir_edit = QLineEdit(self)
        self.cloud_dir_edit.setPlaceholderText("e.g. ~/Nextcloud/ThunarBackups")
        self.browse_dir_btn = QPushButton("Browse...", self)
        self.browse_dir_btn.clicked.connect(self._on_browse_dir)
        dir_row.addWidget(self.cloud_dir_edit, stretch=1)
        dir_row.addWidget(self.browse_dir_btn)

        self.auto_backup_checkbox = QCheckBox(
            "Automatically create a cloud snapshot before first edit per session",
            self,
        )

        self.retention_spin = QSpinBox(self)
        self.retention_spin.setRange(1, 999)

        form.addRow("Cloud Sync Folder:", dir_row)
        form.addRow("", self.auto_backup_checkbox)
        form.addRow("Snapshot Retention Limit:", self.retention_spin)
        root.addLayout(form)

        colors = status_colors(dark=is_dark_palette(self))
        self.security_notice_label = QLabel(
            "Notice: Cloud backups contain local shell scripts unencrypted.",
            self,
        )
        self.security_notice_label.setStyleSheet(f"color: {colors['not_executable'].name()};")
        self.security_notice_label.setWordWrap(True)
        root.addWidget(self.security_notice_label)

        self.xml_notice_label = QLabel(
            "ℹ️ Saving actions normalizes `uca.xml` structure. Manual inline XML "
            "comments outside standard Thunar tags are not preserved.",
            self,
        )
        self.xml_notice_label.setStyleSheet(f"color: {colors['muted'].name()};")
        self.xml_notice_label.setWordWrap(True)
        root.addWidget(self.xml_notice_label)

        self.validation_label = QLabel("", self)
        self.validation_label.setStyleSheet(f"color: {colors['missing'].name()};")
        self.validation_label.setWordWrap(True)
        root.addWidget(self.validation_label)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _load_from_config(self) -> None:
        cloud_dir = self._config.cloud_backup_dir
        self.cloud_dir_edit.setText(str(cloud_dir) if cloud_dir is not None else "")
        self.auto_backup_checkbox.setChecked(self._config.auto_backup_enabled)
        self.retention_spin.setValue(self._config.backup_retention_count)

    def _choose_directory(self) -> str:
        return QFileDialog.getExistingDirectory(
            self,
            "Select Cloud Sync Backup Directory",
            self.cloud_dir_edit.text().strip(),
        )

    def _on_browse_dir(self) -> None:
        chosen = self._choose_directory()
        if chosen:
            self.cloud_dir_edit.setText(chosen)

    def validate(self) -> str | None:
        raw_dir = self.cloud_dir_edit.text().strip()
        if raw_dir:
            ok, reason = validate_cloud_backup_dir(raw_dir)
            if not ok:
                return reason
        return None

    def accept(self) -> None:
        error = self.validate()
        if error is not None:
            self.validation_label.setText(error)
            return
        self.validation_label.setText("")
        raw_dir = self.cloud_dir_edit.text().strip()
        if raw_dir:
            self._config.set_cloud_backup_dir(expand_user_path(raw_dir), validate=True)
        else:
            self._config.set_cloud_backup_dir(None)
        self._config.auto_backup_enabled = self.auto_backup_checkbox.isChecked()
        self._config.backup_retention_count = self.retention_spin.value()
        super().accept()
