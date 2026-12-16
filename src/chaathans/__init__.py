"""Chaathans local workspace service."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("chaathans")
except PackageNotFoundError:
    __version__ = "development"
