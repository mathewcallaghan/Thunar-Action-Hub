import importlib
import importlib.metadata
import tomllib
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication

import thunar_action_hub


def test_package_imports_with_version(monkeypatch: pytest.MonkeyPatch) -> None:
    assert isinstance(thunar_action_hub.__version__, str)
    assert thunar_action_hub.__version__ != ""

    def _missing(_name: str) -> str:
        raise importlib.metadata.PackageNotFoundError("thunar-action-hub")

    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    expected_version = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"][
        "version"
    ]
    monkeypatch.setattr(importlib.metadata, "version", _missing)
    reloaded = importlib.reload(thunar_action_hub)
    assert reloaded.__version__ == expected_version, (
        f"Version mismatch between __init__.py ({reloaded.__version__!r}) "
        f"and pyproject.toml ({expected_version!r})"
    )
    monkeypatch.undo()
    importlib.reload(thunar_action_hub)


def test_qapp_initializes_headlessly(qapp: QApplication) -> None:
    assert QApplication.instance() is qapp


def test_xdg_and_home_are_isolated(
    isolated_env: dict[str, Path],
    tmp_home: Path,
    xdg_config_home: Path,
    xdg_data_home: Path,
) -> None:
    assert Path.home() == tmp_home
    assert isolated_env["XDG_CONFIG_HOME"] == xdg_config_home
    assert isolated_env["XDG_DATA_HOME"] == xdg_data_home
