"""视频模型服务"""

from __future__ import annotations

import os
import random
import subprocess
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from typing import Annotated, TYPE_CHECKING, Any

import imageio_ffmpeg
import numpy as np
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from PIL import Image, ImageDraw
from uuid_utils import uuid7

from aimocker.cache import MediaCache, cache_key
from aimocker.config import app_db
from aimocker.mocks.base import BaseMock, MOCK_LABEL, label_font
from aimocker.utils import (
    Json,
    MockResponse,
    estimate_tokens,
    media_file_path,
    media_read_bytes,
    media_rel_path,
    merge_output,
    mock_error,
    mock_text,
    no_window_kwargs,
    prompt_from,
    random_color,
    read_body,
    size_from_body,
)
from aimocker.video_store import VideoJobStore, job_media_missing, mark_job_active, unmark_job_active

if TYPE_CHECKING:
    from aimocker.config import Settings, VideoConfig


class _GenerationCancelled(Exception):
    """任务被删除时中止后台生成。"""


# fmt -> (MIME, ffmpeg 输出参数)
VIDEO_FORMATS: dict[str, tuple[str, tuple[str, ...]]] = {
    "mp4": (
        "video/mp4",
        ("-f", "mp4", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-crf", "28"),
    ),
    "webm": (
        "video/webm",
        (
            "-f",
            "webm",
            "-c:v",
            "libvpx-vp9",
            "-pix_fmt",
            "yuv420p",
            "-b:v",
            "0",
            "-crf",
            "36",
            "-deadline",
            "realtime",
            "-cpu-used",
            "8",
        ),
    ),
    "mov": (
        "video/quicktime",
        ("-f", "mov", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-crf", "28"),
    ),
}


class VideoMock(BaseMock[tuple[str, int]]):
    """视频生成器。"""

    def __init__(self, cfg: Settings) -> None:
        super().__init__(cfg)
        self.cache = MediaCache(cfg.cache_limit)

    def generate(
        self,
        *,
        out: VideoConfig | None = None,
        size: tuple[int, int] | None = None,
        seconds: float | None = None,
        on_path: Callable[[str], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> tuple[str, int]:
        """同步生成 mp4 / webm / mov，返回 (媒体相对路径, 时长ms)。"""
        cfg = out or self.cfg.video_config
        fmt = cfg.format
        w, h = size or (cfg.width, cfg.height)
        fps = cfg.fps
        duration = seconds if seconds is not None else cfg.frames / fps
        frames = max(1, round(duration * fps))
        out_fps = frames / duration
        rel = media_rel_path("vid", fmt)
        path = media_file_path(self.ensure_media_dir(), rel)
        if on_path is not None:
            on_path(rel)
        if cancelled is not None and cancelled():
            raise _GenerationCancelled
        key = cache_key(fmt, w, h, frames, f"{out_fps:.6f}")
        if self.cache.get_file("video", key, fmt, path):
            self.trim_media()
            return rel, round(duration * 1000)
        cmd = [
            imageio_ffmpeg.get_ffmpeg_exe(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{w}x{h}",
            "-r",
            str(out_fps),
            "-i",
            "pipe:0",
            *VIDEO_FORMATS[fmt][1],
            path,
        ]
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            **no_window_kwargs(),
        )
        if proc.stdin is None:
            raise HTTPException(status_code=500, detail="video writer init failed")
        font = label_font(max(10, min(24, min(w, h) // 12)))
        bbox = font.getbbox(MOCK_LABEL)
        box_w, box_h = bbox[2] - bbox[0] + 16, bbox[3] - bbox[1] + 12
        patch = Image.new("RGB", (box_w, box_h), (255, 255, 255))
        ImageDraw.Draw(patch).text((8 - bbox[0], 6 - bbox[1]), MOCK_LABEL, font=font, fill=(0, 0, 0))
        patch_bgr = np.asarray(patch)[:, :, ::-1].copy()
        base = np.array(random_color(), dtype=np.int16)
        dx = random.randint(-40, 40)
        aborted = False
        failed = False
        try:
            for i in range(frames):
                if cancelled is not None and cancelled():
                    aborted = True
                    raise _GenerationCancelled
                delta = int(i * 160 / frames)
                shade = np.clip(base + delta, 0, 255).astype(np.uint8)
                frame = np.zeros((h, w, 3), dtype=np.uint8)
                frame[:, :] = shade
                bw, bh = min(box_w, w), min(box_h, h)
                x = max(0, min(w - bw, int(i / frames) * (w - bw) + dx))
                y = max(0, h // 2 - bh // 2)
                frame[y : y + bh, x : x + bw] = patch_bgr[:bh, :bw]
                proc.stdin.write(frame.tobytes())
        except _GenerationCancelled:
            raise
        except OSError as exc:
            failed = True
            raise HTTPException(status_code=500, detail=f"video writer failed: {exc}") from exc
        finally:
            with suppress(OSError):
                proc.stdin.close()
            err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
            try:
                rc = proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = proc.wait()
            if aborted or failed or rc != 0:
                with suppress(OSError):
                    os.unlink(path)
            if rc != 0 and not aborted and not failed:
                raise HTTPException(status_code=500, detail=f"video encode failed: {err[:300]}")
        self.cache.put_file("video", key, fmt, path)
        self.trim_media()
        return rel, round(duration * 1000)


def _public_job(job: dict[str, Any]) -> Json:
    """输出 OpenAI Video 对象字段。"""
    return {
        "id": job["id"],
        "object": "video",
        "model": job["model"],
        "status": job["status"],
        "progress": job["progress"],
        "created_at": job["created_at"],
        "completed_at": job["completed_at"],
        "expires_at": job["expires_at"],
        "size": job["size"],
        "seconds": job["seconds"],
        "prompt": job["prompt"],
        "error": job["error"],
        "remixed_from_video_id": None,
    }


def create_router(cfg: Settings) -> APIRouter:
    """构建视频路由（OpenAI Videos API 形态）。"""
    router = APIRouter(prefix="/v1", tags=["video"])
    mock = VideoMock(cfg)
    store = VideoJobStore(app_db(cfg=cfg))

    def _run_job(job: dict[str, Any], out: VideoConfig, size: tuple[int, int] | None, seconds: float | None):
        """后台生成视频并更新任务状态。"""
        job_id = str(job["id"])
        mark_job_active(job_id)
        try:
            job["status"] = "in_progress"
            job["progress"] = 10
            store.update(job)

            def on_path(rel: str) -> None:
                job["rel"] = rel
                store.update(job)

            def cancelled() -> bool:
                return not store.exists(job_id)

            try:
                rel, duration_ms = mock.generate(
                    out=out,
                    size=size,
                    seconds=seconds,
                    on_path=on_path,
                    cancelled=cancelled,
                )
                job.update(
                    rel=rel,
                    mime=VIDEO_FORMATS[out.format][0],
                    duration_ms=duration_ms,
                    status="completed",
                    progress=100,
                    completed_at=int(time.time()),
                )
                if not store.update(job):
                    with suppress(OSError):
                        os.unlink(media_file_path(mock.ensure_media_dir(), rel))
            except _GenerationCancelled:
                return
            except Exception as exc:
                rel = str(job.get("rel") or "")
                if rel:
                    with suppress(OSError):
                        os.unlink(media_file_path(mock.ensure_media_dir(), rel))
                job.update(
                    rel="",
                    status="failed",
                    progress=100,
                    completed_at=int(time.time()),
                    error={"code": "server_error", "message": str(exc)},
                )
                store.update(job)
        finally:
            unmark_job_active(job_id)

    @router.post("/videos")
    async def videos_create(request: Request) -> Response:
        data = await read_body(request)
        mock_resp, error = mock.mock_response(data)
        if error is not None:
            return error
        prompt = prompt_from(data)
        in_tokens = estimate_tokens(prompt)
        out = merge_output(cfg.video_config, data)
        size = size_from_body(data)
        w, h = size or (out.width, out.height)
        raw_seconds = data.get("seconds") if data.get("seconds") is not None else data.get("duration")
        seconds: float | None = None
        if raw_seconds is not None:
            try:
                seconds = float(raw_seconds)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=f"invalid seconds: {raw_seconds}") from exc
            if seconds <= 0:
                raise HTTPException(status_code=400, detail=f"invalid seconds: {seconds}")
        duration_ms = round((seconds if seconds is not None else out.frames / out.fps) * 1000)
        seconds_str = f"{seconds if seconds is not None else duration_ms / 1000:g}"
        base_url = str(request.base_url).rstrip("/")
        status = mock.mock_status(mock_resp)
        headers = mock.mock_headers(mock_resp, {"X-Video-Duration-Ms": str(duration_ms)})
        job: dict[str, Any] = {
            "id": f"video_{uuid7().hex}",
            "model": str(data.get("model") or "mock-video"),
            "status": "queued",
            "progress": 0,
            "created_at": int(time.time()),
            "completed_at": None,
            "expires_at": None,
            "size": f"{w}x{h}",
            "seconds": seconds_str or "0",
            "prompt": prompt,
            "error": None,
            "rel": "",
            "mime": VIDEO_FORMATS[out.format][0],
            "duration_ms": duration_ms,
            "headers": headers,
            "input_tokens": in_tokens,
            "owner_pid": os.getpid(),
        }
        if mock_resp and mock_resp.has_content:
            saved = mock.mock_media(mock_resp, prefix="vid", default_ext=out.format, base_url=base_url)
            if saved:
                job.update(rel=saved[0], mime=saved[2])
            else:
                rel = media_rel_path("vid", out.format)
                with open(media_file_path(mock.ensure_media_dir(), rel), "wb") as f:
                    f.write(mock_text(mock_resp).encode("utf-8"))
                job["rel"] = rel
            job.update(status="completed", progress=100, completed_at=int(time.time()))
            mock.trim_media()
            store.add(job)
            created = _public_job(job)
        else:
            store.add(job)
            created = _public_job(job)
            threading.Thread(target=_run_job, args=(job, out, size, seconds), daemon=True).start()
        return JSONResponse(status_code=status, content=created, headers=headers)

    @router.get("/videos")
    async def videos_list(limit: Annotated[int, Query(ge=1, le=100)] = 20) -> Json:
        return {"object": "list", "data": [_public_job(j) for j in store.list(limit)], "has_more": False}

    def _drop_if_missing(job: dict[str, Any] | None, video_id: str) -> dict[str, Any] | None:
        """已完成任务的媒体文件缺失时顺手删除记录，避免返回不可下载的任务。"""
        if job is not None and job.get("status") == "completed" and job_media_missing(job, mock.ensure_media_dir()):
            store.delete(video_id)
            return None
        return job

    @router.get("/videos/{video_id}")
    async def videos_get(video_id: str) -> Response:
        job = _drop_if_missing(store.get(video_id), video_id)
        if job is None:
            return mock_error(MockResponse(status_code=404), style="openai")
        return JSONResponse(content=_public_job(job), headers=job.get("headers") or {})

    @router.get("/videos/{video_id}/content")
    async def videos_content(video_id: str) -> Response:
        job = _drop_if_missing(store.get(video_id), video_id)
        if job is None:
            return mock_error(MockResponse(status_code=404), style="openai")
        if job["status"] != "completed" or not job["rel"]:
            return mock_error(MockResponse(status_code=409, error={"message": "video is not ready"}), style="openai")
        try:
            raw = media_read_bytes(mock.ensure_media_dir(), job["rel"])
        except OSError as exc:
            if isinstance(exc, FileNotFoundError):
                store.delete(video_id)
            return mock_error(
                MockResponse(status_code=404, error={"message": "video content not found"}), style="openai"
            )
        return Response(
            content=raw,
            media_type=job["mime"],
            headers={"X-Video-Duration-Ms": str(job["duration_ms"]), **(job.get("headers") or {})},
        )

    @router.delete("/videos/{video_id}")
    async def videos_delete(video_id: str) -> Response:
        job = store.delete(video_id)
        if job is None:
            return mock_error(MockResponse(status_code=404), style="openai")
        rel = str(job.get("rel") or "")
        if rel:
            with suppress(OSError):
                os.unlink(media_file_path(mock.ensure_media_dir(), rel))
        return JSONResponse(content={"id": video_id, "object": "video.deleted", "deleted": True})

    return router
