# aimocker

[English](https://github.com/atpuxiner/aimocker/blob/main/README.md) | [简体中文](https://github.com/atpuxiner/aimocker/blob/main/README.zh.md)

Mock OpenAI / Anthropic text, image, audio and video APIs for development, testing and demos without consuming tokens or incurring model costs, with reproducible errors and delays.

## Installation

Requires Python 3.12+.

```bash
pip install aimocker
```

## Getting Started

```bash
aimocker                                   # Show help and commands
aimocker start                             # Run in foreground on 0.0.0.0:8900 (Ctrl+C to stop)
aimocker start -d                          # Run in the background (write PID and logs)
aimocker start -d --port 8901              # Run in the background on another port
aimocker start --api-key sk-test           # Enable authentication
aimocker status / stop / restart           # Manage background services (--port to select an instance)
```

- Auth: no API key by default; with `--api-key` / `AIMOCKER_API_KEY`, `/v1/*` requires `Authorization: Bearer <key>` (`/v1/messages` also accepts `x-api-key`), otherwise 401.
- `start` / `restart` forward aimocker and uvicorn options; `python -m aimocker start` and `uvicorn aimocker.app:app` also work.
- Data dir: defaults to the platform user data directory, with PID, logs and media separated per port; override with `--data-dir` or `AIMOCKER_DATA_DIR`.
- `status` / `stop` / `restart` default to port `8900` (or `AIMOCKER_PORT`); use `--port` for other instances.

### Configuration

`start` / `restart` support:

- Main options: `--host`, `--port`, `--api-key`, `--disable-docs`, `--log-level`, `--data-dir`, `--text-config`, `--image-config`, `--audio-config`, `--video-config`; see `aimocker start --help` for all.
- Environment variables (also readable from `.env.aimocker` in the working directory): `AIMOCKER_HOST`, `AIMOCKER_PORT`, `AIMOCKER_API_KEY`, `AIMOCKER_DISABLE_DOCS`, `AIMOCKER_LOG_LEVEL`, `AIMOCKER_DATA_DIR`, `AIMOCKER_TEXT_CONFIG`, `AIMOCKER_IMAGE_CONFIG`, `AIMOCKER_AUDIO_CONFIG`, `AIMOCKER_VIDEO_CONFIG`
- Priority: CLI > environment variables > `.env.aimocker` > defaults

`start` also accepts `-d` / `--force` / `--wait`; `restart` also accepts `--wait` / `--timeout`.

## Endpoints

| Type  | Route                         | Description                                                      |
| ----- | ----------------------------- | ---------------------------------------------------------------- |
| Text  | `POST /v1/chat/completions`   | OpenAI style, supports `stream`                                  |
| Text  | `POST /v1/messages`           | Anthropic style, supports `stream`                               |
| Image | `POST /v1/images/generations` | Generates png/jpg/jpeg/bmp/tiff/tif/webp/gif, returns `url` / `b64_json` |
| Audio | `POST /v1/audio/speech`       | Generates mp3 / opus / aac / flac / wav / pcm, returns `url` / `bytes`   |
| Video | `POST /v1/videos/generations` | Synchronously generates mp4 / webm / mov, returns `url` / `bytes`        |

- Model: any `model` name is accepted and echoed back; omit it to use a `mock-*` default.
- Utility routes: `GET /media/{name:path}` (media download), `GET /health`, `GET /docs`, `GET /openapi.json`; disable docs with `--disable-docs` or `AIMOCKER_DISABLE_DOCS=1`.

## Output Config

`output_config` is passed flat in the request body and interpreted per endpoint:

| Endpoint | Available fields (defaults) |
| -------- | --------------------------- |
| Text  | `chars`(300), `lang`(`zh`/`en`, default `en`), `sse_chunk_size`(6) |
| Image | `width`(512), `height`(512), `format`(`png`), `response_format`(`url`/`b64_json`, default `url`) |
| Audio | `sample_rate`(24000), `seconds`(3.0), `format`(`mp3`), `response_format`(`url`/`bytes`, default `url`) |
| Video | `width`(320), `height`(240), `fps`(12), `frames`(36), `format`(`mp4`), `response_format`(`url`/`bytes`, default `url`) |

- Priority: request `output_config` > startup defaults > built-in defaults; standard fields `n` (image count 1-10), `size` (`WxH` for image/video), `duration` (video seconds), `voice` (audio) override the matching defaults.
- Startup defaults: pass `--text-config` / `--image-config` / `--audio-config` / `--video-config` (JSON strings) to `start` / `restart`, or set `AIMOCKER_TEXT_CONFIG` / `AIMOCKER_IMAGE_CONFIG` / `AIMOCKER_AUDIO_CONFIG` / `AIMOCKER_VIDEO_CONFIG`. Example: `aimocker start --image-config '{"format": "webp", "width": 256}'`.
- Image, audio and video are saved to disk and return `url` by default (`b64_json` / `bytes` return inline content); audio responses include `X-Audio-Duration-Ms`, video responses include `X-Video-Duration-Ms` and `duration_ms`.
- Example request: `{"prompt": "A cat", "output_config": {"format": "webp"}}`.

## Mock Response (`mock_response`)

Pass `mock_response` in the request body to mock the response content while keeping real API structures and error bodies:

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

- `content`: mocked content. Text endpoints fill it into `choices[0].message.content` / `content[0].text`, objects/arrays are serialized to JSON strings; media endpoints accept `data:<mime>;base64,<b64>` to save and return a downloadable url; `""` means empty content.
- `status_code`: defaults to `200` (`100`–`599`); non-2xx wraps an OpenAI / Anthropic error body with the official default error type and code.
- `error`: error details object, triggers an error response (status defaults to `400`); OpenAI supports `message` / `type` / `code` / `param`, Anthropic supports `message` / `type` / `code` / `request_id` (`code` goes to `error.details.error_code`).
- `headers`: append or override response headers.

`mock_response` is an aimocker extension; API key auth always runs first and a mismatched key returns 401.

## Mock Latency (`mock_latency`)

Pass `mock_latency` (a number in `0`–`300` seconds) to simulate latency; can be combined with `mock_response`:

```json
{ "messages": [{ "role": "user", "content": "hello" }], "mock_latency": 0.5 }
```

- Applies to POST requests carrying the field (including auth failures and mocked errors); async waiting does not block other requests.
- Response header `X-Mock-Latency-Ms` returns the milliseconds; invalid values (negative, non-numeric, > 300) return `400`.

## Logging

- Logs are written per port into the data dir (access log, error log and daemon output), following `--data-dir`, with no separate path option.
- Each entry carries `request_id` and `client_ip`; the request ID comes from `x-request-id` or is generated and returned in `X-Request-Id`.
- Log level: `--log-level` or `AIMOCKER_LOG_LEVEL`.

## License

MIT License. See [LICENSE](https://github.com/atpuxiner/aimocker/blob/main/LICENSE).

---

## ☕ Buy Me a Coffee

Enjoy open source, and thanks for the support.

If this project helps you, Buy Me a Coffee :)

![](https://raw.githubusercontent.com/atpuxiner/aimocker/main/BuyMeaCoffee.jpg)
