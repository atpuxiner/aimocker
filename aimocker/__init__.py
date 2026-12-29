"""
@author axiner
@version v0.1.0
@created 2026/12/26 12:26
@abstract aimocker
@description
@history
"""

from typing import Any

__version__ = "0.1.4"

__all__ = ["__version__", "Settings", "settings", "ensure_media_dir", "create_app"]


def __getattr__(name: str) -> Any:
    """按需导入公开对象，避免 CLI 启动时加载服务依赖。"""
    if name == "create_app":
        from aimocker.app import create_app

        return create_app
    if name in ("Settings", "settings", "ensure_media_dir"):
        from aimocker import config

        return getattr(config, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(__all__)
