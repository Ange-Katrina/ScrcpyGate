"""Shared storage-domain exception types.

This module deliberately has no database or application imports.  Storage
owners and the compatibility facade can therefore share exception identity
without introducing a reverse import from a domain owner into ``storage``.
"""

from __future__ import annotations


class AlasConfigDeviceConflict(ValueError):
    """A shared Runtime configuration cannot target two different devices."""

    def __init__(self, config_name: str):
        self.config_name = config_name
        super().__init__("alas_config_device_conflict")


__all__ = ["AlasConfigDeviceConflict"]
