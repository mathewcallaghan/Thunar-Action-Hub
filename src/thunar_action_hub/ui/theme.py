import importlib
import os
import re
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from xml.parsers import expat

from PyQt6.QtGui import QColor, QIcon, QPalette
from PyQt6.QtWidgets import QApplication, QStyle, QWidget

from thunar_action_hub.config import expand_user_path_token
from thunar_action_hub.resources import (
    bundled_icon_path,
    get_resource_path,
    list_bundled_icons,
)

__all__ = [
    "build_stylesheet",
    "bundled_icon_path",
    "configure_icon_theme",
    "get_app_icon",
    "is_dark_palette",
    "list_bundled_icons",
    "load_app_icon",
    "resolve_action_icon",
    "status_colors",
]

_GTK_THEME_LINE_RE = re.compile(r'^\s*gtk-icon-theme-name\s*=\s*["\']?([^"\'#\r\n]+)')
_PREFERRED_SYSTEM_THEMES: tuple[str, ...] = (
    "Papirus",
    "Papirus-Dark",
    "Adwaita",
    "elementary-xfce",
    "elementary-xfce-dark",
    "breeze",
    "Yaru",
    "hicolor",
)
_THEME_ICON_ALIASES: dict[str, tuple[str, ...]] = {
    "document-edit": ("accessories-text-editor", "gtk-edit", "text-editor"),
    "utilities-terminal": ("terminal", "gnome-terminal", "xfce4-terminal"),
    "image-x-generic": ("image", "view-preview"),
    "video-x-generic": ("video", "multimedia-video-player"),
    "audio-x-generic": ("audio", "multimedia-audio-player"),
    "application-pdf": ("x-office-document", "document-open"),
    "package-x-generic": ("application-x-archive", "archive-extract"),
    "text-x-script": ("application-x-executable", "text-x-generic"),
    "system-run": ("application-x-executable", "emblem-system"),
    "edit-copy": ("gtk-copy", "edit-duplicate"),
    "view-refresh": ("gtk-refresh", "reload"),
}
_THEME_FALLBACK_KEYS: dict[str, str] = {
    "utilities-terminal": "tah-terminal",
    "image-x-generic": "tah-image",
    "video-x-generic": "tah-video",
    "audio-x-generic": "tah-audio",
    "application-pdf": "tah-pdf",
    "package-x-generic": "tah-archive",
    "text-x-script": "tah-script",
    "folder": "tah-folder",
    "system-run": "tah-tools",
    "document-edit": "tah-document",
    "edit-copy": "tah-document",
    "view-refresh": "tah-sync",
}
_THEME_CONFIGURED = False


def _load_defusedxml() -> tuple[Any, type[BaseException]] | None:
    try:
        det = importlib.import_module("defusedxml.ElementTree")
        dcommon = importlib.import_module("defusedxml.common")
    except ImportError:
        return None
    exc_cls = getattr(dcommon, "DefusedXmlException", None)
    if not isinstance(exc_cls, type) or not issubclass(exc_cls, BaseException):
        return None
    return det, exc_cls


_DEFUSED_XML = _load_defusedxml()


def _parse_xsettings_xml(xml_text: str) -> ET.Element | None:
    if _DEFUSED_XML is not None:
        det, defused_exc = _DEFUSED_XML
        try:
            root = det.fromstring(
                xml_text,
                forbid_dtd=False,
                forbid_entities=True,
                forbid_external=True,
            )
        except (ET.ParseError, defused_exc):
            return None
        return root if isinstance(root, ET.Element) else None

    checker = expat.ParserCreate()

    def _reject_entity(*_args: object, **_kwargs: object) -> None:
        raise ET.ParseError("Entity declarations are forbidden")

    def _reject_external(*_args: object, **_kwargs: object) -> int:
        raise ET.ParseError("External entities are forbidden")

    checker.EntityDeclHandler = _reject_entity
    checker.UnparsedEntityDeclHandler = _reject_entity
    checker.ExternalEntityRefHandler = _reject_external

    try:
        checker.Parse(xml_text, True)
        return ET.fromstring(xml_text)
    except (expat.ExpatError, ET.ParseError):
        return None


_SMALL_APP_ICON_SIZES: tuple[int, ...] = (16, 24, 32, 48)
_LARGE_APP_ICON_SIZES: tuple[int, ...] = (64, 128, 256)


def _find_app_icon_file(filename: str) -> Path | None:
    for candidate in (
        get_resource_path(filename),
        get_resource_path(f"icons/{filename}"),
        Path(__file__).resolve().parents[3] / "assets" / filename,
    ):
        if candidate.is_file():
            return candidate
    return None


def _render_svg_variant(icon: QIcon, svg_path: Path, sizes: tuple[int, ...]) -> None:
    source = QIcon(str(svg_path))
    for sz in sizes:
        pixmap = source.pixmap(sz, sz)
        if not pixmap.isNull():
            icon.addPixmap(pixmap)


def get_app_icon() -> QIcon:
    small_path = _find_app_icon_file("icon-small.svg")
    large_path = _find_app_icon_file("icon-large.svg")
    if small_path is None and large_path is None:
        repo_icon = Path(__file__).resolve().parents[3] / "assets" / "thunar-action-hub.svg"
        if repo_icon.is_file():
            return QIcon(str(repo_icon))
        return QIcon()

    effective_small = small_path or large_path
    effective_large = large_path or small_path
    if QApplication.instance() is None:
        fallback_path = effective_large or effective_small
        return QIcon(str(fallback_path)) if fallback_path is not None else QIcon()

    icon = QIcon()
    if effective_small is not None:
        _render_svg_variant(icon, effective_small, _SMALL_APP_ICON_SIZES)
    if effective_large is not None:
        _render_svg_variant(icon, effective_large, _LARGE_APP_ICON_SIZES)
    return icon


def load_app_icon() -> QIcon:
    return get_app_icon()


def is_dark_palette(widget: QWidget | None = None) -> bool:
    if widget is not None:
        bg = widget.palette().color(QPalette.ColorRole.Window)
        return bg.lightness() < 128
    app: object = QApplication.instance()
    if isinstance(app, QApplication):
        bg = app.palette().color(QPalette.ColorRole.Window)
        return bg.lightness() < 128
    return False


def status_colors(*, dark: bool) -> dict[str, QColor]:
    if dark:
        return {
            "ok": QColor("#66bb6a"),
            "unverified": QColor("#60a5fa"),
            "not_executable": QColor("#ffb74d"),
            "missing": QColor("#ef5350"),
            "parse_error": QColor("#ef5350"),
            "muted": QColor("#9aa0a6"),
        }
    return {
        "ok": QColor("#2e7d32"),
        "unverified": QColor("#1d4ed8"),
        "not_executable": QColor("#b26a00"),
        "missing": QColor("#c62828"),
        "parse_error": QColor("#c62828"),
        "muted": QColor("#6b7280"),
    }


def _theme_exists_in_paths(theme_name: str, search_paths: Sequence[str]) -> bool:
    for base in search_paths:
        if (Path(base) / theme_name / "index.theme").is_file():
            return True
    return False


def _detect_gtk_or_xfce_theme() -> str | None:
    raw_cfg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    config_home = Path(raw_cfg).expanduser() if raw_cfg else Path.home() / ".config"

    xsettings = config_home / "xfce4" / "xfconf" / "xfce-perchannel-xml" / "xsettings.xml"
    if xsettings.is_file():
        try:
            root = _parse_xsettings_xml(xsettings.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            root = None
        if root is not None:
            for prop in root.iter("property"):
                if prop.attrib.get("name") == "IconThemeName":
                    val = prop.attrib.get("value", "").strip()
                    if val:
                        return val

    for cfg_file in (
        config_home / "gtk-3.0" / "settings.ini",
        config_home / "gtk-4.0" / "settings.ini",
        Path.home() / ".gtkrc-2.0",
    ):
        if not cfg_file.is_file():
            continue
        try:
            for line in cfg_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                match = _GTK_THEME_LINE_RE.match(line)
                if match:
                    val = match.group(1).strip()
                    if val:
                        return val
        except OSError:
            continue
    return None


def configure_icon_theme(
    extra_search_paths: Sequence[Path | str] | None = None,
) -> str:
    global _THEME_CONFIGURED
    search_paths = list(QIcon.themeSearchPaths())
    extra_candidates = [Path(p) for p in extra_search_paths] if extra_search_paths else []
    system_candidates = [
        Path("/usr/share/icons"),
        Path("/usr/local/share/icons"),
        Path.home() / ".local" / "share" / "icons",
        Path.home() / ".icons",
    ]
    for candidate in extra_candidates:
        path_str = str(candidate)
        if candidate.exists():
            if path_str in search_paths:
                search_paths.remove(path_str)
            search_paths.insert(0, path_str)
    for candidate in system_candidates:
        path_str = str(candidate)
        if path_str not in search_paths and candidate.exists():
            search_paths.append(path_str)
    QIcon.setThemeSearchPaths(search_paths)

    current = QIcon.themeName().strip()
    if not current or current == "hicolor":
        detected = _detect_gtk_or_xfce_theme()
        if detected and _theme_exists_in_paths(detected, search_paths):
            QIcon.setThemeName(detected)
            _THEME_CONFIGURED = True
            return detected
        for fallback_theme in _PREFERRED_SYSTEM_THEMES:
            if _theme_exists_in_paths(fallback_theme, search_paths):
                QIcon.setThemeName(fallback_theme)
                _THEME_CONFIGURED = True
                return fallback_theme
    _THEME_CONFIGURED = True
    return QIcon.themeName()


def resolve_action_icon(icon_value: str) -> QIcon:
    trimmed = icon_value.strip()
    if not trimmed:
        return QIcon()
    if "/" in trimmed or trimmed.startswith(
        ("~", "$HOME", "${HOME}", "$XDG_DATA_HOME", "${XDG_DATA_HOME}")
    ):
        candidate = expand_user_path_token(trimmed)
        if candidate.is_file():
            return QIcon(str(candidate))
        return QIcon()
    bundled = bundled_icon_path(trimmed)
    if bundled is not None:
        return QIcon(str(bundled))

    if not _THEME_CONFIGURED and QApplication.instance() is not None:
        configure_icon_theme()

    theme_icon: QIcon = QIcon.fromTheme(trimmed)
    if not theme_icon.isNull():
        return theme_icon

    for alias in _THEME_ICON_ALIASES.get(trimmed, ()):
        alias_icon: QIcon = QIcon.fromTheme(alias)
        if not alias_icon.isNull():
            return alias_icon

    fallback_key = _THEME_FALLBACK_KEYS.get(trimmed, "tah-tools")
    fallback_path = bundled_icon_path(fallback_key)
    if fallback_path is not None:
        return QIcon(str(fallback_path))

    app: object = QApplication.instance()
    if isinstance(app, QApplication):
        style = app.style()
        if style is not None:
            return style.standardIcon(QStyle.StandardPixmap.SP_FileIcon)
    return QIcon()


def build_stylesheet(*, dark: bool) -> str:
    if dark:
        border = "#3f444d"
        surface = "#262930"
        input_bg = "#1e2026"
        header_bg = "#2b2f38"
        hover_bg = "#353a45"
        alt_row = "#22252c"
        selection_bg = "#2563eb"
        selection_fg = "#ffffff"
        text_muted = "#a3aab5"
        accent = "#3b82f6"
        accent_hover = "#2563eb"
        danger_bg = "rgba(220, 38, 38, 0.16)"
        danger_border = "#dc2626"
        danger_fg = "#fca5a5"
    else:
        border = "#d1d5db"
        surface = "#f8fafc"
        input_bg = "#ffffff"
        header_bg = "#f1f5f9"
        hover_bg = "#e2e8f0"
        alt_row = "#f8fafc"
        selection_bg = "#dbeafe"
        selection_fg = "#1e3a8a"
        text_muted = "#64748b"
        accent = "#2563eb"
        accent_hover = "#1d4ed8"
        danger_bg = "#fef2f2"
        danger_border = "#dc2626"
        danger_fg = "#dc2626"

    return f"""
    QLineEdit, QComboBox, QSpinBox {{
        background-color: {input_bg};
        border: 1px solid {border};
        border-radius: 6px;
        padding: 5px 9px;
    }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{
        border: 1px solid {accent};
    }}
    QPushButton, QToolButton {{
        border: 1px solid {border};
        border-radius: 6px;
        padding: 5px 11px;
        background-color: {surface};
    }}
    QPushButton:hover, QToolButton:hover {{
        background-color: {hover_bg};
    }}
    QPushButton:disabled, QToolButton:disabled {{
        color: {text_muted};
    }}
    QToolButton::menu-indicator {{
        image: none;
        width: 0px;
    }}
    QPushButton[primary="true"] {{
        background-color: {accent};
        border-color: {accent};
        color: #ffffff;
        font-weight: 600;
    }}
    QPushButton[primary="true"]:hover:!disabled {{
        background-color: {accent_hover};
        border-color: {accent_hover};
    }}
    QPushButton[primary="true"]:disabled {{
        background-color: {surface};
        border-color: {border};
        color: {text_muted};
    }}
    QPushButton[danger="true"]:hover:!disabled {{
        background-color: {danger_bg};
        border-color: {danger_border};
        color: {danger_fg};
    }}
    QGroupBox {{
        border: 1px solid {border};
        border-radius: 8px;
        margin-top: 10px;
        padding-top: 10px;
        font-weight: 600;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        left: 10px;
        padding: 0 5px;
    }}
    QTableView, QTableWidget {{
        border: 1px solid {border};
        border-radius: 6px;
        gridline-color: transparent;
        alternate-background-color: {alt_row};
        selection-background-color: {selection_bg};
        selection-color: {selection_fg};
    }}
    QHeaderView::section {{
        background-color: {header_bg};
        border: none;
        border-bottom: 1px solid {border};
        padding: 6px 10px;
        font-weight: 600;
    }}
    QTextEdit {{
        border: 1px solid {border};
        border-radius: 6px;
        background-color: {input_bg};
        padding: 6px;
    }}
    QSplitter::handle {{
        background-color: transparent;
    }}
    QSplitter::handle:horizontal {{
        width: 6px;
    }}
    QSplitter::handle:vertical {{
        height: 6px;
    }}
    QStatusBar {{
        background-color: {header_bg};
        border-top: 1px solid {border};
        padding: 2px 8px;
    }}
    QStatusBar::item {{
        border: none;
    }}
    """
