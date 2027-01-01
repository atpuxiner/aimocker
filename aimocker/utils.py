"""
@author axiner
@version v0.1.0
@created 2026/12/26 12:26
@abstract utils
@description
@history
"""

import base64
import binascii
import json
import mimetypes
import os
import random
import re
import subprocess
import sys
import threading
from collections.abc import AsyncIterator, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, TypeVar

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ValidationError
from uuid_utils import uuid7

type Json = dict[str, object]
TConfig = TypeVar("TConfig", bound=BaseModel)


def random_color() -> tuple[int, int, int]:
    """生成不限范围的随机 RGB 颜色。"""
    return random.randint(0, 255), random.randint(0, 255), random.randint(0, 255)


MEDIA_TYPES = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "bmp": "image/bmp",
    "tiff": "image/tiff",
    "tif": "image/tiff",
    "webp": "image/webp",
    "gif": "image/gif",
    "mp3": "audio/mpeg",
    "opus": "audio/ogg",
    "aac": "audio/aac",
    "flac": "audio/flac",
    "wav": "audio/wav",
    "pcm": "audio/pcm",
    "mp4": "video/mp4",
    "webm": "video/webm",
    "mov": "video/quicktime",
}
_EXT_BY_MIME = {v: k for k, v in MEDIA_TYPES.items()}

_SIZE_SEP = re.compile(r"[xX*]")


def no_window_kwargs(**extra: Any) -> dict[str, Any]:
    """Windows 下隐藏子进程控制台窗口，其它平台仅透传附加参数。"""
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    return flags | extra


@dataclass
class MockResponse:
    """请求体 mock_response 模拟响应参数。"""

    status_code: int = 200
    content: object = None
    has_content: bool = False
    error: object = None
    has_error: bool = False
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def is_error(self) -> bool:
        return self.has_error or self.status_code >= 400


def estimate_tokens(text: str) -> int:
    """粗略估算 token 数：中文按字计，其余按 4 字符/token。"""
    if not text:
        return 0
    cjk = sum(
        1 for ch in text if "\u3400" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef"
    )
    return cjk + (len(text) - cjk + 3) // 4


def text_from_blocks(blocks: list[object]) -> str:
    """提取 content blocks 中的文本。"""
    texts: list[str] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        text = block.get("text")
        if isinstance(text, str):
            texts.append(text)
    return " ".join(texts)


def prompt_from(data: Json) -> str:
    """从 prompt / content / messages 提取提示词。"""
    prompt = data.get("prompt")
    if isinstance(prompt, str):
        return prompt
    content = data.get("content")
    if isinstance(content, list):
        return text_from_blocks(content)
    msgs = data.get("messages")
    if isinstance(msgs, list):
        for m in reversed(msgs):
            if isinstance(m, dict) and m.get("role") == "user":
                c = m.get("content")
                if isinstance(c, str):
                    return c
                if isinstance(c, list):
                    return text_from_blocks(c)
    return ""


def parse_size(value: object) -> tuple[int, int] | None:
    """解析请求体标准字段 size（WxH / W*H），非法返回 None。"""
    if not isinstance(value, str):
        return None
    parts = _SIZE_SEP.split(value)
    if len(parts) == 2 and all(p.isdigit() for p in parts):
        w, h = int(parts[0]), int(parts[1])
        if w > 0 and h > 0:
            return w, h
    return None


def size_from_body(data: Json) -> tuple[int, int] | None:
    """从请求体取 size 覆盖值，非法返回 400。"""
    value = data.get("size")
    if value is None:
        return None
    size = parse_size(value)
    if size is None:
        raise HTTPException(status_code=400, detail=f"invalid size: {value}, expected WxH")
    return size


async def read_body(request: Request) -> Json:
    """读取 JSON 请求体，非法返回 400。"""
    try:
        data = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid JSON body") from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="JSON body must be an object")
    return data


def sse_response(
    chunks: list[str], *, headers: Mapping[str, str] | None = None, status_code: int = 200
) -> StreamingResponse:
    """包装 SSE 流式响应。"""

    async def gen() -> AsyncIterator[bytes]:
        for chunk in chunks:
            yield chunk.encode("utf-8")

    return StreamingResponse(
        gen(), media_type="text/event-stream", headers=dict(headers or {}), status_code=status_code
    )


def mock_response_from(data: Json) -> MockResponse | None:
    """解析 mock_response；未传返回 None，非法字段返回 400。"""
    raw = data.get("mock_response")
    if not isinstance(raw, dict):
        return None
    try:
        status = int(raw.get("status_code", 200))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="invalid mock_response.status_code") from exc
    if not 100 <= status <= 599:
        raise HTTPException(status_code=400, detail="invalid mock_response.status_code")
    headers = raw.get("headers")
    if headers is not None and not isinstance(headers, dict):
        raise HTTPException(status_code=400, detail="invalid mock_response.headers")
    has_error = "error" in raw and raw["error"] is not None
    if has_error and status == 200:
        status = 400
    return MockResponse(
        status_code=status,
        content=raw.get("content"),
        has_content="content" in raw,
        error=raw.get("error"),
        has_error=has_error,
        headers={str(k): str(v) for k, v in (headers or {}).items()},
    )


def mock_text(mock_resp: MockResponse) -> str:
    """把 mock_response.content 转为文本；对象/数组序列化为 JSON 字符串。"""
    value = mock_resp.content
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return "" if value is None else str(value)


def mock_data_uri(value: object) -> tuple[bytes, str] | None:
    """解析 data:<mime>;base64,<b64>；非该格式返回 None。"""
    if not isinstance(value, str) or not value.startswith("data:"):
        return None
    head, sep, payload = value[5:].partition(",")
    if not sep:
        return None
    mime, marker, _ = head.partition(";base64")
    if marker != ";base64" or not mime:
        return None
    try:
        return base64.b64decode(payload, validate=True), mime
    except (ValueError, binascii.Error) as exc:
        raise HTTPException(status_code=400, detail="invalid mock_response.content data URI") from exc


_MEDIA_LOCK = threading.Lock()
MEDIA_URL_PREFIX = "/v1/media"


def media_url(base_url: str, rel: str) -> str:
    """生成受 API Key 保护的媒体下载地址。"""
    return f"{base_url.rstrip('/')}{MEDIA_URL_PREFIX}/{rel}"


def media_rel_path(prefix: str, ext: str) -> str:
    """生成媒体文件相对路径：<prefix>_<uuid>.<ext>，平铺在媒体目录下。"""
    return f"{prefix}_{uuid7().hex}.{ext}"


def media_file_path(media_dir: str, rel: str) -> str:
    """拼接媒体文件路径并确保目标目录存在。"""
    path = os.path.normpath(os.path.join(media_dir, rel))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return path


def trim_media_files(media_dir: str | Path, limit: int) -> list[str]:
    """媒体文件达到上限时只统计平铺文件并删除最旧一半，返回实际删除的文件名。"""
    if limit <= 0:
        return []
    root = Path(media_dir)
    with _MEDIA_LOCK:
        try:
            if len(os.listdir(root)) < limit:
                return []
            with os.scandir(root) as entries:
                files = [entry for entry in entries if entry.is_file()]
        except OSError:
            return []
        if len(files) < limit:
            return []
        stats: list[tuple[int, str]] = []
        for entry in files:
            with suppress(OSError):
                stats.append((entry.stat().st_mtime_ns, entry.path))
        keep = (limit + 1) // 2
        overflow = len(stats) - keep
        if overflow <= 0:
            return []
        stats.sort(key=lambda item: item[0])
        removed: list[str] = []
        for _, path in stats[:overflow]:
            try:
                os.unlink(path)
            except OSError:
                continue
            removed.append(Path(path).name)
        return removed


def media_read_bytes(media_dir: str, rel: str, *, remove: bool = False) -> bytes:
    """读取媒体文件；remove=True 时读取后删除（bytes 模式无需保留文件）。"""
    path = os.path.normpath(os.path.join(media_dir, rel))
    try:
        with open(path, "rb") as f:
            return f.read()
    finally:
        if remove:
            with suppress(OSError):
                os.unlink(path)


def mock_save_media(
    mock_resp: MockResponse, prefix: str, default_ext: str, media_dir: str, base_url: str
) -> tuple[str, str, str, str] | None:
    """若 content 为 data URI，写入媒体目录，返回 (相对路径, url, MIME, base64)。"""
    parsed = mock_data_uri(mock_resp.content)
    if parsed is None:
        return None
    raw, mime = parsed
    guessed = mimetypes.guess_extension(mime, strict=False)
    ext = _EXT_BY_MIME.get(mime) or (guessed.lstrip(".") if guessed else default_ext)
    rel = media_rel_path(prefix, ext)
    with open(media_file_path(media_dir, rel), "wb") as f:
        f.write(raw)
    return rel, media_url(base_url, rel), mime, base64.b64encode(raw).decode("ascii")


# OpenAI 状态码默认 (error.type, error.code)
_OPENAI_ERROR_TYPES: dict[int, tuple[str, str | None]] = {
    400: ("invalid_request_error", None),
    401: ("invalid_request_error", "invalid_api_key"),
    403: ("invalid_request_error", None),
    404: ("invalid_request_error", None),
    409: ("invalid_request_error", None),
    413: ("invalid_request_error", None),
    422: ("invalid_request_error", None),
    429: ("rate_limit_error", "rate_limit_exceeded"),
    500: ("server_error", None),
    502: ("server_error", None),
    503: ("service_unavailable_error", None),
}
# Anthropic 状态码默认 error.type
_ANTHROPIC_ERROR_TYPES: dict[int, str] = {
    400: "invalid_request_error",
    401: "authentication_error",
    402: "billing_error",
    403: "permission_error",
    404: "not_found_error",
    409: "conflict_error",
    413: "request_too_large",
    422: "invalid_request_error",
    429: "rate_limit_error",
    500: "api_error",
    504: "timeout_error",
    529: "overloaded_error",
}
_DEFAULT_ERROR_MESSAGES: dict[int, str] = {
    400: "Invalid request",
    401: "Invalid API key",
    402: "Billing error",
    403: "Permission denied",
    404: "Resource not found",
    409: "Resource conflict",
    413: "Request too large",
    422: "Unprocessable entity",
    429: "Rate limit exceeded",
    500: "Internal server error",
    502: "Bad gateway",
    503: "Service unavailable",
    504: "Gateway timeout",
    529: "Overloaded",
}


def mock_error(mock_resp: MockResponse, *, style: Literal["openai", "anthropic"]) -> JSONResponse:
    """按 OpenAI / Anthropic 官方协议包装模拟错误响应，状态码决定默认错误类型与错误码。"""
    status = mock_resp.status_code
    err = mock_resp.error if isinstance(mock_resp.error, dict) else {}
    message = str(err.get("message") or _DEFAULT_ERROR_MESSAGES.get(status, "API error"))
    headers = {**(mock_resp.headers if mock_resp else {})}
    if style == "anthropic":
        default_type = _ANTHROPIC_ERROR_TYPES.get(status, "invalid_request_error" if status < 500 else "api_error")
        error: Json = {"type": str(err.get("type") or default_type), "message": message}
        if err.get("code") is not None:
            error["details"] = {"error_code": str(err["code"])}
        request_id = str(err.get("request_id") or f"req_{uuid7().hex}")
        headers.setdefault("request-id", request_id)
        return JSONResponse(
            status_code=status,
            content={"type": "error", "error": error, "request_id": request_id},
            headers=headers,
        )
    default_type, default_code = _OPENAI_ERROR_TYPES.get(
        status, ("invalid_request_error" if status < 500 else "server_error", None)
    )
    error = {
        "message": message,
        "type": str(err.get("type") or default_type),
        "param": err.get("param"),
        "code": err.get("code", default_code),
    }
    if status == 401:
        headers.setdefault("WWW-Authenticate", "Bearer")
    return JSONResponse(status_code=status, content={"error": error}, headers=headers)


def merge_output(base: TConfig, data: Json) -> TConfig:
    """按 base 的字段平铺合并请求体 output_config，并校验。"""
    patch = data.get("output_config")
    if patch is None:
        return base
    if not isinstance(patch, dict):
        raise HTTPException(status_code=400, detail="invalid output_config: expected object")
    keys = set(type(base).model_fields)
    try:
        return type(base).model_validate({**base.model_dump(), **{k: v for k, v in patch.items() if k in keys}})
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=f"invalid output_config: {exc.errors(include_url=False)}") from exc


def pick_format(value: object, supported: Mapping[str, object]) -> str:
    """校验输出格式并返回小写键。"""
    fmt = str(value or "").lower()
    if fmt not in supported:
        raise HTTPException(status_code=400, detail=f"unsupported format: {fmt}, supported: {', '.join(supported)}")
    return fmt
