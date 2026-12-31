"""图片模型服务"""

from __future__ import annotations

import base64
import io
import random
import time
from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from PIL import Image, ImageDraw

from aimocker.mocks.base import BaseMock, MOCK_LABEL, label_font
from aimocker.utils import (
    MockResponse,
    Json,
    estimate_tokens,
    media_file_path,
    media_rel_path,
    media_url,
    mock_data_uri,
    mock_text,
    merge_output,
    pick_format,
    prompt_from,
    random_color,
    read_body,
    size_from_body,
)

if TYPE_CHECKING:
    from aimocker.config import ImageConfig, Settings

# fmt -> (Pillow 格式, 文件扩展名)
IMAGE_FORMATS: dict[str, tuple[str, str]] = {
    "jpg": ("JPEG", "jpg"),
    "jpeg": ("JPEG", "jpg"),
    "png": ("PNG", "png"),
    "bmp": ("BMP", "bmp"),
    "tiff": ("TIFF", "tiff"),
    "tif": ("TIFF", "tif"),
    "webp": ("WEBP", "webp"),
    "gif": ("GIF", "gif"),
}


class ImageMock(BaseMock[list[Json]]):
    """图片生成器。"""

    def generate(
        self,
        *,
        out: ImageConfig | None = None,
        n: int = 1,
        size: tuple[int, int] | None = None,
        base_url: str = "",
    ) -> list[Json]:
        """生成指定格式图片，返回 b64_json 或 url 列表。"""
        cfg = out or self.cfg.image_config
        fmt = pick_format(cfg.format, IMAGE_FORMATS)
        pil_fmt, ext = IMAGE_FORMATS[fmt]
        resp_fmt = cfg.response_format
        w, h = size or (cfg.width, cfg.height)
        items: list[Json] = []
        for _ in range(n):
            base = random_color()
            luma = 0.299 * base[0] + 0.587 * base[1] + 0.114 * base[2]
            label_fill = (0, 0, 0) if luma > 150 else (255, 255, 255)
            img = Image.new("RGB", (w, h), base)
            draw = ImageDraw.Draw(img)
            for _ in range(random.randint(4, 12)):
                x1, y1 = random.randint(0, w), random.randint(0, h)
                x2, y2 = random.randint(0, w), random.randint(0, h)
                shade = tuple(max(0, min(255, c + random.randint(-70, 70))) for c in base)
                draw.rectangle([min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)], fill=shade)
            font = label_font(max(10, min(24, min(w, h) // 12)))
            draw.text((12, 12), MOCK_LABEL, font=font, fill=label_fill)
            buf = io.BytesIO()
            img.save(buf, format=pil_fmt)
            raw = buf.getvalue()
            item: Json = {"revised_prompt": f"mock render of {w}x{h} image"}
            if resp_fmt == "b64_json":
                item["b64_json"] = base64.b64encode(raw).decode("ascii")
            else:
                rel = media_rel_path("img", ext)
                with open(media_file_path(self.ensure_media_dir(), rel), "wb") as f:
                    f.write(raw)
                item["url"] = media_url(base_url, rel)
            items.append(item)
        if resp_fmt == "url":
            self.trim_media()
        return items

    def mock_items(self, mock_resp: MockResponse, prompt: str, out: ImageConfig, n: int, base_url: str) -> list[Json]:
        """按协议结构返回模拟图片内容。"""
        text = mock_text(mock_resp)
        item: Json = {"revised_prompt": prompt}
        if out.response_format == "b64_json":
            parsed = mock_data_uri(mock_resp.content)
            item["b64_json"] = base64.b64encode(parsed[0]).decode("ascii") if parsed else text
        else:
            saved = self.mock_media(mock_resp, prefix="img", default_ext="png", base_url=base_url)
            item["url"] = saved[1] if saved else text
            if saved:
                self.trim_media()
        return [dict(item) for _ in range(n)]


def create_router(cfg: Settings) -> APIRouter:
    """构建图片路由。"""
    router = APIRouter(prefix="/v1", tags=["image"])
    mock = ImageMock(cfg)

    @router.post("/images/generations")
    async def images_generations(request: Request) -> JSONResponse:
        data = await read_body(request)
        mock_resp, error = mock.mock_response(data)
        if error is not None:
            return error
        prompt = prompt_from(data)
        in_tokens = estimate_tokens(prompt)
        out = merge_output(cfg.image_config, data)
        top_fmt = data.get("response_format")
        if top_fmt is not None:
            fmt = pick_format(top_fmt, {"b64_json": None, "url": None})
            out = out.model_copy(update={"response_format": fmt})
        size = size_from_body(data)
        raw_n = data.get("n")
        try:
            n = 1 if raw_n is None else int(raw_n)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"invalid n: {raw_n}") from exc
        if not 1 <= n <= 10:
            raise HTTPException(status_code=400, detail=f"invalid n: {n} (expected 1..10)")
        base_url = str(request.base_url).rstrip("/")
        items = (
            mock.mock_items(mock_resp, prompt, out, n, base_url)
            if mock_resp and mock_resp.has_content
            else mock.generate(out=out, n=n, size=size, base_url=base_url)
        )
        return JSONResponse(
            content={
                "created": int(time.time()),
                "data": items,
                "usage": {"total_tokens": in_tokens + n, "input_tokens": in_tokens, "output_tokens": n},
            },
            headers=mock.mock_headers(mock_resp),
            status_code=mock.mock_status(mock_resp),
        )

    return router
