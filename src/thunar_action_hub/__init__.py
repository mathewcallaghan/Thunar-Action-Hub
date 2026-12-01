"""Thunar Action Hub package."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("thunar-action-hub")
except PackageNotFoundError:
    __version__ = "0.2.0"

__all__ = ["__version__"]
