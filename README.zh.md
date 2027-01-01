# aimocker

[English](https://github.com/atpuxiner/aimocker/blob/main/README.md) | [简体中文](https://github.com/atpuxiner/aimocker/blob/main/README.zh.md)

模拟 OpenAI / Anthropic 文本、图片、音频、视频接口，用于开发、测试与演示时替代真实模型联调，不消耗 Token 与调用费用，并可复现错误、延迟等场景。

## 安装

需要 Python 3.12 及以上。

```bash
pip install aimocker
```

## 快速开始

```bash
aimocker                                   # 帮助与命令列表
aimocker start                             # 前台启动，默认 0.0.0.0:8900（Ctrl+C 停止）
aimocker start -d                          # 后台运行（写 PID 与日志）
aimocker start -d --port 8901              # 后台运行，可同时启动多个端口
aimocker start --api-key sk-test           # 开启认证
aimocker status / stop / restart           # 管理后台服务（--port 指定实例）
```

- 认证：默认不校验 API Key；指定 `--api-key` / `AIMOCKER_API_KEY` 后，`/v1/*` 需携带 `Authorization: Bearer <key>` 或 `x-api-key: <key>`，否则 401。
- `start` / `restart` 透传 aimocker 与 uvicorn 参数；也支持 `python -m aimocker start`、`uvicorn aimocker.app:app`。
- 数据目录：默认平台用户数据目录，各端口的 PID、日志、媒体文件与任务数据库按端口隔离；音视频生成缓存固定存放在平台默认数据目录的 `cache/` 下，不随 `--data-dir` 变化，跨端口与自定义数据目录共享。`start` / `restart` 可用 `--data-dir` 或 `AIMOCKER_DATA_DIR` 指定数据目录。
- `status` / `stop` / `restart` 不指定端口时按默认端口 `8900`（或 `AIMOCKER_PORT`），`--port` 可指定实例。`restart` 沿用上次保存的启动规格，仅用本次显式传入的参数覆盖对应项；启动环境与工作目录默认保留（`--update-env` 刷新环境）。

### 配置

`start` / `restart` 均支持：

- 启动参数（主要）：`--host`、`--port`、`--api-key`、`--disable-docs`、`--log-level`、`--data-dir`、`--text-config`、`--image-config`、`--audio-config`、`--video-config`；更多见 `aimocker start --help`
- 环境变量（也可写入执行命令时的工作目录 `.env.aimocker`）：`AIMOCKER_HOST`、`AIMOCKER_PORT`、`AIMOCKER_API_KEY`、`AIMOCKER_DISABLE_DOCS`、`AIMOCKER_LOG_LEVEL`、`AIMOCKER_DATA_DIR`、`AIMOCKER_CACHE_LIMIT`、`AIMOCKER_MEDIA_LIMIT`、`AIMOCKER_TEXT_CONFIG`、`AIMOCKER_IMAGE_CONFIG`、`AIMOCKER_AUDIO_CONFIG`、`AIMOCKER_VIDEO_CONFIG`
- 优先级：命令行 > 环境变量 > `.env.aimocker` > 默认值

`start` 另有 `-d` / `--force` / `--wait`，`restart` 另有 `--wait` / `--timeout` / `--update-env`。

## 接口

| 类型 | 路由                          | 说明                                                             |
| ---- | ----------------------------- | ---------------------------------------------------------------- |
| 文本 | `POST /v1/chat/completions`   | OpenAI 风格，支持 `stream`                                       |
| 文本 | `POST /v1/messages`           | Anthropic 风格，支持 `stream`                                    |
| 图片 | `POST /v1/images/generations` | 生成 png / jpg / jpeg / bmp / tiff / tif / webp / gif，默认返回 `b64_json`（可选 `url`） |
| 音频 | `POST /v1/audio/speech`       | 生成 mp3 / opus / aac / flac / wav / pcm，默认返回音频字节（可选 `url`） |
| 视频 | `POST /v1/videos`             | 创建异步视频任务（mp4 / webm / mov），通过 `GET /v1/videos/{id}/content` 下载 |

- 模型：`model` 可传任意名称并原样回显；不传时使用 `mock-*` 默认名。
- 视频任务流程：`POST /v1/videos` 返回含 `status`（`queued` / `in_progress` / `completed` / `failed`）与 `progress` 的任务对象；`GET /v1/videos/{id}` 查询、`GET /v1/videos` 列表、`DELETE /v1/videos/{id}` 删除。任务记录保存在实例数据目录，服务重启后仍可查询；重启时未完成的任务标记为 `failed`。
- 辅助路由：`GET /v1/media/{name:path}`（媒体下载，与 `/v1/*` 使用同一套 API Key 校验）、`GET /health`、`GET /docs`、`GET /openapi.json`；`--disable-docs` 或 `AIMOCKER_DISABLE_DOCS=1` 关闭文档。

## 输出配置

请求体 `output_config` 平铺传参，按当前接口解释：

| 接口 | 可用字段（默认值）                                                                                                  |
| ---- | ------------------------------------------------------------------------------------------------------------------- |
| 文本 | `chars`(500)、`lang`(`zh`/`en`，默认 `en`)、`sse_chunk_size`(6)                                                     |
| 图片 | `width`(1024)、`height`(1024)、`format`(`png`)、`response_format`(`b64_json`/`url`，默认 `b64_json`)                |
| 音频 | `sample_rate`(24000)、`seconds`(5.0)、`format`(`mp3`)、`response_format`(`bytes`/`url`，默认 `bytes`)               |
| 视频 | `width`(1280)、`height`(720)、`fps`(24)、`frames`(120)、`format`(`mp4`)                                              |

- 优先级：请求体 `output_config` > 启动默认配置 > 内置默认值；标准字段 `n`（图片张数 1-10）、`size`（图片/视频 `WxH`）、`seconds` / `duration`（视频时长）、`voice`（音频）可覆盖对应默认值；顶层 `response_format` 可覆盖图片的 `output_config.response_format`（`b64_json` / `url`）和音频的 `output_config.format`（`mp3` / `opus` / `aac` / `flac` / `wav` / `pcm`，也支持 `url` / `bytes` 设置 `response_format`）。
- 启动默认配置：`start` / `restart` 传 `--text-config` / `--image-config` / `--audio-config` / `--video-config`（JSON 字符串），或设 `AIMOCKER_TEXT_CONFIG` / `AIMOCKER_IMAGE_CONFIG` / `AIMOCKER_AUDIO_CONFIG` / `AIMOCKER_VIDEO_CONFIG`。例：`aimocker start --image-config '{"format": "webp", "width": 256}'`。
- 默认输出：图片直接返回 `b64_json`、音频直接返回音频字节、视频后台生成并通过 `GET /v1/videos/{id}/content` 下载；图片/音频设置 `output_config.response_format=url`（或顶层 `response_format=url`）可改为返回由 `/v1/media` 提供的 JSON `url`。音频响应含 `X-Audio-Duration-Ms`，视频创建/下载响应含 `X-Video-Duration-Ms`。
- 生成缓存：视频与 mp3 / opus / aac / flac 音频按生成参数缓存在平台默认数据目录的 `cache/` 下（跨端口与自定义数据目录共享；每类达到 `--cache-limit` / `AIMOCKER_CACHE_LIMIT` 上限时删除最旧一半，范围 100-10000，默认音频、视频各 200 条），相同参数直接复用缓存；图片、wav、pcm 按需生成不缓存。
- 媒体限制：媒体文件平铺存放在 `<data_dir>/<port>/media/` 下，达到 `--media-limit` / `AIMOCKER_MEDIA_LIMIT`（范围 100-10000，默认每实例 2000 个）时删除最旧一半，同时清理任务库中媒体已删除的已完成视频任务。
- 请求示例：`{"prompt": "一只猫", "output_config": {"format": "webp"}}`。

## 模拟响应（mock_response）

请求体可传 `mock_response` 模拟响应内容，仍套用真实 API 的响应结构与错误体：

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

- `content`：模拟内容。文本接口原样填入 `choices[0].message.content` / `content[0].text`（对象/数组自动转 JSON 字符串）；媒体接口支持 `data:<mime>;base64,<b64>`，按当前接口默认形式返回（图片 `b64_json`、音频字节、视频可下载文件），`url` 模式下落盘并返回 JSON `url`；`""` 表示空内容。
- `status_code`：默认 `200`（范围 `100`–`599`）；非 2xx 按 OpenAI / Anthropic 协议包装错误体，并自动匹配官方错误类型与错误码。
- `error`：错误详情对象，提供时走错误响应（状态码默认 `400`）；OpenAI 支持 `message` / `type` / `code` / `param`，Anthropic 支持 `message` / `type` / `code` / `request_id`（`code` 写入 `error.details.error_code`）。
- `headers`：追加或覆盖响应头。

`mock_response` 是 aimocker 扩展字段；API Key 认证仍先执行，Key 不匹配返回 401。

## 模拟延迟（mock_delay）

请求体可传 `mock_delay`（`0`–`300` 秒，数字）模拟延迟，可与 `mock_response` 同用：

```json
{ "messages": [{ "role": "user", "content": "hello" }], "mock_delay": 0.5 }
```

- 对携带该字段的 POST 请求生效（含认证失败与模拟错误），异步等待不阻塞其他请求。
- 响应头 `X-Mock-Delay-Ms` 返回设定毫秒数；非法值（负数、非数字、超过 300）返回 `400`。

## 日志

- 日志按端口写入数据目录（访问日志、错误日志及后台进程输出），随 `--data-dir`，不单独配置路径。
- 每条日志带 `request_id`、`client_ip`；请求 ID 取自 `x-request-id` 或自动生成，并在响应头 `X-Request-Id` 返回。
- 日志级别：`--log-level` 或 `AIMOCKER_LOG_LEVEL`。

## 许可证

本项目基于 MIT 许可证开源，详见 [LICENSE](https://github.com/atpuxiner/aimocker/blob/main/LICENSE)。

---

## ☕ 请我喝咖啡

享受开源，也感谢支持。

如果本项目对您有用，Buy Me a Coffee :)

![](https://cdn.jsdelivr.net/gh/atpuxiner/aimocker@main/BuyMeaCoffee.jpg)
