"""Thunar Action Hub package."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("thunar-action-hub")
except PackageNotFoundError:
    __version__ = "0.1.5"

__all__ = ["__version__"]
