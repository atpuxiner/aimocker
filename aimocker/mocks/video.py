"""视频模型服务"""

from __future__ import annotations

import random
import subprocess
import time
from typing import TYPE_CHECKING

import imageio_ffmpeg
import numpy as np
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from PIL import Image, ImageDraw

from aimocker.mocks.base import BaseMock, MOCK_LABEL, label_font
from aimocker.utils import (
    PALETTE,
    Json,
    estimate_tokens,
    media_file_path,
    media_read_bytes,
    media_rel_path,
    mock_text,
    merge_output,
    prompt_from,
    read_body,
    size_from_body,
)

if TYPE_CHECKING:
    from aimocker.config import Settings, VideoConfig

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


class VideoMock(BaseMock[list[Json]]):
    """视频生成器。"""

    def generate(
        self,
        *,
        out: VideoConfig | None = None,
        size: tuple[int, int] | None = None,
        seconds: float | None = None,
        base_url: str = "",
    ) -> list[Json]:
        """同步生成 mp4 / webm / mov，返回含 url 的结果列表。"""
        cfg = out or self.cfg.video_config
        fmt = cfg.format
        w, h = size or (cfg.width, cfg.height)
        fps = cfg.fps
        duration = seconds if seconds is not None else cfg.frames / fps
        frames = max(1, round(duration * fps))
        out_fps = frames / duration
        rel = media_rel_path("vid", fmt)
        path = media_file_path(self.ensure_media_dir(), rel)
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
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if proc.stdin is None:
            raise HTTPException(status_code=500, detail="video writer init failed")
        font = label_font(max(10, min(24, min(w, h) // 12)))
        bbox = font.getbbox(MOCK_LABEL)
        box_w, box_h = bbox[2] - bbox[0] + 16, bbox[3] - bbox[1] + 12
        patch = Image.new("RGB", (box_w, box_h), (255, 255, 255))
        ImageDraw.Draw(patch).text((8 - bbox[0], 6 - bbox[1]), MOCK_LABEL, font=font, fill=(0, 0, 0))
        patch_bgr = np.asarray(patch)[:, :, ::-1].copy()
        base = np.array(random.choice(PALETTE), dtype=np.int16)
        dx = random.randint(-40, 40)
        try:
            for i in range(frames):
                delta = int(i * 160 / frames)
                shade = np.clip(base + delta, 0, 255).astype(np.uint8)
                frame = np.zeros((h, w, 3), dtype=np.uint8)
                frame[:, :] = shade
                bw, bh = min(box_w, w), min(box_h, h)
                x = max(0, min(w - bw, int(i / frames) * (w - bw) + dx))
                y = max(0, h // 2 - bh // 2)
                frame[y : y + bh, x : x + bw] = patch_bgr[:bh, :bw]
                proc.stdin.write(frame.tobytes())
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"video writer failed: {exc}") from exc
        finally:
            proc.stdin.close()
            err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
            if proc.wait(timeout=30) != 0:
                raise HTTPException(status_code=500, detail=f"video encode failed: {err[:300]}")
        return [
            {
                "url": f"{base_url}/media/{rel}",
                "revised_prompt": f"mock render of {w}x{h}/{frames}f video",
                "duration_ms": round(duration * 1000),
            }
        ]


def create_router(cfg: Settings) -> APIRouter:
    """构建视频路由。"""
    router = APIRouter(prefix="/v1", tags=["video"])
    mock = VideoMock(cfg)

    @router.post("/videos/generations")
    async def video_generations(request: Request) -> Response:
        data = await read_body(request)
        mock_resp, error = mock.mock_response(data)
        if error is not None:
            return error
        prompt = prompt_from(data)
        in_tokens = estimate_tokens(prompt)
        out = merge_output(cfg.video_config, data)
        size = size_from_body(data)
        seconds: float | None = None
        if data.get("duration") is not None:
            try:
                seconds = float(data["duration"])
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=f"invalid duration: {data['duration']}") from exc
            if seconds <= 0:
                raise HTTPException(status_code=400, detail=f"invalid duration: {seconds}")
        base_url = str(request.base_url).rstrip("/")
        duration_ms = round((seconds if seconds is not None else out.frames / out.fps) * 1000)
        status = mock.mock_status(mock_resp)
        if mock_resp and mock_resp.has_content:
            saved = mock.mock_media(mock_resp, prefix="vid", default_ext="mp4", base_url=base_url)
            headers = mock.mock_headers(mock_resp, {"X-Video-Duration-Ms": str(duration_ms)})
            url = saved[1] if saved else mock_text(mock_resp)
            if out.response_format == "bytes":
                if saved:
                    raw = media_read_bytes(mock.ensure_media_dir(), saved[0], remove=True)
                    media_type = saved[2]
                else:
                    raw = mock_text(mock_resp).encode("utf-8")
                    media_type = VIDEO_FORMATS[out.format][0]
                return Response(content=raw, media_type=media_type, headers=headers, status_code=status)
            return JSONResponse(
                content={
                    "created": int(time.time()),
                    "data": [{"url": url, "revised_prompt": prompt, "duration_ms": duration_ms}],
                    "usage": {"total_tokens": in_tokens + 1, "input_tokens": in_tokens, "output_tokens": 1},
                },
                headers=headers,
                status_code=status,
            )
        items = mock.generate(out=out, size=size, seconds=seconds, base_url=base_url)
        headers = mock.mock_headers(mock_resp, {"X-Video-Duration-Ms": str(items[0]["duration_ms"])})
        if out.response_format == "bytes":
            rel = items[0]["url"].rsplit("/media/", 1)[-1]
            raw = media_read_bytes(mock.ensure_media_dir(), rel, remove=True)
            return Response(content=raw, media_type=VIDEO_FORMATS[out.format][0], headers=headers, status_code=status)
        return JSONResponse(
            content={
                "created": int(time.time()),
                "data": items,
                "usage": {
                    "total_tokens": in_tokens + len(items),
                    "input_tokens": in_tokens,
                    "output_tokens": len(items),
                },
            },
            headers=headers,
            status_code=status,
        )

    return router
