"""音频模型服务"""

from __future__ import annotations

import asyncio
import io
import subprocess
import wave
from typing import TYPE_CHECKING

import imageio_ffmpeg
import numpy as np
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from aimocker.cache import MediaCache, cache_key
from aimocker.mocks.base import BaseMock
from aimocker.utils import (
    media_file_path,
    media_read_bytes,
    media_rel_path,
    media_url,
    merge_output,
    mock_text,
    no_window_kwargs,
    read_body,
)

if TYPE_CHECKING:
    from aimocker.config import AudioConfig, Settings

# fmt -> (Content-Type, ffmpeg 参数)
AUDIO_FORMATS: dict[str, tuple[str, tuple[str, ...]]] = {
    "mp3": ("audio/mpeg", ("-f", "mp3", "-c:a", "libmp3lame", "-b:a", "64k")),
    "opus": ("audio/ogg", ("-f", "ogg", "-c:a", "libopus", "-b:a", "48k")),
    "wav": ("audio/wav", ()),
    "flac": ("audio/flac", ("-f", "flac", "-c:a", "flac")),
    "aac": ("audio/aac", ("-f", "adts", "-c:a", "aac", "-b:a", "64k")),
    "pcm": ("audio/pcm", ()),
}

_CACHEABLE_FORMATS = frozenset({"mp3", "opus", "aac", "flac"})
_NOTES = (392.0, 440.0, 493.88, 523.25, 587.33, 659.25)


def _tone_index(voice: str) -> int:
    """voice 映射到六声音阶索引，音高相同的 voice 共享缓存。"""
    return sum(voice.encode("utf-8")) % len(_NOTES)


class AudioMock(BaseMock[tuple[bytes, str, int]]):
    """音频生成器。"""

    def __init__(self, cfg: Settings) -> None:
        super().__init__(cfg)
        self.cache = MediaCache(cfg.cache_limit)

    def generate(self, *, out: AudioConfig | None = None, voice: str = "alloy") -> tuple[bytes, str, int]:
        """生成音频，返回 (字节, MIME, 时长ms)。"""
        cfg = out or self.cfg.audio_config
        fmt = cfg.format
        rate = cfg.sample_rate
        seconds = cfg.seconds
        mime = AUDIO_FORMATS[fmt][0]
        duration_ms = round(seconds * 1000)
        cacheable = fmt in _CACHEABLE_FORMATS
        key = cache_key(fmt, rate, f"{seconds:.6f}", _tone_index(voice)) if cacheable else ""
        if cacheable:
            cached = self.cache.get_bytes("audio", key, fmt)
            if cached is not None:
                return cached, mime, duration_ms
        pcm = self._pcm(rate, seconds, voice)
        if fmt == "pcm":
            data = pcm
        else:
            wav = self._wav(pcm, rate)
            data = wav if fmt == "wav" else self._transcode(wav, AUDIO_FORMATS[fmt][1])
        if cacheable:
            self.cache.put_bytes("audio", key, fmt, data)
        return data, mime, duration_ms

    @staticmethod
    def _pcm(rate: int, seconds: float, voice: str) -> bytes:
        """合成双音提示音（五声音阶基频 + 泛音 + 柔和衰减包络），voice 决定音高。"""
        frames = int(rate * seconds)
        root = _NOTES[_tone_index(voice)]
        offsets = ((0.0, root), (0.16, root * 1.25))
        fade = min(0.05, seconds / 2)
        t = np.arange(frames, dtype=np.float64) / rate
        val = np.zeros(frames, dtype=np.float64)
        for start, freq in offsets:
            dt = t - start
            active = dt >= 0
            if not active.any():
                continue
            dt = dt[active]
            env = (1 - np.exp(-dt / 0.008)) * np.exp(-dt / 0.42)
            val[active] += env * (
                np.sin(2 * np.pi * freq * dt)
                + 0.3 * np.sin(4 * np.pi * freq * dt)
                + 0.1 * np.sin(6 * np.pi * freq * dt)
            )
        tail = np.minimum(1.0, (seconds - t) / fade) if fade > 0 else np.ones(frames)
        samples = np.trunc(6500 * val * tail).astype("<i2")
        return samples.tobytes()

    @staticmethod
    def _wav(pcm: bytes, rate: int) -> bytes:
        """为单声道 s16 PCM 加上 WAV 头。"""
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm)
        return buf.getvalue()

    @staticmethod
    def _transcode(wav: bytes, args: tuple[str, ...]) -> bytes:
        """调用 ffmpeg 将 WAV 转码为目标格式。"""
        try:
            cmd = [
                imageio_ffmpeg.get_ffmpeg_exe(),
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                "pipe:0",
                *args,
                "pipe:1",
            ]
            proc = subprocess.run(cmd, input=wav, capture_output=True, **no_window_kwargs())
        except (OSError, RuntimeError) as exc:
            raise HTTPException(status_code=500, detail=f"audio transcode failed: {exc}") from exc
        if proc.returncode != 0:
            detail = proc.stderr.decode("utf-8", "replace")[:300]
            raise HTTPException(status_code=500, detail=f"audio transcode failed: {detail}")
        return proc.stdout


def create_router(cfg: Settings) -> APIRouter:
    """构建音频路由。"""
    router = APIRouter(prefix="/v1", tags=["audio"])
    mock = AudioMock(cfg)

    @router.post("/audio/speech", response_model=None)
    async def audio_speech(request: Request) -> Response:
        data = await read_body(request)
        mock_resp, error = mock.mock_response(data)
        if error is not None:
            return error
        out = merge_output(cfg.audio_config, data)
        top_fmt = data.get("response_format")
        if top_fmt is not None:
            fmt = str(top_fmt).lower()
            if fmt in AUDIO_FORMATS:
                out = out.model_copy(update={"format": fmt})
            elif fmt in ("url", "bytes"):
                out = out.model_copy(update={"response_format": fmt})
            else:
                supported = ", ".join((*AUDIO_FORMATS, "url", "bytes"))
                raise HTTPException(status_code=400, detail=f"unsupported format: {fmt}, supported: {supported}")
        duration_ms = round(out.seconds * 1000)
        headers = mock.mock_headers(mock_resp, {"X-Audio-Duration-Ms": str(duration_ms)})
        status = mock.mock_status(mock_resp)
        base_url = str(request.base_url).rstrip("/")
        if mock_resp and mock_resp.has_content:
            saved = mock.mock_media(mock_resp, prefix="aud", default_ext="mp3", base_url=base_url)
            if out.response_format == "url":
                if saved:
                    mock.trim_media()
                return JSONResponse(
                    content={"url": saved[1] if saved else mock_text(mock_resp), "duration_ms": duration_ms},
                    headers=headers,
                    status_code=status,
                )
            if saved:
                raw = media_read_bytes(mock.ensure_media_dir(), saved[0], remove=True)
                media_type = saved[2]
            else:
                raw = mock_text(mock_resp).encode("utf-8")
                media_type = AUDIO_FORMATS[out.format][0]
            return Response(content=raw, media_type=media_type, headers=headers, status_code=status)
        voice = str(data["voice"]) if data.get("voice") is not None else "alloy"
        audio, media_type, duration_ms = await asyncio.to_thread(mock.generate, out=out, voice=voice)
        if out.response_format == "url":
            rel = media_rel_path("aud", out.format)
            with open(media_file_path(mock.ensure_media_dir(), rel), "wb") as f:
                f.write(audio)
            mock.trim_media()
            return JSONResponse(
                content={"url": media_url(base_url, rel), "duration_ms": duration_ms},
                headers=headers,
                status_code=status,
            )
        return Response(content=audio, media_type=media_type, headers=headers, status_code=status)

    return router
