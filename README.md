# aimocker

AI Mock Server — 模拟 OpenAI / Anthropic 文本、图片、音频、视频接口的 Mock 服务（AI mock server for OpenAI / Anthropic-style text, image, audio and video APIs, no real models required.）

## 启动

```bash
aimocker                                   # 帮助与命令列表
aimocker start                             # 前台启动，默认 0.0.0.0:8900（Ctrl+C 停止）
aimocker start -d                          # 后台运行（写 PID 与日志）
aimocker start -d --port 8901              # 后台运行，可同时启动多个端口
aimocker start --api-key sk-test           # 开启认证
aimocker status / stop / restart           # 管理后台服务（--port 指定实例）
```

- 认证：默认不校验 API Key；指定 `--api-key` / `AIMOCKER_API_KEY` 后，`/v1/*` 需携带 `Authorization: Bearer <key>`（`/v1/messages` 也支持 `x-api-key`），否则 401。
- `start` / `restart` 透传全部 aimocker 与 uvicorn 参数（`--host`、`--port`、`--log-level` 等）；也支持 `python -m aimocker start`、`uvicorn aimocker.app:app`。
- 源码开发：修改代码后直接使用 `python -m aimocker ...`，或执行 `pip install --no-deps --force-reinstall .` 更新 `aimocker` 命令。
- 数据目录：默认平台用户数据目录（Windows `%LOCALAPPDATA%\aimocker`、Linux `~/.local/share/aimocker`、macOS `~/Library/Application Support/aimocker`），`start` / `restart` 可用 `--data-dir` 或 `AIMOCKER_DATA_DIR` 指定。
  - 默认数据目录根目录下只有各端口子目录 `<port>/`，内含 `aimocker.pid`（PID + 端口文件锁）、`logs/`（`access.log`、`error.log`、`aimocker.log`）、`media/<YYMM>/`；指定 `--data-dir` 后，该目录下只生成 `logs/` 与 `media/`，PID 仍固定在默认数据目录的 `<port>/aimocker.pid`，保证 `status` / `stop` 总能找到实例。
  - 媒体文件按写盘时的年月落到 `<port>/media/<YYMM>/`（两位年 + 两位月，如 `8900/media/2612/`），下载路径仍为 `/media/<YYMM>/...`。
  - `status` / `stop` / `restart` 不指定端口时按默认端口 `8900`（或 `AIMOCKER_PORT`）处理，`--port` 可指定实例；存活状态由 `<port>/aimocker.pid` 决定。

### 配置

`start` / `restart` 均支持：

- 启动参数（主要）：`--host`、`--port`、`--api-key`、`--disable-docs`、`--log-level`、`--data-dir`、`--text-config`、`--image-config`、`--audio-config`、`--video-config`；更多见 `aimocker start --help`
- 环境变量（也可写入执行命令时的工作目录 `.env.aimocker`）：`AIMOCKER_HOST`、`AIMOCKER_PORT`、`AIMOCKER_API_KEY`、`AIMOCKER_DISABLE_DOCS`、`AIMOCKER_LOG_LEVEL`、`AIMOCKER_DATA_DIR`、`AIMOCKER_TEXT_CONFIG`、`AIMOCKER_IMAGE_CONFIG`、`AIMOCKER_AUDIO_CONFIG`、`AIMOCKER_VIDEO_CONFIG`
- 优先级：命令行 > 环境变量 > `.env.aimocker` > 默认值

`start` 另有 `-d` / `--force` / `--wait`，`restart` 另有 `--wait` / `--timeout`。

## 接口

| 类型 | 路由                          | 说明                                                             |
| ---- | ----------------------------- | ---------------------------------------------------------------- |
| 文本 | `POST /v1/chat/completions`   | OpenAI 风格，支持 `stream`                                       |
| 文本 | `POST /v1/messages`           | Anthropic 风格，支持 `stream`                                    |
| 图片 | `POST /v1/images/generations` | 生成 png/jpg/jpeg/bmp/tiff/tif/webp/gif，返回 `url` / `b64_json` |
| 音频 | `POST /v1/audio/speech`       | 生成 mp3 / opus / aac / flac / wav / pcm，返回 `url` / `bytes`   |
| 视频 | `POST /v1/videos/generations` | 同步生成 mp4 / webm / mov，返回 `url` / `bytes`                  |

- 辅助路由：`GET /media/{name}`（媒体下载）、`GET /health`、`GET /docs`、`/openapi.json`；`--disable-docs` 或 `AIMOCKER_DISABLE_DOCS=1` 关闭文档。

## 输出配置

请求体 `output_config` 平铺传参，按当前接口解释：

| 接口 | 可用字段（默认值）                                                                                                  |
| ---- | ------------------------------------------------------------------------------------------------------------------- |
| 文本 | `chars`(300)、`lang`(`zh`/`en`，默认 `zh`)、`sse_chunk_size`(6)                                                     |
| 图片 | `width`(512)、`height`(512)、`format`(`png`)、`response_format`(`url`/`b64_json`，默认 `url`)                       |
| 音频 | `sample_rate`(24000)、`seconds`(3.0)、`format`(`mp3`)、`response_format`(`url`/`bytes`，默认 `url`)                 |
| 视频 | `width`(320)、`height`(240)、`fps`(12)、`frames`(36)、`format`(`mp4`)、`response_format`(`url`/`bytes`，默认 `url`) |

- 优先级：请求体 `output_config` > 启动默认配置 > 内置默认值；标准字段 `n`（图片张数 1-10）、`size`（图片/视频 `WxH`）、`duration`（视频秒数）、`voice`（音频）可覆盖对应默认值。
- 启动默认配置：`start` / `restart` 传 `--text-config` / `--image-config` / `--audio-config` / `--video-config`（JSON 字符串），或设 `AIMOCKER_TEXT_CONFIG` / `AIMOCKER_IMAGE_CONFIG` / `AIMOCKER_AUDIO_CONFIG` / `AIMOCKER_VIDEO_CONFIG`。例：`aimocker start --image-config '{"format": "webp", "width": 256}'`。
- 图片、音频、视频默认写入 `<port>/media/<YYMM>/` 并返回 `url`（`b64_json` / `bytes` 模式直接返回内容，不落盘）；音频响应含 `X-Audio-Duration-Ms`，视频响应含 `X-Video-Duration-Ms` 与 `duration_ms`。
- 请求示例：`{"prompt": "一只猫", "output_config": {"format": "webp"}}`。

## 模拟返回（mock_response）

请求体可传 `mock_response` 模拟返回内容，仍套用真实 API 的响应结构与错误体：

```json
{
  "messages": [{ "role": "user", "content": "hello" }],
  "mock_response": {
    "content": "{\"ok\": true, \"items\": [1, 2]}",
    "status_code": 200,
    "error": null,
    "headers": { "X-Request-Id": "demo" }
  }
}
```

- `content`：模拟内容。文本接口原样填入 `choices[0].message.content` / `content[0].text`，对象/数组自动转 JSON 字符串；媒体接口支持 `data:<mime>;base64,<b64>` 写入 `<port>/media/<YYMM>/` 并返回可下载 url；`""` 表示空内容。
- `status_code`：默认 `200`；非 2xx 按 OpenAI / Anthropic 协议包装错误体，并自动匹配官方默认 `error.type` / `error.code`（如 OpenAI 401→`invalid_api_key`、429→`rate_limit_error`；Anthropic 401→`authentication_error`、529→`overloaded_error`）。
- `error`：错误详情对象（`message` / `type` / `code` / `param`；Anthropic 另有 `request_id`），提供时走错误响应（状态码默认 `400`）。
- `headers`：追加或覆盖响应头。

`mock_response` 是 aimocker 扩展字段；API Key 认证仍先执行，Key 不匹配返回 401。

## 模拟耗时（mock_sleep）

请求体可传 `mock_sleep`（`0`–`300` 秒，数字）模拟延迟，可与 `mock_response` 同用：

```json
{ "messages": [{ "role": "user", "content": "hello" }], "mock_sleep": 0.5 }
```

- 对所有 POST 接口生效（含认证失败与模拟错误），异步等待不阻塞其他请求。
- 响应头 `X-Mock-Sleep-Ms` 返回设定毫秒数；非法值（负数、非数字、超过 300）返回 `400`。

## 日志

- 文件：`<port>/logs/access.log`、`<port>/logs/error.log`、`<port>/logs/aimocker.log`（后台进程输出），均随 `--data-dir`，不单独配置路径。
- 切割：`aimocker.log` 按大小轮转（10MB × 5 份）；`access.log` / `error.log` 按天切割，保留 30 天。
- 每条日志带 `request_id`、`client_ip`；请求 ID 取自 `x-request-id` 或自动生成，并在响应头 `X-Request-Id` 返回。
- 日志级别：`--log-level` 或 `AIMOCKER_LOG_LEVEL`。

## 测试

直接用 `pytest` 即可，无需手动启动服务（接口测试会在空闲端口临时拉起服务并自动清理，Windows 下不额外弹出 cmd 窗口）：

```bash
pytest tests/               # 全部：102 个接口用例 + 认证 + 禁文档 + 11 个单元测试
pytest tests/test_pid.py    # 仅单元测试（PID 文件、跨平台锁、路径与日志轮转等）
```

若 `AIMOCKER_TEST_URL` 指向已在运行的服务则直接复用（默认 `http://127.0.0.1:8900`），`AIMOCKER_API_KEY` 用于该实例的认证；否则自动覆盖默认、`--api-key`、`--disable-docs` 三种服务形态。

## License

This project is released under the MIT License (MIT). See [LICENSE](LICENSE)

---

## ☕ 请我喝咖啡

享受开源，也感谢支持。

如果本项目对您有用，Buy Me a Coffee :)

![](BuyMeaCoffee.jpg)
