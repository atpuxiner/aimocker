"""aimocker 全接口冒烟测试（pytest）

每个用例是一个字典，包含 title / url / payload / expect / media / verify 等字段。
被测服务由 pytest 夹具按需启动与清理，无需手动启动。
"""

from __future__ import annotations

import base64
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from aimocker.app import create_app
from aimocker.cache import MediaCache
from aimocker.config import (
    AudioConfig,
    ImageConfig,
    Settings,
    TextConfig,
    VideoConfig,
    cache_dir,
    media_dir,
    app_db,
)
from aimocker.mocks.audio import AudioMock
from aimocker.mocks.image import ImageMock
from aimocker.mocks.text import TextMock
from aimocker.mocks.video import VideoMock, _GenerationCancelled
from aimocker.utils import media_rel_path, no_window_kwargs, random_color, trim_media_files

TIMEOUT = 10
IMAGE_FORMATS = {
    "jpg": ("image/jpeg", b"\xff\xd8\xff"),
    "jpeg": ("image/jpeg", b"\xff\xd8\xff"),
    "png": ("image/png", b"\x89PNG\r\n\x1a\n"),
    "gif": ("image/gif", b"GIF8"),
    "bmp": ("image/bmp", b"BM"),
    "tiff": ("image/tiff", b"II*\x00"),
    "tif": ("image/tiff", b"II*\x00"),
    "webp": ("image/webp", b"RIFF"),
}
AUDIO_FORMATS = {
    "mp3": "audio/mpeg",
    "opus": "audio/ogg",
    "aac": "audio/aac",
    "flac": "audio/flac",
    "wav": "audio/wav",
    "pcm": "audio/pcm",
}
VIDEO_FORMATS = {
    "mp4": ("video/mp4", b"ftyp"),
    "webm": ("video/webm", b"\x1a\x45\xdf\xa3"),
    "mov": ("video/quicktime", b"ftyp"),
}
ROUTES = {
    "/v1/chat/completions",
    "/v1/messages",
    "/v1/images/generations",
    "/v1/audio/speech",
    "/v1/videos",
    "/v1/videos/{video_id}",
    "/v1/videos/{video_id}/content",
    "/v1/media/{name}",
    "/health",
}
PRESENT = object()  # expect.json 中表示该字段存在（值可为任意，含 None）
_ABSENT = object()


def stop_proc(proc: subprocess.Popen[bytes]) -> None:
    """终止临时子进程并回收。"""
    if proc.poll() is None:
        proc.terminate()
        with suppress(subprocess.SubprocessError):
            proc.wait(timeout=5)
        if proc.poll() is None:
            proc.kill()
            with suppress(subprocess.SubprocessError):
                proc.wait(timeout=3)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_health(url: str, timeout: float = 12.0) -> bool:
    """轮询 /health，确认返回的是 aimocker 服务。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with suppress(OSError), urllib.request.urlopen(url, timeout=0.5) as resp:
            if '"aimocker"' in resp.read().decode("utf-8", "replace"):
                return True
        time.sleep(0.1)
    return False


def start_temp_server(*args: str) -> tuple[str, subprocess.Popen[bytes]]:
    """在空闲端口临时启动前台服务，返回 (base_url, proc)。"""
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    cmd = [
        sys.executable,
        "-m",
        "aimocker",
        "start",
        "--foreground",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        *args,
    ]
    env = {k: v for k, v in os.environ.items() if not k.startswith("AIMOCKER_")}
    proc = subprocess.Popen(
        cmd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **no_window_kwargs(),
    )
    try:
        if not wait_health(f"{base_url}/health"):
            raise RuntimeError(f"临时服务未就绪：{' '.join(cmd)}")
    except BaseException:
        stop_proc(proc)
        raise
    return base_url, proc


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def is_len(n: int) -> Callable[[Any], bool]:
    def fn(v: Any) -> bool:
        return isinstance(v, str) and len(v) == n

    fn.__name__ = f"len={n}"
    return fn


def ends_with(suffix: str) -> Callable[[Any], bool]:
    def fn(v: Any) -> bool:
        return isinstance(v, str) and v.endswith(suffix)

    fn.__name__ = f"ends_with({suffix!r})"
    return fn


def in_body(prefixes: bytes | tuple[bytes, ...], *, head: int = 64) -> Callable[[bytes], None]:
    def fn(raw: bytes) -> None:
        check(
            any(p in raw[:head] for p in ((prefixes,) if isinstance(prefixes, bytes) else prefixes)),
            f"文件前缀异常：{raw[:head]!r}",
        )

    fn.__name__ = "in_body(...)"
    return fn


@dataclass
class Resp:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> dict:
        return json.loads(self.body.decode("utf-8"))

    def header(self, name: str) -> str:
        return next((v for k, v in self.headers.items() if k.lower() == name.lower()), "")

    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


class Client:
    def __init__(self, base_url: str, api_key: str = ""):
        self.base_url, self.api_key = base_url.rstrip("/"), api_key

    def request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        *,
        auth: bool = True,
        headers: dict[str, str] | None = None,
    ) -> Resp:
        url = path if path.startswith("http") else self.base_url + path
        h = dict(headers or {})
        if body is not None:
            h.setdefault("Content-Type", "application/json")
        if auth and self.api_key and url.startswith(f"{self.base_url}/v1/"):
            h["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(url, data=body, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return Resp(r.status, dict(r.headers), r.read())
        except urllib.error.HTTPError as exc:
            return Resp(exc.code, dict(exc.headers), exc.read())

    def get(self, path: str, *, auth: bool = True) -> Resp:
        return self.request("GET", path, auth=auth)

    def delete(self, path: str, *, auth: bool = True) -> Resp:
        return self.request("DELETE", path, auth=auth)

    def post(
        self, path: str, payload: dict | bytes, *, auth: bool = True, headers: dict[str, str] | None = None
    ) -> Resp:
        body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return self.request("POST", path, body, auth=auth, headers=headers)


def sse_events(text: str) -> list[tuple[str, str]]:
    """解析 SSE 块为 (event, data) 列表。"""
    out: list[tuple[str, str]] = []
    for block in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if fields:
            out.append((fields.get("event", "message"), fields.get("data", "")))
    return out


def get_path(data: Any, path: str) -> Any:
    """按点分路径取值，支持 list 下标。"""
    cur = data
    for part in path.split("."):
        cur = cur[int(part)] if isinstance(cur, list) else cur[part]
    return cur


def check_raw_media(r: Resp, spec: dict[str, Any]) -> None:
    """校验直接返回的二进制媒体响应。"""
    if "content_type" in spec:
        check(spec["content_type"] in r.header("Content-Type"), f"Content-Type={r.header('Content-Type')!r} 异常")
    _check_media_bytes(r.body, spec)


def _check_media_bytes(raw: bytes, spec: dict[str, Any]) -> None:
    if "magic" in spec:
        check(raw.startswith(spec["magic"]), f"文件头异常：{raw[:16]!r}")
    if "size" in spec:
        with Image.open(io.BytesIO(raw)) as img:
            check(img.size == spec["size"], f"尺寸 {img.size} != {spec['size']}")
    if "min_len" in spec:
        check(len(raw) >= spec["min_len"], f"内容过短：{len(raw)} < {spec['min_len']}")
    if "len_eq" in spec:
        check(len(raw) == spec["len_eq"], f"内容长度 {len(raw)} != {spec['len_eq']}")
    if "check" in spec:
        spec["check"](raw)


def check_media(c: Client, r: Resp, spec: dict[str, Any]) -> None:
    """校验响应中的媒体 URL 或 b64_json 内容。"""
    data = r.json()
    path = spec.get("path")
    if path is None:
        for candidate in ("url", "data.0.url", "b64_json", "data.0.b64_json"):
            with suppress(KeyError, IndexError, TypeError, ValueError):
                get_path(data, candidate)
                path = candidate
                break
    check(path is not None, "响应中未找到 url / b64_json")
    value = get_path(data, path)
    check(isinstance(value, str), f"媒体字段 {path} 不是字符串：{value!r}")
    if "b64_json" in path:
        raw = base64.b64decode(value)
    else:
        m = c.get(value, auth=False)
        check(m.status == 200, f"媒体下载失败：{m.status}")
        if "content_type" in spec:
            check(spec["content_type"] in m.header("Content-Type"), f"Content-Type={m.header('Content-Type')!r} 异常")
        raw = m.body
    _check_media_bytes(raw, spec)


def run_case(c: Client, s: dict[str, Any], case: dict[str, Any]) -> str:
    """按字典描述执行单个用例。"""
    if (skip := case.get("skip_if")) and (reason := skip(c, s)):
        pytest.skip(reason)
    if run := case.get("run"):
        return run(c, s)
    payload = case.get("payload")
    method = case.get("method", "POST" if payload is not None else "GET")
    body = (
        payload
        if isinstance(payload, bytes)
        else (json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None)
    )
    start = time.monotonic()
    r = c.request(method, case["url"], body=body, auth=case.get("auth", True), headers=case.get("headers"))
    elapsed = time.monotonic() - start
    expect = case.get("expect", {})
    want_status = expect.get("status", 200)
    allowed = (want_status,) if isinstance(want_status, int) else want_status
    check(r.status in allowed, f"状态码 {r.status}，期望 {allowed}：{r.text()[:200]}")
    for name, want in expect.get("headers", {}).items():
        actual = r.header(name)
        check((want(actual) if callable(want) else actual == want), f"响应头 {name}={actual!r}，期望 {want!r}")
    if "min_elapsed" in case:
        check(elapsed >= case["min_elapsed"], f"耗时 {elapsed:.2f}s < {case['min_elapsed']}s")
    if "json" in expect:
        data = r.json()
        for path, want in expect["json"].items():
            try:
                actual = get_path(data, path)
            except (KeyError, IndexError, TypeError, ValueError):
                actual = _ABSENT
            check(actual is not _ABSENT, f"json 缺少字段 {path}")
            if want is PRESENT:
                continue
            check((want(actual) if callable(want) else actual == want), f"json {path}={actual!r}，期望 {want!r}")
    body_contains = expect.get("body_contains")
    if body_contains:
        for sub in [body_contains] if isinstance(body_contains, str) else body_contains:
            check(sub in r.text(), f"响应体不含 {sub!r}")
    if "body_prefix" in expect:
        prefixes = expect["body_prefix"]
        check(
            any(r.body.startswith(p) for p in ((prefixes,) if isinstance(prefixes, bytes) else prefixes)),
            f"响应体前缀异常：{r.body[:16]!r}",
        )
    if "media" in case:
        check_media(c, r, case["media"])
    if "raw_media" in case:
        check_raw_media(r, case["raw_media"])
    detail = case.get("detail", "")
    if verify := case.get("verify"):
        detail = verify(c, r, s) or detail
    return detail


# ---------- 少数需要多请求 / 解析 SSE / 解 base64 的用例回调 ----------


def check_openapi(c: Client, s: dict[str, Any]) -> str:
    r = c.get("/openapi.json")
    if r.status == 404:
        s["docs"] = False
        pytest.skip("已通过 --disable-docs 关闭文档")
    s["docs"] = True
    paths = set(r.json().get("paths") or {})
    check(r.status == 200 and paths >= ROUTES, f"缺少路由：{ROUTES - paths}")
    return f"{len(paths)} 个路由"


def check_docs(c: Client, s: dict[str, Any]) -> str:
    if "docs" not in s:
        s["docs"] = c.get("/openapi.json").status != 404
    r = c.get("/docs")
    check(r.status == (200 if s["docs"] else 404), f"状态码 {r.status}，docs={s['docs']}")
    if s["docs"]:
        check("swagger-ui" in r.text(), "未返回 Swagger UI 页面")
    return "swagger-ui" if s["docs"] else "已关闭"


def check_auth(c: Client, s: dict[str, Any]) -> str:
    payload = {"model": "mock-text", "messages": [{"role": "user", "content": "测试"}]}
    r = c.post("/v1/chat/completions", payload, auth=False)
    check(r.status == 401 and r.header("WWW-Authenticate") == "Bearer", f"无 Key 应 401，实际 {r.status}")
    check(r.json().get("error", {}).get("code") == "invalid_api_key", "OpenAI 风格错误体异常")
    r = c.post("/v1/messages", payload, auth=False)
    check(
        r.status == 401 and r.json().get("error", {}).get("type") == "authentication_error", "Anthropic 风格错误体异常"
    )
    r = c.post("/v1/messages", payload, auth=False, headers={"x-api-key": c.api_key})
    check(r.status == 200 and c.get("/health").status == 200, "x-api-key 或 /health 认证异常")
    start = time.monotonic()
    r = c.post("/v1/chat/completions", {**payload, "mock_delay": 0.1}, auth=False)
    elapsed = time.monotonic() - start
    check(
        r.status == 401 and elapsed >= 0.08 and r.header("X-Mock-Delay-Ms") == "100",
        f"认证失败未应用 mock_delay：{r.status} {elapsed:.2f}s {r.header('X-Mock-Delay-Ms')!r}",
    )
    return "401 双风格错误体 / Bearer / x-api-key / mock_delay"


def check_start_configs(c: Client, s: dict[str, Any]) -> str:
    """验证 start --*-config 与 AIMOCKER_*_CONFIG 环境变量 JSON 覆盖默认参数。"""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("AIMOCKER_")},
        "AIMOCKER_AUDIO_CONFIG": '{"seconds": 0.5, "format": "wav"}',
        "AIMOCKER_VIDEO_CONFIG": '{"fps": 6, "frames": 12}',
    }
    cmd = [
        sys.executable,
        "-m",
        "aimocker",
        "start",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--text-config",
        '{"chars": 12}',
        "--image-config",
        '{"width": 64, "height": 48, "format": "webp"}',
    ]
    proc = subprocess.Popen(cmd, env=env, **no_window_kwargs(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    try:
        sub = Client(f"http://127.0.0.1:{port}", "")
        if not wait_health(f"{sub.base_url}/health"):
            raise AssertionError("临时服务未就绪")
        r = sub.post("/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}]})
        check(r.status == 200 and len(r.json()["choices"][0]["message"]["content"]) == 12, "--text-config 未生效")
        r = sub.post("/v1/images/generations", {"prompt": "cat"})
        with Image.open(io.BytesIO(base64.b64decode(r.json()["data"][0]["b64_json"]))) as img:
            check(img.format == "WEBP" and img.size == (64, 48), "--image-config 未生效")
        r = sub.post("/v1/audio/speech", {"input": "hi"})
        check(
            r.body.startswith(b"RIFF") and r.header("X-Audio-Duration-Ms") == "500",
            "AIMOCKER_AUDIO_CONFIG 未生效",
        )
        r = sub.post("/v1/videos", {"prompt": "go"})
        check(
            r.json()["seconds"] == "2" and r.header("X-Video-Duration-Ms") == "2000",
            "AIMOCKER_VIDEO_CONFIG 未生效",
        )
    finally:
        stop_proc(proc)
    return "CLI 与环境变量 JSON 配置"


def check_chat_stream(c: Client, r: Resp, s: dict[str, Any]) -> str:
    check("text/event-stream" in r.header("Content-Type"), f"Content-Type={r.header('Content-Type')}")
    events = sse_events(r.text())
    check(events and events[-1][1] == "[DONE]", "缺少 [DONE]")
    chunks = [json.loads(data) for _, data in events if data != "[DONE]"]
    check(chunks and all(x["object"] == "chat.completion.chunk" for x in chunks), "chunk 结构异常")
    check(chunks[-1]["choices"][0]["finish_reason"] == "stop", "缺少 finish_reason=stop")
    return f"{len(chunks)} 个 chunk"


def check_messages_stream(c: Client, r: Resp, s: dict[str, Any]) -> str:
    check("text/event-stream" in r.header("Content-Type"), f"Content-Type={r.header('Content-Type')}")
    events = sse_events(r.text())
    names = [name for name, _ in events]
    check("message_start" in names and "content_block_delta" in names and "message_stop" in names, f"事件缺失：{names}")
    check(json.loads(events[0][1])["message"]["usage"]["input_tokens"] > 0, "message_start 缺少 input_tokens")
    delta = json.loads(next(data for name, data in events if name == "message_delta"))
    check(delta["usage"]["output_tokens"] > 0, "message_delta 缺少 output_tokens")
    return f"{len(events)} 个事件"


def check_b64_images(n: int, size: tuple[int, int]) -> Callable[[Client, Resp, dict[str, Any]], str]:
    def _check(c: Client, r: Resp, s: dict[str, Any]) -> str:
        items = r.json()["data"]
        check(len(items) == n, f"n={n} 未生效，实际 {len(items)}")
        for item in items:
            with Image.open(io.BytesIO(base64.b64decode(item["b64_json"]))) as img:
                check(img.size == size, f"图片尺寸异常：{img.size} != {size}")
        return f"{n} × {size[0]}x{size[1]}"

    return _check


# ---------- 用例数据 ----------


def _image_format_cases() -> list[dict[str, Any]]:
    cases = []
    for fmt, (media_type, magic) in IMAGE_FORMATS.items():
        ext = "jpg" if fmt == "jpeg" else fmt
        spec: dict[str, Any] = {"content_type": media_type, "magic": magic, "size": (64, 48)}
        if fmt == "webp":
            spec["check"] = lambda raw: check(raw[8:12] == b"WEBP", "WebP 文件头异常")
        cases.append(
            {
                "title": f"POST /v1/images/generations — {fmt}",
                "url": "/v1/images/generations",
                "payload": {
                    "prompt": "一只猫",
                    "output_config": {"width": 64, "height": 48, "format": fmt, "response_format": "url"},
                },
                "expect": {"json": {"data.0.url": ends_with(f".{ext}")}},
                "media": spec,
                "detail": f"{media_type} / 64x48",
            }
        )
    return cases


def _audio_format_cases() -> list[dict[str, Any]]:
    return [
        {
            "title": f"POST /v1/audio/speech — {fmt}",
            "url": "/v1/audio/speech",
            "payload": {"input": "测试", "response_format": fmt, "output_config": {"seconds": 0.2}},
            "expect": {"headers": {"X-Audio-Duration-Ms": "200"}},
            "raw_media": {
                "content_type": media_type,
                "min_len": 100,
                **({"check": lambda raw: check(raw.startswith(b"RIFF"), "WAV 头异常")} if fmt == "wav" else {}),
            },
            "detail": f"{media_type} / 0.2s",
        }
        for fmt, media_type in AUDIO_FORMATS.items()
    ]


def check_video_job(
    c: Client,
    payload: dict[str, Any],
    *,
    seconds: str,
    size: str = "1280x720",
    media_type: str = "video/mp4",
    magic: bytes | tuple[bytes, ...] = b"ftyp",
    duration_ms: str = "5000",
    status_code: int = 200,
    download: bool = True,
    expect_content: bytes | None = None,
) -> str:
    """创建视频任务、轮询完成、下载内容并校验。"""
    r = c.post("/v1/videos", payload)
    check(
        r.status == status_code and r.header("X-Video-Duration-Ms") == duration_ms,
        f"创建任务异常：{r.status} {r.text()[:200]}",
    )
    job = r.json()
    check(job["object"] == "video" and job["status"] in ("queued", "in_progress", "completed"), f"任务对象异常：{job}")
    check(job["seconds"] == seconds and job["size"] == size, f"视频规格异常：{job['seconds']} {job['size']}")
    vid = job["id"]
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        g = c.get(f"/v1/videos/{vid}")
        check(g.status == 200, f"查询任务失败：{g.status}")
        cur = g.json()
        check(cur["object"] == "video" and cur["id"] == vid, f"任务结构异常：{cur}")
        if cur["status"] in ("completed", "failed"):
            break
        time.sleep(0.05)
    check(cur["status"] == "completed" and cur["progress"] == 100 and cur["error"] is None, f"任务未完成：{cur}")
    check(c.get("/v1/videos").json()["object"] == "list", "任务列表异常")
    if not download and expect_content is None:
        return f"{size} / {seconds}s / {cur['status']}"
    m = c.get(f"/v1/videos/{vid}/content")
    check(m.status == 200 and media_type in m.header("Content-Type"), f"视频下载异常：{m.status}")
    check(m.header("X-Video-Duration-Ms") == duration_ms, f"下载响应头异常：{m.header('X-Video-Duration-Ms')}")
    if expect_content is not None:
        check(m.body == expect_content, f"模拟内容异常：{m.body[:100]!r}")
    else:
        in_body(magic)(m.body)
    d = c.delete(f"/v1/videos/{vid}")
    check(
        d.status == 200 and d.json() == {"id": vid, "object": "video.deleted", "deleted": True},
        f"删除任务异常：{d.status} {d.text()[:120]}",
    )
    check(c.get(f"/v1/videos/{vid}").status == 404, "删除后仍可查询")
    return f"{size} / {seconds}s / {media_type}"


def _video_format_cases() -> list[dict[str, Any]]:
    return [
        {
            "title": f"POST /v1/videos — {fmt}",
            "url": "/v1/videos",
            "run": lambda c, s, fmt=fmt, media_type=media_type, magic=magic: check_video_job(
                c,
                {"prompt": "推进", "output_config": {"width": 64, "height": 48, "fps": 10, "frames": 2, "format": fmt}},
                seconds="0.2",
                size="64x48",
                media_type=media_type,
                magic=magic,
                duration_ms="200",
            ),
        }
        for fmt, (media_type, magic) in VIDEO_FORMATS.items()
    ]


def _error_code_cases() -> list[dict[str, Any]]:
    openai_types = {
        400: "invalid_request_error",
        401: "invalid_request_error",
        403: "invalid_request_error",
        404: "invalid_request_error",
        409: "invalid_request_error",
        422: "invalid_request_error",
        429: "rate_limit_error",
        500: "server_error",
        503: "service_unavailable_error",
    }
    anthropic_types = {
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
    cases = [
        {
            "title": f"mock_response OpenAI {status} → {err_type}",
            "url": "/v1/chat/completions",
            "payload": {"mock_response": {"status_code": status}},
            "expect": {
                "status": status,
                "json": {
                    "error.type": err_type,
                    "error.message": lambda v: isinstance(v, str) and bool(v),
                    "error.param": PRESENT,
                    "error.code": PRESENT,
                },
            },
        }
        for status, err_type in openai_types.items()
    ]
    cases += [
        {
            "title": f"mock_response Anthropic {status} → {err_type}",
            "url": "/v1/messages",
            "payload": {"mock_response": {"status_code": status}},
            "expect": {
                "status": status,
                "json": {
                    "type": "error",
                    "error.type": err_type,
                    "error.message": lambda v: isinstance(v, str) and bool(v),
                    "request_id": lambda v: isinstance(v, str) and bool(v),
                },
            },
            "verify": lambda c, r, s: check(
                r.json()["request_id"] == r.header("request-id"), "request_id 与响应头不一致"
            ),
        }
        for status, err_type in anthropic_types.items()
    ]
    cases += [
        {
            "title": "mock_response OpenAI 401 错误码与认证头",
            "url": "/v1/chat/completions",
            "payload": {"mock_response": {"status_code": 401}},
            "expect": {
                "status": 401,
                "headers": {"WWW-Authenticate": "Bearer"},
                "json": {"error.code": "invalid_api_key"},
            },
        },
        {
            "title": "mock_response OpenAI error.code 覆盖",
            "url": "/v1/chat/completions",
            "payload": {"mock_response": {"status_code": 429, "error": {"code": "slow_down"}}},
            "expect": {"status": 429, "json": {"error.code": "slow_down"}},
        },
        {
            "title": "mock_response Anthropic 错误码覆盖",
            "url": "/v1/messages",
            "payload": {"mock_response": {"status_code": 429, "error": {"code": "enforced_spend_limit_reached"}}},
            "expect": {"status": 429, "json": {"error.details.error_code": "enforced_spend_limit_reached"}},
        },
    ]
    return cases


CASES: list[dict[str, Any]] = [
    # --- 基础与文档 ---
    {
        "title": "GET /health",
        "url": "/health",
        "expect": {"json": {"status": "ok", "service": "aimocker", "models": ["text", "image", "audio", "video"]}},
        "detail": "models=text,image,audio,video",
    },
    {"title": "GET /openapi.json", "url": "/openapi.json", "run": check_openapi},
    {"title": "GET /docs", "url": "/docs", "run": check_docs},
    {"title": "GET /redoc", "url": "/redoc", "expect": {"status": 404}},
    {
        "title": "API Key 认证",
        "url": "/health",
        "run": check_auth,
        "skip_if": lambda c, s: None if c.api_key else "未启用 API Key",
    },
    # --- 默认生成参数 ---
    {
        "title": "默认参数 — 文本 500 字",
        "url": "/v1/chat/completions",
        "payload": {"messages": [{"role": "user", "content": "测试"}]},
        "expect": {"json": {"choices.0.message.content": is_len(500)}},
        "detail": "500 字",
    },
    {
        "title": "默认参数 — 图片 1024x1024(png)",
        "url": "/v1/images/generations",
        "payload": {"prompt": "一只猫"},
        "expect": {"json": {"data.0.b64_json": PRESENT}},
        "media": {"path": "data.0.b64_json", "magic": IMAGE_FORMATS["png"][1], "size": (1024, 1024)},
        "detail": "1024x1024 png b64_json",
    },
    {
        "title": "默认参数 — 音频 5s(mp3)",
        "url": "/v1/audio/speech",
        "payload": {"input": "测试"},
        "expect": {"headers": {"X-Audio-Duration-Ms": "5000"}},
        "raw_media": {"content_type": "audio/mpeg", "min_len": 100},
        "detail": "5s mp3 bytes",
    },
    {
        "title": "默认参数 — 视频 5s(mp4)",
        "url": "/v1/videos",
        "run": lambda c, s: check_video_job(c, {"prompt": "一只猫"}, seconds="5", duration_ms="5000"),
    },
    # --- output_config 请求级覆盖 ---
    {
        "title": "output_config — 文本 chars=12",
        "url": "/v1/chat/completions",
        "payload": {"messages": [{"role": "user", "content": "测试"}], "output_config": {"chars": 12}},
        "expect": {"json": {"choices.0.message.content": is_len(12)}},
    },
    {
        "title": "output_config — sse_chunk_size=4",
        "url": "/v1/chat/completions",
        "payload": {
            "messages": [{"role": "user", "content": "测试"}],
            "stream": True,
            "output_config": {"chars": 12, "sse_chunk_size": 4},
        },
        "verify": lambda c, r, s: (
            check(
                sum(
                    1
                    for _, d in sse_events(r.text())
                    if d != "[DONE]" and json.loads(d)["choices"][0]["delta"].get("content")
                )
                == 3,
                "sse_chunk_size 未生效",
            )
            or "sse_chunk_size=4 → 3 个内容 chunk"
        ),
    },
    {
        "title": "output_config — 音频采样率/时长/格式",
        "url": "/v1/audio/speech",
        "payload": {"input": "测试", "output_config": {"sample_rate": 16000, "seconds": 0.5, "format": "wav"}},
        "expect": {"headers": {"X-Audio-Duration-Ms": "500"}},
        "raw_media": {
            "content_type": "audio/wav",
            "check": lambda raw: check(
                raw.startswith(b"RIFF") and int.from_bytes(raw[24:28], "little") == 16000, "WAV 头或采样率异常"
            ),
        },
        "detail": "16000Hz",
    },
    {
        "title": "output_config — 音频 url 模式",
        "url": "/v1/audio/speech",
        "payload": {"input": "测试", "output_config": {"response_format": "url"}},
        "expect": {"json": {"url": ends_with(".mp3"), "duration_ms": 5000}},
        "media": {"content_type": "audio/mpeg", "min_len": 100},
    },
    {
        "title": "output_config — 视频 webm / 1s",
        "url": "/v1/videos",
        "run": lambda c, s: check_video_job(
            c,
            {
                "prompt": "推进",
                "seconds": "1",
                "output_config": {"width": 80, "height": 60, "fps": 10, "frames": 10, "format": "webm"},
            },
            seconds="1",
            size="80x60",
            media_type="video/webm",
            magic=b"\x1a\x45\xdf\xa3",
            duration_ms="1000",
        ),
    },
    {
        "title": "output_config — 非法 format 应 400",
        "url": "/v1/images/generations",
        "payload": {"prompt": "一只猫", "output_config": {"format": "xyz"}},
        "expect": {"status": 400, "body_contains": "invalid output_config"},
    },
    {
        "title": "output_config — 忽略其他模态字段",
        "url": "/v1/chat/completions",
        "payload": {"messages": [{"role": "user", "content": "测试"}], "output_config": {"chars": 8, "format": "webp"}},
        "expect": {"json": {"choices.0.message.content": is_len(8)}},
    },
    {"title": "start 与环境变量默认配置", "url": "/health", "run": check_start_configs},
    # --- 文本接口 ---
    {
        "title": "POST /v1/chat/completions 同步",
        "url": "/v1/chat/completions",
        "payload": {
            "model": "mock-text",
            "messages": [{"role": "user", "content": "测试"}],
            "output_config": {"chars": 32},
        },
        "expect": {
            "json": {
                "object": "chat.completion",
                "choices.0.message.content": is_len(32),
                "usage.prompt_tokens": lambda v: v > 0,
                "usage.completion_tokens": lambda v: v > 0,
            }
        },
        "verify": lambda c, r, s: (
            check(
                (u := r.json()["usage"])["total_tokens"] == u["prompt_tokens"] + u["completion_tokens"],
                "usage total 异常",
            )
            or f"prompt={u['prompt_tokens']} completion={u['completion_tokens']}"
        ),
    },
    {
        "title": "POST /v1/chat/completions 流式",
        "url": "/v1/chat/completions",
        "payload": {
            "model": "mock-text",
            "messages": [{"role": "user", "content": "测试"}],
            "stream": True,
            "output_config": {"chars": 16},
        },
        "verify": check_chat_stream,
    },
    {
        "title": "POST /v1/messages 同步",
        "url": "/v1/messages",
        "payload": {
            "model": "mock-text",
            "messages": [{"role": "user", "content": "hello"}],
            "output_config": {"chars": 32, "lang": "en"},
        },
        "expect": {
            "json": {
                "type": "message",
                "content.0.text": lambda v: len(v) == 32 and v.isascii(),
                "usage.input_tokens": lambda v: v > 0,
                "usage.output_tokens": lambda v: v > 0,
            }
        },
        "verify": lambda c, r, s: (u := r.json()["usage"]) and f"input={u['input_tokens']} output={u['output_tokens']}",
    },
    {
        "title": "POST /v1/messages 流式",
        "url": "/v1/messages",
        "payload": {
            "model": "mock-text",
            "messages": [{"role": "user", "content": "hello"}],
            "stream": True,
            "output_config": {"chars": 16},
        },
        "verify": check_messages_stream,
    },
    # --- 图片接口 ---
    {
        "title": "POST /v1/images/generations b64_json",
        "url": "/v1/images/generations",
        "payload": {
            "prompt": "一只猫",
            "n": 2,
            "output_config": {"width": 64, "height": 48, "response_format": "b64_json"},
        },
        "expect": {"json": {"usage.input_tokens": lambda v: v > 0}},
        "verify": lambda c, r, s: (
            check((u := r.json()["usage"])["total_tokens"] == u["input_tokens"] + u["output_tokens"], "usage 异常")
            or check_b64_images(2, (64, 48))(c, r, s) + f" usage={u}"
        ),
    },
    {
        "title": "POST /v1/images/generations 严格参数",
        "url": "/v1/images/generations",
        "payload": {
            "prompt": "猫",
            "n": 5,
            "output_config": {"width": 2049, "height": 1025, "response_format": "b64_json"},
        },
        "verify": check_b64_images(5, (2049, 1025)),
    },
    {
        "title": "POST /v1/images/generations — 默认 png",
        "url": "/v1/images/generations",
        "payload": {"prompt": "一只猫"},
        "expect": {"json": {"data.0.b64_json": PRESENT}},
        "media": {"path": "data.0.b64_json", "magic": IMAGE_FORMATS["png"][1], "size": (1024, 1024)},
        "detail": "default=png b64_json",
    },
    *_image_format_cases(),
    {
        "title": "POST /v1/images/generations — size+n+gif",
        "url": "/v1/images/generations",
        "payload": {
            "prompt": "一只猫",
            "size": "64x48",
            "n": 2,
            "output_config": {"format": "gif", "response_format": "url"},
        },
        "expect": {"json": {"data.1.url": ends_with(".gif")}},
        "media": {
            "content_type": "image/gif",
            "check": lambda raw: check(
                (int.from_bytes(raw[6:8], "little"), int.from_bytes(raw[8:10], "little")) == (64, 48), "GIF 尺寸异常"
            ),
        },
        "detail": "2 × 64x48 gif",
    },
    {
        "title": "POST /v1/images/generations — 顶层 response_format 覆盖",
        "url": "/v1/images/generations",
        "payload": {
            "prompt": "一只猫",
            "response_format": "url",
            "output_config": {"format": "webp", "response_format": "b64_json"},
        },
        "expect": {"json": {"data.0.url": ends_with(".webp")}},
        "media": {"content_type": "image/webp", "magic": IMAGE_FORMATS["webp"][1], "size": (1024, 1024)},
    },
    # --- 媒体下载与路径穿越 ---
    {
        "title": "GET /v1/media 不存在",
        "url": "/v1/media/not-exist.png",
        "expect": {"status": 404, "json": {"error": "not found"}},
    },
    {"title": "GET /v1/media 路径穿越应 404", "url": "/v1/media/%2e%2e/aimocker.pid", "expect": {"status": 404}},
    # --- 音频接口 ---
    {
        "title": "POST /v1/audio/speech — 默认 mp3",
        "url": "/v1/audio/speech",
        "payload": {"input": "测试"},
        "expect": {"headers": {"X-Audio-Duration-Ms": "5000"}, "body_prefix": (b"ID3", b"\xff\xfb")},
        "raw_media": {"content_type": "audio/mpeg", "min_len": 100},
        "detail": "default=mp3 bytes",
    },
    *_audio_format_cases(),
    {
        "title": "POST /v1/audio/speech — url 模式",
        "url": "/v1/audio/speech",
        "payload": {"input": "测试", "output_config": {"response_format": "url"}},
        "expect": {"json": {"url": ends_with(".mp3"), "duration_ms": 5000}},
        "media": {"content_type": "audio/mpeg", "min_len": 100},
    },
    *[
        {
            "title": f"POST /v1/audio/speech — {seconds}s {fmt}",
            "url": "/v1/audio/speech",
            "payload": {"input": "测试", "output_config": {"seconds": seconds, "format": fmt}},
            "expect": {"headers": {"X-Audio-Duration-Ms": str(int(seconds * 1000))}},
            **(
                {
                    "raw_media": {"content_type": "audio/pcm", "len_eq": int(seconds * 24000 * 2)},
                    "detail": f"{seconds}s / {int(seconds * 24000 * 2)}B",
                }
                if fmt == "pcm"
                else {}
            ),
        }
        for seconds, fmt in ((0.3, "wav"), (0.05, "wav"), (61, "pcm"))
    ],
    # --- 视频接口 ---
    {
        "title": "POST /v1/videos — 默认 mp4",
        "url": "/v1/videos",
        "run": lambda c, s: check_video_job(c, {"prompt": "一只猫"}, seconds="5", duration_ms="5000"),
    },
    *_video_format_cases(),
    {
        "title": "POST /v1/videos — size/seconds/format 覆盖",
        "url": "/v1/videos",
        "run": lambda c, s: check_video_job(
            c,
            {"prompt": "推进", "size": "64x48", "seconds": "0.2", "output_config": {"format": "mov"}},
            seconds="0.2",
            size="64x48",
            media_type="video/quicktime",
            duration_ms="200",
        ),
    },
    # --- 非法请求 ---
    {
        "title": "非法 JSON — 400",
        "url": "/v1/chat/completions",
        "method": "POST",
        "payload": b"{invalid",
        "expect": {"status": 400, "json": {"detail": "invalid JSON body"}},
    },
    {
        "title": "非法音频格式 — 400",
        "url": "/v1/audio/speech",
        "payload": {"input": "测试", "response_format": "xyz"},
        "expect": {"status": 400, "body_contains": "unsupported format"},
    },
    *[
        {"title": f"非法字段 — {path} {payload}", "url": path, "payload": payload, "expect": {"status": 400}}
        for path, payload in (
            ("/v1/images/generations", {"prompt": "猫", "size": "bad"}),
            ("/v1/images/generations", {"prompt": "猫", "n": 0}),
            ("/v1/images/generations", {"prompt": "猫", "n": 11}),
            ("/v1/images/generations", {"prompt": "猫", "output_config": "bad"}),
            ("/v1/images/generations", {"prompt": "猫", "response_format": "xyz"}),
            ("/v1/videos", {"prompt": "推进", "seconds": -1}),
            ("/v1/videos", {"prompt": "推进", "size": "bad"}),
        )
    ],
    {"title": "错误请求方法 — 405", "url": "/v1/chat/completions", "method": "GET", "expect": {"status": 405}},
    # --- mock_response 模拟响应 ---
    {
        "title": "mock_response — 文本字符串内容与响应头",
        "url": "/v1/chat/completions",
        "payload": {
            "messages": [{"role": "user", "content": "hello"}],
            "mock_response": {"content": '{"ok": true}', "headers": {"X-Request-Id": "demo"}},
        },
        "expect": {
            "headers": {"X-Request-Id": "demo"},
            "json": {
                "object": "chat.completion",
                "choices.0.message.content": '{"ok": true}',
                "usage.completion_tokens": lambda v: v > 0,
            },
        },
        "verify": lambda c, r, s: (
            check(json.loads(r.json()["choices"][0]["message"]["content"]) == {"ok": True}, "JSON 字符串内容异常")
            or check(
                (u := r.json()["usage"])["total_tokens"] == u["prompt_tokens"] + u["completion_tokens"], "usage 异常"
            )
            or "字符串内容 / 响应头 / usage"
        ),
    },
    {
        "title": "mock_response — 对象内容自动序列化",
        "url": "/v1/chat/completions",
        "payload": {
            "messages": [{"role": "user", "content": "hello"}],
            "mock_response": {"content": {"ok": True, "items": [1, 2]}},
        },
        "expect": {"json": {"choices.0.message.content": '{"ok": true, "items": [1, 2]}'}},
    },
    {
        "title": "mock_response — 空内容",
        "url": "/v1/chat/completions",
        "payload": {"messages": [{"role": "user", "content": "hello"}], "mock_response": {"content": ""}},
        "expect": {"json": {"choices.0.message.content": "", "usage.completion_tokens": 0}},
    },
    {
        "title": "mock_response — OpenAI 错误体",
        "url": "/v1/chat/completions",
        "payload": {
            "mock_response": {
                "status_code": 429,
                "error": {"message": "slow down", "type": "rate_limit_error", "code": "rate_limit_exceeded"},
            }
        },
        "expect": {
            "status": 429,
            "json": {
                "error": {
                    "message": "slow down",
                    "type": "rate_limit_error",
                    "param": None,
                    "code": "rate_limit_exceeded",
                }
            },
        },
    },
    {
        "title": "mock_response — Anthropic 文本",
        "url": "/v1/messages",
        "payload": {"messages": [{"role": "user", "content": "hello"}], "mock_response": {"content": '{"a": 1}'}},
        "expect": {"json": {"type": "message", "content.0.text": '{"a": 1}'}},
    },
    {
        "title": "mock_response — Anthropic 错误体",
        "url": "/v1/messages",
        "payload": {"mock_response": {"error": {"message": "bad", "type": "invalid_request_error"}}},
        "expect": {
            "status": 400,
            "json": {
                "type": "error",
                "error": {"type": "invalid_request_error", "message": "bad"},
                "request_id": lambda v: bool(v),
            },
        },
        "verify": lambda c, r, s: check(r.json()["request_id"] == r.header("request-id"), "request_id 与响应头不一致"),
    },
    {
        "title": "mock_response — SSE 分片",
        "url": "/v1/chat/completions",
        "payload": {"stream": True, "output_config": {"sse_chunk_size": 4}, "mock_response": {"content": "abcdefghij"}},
        "verify": lambda c, r, s: (
            check(
                (chunks := [json.loads(d) for _, d in sse_events(r.text()) if d != "[DONE]"])
                and "".join(ch["choices"][0]["delta"].get("content", "") for ch in chunks) == "abcdefghij",
                "模拟 SSE 内容异常",
            )
            or check(chunks[-1]["choices"][0]["finish_reason"] == "stop", "缺少 finish_reason=stop")
            or "10 字符 / sse_chunk_size=4"
        ),
    },
    {
        "title": "mock_response — 图片 url",
        "url": "/v1/images/generations",
        "payload": {
            "prompt": "猫",
            "output_config": {"response_format": "url"},
            "mock_response": {"content": "https://example.com/a.png"},
        },
        "expect": {"json": {"data.0.url": "https://example.com/a.png"}},
    },
    {
        "title": "mock_response — 图片 data URI 落盘",
        "url": "/v1/images/generations",
        "payload": {
            "prompt": "猫",
            "output_config": {"response_format": "url"},
            "mock_response": {
                "content": "data:image/png;base64,"
                + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20).decode("ascii")
            },
        },
        "media": {"content_type": "image/png", "magic": b"\x89PNG"},
    },
    {
        "title": "mock_response — 图片 b64_json data URI",
        "url": "/v1/images/generations",
        "payload": {
            "prompt": "猫",
            "mock_response": {
                "content": "data:image/png;base64,"
                + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20).decode("ascii")
            },
        },
        "media": {"path": "data.0.b64_json", "magic": b"\x89PNG"},
    },
    {
        "title": "mock_response — 音频 url",
        "url": "/v1/audio/speech",
        "payload": {
            "input": "测试",
            "output_config": {"response_format": "url"},
            "mock_response": {"content": "https://example.com/a.mp3"},
        },
        "expect": {"headers": {"X-Audio-Duration-Ms": "5000"}, "json": {"url": "https://example.com/a.mp3"}},
    },
    {
        "title": "mock_response — 视频内容与自定义状态码",
        "url": "/v1/videos",
        "run": lambda c, s: check_video_job(
            c,
            {"prompt": "推进", "mock_response": {"content": "https://example.com/a.mp4", "status_code": 201}},
            seconds="5",
            status_code=201,
            download=False,
            expect_content=b"https://example.com/a.mp4",
        ),
    },
    {
        "title": "mock_response — 音频模拟错误",
        "url": "/v1/audio/speech",
        "payload": {"mock_response": {"status_code": 503, "error": {"message": "busy"}}},
        "expect": {"status": 503, "json": {"error.message": "busy"}},
    },
    {
        "title": "mock_response — 非法状态码应 400",
        "url": "/v1/chat/completions",
        "payload": {"mock_response": {"status_code": 99}},
        "expect": {"status": 400, "body_contains": "invalid mock_response.status_code"},
    },
    *_error_code_cases(),
    # --- mock_delay 模拟延迟 ---
    {
        "title": "mock_delay — 0.25s 与响应头",
        "url": "/v1/chat/completions",
        "payload": {"messages": [{"role": "user", "content": "hi"}], "mock_delay": 0.25},
        "expect": {"headers": {"X-Mock-Delay-Ms": "250"}},
        "min_elapsed": 0.22,
        "detail": "0.25s",
    },
    {
        "title": "mock_delay — 与 mock_response 同用",
        "url": "/v1/chat/completions",
        "payload": {
            "messages": [{"role": "user", "content": "hi"}],
            "mock_delay": 0.1,
            "mock_response": {"content": "slow-ok"},
        },
        "expect": {"json": {"choices.0.message.content": "slow-ok"}},
    },
    {
        "title": "mock_delay — 非法值应 400",
        "url": "/v1/chat/completions",
        "payload": {"messages": [{"role": "user", "content": "hi"}], "mock_delay": -1},
        "expect": {"status": 400},
    },
    # --- 请求 ID ---
    {
        "title": "请求 ID — 自定义 X-Request-Id",
        "url": "/health",
        "headers": {"X-Request-Id": "smoke-req"},
        "expect": {"headers": {"X-Request-Id": "smoke-req"}},
    },
    {"title": "请求 ID — 自动生成", "url": "/health", "expect": {"headers": {"X-Request-Id": lambda v: bool(v)}}},
]


@pytest.fixture(autouse=True)
def isolate_default_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """隔离默认数据目录，避免测试触碰真实缓存。"""
    monkeypatch.setattr("aimocker.config.DEFAULT_DATA_DIR", tmp_path / "default-data")


@pytest.fixture(scope="session")
def api_state() -> dict[str, Any]:
    """用例共享状态（如 /openapi.json 是否可用）。"""
    return {}


@pytest.fixture(scope="session")
def api_client() -> Iterator[Client]:
    """默认形态服务：复用 AIMOCKER_TEST_URL 指向的实例，否则临时启动。"""
    base_url = os.getenv("AIMOCKER_TEST_URL", "http://127.0.0.1:8900").rstrip("/")
    api_key = os.getenv("AIMOCKER_API_KEY", "")
    if wait_health(f"{base_url}/health", timeout=0.8):
        yield Client(base_url, api_key)
        return
    url, proc = start_temp_server()
    try:
        yield Client(url)
    finally:
        stop_proc(proc)


@pytest.fixture
def api_key_client() -> Iterator[Client]:
    """带 --api-key 的服务，用于认证用例。"""
    url, proc = start_temp_server("--api-key", "sk-test")
    try:
        yield Client(url, "sk-test")
    finally:
        stop_proc(proc)


@pytest.fixture
def no_docs_client() -> Iterator[Client]:
    """带 --disable-docs 的服务，用于文档关闭用例。"""
    url, proc = start_temp_server("--disable-docs")
    try:
        yield Client(url)
    finally:
        stop_proc(proc)


@pytest.mark.parametrize("case", CASES, ids=[case["title"] for case in CASES])
def test_api_case(case: dict[str, Any], api_client: Client, api_state: dict[str, Any]) -> None:
    """默认服务形态下的全接口用例。"""
    run_case(api_client, api_state, case)


def test_api_key_auth(api_key_client: Client, api_state: dict[str, Any]) -> None:
    """带 API Key 服务下验证 401 双风格错误体 / Bearer / x-api-key。"""
    check_auth(api_key_client, api_state)


def test_no_docs(no_docs_client: Client) -> None:
    """--disable-docs 服务下 /openapi.json 与 /docs 均应 404。"""
    for path in ("/openapi.json", "/docs"):
        r = no_docs_client.get(path)
        check(r.status == 404, f"{path} 应 404，实际 {r.status}")


def test_custom_settings_media_isolation(tmp_path: Path) -> None:
    """create_app(cfg) 生成的媒体应从同一 cfg 的 /v1/media 路由下载。"""
    cfg = Settings(data_dir=str(tmp_path / "custom"), port=18998)
    with TestClient(create_app(cfg)) as client:
        r = client.post("/v1/images/generations", json={"prompt": "cat", "response_format": "url"})
        check(r.status_code == 200, f"图片请求异常：{r.status_code} {r.text[:200]}")
        url = r.json()["data"][0]["url"]
        check("/v1/media/" in url, f"媒体链接异常：{url}")
        m = client.get(url)
        check(m.status_code == 200 and m.content.startswith(b"\x89PNG"), "自定义 data_dir 下 /v1/media 下载失败")
    check((tmp_path / "custom" / "18998" / "media").is_dir(), "未使用自定义媒体目录")


def test_media_requires_api_key(tmp_path: Path) -> None:
    """/v1/media 与视频等 /v1/* 接口共用同一套 API Key 校验。"""
    cfg = Settings(data_dir=str(tmp_path / "key-media"), port=18995, api_key="sk-media")
    headers = {"Authorization": "Bearer sk-media"}
    with TestClient(create_app(cfg)) as client:
        r = client.post(
            "/v1/images/generations",
            json={"prompt": "cat", "response_format": "url"},
            headers=headers,
        )
        check(r.status_code == 200, f"图片请求异常：{r.status_code} {r.text[:200]}")
        url = r.json()["data"][0]["url"]
        check("/v1/media/" in url, f"媒体链接异常：{url}")
        check(client.get(url).status_code == 401, "/v1/media 未携带 API Key 应 401")
        check(
            client.get(url, headers={"Authorization": "Bearer wrong"}).status_code == 401,
            "/v1/media 错误 API Key 应 401",
        )
        m = client.get(url, headers=headers)
        check(m.status_code == 200 and m.content.startswith(b"\x89PNG"), "携带 API Key 后 /v1/media 应可下载")
        m2 = client.get(url, headers={"x-api-key": "sk-media"})
        check(m2.status_code == 200, "x-api-key 也应可下载 /v1/media")
        check(
            client.get(url.replace("/v1/media/", "/media/"), headers=headers).status_code == 404, "旧 /media 路径应 404"
        )
        check(client.get("/v1/media/not-exist.png", headers=headers).status_code == 404, "不存在的媒体应 404")


def test_video_store_pid_alive() -> None:
    """任务恢复用的进程存活判断：当前进程为真，不存在进程为假。"""
    from aimocker.video_store import _pid_alive

    assert _pid_alive(os.getpid()) is True
    assert _pid_alive(2**30) is False
    assert _pid_alive(0) is False


def test_video_generation_cancel_cleans_file(tmp_path: Path) -> None:
    """视频生成被取消时应中止并清理已落盘文件。"""
    cfg = Settings(data_dir=str(tmp_path / "vid"), port=18997)
    mock = VideoMock(cfg)
    paths: list[str] = []
    with pytest.raises(_GenerationCancelled):
        mock.generate(on_path=paths.append, cancelled=lambda: True)
    check(len(paths) == 1, "未回调媒体路径")
    check(not (media_dir(cfg=cfg) / paths[0]).exists(), "取消后媒体文件未清理")


def test_video_encode_failure_cleans_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """视频编码失败时应清理残留文件且不写入缓存。"""
    import aimocker.mocks.video as video_module

    monkeypatch.setattr("aimocker.config.DEFAULT_DATA_DIR", tmp_path / "default")
    cfg = Settings(data_dir=str(tmp_path / "vid"), port=18995)
    mock = VideoMock(cfg)

    class FakeProc:
        def __init__(self) -> None:
            self.stdin = io.BytesIO()
            self.stderr = io.BytesIO(b"encode boom")

        def wait(self, timeout: float | None = None) -> int:
            return 1

        def kill(self) -> None:
            pass

    monkeypatch.setattr(video_module.subprocess, "Popen", lambda *a, **k: FakeProc())
    monkeypatch.setattr(video_module.imageio_ffmpeg, "get_ffmpeg_exe", lambda: "ffmpeg")
    paths: list[str] = []
    out = VideoConfig(width=16, height=16, fps=2, frames=2, format="mp4")
    with pytest.raises(HTTPException) as excinfo:
        mock.generate(out=out, on_path=paths.append)
    check(excinfo.value.status_code == 500, "编码失败应返回 500")
    check(len(paths) == 1, "未回调媒体路径")
    media_files = [p for p in media_dir(cfg=cfg).iterdir() if p.is_file()]
    check(not media_files, f"编码失败后残留媒体文件：{media_files}")
    cache_dir_path = cache_dir() / "video"
    cache_files = list(cache_dir_path.iterdir()) if cache_dir_path.exists() else []
    check(not cache_files, f"编码失败不应写入缓存：{cache_files}")


def test_non_ascii_api_key(tmp_path: Path) -> None:
    """非 ASCII API Key 不应触发 compare_digest TypeError。"""
    cfg = Settings(data_dir=str(tmp_path / "key"), port=18996, api_key="密钥")
    with TestClient(create_app(cfg)) as client:
        headers = {b"authorization": b"Bearer " + "密钥".encode()}
        r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]}, headers=headers)
        check(r.status_code == 200, f"非 ASCII Key 认证失败：{r.status_code}")
        r = client.post(
            "/v1/chat/completions",
            json={"messages": [{"role": "user", "content": "hi"}]},
            headers={b"authorization": b"Bearer wrong"},
        )
        check(r.status_code == 401, f"错误 Key 应为 401，实际 {r.status_code}")


def test_no_window_kwargs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows 下应附加 CREATE_NO_WINDOW，其它平台仅透传参数。"""
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    check(no_window_kwargs() == {"creationflags": 0x08000000}, "Windows 未附加 CREATE_NO_WINDOW")
    check(
        no_window_kwargs(stdout=subprocess.DEVNULL) == {"creationflags": 0x08000000, "stdout": subprocess.DEVNULL},
        "附加参数丢失",
    )
    monkeypatch.setattr(sys, "platform", "linux")
    check(
        no_window_kwargs(stdout=subprocess.DEVNULL) == {"stdout": subprocess.DEVNULL}, "非 Windows 不应传 creationflags"
    )


def test_cache_limit_lru(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """缓存固定在默认数据目录根下，达到上限时按最近使用删除最旧一半。"""
    default_root = tmp_path / "default"
    monkeypatch.setattr("aimocker.config.DEFAULT_DATA_DIR", default_root)
    root = cache_dir()
    check(root == default_root / "cache", f"缓存路径异常：{root}")
    limit = 4
    cache = MediaCache(limit)
    base = time.time_ns()
    for i in range(3):
        key = f"a{i}"
        cache.put_bytes("audio", key, "bin", b"a")
        stamp = base - (3 - i) * 10**9
        os.utime(root / "audio" / f"{key}.bin", ns=(stamp, stamp))
    check(cache.get_bytes("audio", "a0", "bin") == b"a", "缓存读取失败")
    stale = root / "audio" / ".tmp-stale"
    stale.write_bytes(b"x")
    old = time.time_ns() - 7200 * 10**9
    os.utime(stale, ns=(old, old))
    cache.put_bytes("audio", "a3", "bin", b"a")
    audio_names = sorted(p.name for p in (root / "audio").iterdir() if p.is_file())
    check(len(audio_names) == 2, f"音频达到上限后应保留一半：{audio_names}")
    check("a0.bin" in audio_names and "a3.bin" in audio_names, "最近访问或新写入条目被误淘汰")
    check("a1.bin" not in audio_names and "a2.bin" not in audio_names, "最久未使用的音频条目未被淘汰")
    check(not stale.exists(), "过期临时文件未清理")
    for i in range(3):
        key = f"v{i}"
        cache.put_bytes("video", key, "bin", b"v")
        stamp = base - (3 - i) * 10**9
        os.utime(root / "video" / f"{key}.bin", ns=(stamp, stamp))
    video_names = sorted(p.name for p in (root / "video").iterdir() if p.is_file())
    check(video_names == ["v0.bin", "v1.bin", "v2.bin"], f"音频淘汰不应影响视频缓存：{video_names}")
    cache.put_bytes("video", "v3", "bin", b"v")
    video_names = sorted(p.name for p in (root / "video").iterdir() if p.is_file())
    check(
        len(video_names) == 2 and "v0.bin" not in video_names and "v1.bin" not in video_names,
        f"视频达到上限后应删除最旧一半：{video_names}",
    )
    check("v2.bin" in video_names and "v3.bin" in video_names, "视频最近条目被误淘汰")


def test_cache_ignores_empty_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """空的缓存文件视为损坏，读取返回未命中并删除。"""
    root = tmp_path / "default"
    monkeypatch.setattr("aimocker.config.DEFAULT_DATA_DIR", root)
    cache = MediaCache(200)
    audio = root / "cache" / "audio"
    audio.mkdir(parents=True)
    empty = audio / "bad.mp3"
    empty.write_bytes(b"")
    check(cache.get_bytes("audio", "bad", "mp3") is None, "空音频缓存应未命中")
    check(not empty.exists(), "空音频缓存文件应被删除")
    video = root / "cache" / "video"
    video.mkdir(parents=True)
    empty_video = video / "bad.mp4"
    empty_video.write_bytes(b"")
    dest = tmp_path / "out.mp4"
    check(cache.get_file("video", "bad", "mp4", dest) is False, "空视频缓存应未命中")
    check(not dest.exists(), "空视频缓存不应被复制")
    check(not empty_video.exists(), "空视频缓存文件应被删除")


def test_cache_trim_on_startup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """启动时按上限清理各类型缓存并清理过期临时文件。"""
    default_root = tmp_path / "default"
    monkeypatch.setattr("aimocker.config.DEFAULT_DATA_DIR", default_root)
    cache_root = cache_dir()
    now = time.time_ns()
    for kind in ("audio", "video"):
        base = cache_root / kind
        base.mkdir(parents=True)
        for i in range(100):
            path = base / f"{kind}{i:03d}.bin"
            path.write_bytes(b"x")
            stamp = now - (100 - i) * 10**9
            os.utime(path, ns=(stamp, stamp))
        stale = base / ".tmp-stale"
        stale.write_bytes(b"x")
        old = now - 7200 * 10**9
        os.utime(stale, ns=(old, old))
    cfg = Settings(data_dir=str(tmp_path / "data"), port=18990, cache_limit=100)
    with TestClient(create_app(cfg)):
        pass
    for kind in ("audio", "video"):
        base = cache_root / kind
        names = {p.name for p in base.iterdir() if p.is_file()}
        check(f"{kind}050.bin" in names and f"{kind}099.bin" in names, f"启动缓存清理误删最新：{kind}")
        check(f"{kind}000.bin" not in names and f"{kind}049.bin" not in names, f"启动缓存清理未删最旧：{kind}")
        check(len(names) == 50, f"启动缓存清理未保留一半：{kind} {len(names)}")
        check(not (base / ".tmp-stale").exists(), f"启动未清理过期临时文件：{kind}")


def test_video_cache_hit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """相同参数视频复用公共缓存，删除任务文件不影响缓存。"""
    import aimocker.mocks.video as video_module

    monkeypatch.setattr("aimocker.config.DEFAULT_DATA_DIR", tmp_path / "default")
    cfg = Settings(data_dir=str(tmp_path / "vid"), port=18994)
    mock = VideoMock(cfg)
    real_popen = subprocess.Popen
    calls: list[object] = []

    def spy(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        calls.append(args)
        return real_popen(*args, **kwargs)

    video_module.imageio_ffmpeg.get_ffmpeg_exe()  # 预热 ffmpeg 路径探测，避免计入调用次数
    monkeypatch.setattr(video_module.subprocess, "Popen", spy)
    rel1, _ = mock.generate()
    check(len(calls) == 1, "首次视频应启动 ffmpeg")
    path1 = media_dir(cfg=cfg) / rel1
    first = path1.read_bytes()
    path1.unlink()
    rel2, _ = mock.generate()
    check(len(calls) == 1, "相同参数视频应命中缓存")
    check(rel2 != rel1, "缓存命中仍应生成新的任务媒体路径")
    path2 = media_dir(cfg=cfg) / rel2
    check(path2.exists() and path2.read_bytes() == first, "缓存命中内容不一致")
    rel3, _ = VideoMock(cfg).generate()
    check(rel3 != rel2 and len(calls) == 1, "视频缓存未跨实例复用")
    cache_files = [p for p in (cache_dir() / "video").iterdir() if p.is_file()]
    check(len(cache_files) == 1, "视频缓存未写入预期位置")
    check(not (tmp_path / "vid" / "cache").exists(), "自定义 data_dir 不应单独建缓存目录")
    mock.generate(out=cfg.video_config.model_copy(update={"format": "webm"}))
    check(len(calls) == 2, "不同格式应重新生成")


def test_audio_cache_hit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """音频转码结果按参数缓存，wav/pcm 不缓存。"""
    import aimocker.mocks.audio as audio_module

    monkeypatch.setattr("aimocker.config.DEFAULT_DATA_DIR", tmp_path / "default")
    cfg = Settings(data_dir=str(tmp_path / "aud"), port=18993)
    mock = AudioMock(cfg)
    real_run = subprocess.run
    calls: list[object] = []

    def spy(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(args)
        return real_run(*args, **kwargs)

    monkeypatch.setattr(audio_module.subprocess, "run", spy)
    data1, mime1, _ = mock.generate(voice="alloy")
    check(mime1 == "audio/mpeg", f"mp3 MIME 异常：{mime1}")
    check(len(calls) == 1, "首次 mp3 应启动 ffmpeg")
    data2, _, _ = mock.generate(voice="alloy")
    check(data2 == data1, "音频缓存内容不一致")
    check(len(calls) == 1, "相同参数音频应命中缓存")
    data3, _, _ = AudioMock(cfg).generate(voice="alloy")
    check(data3 == data1 and len(calls) == 1, "磁盘缓存未跨实例复用")
    mock.generate(out=cfg.audio_config.model_copy(update={"format": "aac"}), voice="alloy")
    check(len(calls) == 2, "不同音频格式应重新生成")
    mock.generate(out=cfg.audio_config.model_copy(update={"seconds": 1.5}), voice="alloy")
    check(len(calls) == 3, "不同音频时长应重新生成")
    mock.generate(out=cfg.audio_config.model_copy(update={"format": "wav"}))
    mock.generate(out=cfg.audio_config.model_copy(update={"format": "pcm"}))
    check(len(calls) == 3, "wav/pcm 不应调用 ffmpeg")
    cache_files = [p for p in (cache_dir() / "audio").iterdir() if p.is_file()]
    check(len(cache_files) == 3, "wav/pcm 不应写入缓存")
    check(not (tmp_path / "aud" / "cache").exists(), "自定义 data_dir 不应单独建缓存目录")


def test_random_color() -> None:
    """颜色不设固定调色板，随机 RGB 均在合法范围内。"""
    colors = {random_color() for _ in range(16)}
    check(all(len(c) == 3 and all(0 <= v <= 255 for v in c) for c in colors), "随机颜色非法")
    check(len(colors) > 1, "随机颜色不应固定")


def test_text_first_char(monkeypatch: pytest.MonkeyPatch) -> None:
    """文本首字符应为中文或英文字母，不能是标点或空白。"""
    cfg = Settings()
    mock = TextMock(cfg)

    def assert_first(lang: str, chars: int) -> None:
        out = cfg.text_config.model_copy(update={"lang": lang, "chars": chars})
        text = mock.generate(out=out)
        check(len(text) == chars, f"文本长度异常：{lang}/{chars}/{len(text)}")
        first = text[0]
        if lang == "zh":
            check("\u4e00" <= first <= "\u9fff", f"中文首字符异常：{first!r}")
        else:
            check(first.isascii() and first.isalpha(), f"英文首字符异常：{first!r}")

    for lang in ("zh", "en"):
        for chars in (1, 2, 500):
            for _ in range(200):
                assert_first(lang, chars)
    for lang in ("zh", "en"):
        for forced in (0.90, 0.99):
            monkeypatch.setattr("aimocker.mocks.text.random.random", lambda forced=forced: forced)
            assert_first(lang, 20)


def test_default_output_configs() -> None:
    """默认输出参数应与文档一致，视频默认 5 秒。"""
    text = TextConfig()
    check((text.chars, text.lang, text.sse_chunk_size) == (500, "en", 6), "文本默认参数异常")
    image = ImageConfig()
    check(
        (image.width, image.height, image.format, image.response_format) == (1024, 1024, "png", "b64_json"),
        "图片默认参数异常",
    )
    audio = AudioConfig()
    check(
        (audio.sample_rate, audio.seconds, audio.format, audio.response_format) == (24000, 5.0, "mp3", "bytes"),
        "音频默认参数异常",
    )
    video = VideoConfig()
    check(
        (video.width, video.height, video.fps, video.frames, video.format) == (1280, 720, 24, 120, "mp4"),
        "视频默认参数异常",
    )
    check(video.frames / video.fps == 5.0, "视频默认时长应为 5 秒")


def test_media_limit_trim(tmp_path: Path) -> None:
    """媒体文件达到上限时只统计平铺文件并删除最旧一半。"""
    root = tmp_path / "media"
    legacy = root / "2412"
    legacy.mkdir(parents=True)
    legacy_file = legacy / "legacy.png"
    legacy_file.write_bytes(b"x")
    base = time.time_ns()
    os.utime(legacy_file, ns=(base - 90 * 10**9, base - 90 * 10**9))
    entries = [
        (root / "img_old1.png", base - 60 * 10**9),
        (root / "img_old2.png", base - 50 * 10**9),
        (root / "img_old3.png", base - 40 * 10**9),
        (root / "img_new1.png", base - 30 * 10**9),
    ]
    for path, stamp in entries:
        path.write_bytes(b"x")
        os.utime(path, ns=(stamp, stamp))
    removed = trim_media_files(root, 4)
    check(set(removed) == {"img_old1.png", "img_old2.png"}, f"裁剪返回值异常：{removed}")
    names = {p.name for p in root.iterdir() if p.is_file()}
    check(names == {"img_old3.png", "img_new1.png"}, f"平铺媒体清理异常：{names}")
    check(legacy_file.exists(), "旧子目录文件不应参与统计或清理")
    rel = media_rel_path("img", "png")
    check(rel.startswith("img_") and rel.endswith(".png") and "/" not in rel, f"媒体路径应为平铺：{rel}")


def test_trim_media_prunes_completed_video_jobs(tmp_path: Path) -> None:
    """媒体裁剪删除视频文件后，SQLite 中已完成的关联任务同步清理。"""
    from aimocker.video_store import VideoJobStore

    cfg = Settings(data_dir=str(tmp_path / "prune"), port=18994, media_limit=100)
    root = media_dir(cfg=cfg)
    root.mkdir(parents=True)
    base = time.time_ns()
    for i in range(100):
        path = root / f"f_{i:03d}.bin"
        path.write_bytes(b"x")
        stamp = base - (100 - i) * 10**9
        os.utime(path, ns=(stamp, stamp))
    store = VideoJobStore(app_db(cfg=cfg))
    store.add({"id": "vid_old", "status": "completed", "rel": "f_000.bin", "created_at": 1})
    store.add({"id": "vid_new", "status": "completed", "rel": "f_099.bin", "created_at": 2})
    store.add({"id": "vid_running", "status": "in_progress", "rel": "f_001.bin", "created_at": 3})
    store.close()
    VideoMock(cfg).trim_media()
    check(not (root / "f_000.bin").exists(), "旧媒体文件应被裁剪")
    store = VideoJobStore(app_db(cfg=cfg))
    try:
        check(store.get("vid_old") is None, "媒体已裁剪的已完成任务应从 SQLite 清理")
        check(store.get("vid_new") is not None, "媒体仍存在的已完成任务不应被清理")
        check(store.get("vid_running") is not None, "进行中的任务不应被清理")
    finally:
        store.close()


def test_video_missing_media_row_removed_on_access(tmp_path: Path) -> None:
    """已完成视频的媒体文件缺失时，访问详情或内容会返回 404 并清理任务记录。"""
    from aimocker.video_store import VideoJobStore

    cfg = Settings(data_dir=str(tmp_path / "lazy"), port=18993)
    payload = {"prompt": "cat", "mock_response": {"content": "data:video/mp4;base64,AAAA"}}
    with TestClient(create_app(cfg)) as client:
        created = client.post("/v1/videos", json=payload)
        check(created.status_code == 200, f"创建视频任务异常：{created.status_code} {created.text[:200]}")
        job_id = created.json()["id"]
        files = [p for p in media_dir(cfg=cfg).iterdir() if p.is_file()]
        check(len(files) == 1, f"媒体文件数量异常：{files}")
        files[0].unlink()
        response = client.get(f"/v1/videos/{job_id}")
        check(response.status_code == 404, f"媒体缺失的任务详情应 404，实际 {response.status_code}")
        store = VideoJobStore(app_db(cfg=cfg))
        try:
            check(store.get(job_id) is None, "媒体缺失的已完成任务记录应被删除")
        finally:
            store.close()

        created = client.post("/v1/videos", json=payload)
        check(created.status_code == 200, f"创建视频任务异常：{created.status_code} {created.text[:200]}")
        job_id = created.json()["id"]
        for path in media_dir(cfg=cfg).iterdir():
            if path.is_file():
                path.unlink()
        content = client.get(f"/v1/videos/{job_id}/content")
        check(content.status_code == 404, f"媒体缺失的视频内容应 404，实际 {content.status_code}")
        check(client.get(f"/v1/videos/{job_id}").status_code == 404, "内容缺失后任务记录应同步移除")


def test_video_jobs_persist_across_restart(tmp_path: Path) -> None:
    """视频任务持久化到实例目录，重建应用后仍可查询、下载与删除。"""
    cfg = Settings(
        data_dir=str(tmp_path / "data"),
        port=18988,
        video_config=VideoConfig(width=64, height=64, fps=4, frames=8),
    )
    with TestClient(create_app(cfg)) as client:
        r = client.post("/v1/videos", json={"prompt": "persist"})
        check(r.status_code == 200, f"创建视频任务失败：{r.status_code} {r.text[:200]}")
        vid = r.json()["id"]
        deadline = time.monotonic() + 10
        job = {}
        while time.monotonic() < deadline:
            job = client.get(f"/v1/videos/{vid}").json()
            if job["status"] in ("completed", "failed"):
                break
            time.sleep(0.05)
        check(job.get("status") == "completed", f"视频任务未完成：{job}")
    check(app_db(cfg=cfg).is_file(), "未在实例目录生成 aimocker.db")
    with TestClient(create_app(cfg)) as client:
        g = client.get(f"/v1/videos/{vid}")
        check(
            g.status_code == 200 and g.json()["status"] == "completed",
            f"重启后查询任务失败：{g.status_code} {g.text[:200]}",
        )
        lst = client.get("/v1/videos").json()
        check(any(j["id"] == vid for j in lst["data"]), "重启后任务列表缺少任务")
        m = client.get(f"/v1/videos/{vid}/content")
        check(m.status_code == 200 and b"ftyp" in m.content, f"重启后下载视频失败：{m.status_code}")
        d = client.delete(f"/v1/videos/{vid}")
        check(d.status_code == 200, "重启后删除任务失败")
    with TestClient(create_app(cfg)) as client:
        check(client.get(f"/v1/videos/{vid}").status_code == 404, "删除后重启仍可查询")


def test_video_jobs_recover_on_startup(tmp_path: Path) -> None:
    """启动恢复：中断任务标记失败并清理半成品，媒体缺失的已完成任务被移除。"""
    from aimocker.video_store import VideoJobStore

    cfg = Settings(data_dir=str(tmp_path / "data"), port=18987)
    media = media_dir(cfg=cfg)
    media.mkdir(parents=True, exist_ok=True)
    partial = media / "vid_partial.mp4"
    partial.write_bytes(b"partial")
    valid = media / "vid_valid.mp4"
    valid.write_bytes(b"valid")
    base = {
        "model": "mock-video",
        "progress": 0,
        "created_at": int(time.time()),
        "completed_at": None,
        "expires_at": None,
        "size": "64x64",
        "seconds": "1",
        "prompt": "p",
        "error": None,
        "rel": "",
        "mime": "video/mp4",
        "duration_ms": 1000,
        "headers": {},
        "input_tokens": 1,
        "owner_pid": 0,
    }
    store = VideoJobStore(app_db(cfg=cfg))
    store.add({**base, "id": "video_interrupted", "status": "in_progress", "progress": 10, "rel": "vid_partial.mp4"})
    store.add({**base, "id": "video_missing", "status": "completed", "progress": 100, "rel": "vid_gone.mp4"})
    store.add({**base, "id": "video_valid", "status": "completed", "progress": 100, "rel": "vid_valid.mp4"})
    store.close()
    with TestClient(create_app(cfg)) as client:
        g = client.get("/v1/videos/video_interrupted")
        check(g.status_code == 200, f"中断任务查询失败：{g.status_code}")
        job = g.json()
        check(job["status"] == "failed" and job["progress"] == 100, f"中断任务未标记失败：{job}")
        check(job["error"] and job["error"]["code"] == "server_error", f"中断任务错误信息异常：{job['error']}")
        check(not partial.exists(), "中断任务半成品文件未清理")
        check(client.get("/v1/videos/video_interrupted/content").status_code == 409, "中断任务内容应返回 409")
        check(client.get("/v1/videos/video_missing").status_code == 404, "媒体缺失的已完成任务未清理")
        ok = client.get("/v1/videos/video_valid")
        check(ok.status_code == 200 and ok.json()["status"] == "completed", "正常已完成任务被误清理")
        m = client.get("/v1/videos/video_valid/content")
        check(m.status_code == 200 and m.content == b"valid", "正常任务内容下载失败")


def test_video_jobs_shared_between_instances(tmp_path: Path) -> None:
    """多实例（多 worker）共享任务数据库：可跨实例查询、下载与删除。"""
    cfg = Settings(data_dir=str(tmp_path / "data"), port=18986)
    with TestClient(create_app(cfg)) as a, TestClient(create_app(cfg)) as b:
        payload = {"prompt": "shared", "mock_response": {"content": "data:video/mp4;base64,AAAA"}}
        r = a.post("/v1/videos", json=payload)
        check(r.status_code == 200, f"创建模拟视频任务失败：{r.status_code} {r.text[:200]}")
        vid = r.json()["id"]
        g = b.get(f"/v1/videos/{vid}")
        check(g.status_code == 200 and g.json()["status"] == "completed", f"跨实例查询失败：{g.status_code}")
        lst = b.get("/v1/videos").json()
        check(any(j["id"] == vid for j in lst["data"]), "跨实例列表缺少任务")
        m = b.get(f"/v1/videos/{vid}/content")
        check(
            m.status_code == 200 and m.content == b"\x00\x00\x00",
            f"跨实例下载失败：{m.status_code} {m.content!r}",
        )
        files = [p for p in media_dir(cfg=cfg).iterdir() if p.is_file()]
        check(len(files) == 1, f"媒体文件异常：{files}")
        files[0].unlink()
        missing = b.get(f"/v1/videos/{vid}/content")
        check(missing.status_code == 404, f"媒体缺失时应返回 404：{missing.status_code}")
        check(a.get(f"/v1/videos/{vid}").status_code == 404, "媒体缺失后任务记录应同步清理")
        r2 = a.post("/v1/videos", json=payload)
        check(r2.status_code == 200, f"创建第二个模拟视频任务失败：{r2.status_code}")
        vid2 = r2.json()["id"]
        d = b.delete(f"/v1/videos/{vid2}")
        check(d.status_code == 200, "跨实例删除失败")
        check(a.get(f"/v1/videos/{vid2}").status_code == 404, "跨实例删除后仍可查询")


def test_video_job_cancel_across_instances(tmp_path: Path) -> None:
    """跨实例删除运行中的任务会中止后台生成并清理媒体文件。"""
    cfg = Settings(
        data_dir=str(tmp_path / "data"),
        port=18985,
        video_config=VideoConfig(width=64, height=64, fps=24, frames=24),
    )
    with TestClient(create_app(cfg)) as a, TestClient(create_app(cfg)) as b:
        r = a.post("/v1/videos", json={"prompt": "cancel me"})
        check(r.status_code == 200, f"创建任务失败：{r.status_code}")
        vid = r.json()["id"]
        d = b.delete(f"/v1/videos/{vid}")
        check(d.status_code == 200, f"跨实例删除失败：{d.status_code}")

        def media_files() -> list[Path]:
            path = media_dir(cfg=cfg)
            return [p for p in path.iterdir() if p.is_file()] if path.is_dir() else []

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if a.get(f"/v1/videos/{vid}").status_code == 404 and not media_files():
                break
            time.sleep(0.05)
        check(a.get(f"/v1/videos/{vid}").status_code == 404, "跨实例删除后任务复活")
        check(not media_files(), f"取消后仍残留媒体文件：{media_files()}")


def test_video_jobs_store_falls_back_to_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SQLite 不可用时降级内存存储，接口仍可用。"""
    import aimocker.video_store as video_store

    def fail(*args: Any, **kwargs: Any) -> Any:
        raise OSError("sqlite unavailable")

    monkeypatch.setattr(video_store.sqlite3, "connect", fail)
    cfg = Settings(data_dir=str(tmp_path / "data"), port=18984)
    with TestClient(create_app(cfg)) as client:
        payload = {"prompt": "mem", "mock_response": {"content": "data:video/mp4;base64,AAAA"}}
        r = client.post("/v1/videos", json=payload)
        check(r.status_code == 200, f"降级模式创建失败：{r.status_code} {r.text[:200]}")
        vid = r.json()["id"]
        g = client.get(f"/v1/videos/{vid}")
        check(g.status_code == 200 and g.json()["status"] == "completed", "降级模式查询失败")
        d = client.delete(f"/v1/videos/{vid}")
        check(d.status_code == 200, "降级模式删除失败")
    check(not app_db(cfg=cfg).exists(), "降级模式不应创建数据库文件")


def test_video_job_store_concurrent_access(tmp_path: Path) -> None:
    """多连接并发初始化、写入与删除同一数据库时保持一致。"""
    from aimocker.video_store import VideoJobStore

    db_path = app_db(cfg=Settings(data_dir=str(tmp_path / "data"), port=18980))
    errors: list[BaseException] = []

    def base_job(job_id: str) -> dict[str, Any]:
        return {
            "id": job_id,
            "model": "mock-video",
            "status": "queued",
            "progress": 0,
            "created_at": int(time.time()),
            "completed_at": None,
            "expires_at": None,
            "size": "64x64",
            "seconds": "1",
            "prompt": "p",
            "error": None,
            "rel": "",
            "mime": "video/mp4",
            "duration_ms": 1000,
            "headers": {},
            "input_tokens": 1,
            "owner_pid": 0,
        }

    def seed(index: int) -> None:
        try:
            store = VideoJobStore(db_path)
            job = base_job(f"video_{index}")
            store.add(job)
            store.update({**job, "status": "completed", "progress": 100})
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=seed, args=(i,)) for i in range(12)]
    for pick in threads:
        pick.start()
    for pick in threads:
        pick.join()
    check(not errors, f"并发写入异常：{errors}")
    reader = VideoJobStore(db_path)
    jobs = reader.all()
    check(len(jobs) == 12 and all(j["status"] == "completed" for j in jobs), f"并发写入结果不完整：{len(jobs)}")
    target = jobs[0]["id"]
    deleted: list[dict[str, Any] | None] = []
    lock = threading.Lock()

    def remove() -> None:
        result = VideoJobStore(db_path).delete(target)
        with lock:
            deleted.append(result)

    threads = [threading.Thread(target=remove) for _ in range(8)]
    for pick in threads:
        pick.start()
    for pick in threads:
        pick.join()
    check(sum(item is not None for item in deleted) == 1, f"并发删除应仅一个成功：{deleted}")
    check(len(reader.all()) == 11, "并发删除后记录数异常")


def test_media_limit_via_mock_and_startup(tmp_path: Path) -> None:
    """生成媒体和启动时均按上限清理，媒体目录保持平铺。"""
    cfg = Settings(data_dir=str(tmp_path / "media"), port=18992, media_limit=100)
    mock = ImageMock(cfg)
    out = ImageConfig(width=8, height=8, format="png", response_format="url")
    urls = [mock.generate(out=out)[0]["url"] for _ in range(100)]
    media = media_dir(cfg=cfg)
    files = [p for p in media.iterdir() if p.is_file()]
    check(len(files) == 50, f"media 达到上限后应保留一半：{len(files)}")
    check(not any(p.is_dir() for p in media.iterdir()), "媒体目录不应再创建年月子目录")
    old_name = urls[0].rsplit("/", 1)[-1]
    check(not (media / old_name).exists(), "最旧媒体未被清理")
    cfg2 = Settings(data_dir=str(tmp_path / "startup"), port=18991, media_limit=100)
    startup_media = media_dir(cfg=cfg2)
    startup_media.mkdir(parents=True, exist_ok=True)
    for i in range(100):
        path = startup_media / f"img_startup_{i:03d}.png"
        path.write_bytes(b"x")
        stamp = time.time_ns() - (i + 10) * 10**9
        os.utime(path, ns=(stamp, stamp))
    with TestClient(create_app(cfg2)):
        pass
    remaining = [p for p in startup_media.iterdir() if p.is_file()]
    check(len(remaining) == 50, f"启动清理未保留一半：{len(remaining)}")
    check((startup_media / "img_startup_000.png").exists(), "启动清理误删最新文件")
    check(not (startup_media / "img_startup_050.png").exists(), "启动清理未删除最旧文件")
