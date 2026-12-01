from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon, QPixmap
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLayout,
    QVBoxLayout,
    QWidget,
)

from thunar_action_hub import __version__
from thunar_action_hub.resources import get_resource_path
from thunar_action_hub.ui.theme import is_dark_palette, status_colors

_GITHUB_REPO_URL = "https://github.com/thunar-action-hub/thunar-action-hub"
_GITHUB_ISSUES_URL = "https://github.com/thunar-action-hub/thunar-action-hub/issues"


class AboutDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("About Thunar Action Hub")
        self.setWindowFlag(Qt.WindowType.MSWindowsFixedSizeDialogHint, True)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
        root.setContentsMargins(24, 20, 24, 16)
        root.setSpacing(10)

        self.logo_label = QLabel(self)
        self.logo_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo_path = get_resource_path("logo.svg")
        pixmap = (
            QIcon(str(logo_path)).pixmap(240, 60)
            if logo_path.is_file()
            else QPixmap()
        )
        if not pixmap.isNull():
            self.logo_label.setPixmap(pixmap)
        else:
            self.logo_label.setText("Thunar Action Hub")
        root.addWidget(self.logo_label)

        muted = status_colors(dark=is_dark_palette(self))["muted"].name()
        self.version_label = QLabel(f"Version {__version__}", self)
        self.version_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.version_label.setStyleSheet(f"color: {muted}; font-weight: 600;")
        root.addWidget(self.version_label)

        self.description_label = QLabel(
            "Fast, 100% deterministic local desktop automation for Thunar custom actions.",
            self,
        )
        self.description_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.description_label.setWordWrap(True)
        self.description_label.setMinimumWidth(340)
        root.addWidget(self.description_label)

        self.links_label = QLabel(
            f'<a href="{_GITHUB_REPO_URL}">GitHub Repository</a> | '
            f'<a href="{_GITHUB_ISSUES_URL}">Report Issue</a>',
            self,
        )
        self.links_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.links_label.setTextFormat(Qt.TextFormat.RichText)
        self.links_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextBrowserInteraction
        )
        self.links_label.setOpenExternalLinks(True)
        root.addWidget(self.links_label)

        self.button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Close,
            self,
        )
        self.button_box.setCenterButtons(True)
        self.button_box.rejected.connect(self.accept)
        root.addWidget(self.button_box)
