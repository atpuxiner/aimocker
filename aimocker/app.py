"""
@author axiner
@version v0.1.0
@created 2026/12/26 12:26
@abstract app
@description
@history
"""

import asyncio
import hmac
import json
import math
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from uuid_utils import uuid7

from aimocker import __version__
from aimocker.cache import MediaCache
from aimocker.config import Settings, app_db, media_dir, settings
from aimocker.logging import client_ip_var, logger, request_id_var
from aimocker.mocks import audio, image, text, video
from aimocker.utils import MEDIA_TYPES, MEDIA_URL_PREFIX, Json, MockResponse, mock_error, trim_media_files
from aimocker.video_store import recover_jobs


# 新增模型：在 mocks/ 下添加 <name>.py 并在此注册
MODEL_BUILDERS = {
    "text": text.create_router,
    "image": image.create_router,
    "audio": audio.create_router,
    "video": video.create_router,
}


def _unauthorized(path: str) -> JSONResponse:
    """按 OpenAI / Anthropic 协议返回 401。"""
    return mock_error(
        MockResponse(status_code=401, has_error=True),
        style="anthropic" if path == "/v1/messages" else "openai",
    )


def _token_bytes(value: str) -> bytes:
    """还原请求头原始字节，非 Latin-1 时按 UTF-8 处理，保证 compare_digest 可用。"""
    try:
        return value.encode("latin-1")
    except UnicodeEncodeError:
        return value.encode("utf-8")


def create_app(cfg: Settings | None = None) -> FastAPI:
    """创建应用实例。"""
    cfg = cfg or settings

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        """服务启动时清理超出上限的媒体文件与缓存条目，并恢复视频任务状态。"""
        trim_media_files(media_dir(cfg=cfg), cfg.media_limit)
        MediaCache(cfg.cache_limit).trim_all()
        recover_jobs(app_db(cfg=cfg), media_dir(cfg=cfg))
        yield

    app = FastAPI(
        title="aimocker",
        version=__version__,
        description="Mock OpenAI / Anthropic text, image, audio and video APIs",
        docs_url=None if cfg.disable_docs else "/docs",
        redoc_url=None,
        openapi_url=None if cfg.disable_docs else "/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = cfg

    @app.middleware("http")
    async def api_key_auth(request: Request, call_next):
        if cfg.api_key and request.url.path.startswith("/v1/"):
            authorization = request.headers.get("authorization", "")
            bearer = authorization[7:] if authorization[:7].lower() == "bearer " else ""
            x_api_key = request.headers.get("x-api-key", "")
            expected = _token_bytes(cfg.api_key)
            if not any(hmac.compare_digest(_token_bytes(token), expected) for token in (bearer, x_api_key)):
                logger.warning("unauthorized request %s", request.url.path)
                return _unauthorized(request.url.path)
        return await call_next(request)

    @app.middleware("http")
    async def request_logging(request: Request, call_next):
        rid = request.headers.get("x-request-id") or uuid7().hex
        ip = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (
            request.client.host if request.client else "-"
        )
        rt = request_id_var.set(rid)
        ct = client_ip_var.set(ip)
        start = time.perf_counter()
        try:
            response = await call_next(request)
            response.headers.setdefault("X-Request-Id", rid)
            logger.info(
                "%s %s -> %s %sms",
                request.method,
                request.url.path,
                response.status_code,
                round((time.perf_counter() - start) * 1000),
            )
            return response
        except Exception:
            logger.exception("request failed %s %s", request.method, request.url.path)
            raise
        finally:
            request_id_var.reset(rt)
            client_ip_var.reset(ct)

    @app.middleware("http")
    async def mock_delay(request: Request, call_next):
        """mock_delay 扩展字段：模拟延迟（秒），对携带该字段的写请求生效。"""
        raw = None
        if request.method in ("POST", "PUT", "PATCH"):
            body = await request.body()
            if body:
                try:
                    data = json.loads(body)
                except ValueError:
                    data = None
                if isinstance(data, dict):
                    raw = data.get("mock_delay")
        if raw is None:
            return await call_next(request)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw) or not 0 <= raw <= 300:
            return JSONResponse({"detail": f"invalid mock_delay: {raw}"}, status_code=400)
        await asyncio.sleep(raw)
        response = await call_next(request)
        response.headers.setdefault("X-Mock-Delay-Ms", str(round(raw * 1000)))
        return response

    for builder in MODEL_BUILDERS.values():
        app.include_router(builder(cfg))

    @app.get(f"{MEDIA_URL_PREFIX}/{{name:path}}")
    async def media(name: str) -> Response:
        root = media_dir(cfg=cfg).resolve()
        fp = (root / name).resolve()
        if not fp.is_relative_to(root) or not fp.is_file():
            return JSONResponse({"error": "not found"}, status_code=404)
        suffix = fp.suffix.lstrip(".").lower()
        return FileResponse(fp, media_type=MEDIA_TYPES.get(suffix, "application/octet-stream"))

    @app.get("/health")
    async def health() -> Json:
        return {"status": "ok", "service": "aimocker", "models": list(MODEL_BUILDERS)}

    return app


app = create_app()
