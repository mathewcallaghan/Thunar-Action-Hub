from pathlib import Path

import pytest
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication

from thunar_action_hub.ui import theme as theme_mod
from thunar_action_hub.ui.theme import (
    _detect_gtk_or_xfce_theme,
    build_stylesheet,
    bundled_icon_path,
    configure_icon_theme,
    get_app_icon,
    list_bundled_icons,
    load_app_icon,
    resolve_action_icon,
)


def test_get_app_icon_binds_small_and_large_variants(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    assert not Path("src/thunar_action_hub/resources/app_icon.svg").exists()

    res_dir = tmp_path / "resources"
    res_dir.mkdir()
    (res_dir / "icon-small.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        '<rect width="24" height="24" fill="#ff0000"/></svg>',
        encoding="utf-8",
    )
    (res_dir / "icon-large.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
        '<rect width="128" height="128" fill="#0000ff"/></svg>',
        encoding="utf-8",
    )
    monkeypatch.setattr("thunar_action_hub.resources._RESOURCES_DIR", res_dir)

    icon = get_app_icon()
    assert not icon.isNull()
    small_px = icon.pixmap(24, 24).toImage().pixelColor(12, 12)
    large_px = icon.pixmap(128, 128).toImage().pixelColor(64, 64)
    assert small_px.red() > 200 and small_px.blue() < 50
    assert large_px.blue() > 200 and large_px.red() < 50


def test_bundled_svg_icons_list_and_resolve(qapp: QApplication, tmp_path: Path) -> None:
    assert qapp is not None
    app_icon = get_app_icon()
    assert not app_icon.isNull()
    assert not load_app_icon().isNull()
    assert not app_icon.pixmap(16, 16).isNull()
    assert not app_icon.pixmap(128, 128).isNull()

    icons = dict(list_bundled_icons())
    for expected in (
        "tah-image",
        "tah-video",
        "tah-audio",
        "tah-document",
        "tah-pdf",
        "tah-archive",
        "tah-terminal",
        "tah-script",
        "tah-tools",
    ):
        assert expected in icons
        assert bundled_icon_path(expected) == icons[expected]
        assert not resolve_action_icon(expected).isNull()
        assert not resolve_action_icon(f"{expected}.svg").isNull()

    assert bundled_icon_path("../escape") is None
    assert resolve_action_icon("").isNull()
    assert resolve_action_icon(str(tmp_path / "missing.svg")).isNull()

    custom_svg = tmp_path / "custom.svg"
    custom_svg.write_text("<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 8 8'/>", "utf-8")
    assert not resolve_action_icon(str(custom_svg)).isNull()


def test_resolve_action_icon_expands_unset_xdg_data_home(
    qapp: QApplication,
    tmp_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    icons_dir = tmp_home / ".local" / "share" / "thunar-action-hub" / "icons"
    icons_dir.mkdir(parents=True)
    svg = icons_dir / "custom_xdg.svg"
    svg.write_text("<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 8 8'/>", "utf-8")

    icon = resolve_action_icon("$XDG_DATA_HOME/thunar-action-hub/icons/custom_xdg.svg")
    assert not icon.isNull()


def test_configure_icon_theme_resolves_gtk_and_xfce_document_edit(
    qapp: QApplication,
    tmp_path: Path,
    xdg_config_home: Path,
) -> None:
    assert qapp is not None
    orig_paths = list(QIcon.themeSearchPaths())
    orig_theme = QIcon.themeName()
    try:
        icons_root = tmp_path / "sys_icons"
        theme_dir = icons_root / "CustomGtkTheme"
        actions_dir = theme_dir / "scalable" / "actions"
        actions_dir.mkdir(parents=True)
        (theme_dir / "index.theme").write_text(
            "[Icon Theme]\nName=CustomGtkTheme\nDirectories=scalable/actions\n\n"
            "[scalable/actions]\nSize=24\nType=Scalable\n",
            encoding="utf-8",
        )
        (actions_dir / "document-edit.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" '
            'viewBox="0 0 24 24"><path d="M3 21h18"/></svg>',
            encoding="utf-8",
        )

        gtk_ini = xdg_config_home / "gtk-3.0" / "settings.ini"
        gtk_ini.parent.mkdir(parents=True, exist_ok=True)
        gtk_ini.write_text("[Settings]\ngtk-icon-theme-name=CustomGtkTheme\n", encoding="utf-8")

        QIcon.setThemeName("hicolor")
        active_theme = configure_icon_theme(extra_search_paths=[icons_root])
        assert active_theme == "CustomGtkTheme"
        assert str(icons_root) in QIcon.themeSearchPaths()

        doc_edit = resolve_action_icon("document-edit")
        assert not doc_edit.isNull()

        # Unknown theme name falls back cleanly rather than returning a blank QIcon.
        assert not resolve_action_icon("nonexistent-theme-icon-name").isNull()

        # Xfce xsettings.xml takes precedence when present.
        xfce_theme_dir = icons_root / "XfceTheme"
        xfce_theme_dir.mkdir(parents=True)
        (xfce_theme_dir / "index.theme").write_text(
            "[Icon Theme]\nName=XfceTheme\n",
            encoding="utf-8",
        )
        xsettings = (
            xdg_config_home / "xfce4" / "xfconf" / "xfce-perchannel-xml" / "xsettings.xml"
        )
        xsettings.parent.mkdir(parents=True, exist_ok=True)
        xsettings.write_text(
            '<channel name="xsettings" version="1.0">'
            '<property name="Net" type="empty">'
            '<property name="IconThemeName" type="string" value="XfceTheme"/>'
            "</property></channel>",
            encoding="utf-8",
        )
        QIcon.setThemeName("")
        assert configure_icon_theme(extra_search_paths=[icons_root]) == "XfceTheme"
    finally:
        QIcon.setThemeSearchPaths(orig_paths)
        QIcon.setThemeName(orig_theme)


def test_build_stylesheet_styles_disabled_primary_buttons() -> None:
    for dark in (False, True):
        css = build_stylesheet(dark=dark)
        assert 'QPushButton[primary="true"]:disabled' in css
        assert 'QPushButton[primary="true"]:hover:!disabled' in css


def test_detect_xfce_theme_rejects_entity_expansion(
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    xsettings = (
        xdg_config_home / "xfce4" / "xfconf" / "xfce-perchannel-xml" / "xsettings.xml"
    )
    xsettings.parent.mkdir(parents=True, exist_ok=True)
    xsettings.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE channel [ <!ENTITY t "EvilTheme"> ]>\n'
        '<channel name="xsettings"><property name="Net" type="empty">'
        '<property name="IconThemeName" type="string" value="&t;"/>'
        "</property></channel>",
        encoding="utf-8",
    )

    assert _detect_gtk_or_xfce_theme() is None

    monkeypatch.setattr(theme_mod, "_DEFUSED_XML", None)
    assert _detect_gtk_or_xfce_theme() is None
