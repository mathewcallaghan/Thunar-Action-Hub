"""Bundled static assets for Thunar Action Hub."""

import re
from pathlib import Path

_RESOURCES_DIR = Path(__file__).resolve().parent
_BUNDLED_ICONS_DIR = _RESOURCES_DIR / "icons"
_ICON_KEY_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_NON_PICKER_ICON_STEMS = frozenset({"icon-small", "icon-large"})


def get_resource_path(relative_path: str) -> Path:
    return _RESOURCES_DIR / relative_path


def bundled_icon_path(icon_key: str) -> Path | None:
    trimmed = icon_key.strip()
    if not trimmed or "/" in trimmed or "\\" in trimmed or ".." in trimmed:
        return None
    stem = trimmed[:-4] if trimmed.endswith(".svg") else trimmed
    if not stem or not _ICON_KEY_RE.match(stem):
        return None
    candidate = _BUNDLED_ICONS_DIR / f"{stem}.svg"
    if candidate.is_file():
        return candidate
    return None


def list_bundled_icons() -> list[tuple[str, Path]]:
    if not _BUNDLED_ICONS_DIR.is_dir():
        return []
    return sorted(
        (path.stem, path)
        for path in _BUNDLED_ICONS_DIR.glob("*.svg")
        if path.stem not in _NON_PICKER_ICON_STEMS
    )
