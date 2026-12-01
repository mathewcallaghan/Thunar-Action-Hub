import importlib
import re
import tomllib
from pathlib import Path

from PyQt6.QtWidgets import QApplication

import thunar_action_hub


def test_package_imports_with_version() -> None:
    assert isinstance(thunar_action_hub.__version__, str)
    assert re.fullmatch(r"\d+\.\d+\.\d+(?:[-.+].+)?", thunar_action_hub.__version__)

    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    assert "version" in data["project"]["dynamic"]
    assert data["tool"]["setuptools"]["dynamic"]["version"]["attr"] == (
        "thunar_action_hub.__version__"
    )

    reloaded = importlib.reload(thunar_action_hub)
    assert reloaded.__version__ == thunar_action_hub.__version__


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
