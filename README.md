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

- Auth: no API key by default; with `--api-key` / `AIMOCKER_API_KEY`, `/v1/*` requires `Authorization: Bearer <key>` or `x-api-key: <key>`, otherwise 401.
- `start` / `restart` forward aimocker and uvicorn options; `python -m aimocker start` and `uvicorn aimocker.app:app` also work.
- Data dir: defaults to the platform user data directory, with PID, logs, media and task database separated per port; generated audio/video cache is fixed under the default data directory's `cache/` and shared across ports and custom data dirs. Override the data dir with `--data-dir` or `AIMOCKER_DATA_DIR`.
- `status` / `stop` / `restart` default to port `8900` (or `AIMOCKER_PORT`); use `--port` for other instances. `restart` replays the saved startup spec and overrides only the options passed on the command line; the launch environment and working directory are preserved (`--update-env` refreshes the environment).

### Configuration

`start` / `restart` support:

- Main options: `--host`, `--port`, `--api-key`, `--disable-docs`, `--log-level`, `--data-dir`, `--text-config`, `--image-config`, `--audio-config`, `--video-config`; see `aimocker start --help` for all.
- Environment variables (also readable from `.env.aimocker` in the working directory): `AIMOCKER_HOST`, `AIMOCKER_PORT`, `AIMOCKER_API_KEY`, `AIMOCKER_DISABLE_DOCS`, `AIMOCKER_LOG_LEVEL`, `AIMOCKER_DATA_DIR`, `AIMOCKER_CACHE_LIMIT`, `AIMOCKER_MEDIA_LIMIT`, `AIMOCKER_TEXT_CONFIG`, `AIMOCKER_IMAGE_CONFIG`, `AIMOCKER_AUDIO_CONFIG`, `AIMOCKER_VIDEO_CONFIG`
- Priority: CLI > environment variables > `.env.aimocker` > defaults

`start` also accepts `-d` / `--force` / `--wait`; `restart` also accepts `--wait` / `--timeout` / `--update-env`.

## Endpoints

| Type  | Route                         | Description                                                      |
| ----- | ----------------------------- | ---------------------------------------------------------------- |
| Text  | `POST /v1/chat/completions`   | OpenAI style, supports `stream`                                  |
| Text  | `POST /v1/messages`           | Anthropic style, supports `stream`                               |
| Image | `POST /v1/images/generations` | Generates png / jpg / jpeg / bmp / tiff / tif / webp / gif, returns `b64_json` (`url` optional) |
| Audio | `POST /v1/audio/speech`       | Generates mp3 / opus / aac / flac / wav / pcm, returns audio bytes (`url` optional) |
| Video | `POST /v1/videos`             | Creates an async video job (mp4 / webm / mov); download via `GET /v1/videos/{id}/content` |

- Model: any `model` name is accepted and echoed back; omit it to use a `mock-*` default.
- Video lifecycle: `POST /v1/videos` returns a job object with `status` (`queued` / `in_progress` / `completed` / `failed`) and `progress`; poll `GET /v1/videos/{id}`, list via `GET /v1/videos`, delete via `DELETE /v1/videos/{id}`. Jobs are stored in the instance data directory and survive service restarts; jobs still unfinished at restart are marked `failed`.
- Utility routes: `GET /v1/media/{name:path}` (media download, protected by the same API key as `/v1/*`), `GET /health`, `GET /docs`, `GET /openapi.json`; disable docs with `--disable-docs` or `AIMOCKER_DISABLE_DOCS=1`.

## Output Config

`output_config` is passed flat in the request body and interpreted per endpoint:

| Endpoint | Available fields (defaults) |
| -------- | --------------------------- |
| Text  | `chars`(500), `lang`(`zh`/`en`, default `en`), `sse_chunk_size`(6) |
| Image | `width`(1024), `height`(1024), `format`(`png`), `response_format`(`b64_json`/`url`, default `b64_json`) |
| Audio | `sample_rate`(24000), `seconds`(5.0), `format`(`mp3`), `response_format`(`bytes`/`url`, default `bytes`) |
| Video | `width`(1280), `height`(720), `fps`(24), `frames`(120), `format`(`mp4`) |

- Priority: request `output_config` > startup defaults > built-in defaults; standard fields `n` (image count 1-10), `size` (`WxH` for image/video), `seconds` / `duration` (video duration), `voice` (audio) override the matching defaults; top-level `response_format` overrides `output_config.response_format` for image (`b64_json` / `url`) and `output_config.format` for audio (`mp3` / `opus` / `aac` / `flac` / `wav` / `pcm`, also `url` / `bytes` for `response_format`).
- Startup defaults: pass `--text-config` / `--image-config` / `--audio-config` / `--video-config` (JSON strings) to `start` / `restart`, or set `AIMOCKER_TEXT_CONFIG` / `AIMOCKER_IMAGE_CONFIG` / `AIMOCKER_AUDIO_CONFIG` / `AIMOCKER_VIDEO_CONFIG`. Example: `aimocker start --image-config '{"format": "webp", "width": 256}'`.
- Default output: image returns inline `b64_json`, audio returns audio bytes, and video is generated in the background and downloaded via `GET /v1/videos/{id}/content`; set `output_config.response_format=url` (or top-level `response_format=url`) for image/audio to get a JSON `url` served from `/v1/media`. Audio responses include `X-Audio-Duration-Ms`, video creation/content responses include `X-Video-Duration-Ms`.
- Cache: video and mp3 / opus / aac / flac audio are cached by generation parameters under the default data directory's `cache/` (shared across ports and custom data dirs); reaching `--cache-limit` / `AIMOCKER_CACHE_LIMIT` (range 100-10000, default 200 per type — video and audio each) removes the oldest half; identical parameters reuse the cached media, while image, wav and pcm are generated on demand.
- Media limits: media files are stored flat under `<data_dir>/<port>/media/`; reaching `--media-limit` / `AIMOCKER_MEDIA_LIMIT` (range 100-10000, default 2000 per instance) removes the oldest half, and completed video jobs whose media files are removed are pruned from the task database.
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

- `content`: mocked content. Text endpoints fill it into `choices[0].message.content` / `content[0].text` (objects/arrays serialized to JSON strings); media endpoints accept `data:<mime>;base64,<b64>` and return it in the endpoint's default form (inline `b64_json` for image, audio bytes for audio, a downloadable file for video), or save and return a `url` in `url` mode; `""` means empty content.
- `status_code`: defaults to `200` (`100`–`599`); non-2xx wraps an OpenAI / Anthropic error body with the official default error type and code.
- `error`: error details object, triggers an error response (status defaults to `400`); OpenAI supports `message` / `type` / `code` / `param`, Anthropic supports `message` / `type` / `code` / `request_id` (`code` goes to `error.details.error_code`).
- `headers`: append or override response headers.

`mock_response` is an aimocker extension; API key auth always runs first and a mismatched key returns 401.

## Mock Delay (`mock_delay`)

Pass `mock_delay` (a number in `0`–`300` seconds) to simulate a delay; can be combined with `mock_response`:

```json
{ "messages": [{ "role": "user", "content": "hello" }], "mock_delay": 0.5 }
```

- Applies to POST requests carrying the field (including auth failures and mocked errors); async waiting does not block other requests.
- Response header `X-Mock-Delay-Ms` returns the milliseconds; invalid values (negative, non-numeric, > 300) return `400`.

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

![](https://cdn.jsdelivr.net/gh/atpuxiner/aimocker@main/BuyMeaCoffee.jpg)
