"""
@author axiner
@version v0.1.0
@created 2026/12/26 12:26
@abstract config
@description
@history
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Literal

import platformdirs
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8900
DEFAULT_DATA_DIR = Path(platformdirs.user_data_dir("aimocker", appauthor=False))
DEFAULT_CACHE_LIMIT = 200
DEFAULT_MEDIA_LIMIT = 2000
MIN_CACHE_LIMIT = 100
MIN_MEDIA_LIMIT = 100
MAX_CACHE_LIMIT = 10_000
MAX_MEDIA_LIMIT = 10_000


def cache_dir() -> Path:
    """缓存目录固定在默认数据目录根下，跨端口与自定义 data_dir 共享。"""
    return DEFAULT_DATA_DIR / "cache"


def pid_file(port: int | None = None, cfg: Settings | None = None) -> Path:
    """PID 与文件锁固定在默认根目录，保证管理命令总能定位实例。"""
    return DEFAULT_DATA_DIR / str(port or (cfg or settings).port) / "aimocker.pid"


def snapshot_file(port: int | None = None, cfg: Settings | None = None) -> Path:
    """启动规格快照固定在默认根目录，与 PID 文件同目录，stop 后保留供 restart 复用。"""
    return DEFAULT_DATA_DIR / str(port or (cfg or settings).port) / "aimocker.state.json"


def data_dir(cfg: Settings | None = None) -> Path:
    """当前数据目录：cfg.data_dir 优先，否则平台默认目录。"""
    s = cfg or settings
    if s.data_dir:
        return Path(s.data_dir).expanduser().resolve()
    return DEFAULT_DATA_DIR


def instance_dir(port: int | None = None, cfg: Settings | None = None) -> Path:
    """端口子目录：<data_dir>/<port>。"""
    return data_dir(cfg) / str(port or (cfg or settings).port)


def media_dir(port: int | None = None, cfg: Settings | None = None) -> Path:
    return instance_dir(port, cfg) / "media"


def app_db(port: int | None = None, cfg: Settings | None = None) -> Path:
    """应用数据库与媒体同实例目录：<data_dir>/<port>/aimocker.db，可扩展其他表。"""
    return instance_dir(port, cfg) / "aimocker.db"


def ensure_media_dir(port: int | None = None, cfg: Settings | None = None) -> str:
    """确保媒体目录存在并返回其路径。"""
    path = str(media_dir(port, cfg))
    os.makedirs(path, exist_ok=True)
    return path


def log_dir(port: int | None = None, cfg: Settings | None = None) -> Path:
    return instance_dir(port, cfg) / "logs"


def daemon_log_file(port: int | None = None, cfg: Settings | None = None) -> Path:
    target_port = port or (cfg or settings).port
    return log_dir(target_port, cfg) / "aimocker.log"


class TextConfig(BaseModel):
    """文本输出默认参数。"""

    chars: Annotated[int, Field(ge=1)] = 500
    lang: Literal["zh", "en"] = "en"
    sse_chunk_size: Annotated[int, Field(ge=1)] = 6


class ImageConfig(BaseModel):
    """图片输出默认参数。"""

    width: Annotated[int, Field(ge=1)] = 1024
    height: Annotated[int, Field(ge=1)] = 1024
    format: Literal["jpg", "jpeg", "png", "bmp", "tiff", "tif", "webp", "gif"] = "png"
    response_format: Literal["b64_json", "url"] = "b64_json"


class AudioConfig(BaseModel):
    """音频输出默认参数。"""

    sample_rate: Annotated[int, Field(ge=1)] = 24000
    seconds: Annotated[float, Field(gt=0)] = 5.0
    format: Literal["mp3", "opus", "aac", "flac", "wav", "pcm"] = "mp3"
    response_format: Literal["url", "bytes"] = "bytes"


class VideoConfig(BaseModel):
    """视频输出默认参数。"""

    width: Annotated[int, Field(ge=1)] = 1280
    height: Annotated[int, Field(ge=1)] = 720
    fps: Annotated[int, Field(ge=1)] = 24
    frames: Annotated[int, Field(ge=1)] = 120
    format: Literal["mp4", "webm", "mov"] = "mp4"


class Settings(BaseSettings):
    """服务配置；环境变量前缀 AIMOCKER_，支持 .env，命令行优先覆盖。"""

    model_config = SettingsConfigDict(
        env_prefix="AIMOCKER_",
        env_file=".env.aimocker",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = DEFAULT_HOST
    port: Annotated[int, Field(ge=1, le=65535)] = DEFAULT_PORT
    api_key: str = ""  # 非空时 /v1/* 需匹配 Bearer / x-api-key
    disable_docs: bool = False
    log_level: str = "INFO"
    data_dir: str = ""
    cache_limit: Annotated[int, Field(ge=MIN_CACHE_LIMIT, le=MAX_CACHE_LIMIT)] = DEFAULT_CACHE_LIMIT
    media_limit: Annotated[int, Field(ge=MIN_MEDIA_LIMIT, le=MAX_MEDIA_LIMIT)] = DEFAULT_MEDIA_LIMIT
    text_config: TextConfig = Field(default_factory=TextConfig)
    image_config: ImageConfig = Field(default_factory=ImageConfig)
    audio_config: AudioConfig = Field(default_factory=AudioConfig)
    video_config: VideoConfig = Field(default_factory=VideoConfig)


settings = Settings()
