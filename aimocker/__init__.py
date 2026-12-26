"""
@author axiner
@version v0.1.0
@created 2026/12/26 12:26
@abstract aimocker
@description
@history
"""

__version__ = "0.1.0"

from aimocker.app import create_app
from aimocker.config import Settings, ensure_media_dir, settings

__all__ = ["__version__", "Settings", "settings", "ensure_media_dir", "create_app"]
