"""模型生成器基类"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from functools import lru_cache
from typing import TYPE_CHECKING, Literal

from fastapi.responses import JSONResponse
from PIL import ImageFont

from aimocker.config import app_db, ensure_media_dir, media_dir
from aimocker.utils import MockResponse, Json, mock_error, mock_response_from, mock_save_media, trim_media_files
from aimocker.video_store import prune_completed_jobs

if TYPE_CHECKING:
    from aimocker.config import Settings

MOCK_LABEL = "AIMOCKER"


@lru_cache(maxsize=8)
def label_font(size: int) -> ImageFont.ImageFont:
    """使用 Pillow 自带免费字体，不依赖系统字体。"""
    return ImageFont.load_default(size=size)


class BaseMock[T](ABC):
    def __init__(self, cfg: Settings) -> None:
        self.cfg = cfg

    def ensure_media_dir(self) -> str:
        """确保媒体目录存在。"""
        return ensure_media_dir(cfg=self.cfg)

    def trim_media(self) -> None:
        """媒体文件达到上限时删除最旧一半，并清理已失去媒体的已完成视频任务。"""
        removed = trim_media_files(self.ensure_media_dir(), self.cfg.media_limit)
        if removed:
            prune_completed_jobs(app_db(cfg=self.cfg), media_dir(cfg=self.cfg))

    @abstractmethod
    def generate(self) -> T:
        """按配置生成内容。"""

    def mock_response(
        self, data: Json, *, style: Literal["openai", "anthropic"] = "openai"
    ) -> tuple[MockResponse | None, JSONResponse | None]:
        """解析 mock_response；若为模拟错误则直接返回协议合规响应。"""
        mock_resp = mock_response_from(data)
        if mock_resp and mock_resp.is_error:
            return mock_resp, mock_error(mock_resp, style=style)
        return mock_resp, None

    @staticmethod
    def mock_headers(mock_resp: MockResponse | None, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        """合并默认响应头与 mock_response.headers。"""
        return {**(extra or {}), **(mock_resp.headers if mock_resp else {})}

    @staticmethod
    def mock_status(mock_resp: MockResponse | None) -> int:
        """取模拟状态码。"""
        return mock_resp.status_code if mock_resp else 200

    def mock_media(
        self, mock_resp: MockResponse, *, prefix: str, default_ext: str, base_url: str
    ) -> tuple[str, str, str, str] | None:
        """若模拟内容为 data URI，平铺落盘到媒体目录，返回 (相对路径, url, MIME, base64)。"""
        return mock_save_media(mock_resp, prefix, default_ext, self.ensure_media_dir(), base_url)
