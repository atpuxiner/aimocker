"""
@author axiner
@version v0.1.0
@created 2026/12/26 12:26
@abstract cli
@description
@history
"""

import copy
import ctypes
import json
import os
import signal
import subprocess
import sys
import sysconfig
import time
import unicodedata
import urllib.request
from collections.abc import Sequence
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path
from typing import Any

import click
from pydantic import BaseModel, ValidationError
from uvicorn import run as uvicorn_run
from uvicorn.main import main as uvicorn_main

from aimocker import __version__
from aimocker.config import (
    AudioConfig,
    DEFAULT_DATA_DIR,
    ImageConfig,
    MAX_CACHE_LIMIT,
    MAX_MEDIA_LIMIT,
    MIN_CACHE_LIMIT,
    MIN_MEDIA_LIMIT,
    Settings,
    TextConfig,
    VideoConfig,
    daemon_log_file,
    data_dir,
    pid_file,
    settings,
    snapshot_file,
)
from aimocker.logging import init_logger

# 仅排除与 aimocker 自有参数冲突的项
_UVICORN_EXCLUDED = {"app", "host", "port", "factory", "version"}

_CONFIG_MODELS: dict[str, type[BaseModel]] = {
    "text_config": TextConfig,
    "image_config": ImageConfig,
    "audio_config": AudioConfig,
    "video_config": VideoConfig,
}

_ENDPOINTS_HELP = (
    "\b\n"
    "Endpoints (all enabled):\n"
    "  Text  POST /v1/chat/completions    OpenAI style, supports stream\n"
    "  Text  POST /v1/messages            Anthropic style, supports stream\n"
    "  Image POST /v1/images/generations  returns b64_json (png / jpg / jpeg / bmp / tiff / tif / webp / gif), url optional\n"
    "  Audio POST /v1/audio/speech        returns audio bytes (mp3 / opus / aac / flac / wav / pcm), url optional\n"
    "  Video POST /v1/videos              creates async video job (mp4 / webm / mov); GET /v1/videos[/{id}[/content]], DELETE /v1/videos/{id}\n"
    "  Misc  GET /v1/media/{name:path} (API key protected like /v1), GET /health, GET /docs, GET /openapi.json (disable with --disable-docs)\n"
    "  Model any model name is accepted and echoed back; omit it to use a mock-* default\n"
    "\n"
    "\b\n"
    "output_config (flat in request body, overrides defaults per endpoint):\n"
    "  Text  chars=500, lang=zh/en (default en), sse_chunk_size=6\n"
    "  Image width=1024, height=1024, format=png, response_format=b64_json/url (default b64_json; top-level response_format also overrides)\n"
    "  Audio sample_rate=24000, seconds=5.0, format=mp3, response_format=bytes/url (default bytes; top-level response_format=<fmt> also overrides)\n"
    "  Video width=1280, height=720, fps=24, frames=120, format=mp4\n"
    "  Standard fields  n (image count 1-10), size=WxH (image/video), seconds/duration (video duration), voice (audio)\n"
    '  Example  {"prompt": "A cat", "output_config": {"format": "jpg"}}\n'
    "  Default config  start --text-config / --image-config / --audio-config / --video-config (JSON string, or AIMOCKER_*_CONFIG env vars)\n"
    "\n"
    "\b\n"
    "mock_response (mocked response, still conforms to real API protocols):\n"
    "  content=mock content (string / JSON object / data:<mime>;base64,...), status_code=200 (100-599)\n"
    "  error=error details (triggers error response, status defaults to 400), headers optional; official default type/code matched by status\n"
    "    OpenAI supports message/type/code/param; Anthropic supports message/type/code/request_id (code goes to error.details.error_code)\n"
    '  Example  {"messages": [...], "mock_response": {"content": "{\\"ok\\": true}"}}\n'
    "\n"
    "\b\n"
    "mock_delay (mocked delay, extension field):\n"
    "  flat in request body: mock_delay=seconds (0-300, number), applies to all POST endpoints (including auth failure and mocked errors)\n"
    "  Response header X-Mock-Delay-Ms returns the milliseconds; invalid values return 400; works with mock_response\n"
    '  Example  {"messages": [...], "mock_delay": 0.5}\n'
    "\n"
    "\b\n"
    "Multiple instances (different ports run simultaneously):\n"
    "  aimocker start -d --port 8901    # coexists with 8902, each port has its own PID, logs and media\n"
    "  aimocker status --port 8901 / stop --port 8901 / restart --port 8901\n"
    "  Without --port, start listens on 8900 and status / stop / restart operate on the 8900 daemon (AIMOCKER_PORT changes the default port)\n"
    "  PID file: <default data dir>/<port>/aimocker.pid (fixed location, independent of --data-dir, used by management commands)\n"
    "  Startup spec: <default data dir>/<port>/aimocker.state.json (reused by restart; explicit options override only those fields)\n"
    "  Log files: <data_dir>/<port>/logs/{aimocker.log, access.log, error.log}\n"
    "  Data dir: <data_dir> (defaults to <default data dir>; logs and media live under <data_dir>/<port>/)\n"
    "  Cache dir: <default data dir>/cache (fixed location, independent of --data-dir; shared across ports; "
    "up to 200 LRU files per type; --cache-limit range 100-10000; reaching the limit removes the oldest half)\n"
    "  Media files: <data_dir>/<port>/media (flat directory; --media-limit default 2000, range 100-10000; "
    "reaching the limit removes the oldest half)"
)


def _align_status(label: str, value: str, width: int = 10) -> str:
    """按终端显示宽度对齐状态标签（中文占 2 列）。"""
    used = sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in label)
    return f"  {label}{' ' * max(1, width - used)}  {value}"


def _format_time(raw: str) -> str:
    with suppress(ValueError):
        return datetime.fromisoformat(raw).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    return raw


def _echo(message: str, *, err: bool = False) -> None:
    click.echo(f"aimocker {message}", err=err)


def _error(message: str, *, log_file: Path | None = None) -> None:
    _echo(f"failed: {message}", err=True)
    if log_file is not None:
        click.echo(_align_status("Log file", str(log_file)), err=True)


def _not_running(pid_path: Path) -> None:
    _echo("not running")
    click.echo(_align_status("PID file", str(pid_path)))


def _already_running(pid: int, hint: str) -> None:
    _echo(f"already running (PID {pid})")
    click.echo(_align_status("Hint", hint))


_WAIT_OPTION = click.Option(
    ["--wait"],
    type=float,
    default=10.0,
    show_default=True,
    help="Seconds to wait for the service to be ready; 0 disables waiting",
)
_PORT_OPTION = click.Option(
    ["--port"],
    type=int,
    default=None,
    help=f"Target daemon port (default {settings.port})",
)
_TIMEOUT_OPTION = click.Option(
    ["--timeout"],
    type=float,
    default=5.0,
    show_default=True,
    help="Seconds to wait for the process to exit",
)
_UPDATE_ENV_OPTION = click.Option(
    ["--update-env"],
    is_flag=True,
    help="Refresh the launch environment from the current shell instead of reusing the saved one",
)

_START_OPTIONS = [
    click.Option(["-d", "--daemon"], is_flag=True, help="Run in the background (write PID file and logs)"),
    click.Option(
        ["-f", "--foreground"], is_flag=True, hidden=True, help="Run in the foreground (default, for daemon child)"
    ),
    _WAIT_OPTION,
    click.Option(["--force"], is_flag=True, help="Stop an existing instance before starting"),
]
_RESTART_OPTIONS = [_WAIT_OPTION, _TIMEOUT_OPTION, _UPDATE_ENV_OPTION]
_DAEMON_OPTIONS = [*_START_OPTIONS, _TIMEOUT_OPTION, _UPDATE_ENV_OPTION]

_DAEMON_LOG_MAX_BYTES = 10 * 1024 * 1024
_DAEMON_LOG_BACKUPS = 5
_DAEMON_LOG_ENV = "AIMOCKER_DAEMON_LOG"

# 原始命令行参数，供后台子进程透传
_CURRENT_ARGS: list[str] = []


class _RotatingFileStream:
    """后台进程 stdout/stderr 输出流，按大小轮转（10MB × 5 份）。"""

    def __init__(self, path: Path, max_bytes: int, backup_count: int) -> None:
        self._path = path
        self._max_bytes = max_bytes
        self._backup_count = backup_count
        self._fp = None
        self._open()

    def _open(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._fp = self._path.open("a", encoding="utf-8")

    def _rotate(self) -> None:
        if self._fp is not None:
            self._fp.close()
            self._fp = None
        for i in range(self._backup_count - 1, 0, -1):
            src = self._path.with_name(f"{self._path.name}.{i}")
            dst = self._path.with_name(f"{self._path.name}.{i + 1}")
            with suppress(OSError):
                dst.unlink(missing_ok=True)
                src.rename(dst)
        with suppress(OSError):
            self._path.rename(self._path.with_name(f"{self._path.name}.1"))
        self._open()

    def write(self, text: str) -> int:
        if self._fp is None:
            self._open()
        raw = text.encode("utf-8")
        if self._path.exists() and self._path.stat().st_size + len(raw) > self._max_bytes:
            self._rotate()
        assert self._fp is not None
        self._fp.write(text)
        self._fp.flush()
        return len(text)

    def flush(self) -> None:
        if self._fp is not None:
            self._fp.flush()

    def fileno(self) -> int:
        assert self._fp is not None
        return self._fp.fileno()

    def isatty(self) -> bool:
        return False

    @property
    def encoding(self) -> str:
        return "utf-8"

    @property
    def closed(self) -> bool:
        return self._fp is None

    def close(self) -> None:
        if self._fp is not None:
            self._fp.close()
            self._fp = None


def _uvicorn_params() -> list[click.Parameter]:
    """复制 uvicorn 参数并在 help 中展示。"""
    return [copy.copy(param) for param in uvicorn_main.params if param.name not in _UVICORN_EXCLUDED]


def _apply_configs(cfg: Settings, kwargs: dict[str, Any]) -> None:
    """解析并应用各模态默认输出参数（JSON 字符串）。"""
    for name, model in _CONFIG_MODELS.items():
        raw = kwargs.pop(name, None)
        if raw is None:
            continue
        try:
            parsed = model.model_validate(json.loads(raw))
        except (TypeError, ValueError, ValidationError) as exc:
            raise click.BadParameter(f"invalid {name}: {exc}", param_hint=f"--{name.replace('_', '-')}") from exc
        setattr(cfg, name, parsed)
        os.environ[f"AIMOCKER_{name.upper()}"] = parsed.model_dump_json()


def _apply_data_dir(data_dir: str | None) -> None:
    """start/restart 指定 --data-dir 时覆盖 settings.data_dir。"""
    if data_dir:
        settings.data_dir = data_dir


def _run_server(**kwargs: Any) -> None:
    """启动前台服务；命令行显式传参优先覆盖 settings。"""
    api_key: str | None = kwargs.pop("api_key")
    disable_docs: bool = kwargs.pop("disable_docs")
    host: str | None = kwargs.pop("host")
    port: int | None = kwargs.pop("port")
    log_level: str | None = kwargs.pop("log_level")
    cache_limit: int | None = kwargs.pop("cache_limit", None)
    media_limit: int | None = kwargs.pop("media_limit", None)
    _apply_configs(settings, kwargs)

    if host is not None:
        settings.host = host
    if port is not None:
        settings.port = port
    if api_key is not None:
        settings.api_key = api_key
    if disable_docs:
        settings.disable_docs = True
    if log_level is not None:
        settings.log_level = log_level.upper()
    if cache_limit is not None:
        settings.cache_limit = cache_limit
    if media_limit is not None:
        settings.media_limit = media_limit

    # 同步最终配置，保证 --workers 子进程一致
    os.environ["AIMOCKER_HOST"] = settings.host
    os.environ["AIMOCKER_PORT"] = str(settings.port)
    os.environ["AIMOCKER_API_KEY"] = settings.api_key
    os.environ["AIMOCKER_DISABLE_DOCS"] = "1" if settings.disable_docs else "0"
    os.environ["AIMOCKER_LOG_LEVEL"] = settings.log_level.upper()
    os.environ["AIMOCKER_DATA_DIR"] = str(data_dir())
    os.environ["AIMOCKER_CACHE_LIMIT"] = str(settings.cache_limit)
    os.environ["AIMOCKER_MEDIA_LIMIT"] = str(settings.media_limit)

    # 后台进程将 stdout/stderr 接入按大小轮转的日志文件
    daemon_log = os.environ.get(_DAEMON_LOG_ENV)
    if daemon_log:
        stream = _RotatingFileStream(Path(daemon_log), _DAEMON_LOG_MAX_BYTES, _DAEMON_LOG_BACKUPS)
        sys.stdout = stream
        sys.stderr = stream

    # --data-dir 可能改变日志目录，按当前目录重新初始化
    init_logger(level=settings.log_level.upper())
    # 避免 uvicorn 重复输出访问日志
    if kwargs.get("access_log") and "--access-log" not in _CURRENT_ARGS:
        kwargs["access_log"] = False

    # None 表示恢复 uvicorn.run 的默认日志配置
    if kwargs.get("log_config") is None:
        kwargs.pop("log_config", None)

    kwargs["host"] = settings.host
    kwargs["port"] = settings.port
    kwargs["log_level"] = settings.log_level.lower()
    uvicorn_run("aimocker.app:create_app", factory=True, **kwargs)


_SERVER_PARAMS = [
    click.Option(["--host"], default=None, help=f"Bind host (default {settings.host})"),
    click.Option(["--port"], type=int, default=None, help=f"Listen port (default {settings.port})"),
    click.Option(
        ["--api-key"],
        default=None,
        help="API key; when set, /v1/* requires a matching Bearer / x-api-key, otherwise no auth",
    ),
    click.Option(
        ["--data-dir"],
        type=click.Path(file_okay=False),
        default=None,
        help="Data root for logs and media (PID file and cache stay in the default data dir)",
    ),
    click.Option(
        ["--disable-docs"],
        is_flag=True,
        help="Disable /docs and /openapi.json (enabled by default)",
    ),
    click.Option(
        ["--cache-limit"],
        type=click.IntRange(min=MIN_CACHE_LIMIT, max=MAX_CACHE_LIMIT),
        default=None,
        help=(
            f"Max cache files per type; reaching it removes the oldest half; "
            f"range {MIN_CACHE_LIMIT}-{MAX_CACHE_LIMIT} (default {settings.cache_limit})"
        ),
    ),
    click.Option(
        ["--media-limit"],
        type=click.IntRange(min=MIN_MEDIA_LIMIT, max=MAX_MEDIA_LIMIT),
        default=None,
        help=(
            f"Max media files per instance; reaching it removes the oldest half; "
            f"range {MIN_MEDIA_LIMIT}-{MAX_MEDIA_LIMIT} (default {settings.media_limit})"
        ),
    ),
    click.Option(
        ["--text-config"],
        default=None,
        help="Default text output config (JSON string, e.g. '{\"chars\": 100}')",
    ),
    click.Option(
        ["--image-config"],
        default=None,
        help='Default image output config (JSON string, e.g. \'{"format": "webp"}\')',
    ),
    click.Option(
        ["--audio-config"],
        default=None,
        help="Default audio output config (JSON string, e.g. '{\"seconds\": 5}')",
    ),
    click.Option(
        ["--video-config"],
        default=None,
        help="Default video output config (JSON string, e.g. '{\"fps\": 24}')",
    ),
    *_uvicorn_params(),
]

_OPTION_LOOKUP: dict[str, click.Option] = {
    opt: param
    for param in _SERVER_PARAMS
    if isinstance(param, click.Option)
    for opt in (*param.opts, *param.secondary_opts)
}


def _server_arg_items(args: Sequence[str]) -> list[tuple[str | None, list[str]]]:
    """按选项名切分启动参数，返回 (参数名, 原始 token)；未知项名为 None。"""
    items: list[tuple[str | None, list[str]]] = []
    i = 0
    total = len(args)
    while i < total:
        arg = args[i]
        opt, sep, _ = arg.partition("=")
        param = _OPTION_LOOKUP.get(opt)
        if param is None:
            items.append((None, [arg]))
            i += 1
            continue
        tokens = [arg]
        i += 1
        if not sep and not (param.is_flag or param.count):
            for _ in range(param.nargs or 1):
                if i < total:
                    tokens.append(args[i])
                    i += 1
        items.append((param.name, tokens))
    return items


def _strip_named_options(args: Sequence[str], names: set[str]) -> list[str]:
    """剔除指定名字的选项及其取值，保留其余参数顺序。"""
    return [token for name, tokens in _server_arg_items(args) if name not in names for token in tokens]


@click.group(
    name="aimocker",
    invoke_without_command=True,
    help="Mock OpenAI / Anthropic text, image, audio and video APIs for development, testing and demos "
    "without consuming tokens or incurring model costs, with reproducible errors and delays.\n\n"
    "Extra uvicorn options are forwarded to start / restart; see aimocker start --help.",
    epilog=_ENDPOINTS_HELP,
)
@click.version_option(__version__, prog_name="aimocker")
@click.pass_context
def cli(ctx: click.Context) -> None:
    """aimocker 命令行入口。"""
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


def _has_arg(name: str) -> bool:
    """判断原始命令行是否显式传入了某个选项。"""
    return any(arg == name or arg.startswith(name + "=") for arg in _CURRENT_ARGS)


def _read_pid_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or type(data.get("pid")) is not int or data["pid"] <= 0:
        return None
    cmdline = data.get("cmdline")
    if cmdline is not None and not (isinstance(cmdline, list) and all(isinstance(item, str) for item in cmdline)):
        return None
    return data


def _clear_pid_file(fd: int) -> None:
    """清空 PID 文件（保留 inode 与文件锁），表示无存活实例。"""
    os.lseek(fd, 0, os.SEEK_SET)
    os.ftruncate(fd, 0)


def _write_pid_file(fd: int, data: dict[str, Any]) -> None:
    """写入已加锁的 PID 文件，保持 inode 不变。"""
    payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    _clear_pid_file(fd)
    os.write(fd, payload)
    os.fsync(fd)


def _restrict_permissions(path: Path, mode: int) -> None:
    """POSIX 下收紧状态文件/目录权限；Windows 依赖用户目录 ACL。"""
    if sys.platform == "win32":
        return
    with suppress(OSError):
        os.chmod(path, mode)


@contextmanager
def _pid_lock(path: Path, timeout: float = 5.0):
    """直接加在端口 PID 文件上的进程间锁，串行化该端口的 start/stop/restart。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    _restrict_permissions(path.parent, 0o700)
    if sys.platform == "win32":
        import msvcrt

        # 锁在超出 JSON 内容的偏移处，避免 Windows 锁字节阻塞读取 PID
        lock_offset = 4096
        fd = os.open(path, os.O_RDWR | os.O_CREAT)
        try:
            deadline = time.monotonic() + timeout
            while True:
                os.lseek(fd, lock_offset, os.SEEK_SET)
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.1)
            try:
                yield fd
            finally:
                os.lseek(fd, lock_offset, os.SEEK_SET)
                with suppress(OSError):
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)
    else:
        import fcntl

        with open(path, "a+") as fp:
            _restrict_permissions(path, 0o600)
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX)
            try:
                yield fp.fileno()
            finally:
                fcntl.flock(fp.fileno(), fcntl.LOCK_UN)


def _pid_alive(pid: int) -> bool:
    """跨平台检查进程存活，并排除 Linux/macOS 僵尸进程。"""
    if sys.platform == "win32":
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            exit_code = ctypes.c_uint()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == 259  # STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    if sys.platform.startswith("linux"):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="ignore")
            if stat.rsplit(")", 1)[1].split()[0] == "Z":
                return False
        except (OSError, IndexError):
            pass
    elif sys.platform == "darwin":
        with suppress(OSError, subprocess.SubprocessError):
            out = subprocess.run(
                ["ps", "-p", str(pid), "-o", "stat="],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            ).stdout.strip()
            if out.startswith("Z"):
                return False
    return True


def _cmdline(pid: int) -> str | None:
    """读取进程命令行，防止 PID 复用误杀。"""
    if sys.platform == "win32":
        ps = f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=5,
                check=False,
            )
            return result.stdout.strip() or None
        except (OSError, subprocess.SubprocessError):
            return None
    if sys.platform == "linux":
        with suppress(OSError):
            return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace").strip()
        return None
    with suppress(OSError, subprocess.SubprocessError):
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=5, check=False
        )
        return result.stdout.strip() or None
    return None


def _load_running(path: Path) -> dict[str, Any] | None:
    """只读检查 PID 文件是否对应存活的 aimocker 进程。"""
    data = _read_pid_file(path)
    if data is None:
        return None
    if not _pid_alive(data["pid"]):
        return None
    cmdline = _cmdline(data["pid"])
    if cmdline is not None and "aimocker" not in cmdline.lower():
        return None
    return data


def _strip_daemon_args(args: Sequence[str]) -> list[str]:
    """剔除后台管理选项。"""
    opts = {opt for param in _DAEMON_OPTIONS for opt in param.opts}
    flags = {opt for param in _DAEMON_OPTIONS if param.is_flag or param.count for opt in param.opts}
    out: list[str] = []
    skip_next = False
    for i, arg in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if arg == "--":
            out.extend(args[i:])
            break
        opt, sep, _ = arg.partition("=")
        if opt in opts:
            if not sep and opt not in flags:
                skip_next = True
            continue
        out.append(arg)
    return out


def _forwarded_server_args(args: Sequence[str]) -> list[str]:
    """提取子命令后的启动参数。"""
    rest = list(args[1:]) if args and args[0] in ("start", "restart") else list(args)
    return _strip_daemon_args(rest)


def _resolve_host_port(argv: Sequence[str]) -> tuple[str, int]:
    """解析子进程实际监听地址与端口。"""
    host = settings.host
    port = settings.port
    i = 0
    while i < len(argv):
        arg = argv[i]
        opt, sep, value = arg.partition("=")
        if opt in ("--host", "--port"):
            if not sep and i + 1 < len(argv):
                value = argv[i + 1]
                i += 1
            if opt == "--host":
                host = value
            else:
                with suppress(ValueError):
                    port = int(value)
        i += 1
    return host, port


def _log_tail(log_file: Path, size: int = 4096, offset: int = 0) -> str:
    try:
        with log_file.open("rb") as fp:
            fp.seek(0, os.SEEK_END)
            end = fp.tell()
            fp.seek(max(0 if end <= offset else offset, end - size))
            return fp.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _wait_ready(pid: int, host: str, port: int, timeout: float, log_file: Path, log_offset: int = 0) -> bool:
    target = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host.strip("[]")
    netloc = f"[{target}]" if ":" in target else target
    url = f"http://{netloc}:{port}/health"
    deadline = time.monotonic() + timeout

    def has_bind_error() -> bool:
        return "error while attempting to bind" in _log_tail(log_file, offset=log_offset)

    while time.monotonic() < deadline:
        if has_bind_error():
            _error(f"port {port} is already in use", log_file=log_file)
            return False
        if not _pid_alive(pid):
            _error("process exited", log_file=log_file)
            return False
        with suppress(OSError), urllib.request.urlopen(url, timeout=0.5) as resp:
            if '"aimocker"' in resp.read().decode("utf-8", "replace") and _pid_alive(pid):
                # 旧进程可能仍占用端口，稍等并复核子进程存活与绑定错误
                time.sleep(0.5)
                if _pid_alive(pid) and not has_bind_error():
                    click.echo(_align_status("Service ready", url))
                    return True
        time.sleep(0.2)
    _error(f"timed out waiting for readiness ({timeout:g}s)", log_file=log_file)
    return False


def _strip_data_dir_args(args: Sequence[str]) -> list[str]:
    """剔除已有的 --data-dir 参数。"""
    out: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
            continue
        opt, sep, _ = arg.partition("=")
        if opt == "--data-dir":
            if not sep:
                skip = True
            continue
        out.append(arg)
    return out


def _canonical_child_argv(argv: Sequence[str], data_dir: Path) -> list[str]:
    """统一后台子进程启动命令，并显式带上 --data-dir。"""
    rest = list(argv)
    if rest and rest[0] == sys.executable:
        rest = rest[1:]
    while rest and rest[0] in ("-m", "aimocker", "start", "--foreground"):
        rest.pop(0)
    rest = _strip_data_dir_args(rest)
    return [sys.executable, "-m", "aimocker", "start", "--foreground", "--data-dir", str(data_dir), *rest]


def _snapshot_args(child_argv: Sequence[str]) -> list[str]:
    """从规范子进程命令中提取除 host/port/data-dir 外的启动参数。"""
    rest = list(child_argv)
    if rest and rest[0] == sys.executable:
        rest = rest[1:]
    while rest and rest[0] in ("-m", "aimocker", "start", "--foreground"):
        rest.pop(0)
    return _strip_named_options(rest, {"data_dir", "host", "port"})


def _read_snapshot(port: int) -> dict[str, Any] | None:
    path = snapshot_file(port)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    args = data.get("args")
    if not (isinstance(args, list) and all(isinstance(item, str) for item in args)):
        return None
    env = data.get("env")
    if env is not None and not (
        isinstance(env, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())
    ):
        return None
    for key in ("host", "data_dir", "cwd"):
        value = data.get(key)
        if value is not None and not isinstance(value, str):
            return None
    return data


def _write_snapshot(port: int, data: dict[str, Any]) -> None:
    path = snapshot_file(port)
    path.parent.mkdir(parents=True, exist_ok=True)
    _restrict_permissions(path.parent, 0o700)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            _restrict_permissions(tmp, 0o600)
            json.dump(data, fp, ensure_ascii=False, indent=2)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp, path)
    finally:
        with suppress(OSError):
            tmp.unlink()


def _snapshot_from_active(active: dict[str, Any]) -> dict[str, Any]:
    """兼容旧 PID 文件：从其 cmdline 与元数据还原启动规格。"""
    cmdline = active.get("cmdline")
    rest = list(cmdline) if isinstance(cmdline, list) else []
    if rest and rest[0] == sys.executable:
        rest = rest[1:]
    while rest and rest[0] in ("-m", "aimocker", "start", "--foreground"):
        rest.pop(0)
    return {
        "version": 1,
        "host": active.get("host") if isinstance(active.get("host"), str) else settings.host,
        "port": active.get("port") if type(active.get("port")) is int else settings.port,
        "data_dir": active.get("data_dir") if isinstance(active.get("data_dir"), str) else "",
        "args": _strip_named_options(rest, {"data_dir", "host", "port"}),
        "env": None,
        "cwd": None,
    }


def _spawn_daemon(
    child_argv: Sequence[str],
    *,
    pid_file: Path,
    port: int,
    lock_fd: int,
    wait: float,
    env_base: dict[str, str] | None = None,
    cwd: str | None = None,
) -> None:
    child_argv = _canonical_child_argv(child_argv, data_dir())
    log_file = daemon_log_file(port)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_offset = log_file.stat().st_size if log_file.exists() else 0
    env = dict(env_base) if env_base is not None else os.environ.copy()
    snapshot_env = dict(env)
    snapshot_env.pop(_DAEMON_LOG_ENV, None)
    env[_DAEMON_LOG_ENV] = str(log_file)
    pkg_root = Path(__file__).resolve().parent.parent
    site_packages = Path(sysconfig.get_paths()["purelib"]).resolve()
    # 避免旧版 site-packages 抢占标准库
    paths = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    paths = [
        p for p in paths if (resolved := Path(p).resolve()) != site_packages and site_packages not in resolved.parents
    ]
    if pkg_root != site_packages and site_packages not in pkg_root.parents:
        paths.insert(0, str(pkg_root))
    env["PYTHONPATH"] = os.pathsep.join(paths)
    spawn_cwd = cwd if cwd and Path(cwd).is_dir() else os.getcwd()
    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.STDOUT,
        "cwd": spawn_cwd,
        "env": env,
        "close_fds": True,
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        )
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(child_argv, **popen_kwargs)

    host, actual_port = _resolve_host_port(child_argv)
    started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    _write_snapshot(
        actual_port,
        {
            "version": 1,
            "host": host,
            "port": actual_port,
            "data_dir": str(data_dir()),
            "args": _snapshot_args(child_argv),
            "env": snapshot_env,
            "cwd": spawn_cwd,
            "saved_at": started_at,
        },
    )
    _write_pid_file(
        lock_fd,
        {
            "pid": proc.pid,
            "cmdline": list(child_argv),
            "host": host,
            "port": actual_port,
            "data_dir": str(data_dir()),
            "log_file": str(log_file),
            "started_at": started_at,
        },
    )
    _echo(f"started in background (PID {proc.pid})")
    click.echo(_align_status("PID file", str(pid_file)))
    click.echo(_align_status("Log file", str(log_file)))
    click.echo(_align_status("Data dir", str(data_dir())))
    if wait > 0:
        try:
            ready = _wait_ready(proc.pid, host, actual_port, wait, log_file, log_offset)
        except BaseException:
            _cleanup_failed_daemon(proc.pid, lock_fd)
            raise
        if not ready:
            _cleanup_failed_daemon(proc.pid, lock_fd)
            return


def _cleanup_failed_daemon(pid: int, fd: int) -> None:
    """启动失败时清空 PID 文件并停止子进程，避免遗留。"""
    _clear_pid_file(fd)
    if _pid_alive(pid):
        _stop_pid(pid, timeout=2.0)


def _terminate(pid: int, *, force: bool) -> None:
    if sys.platform == "win32":
        # 脱离控制台的进程需 /F 强制结束进程树
        args = ["taskkill", "/PID", str(pid), "/T", "/F"]
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                args, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=10, check=False
            )
    else:
        with suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)


def _stop_pid(pid: int, timeout: float) -> bool:
    _terminate(pid, force=False)
    deadline = time.monotonic() + max(timeout, 0)
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.1)
    if _pid_alive(pid):
        _terminate(pid, force=True)
        time.sleep(0.2)
    return not _pid_alive(pid)


def _start(**kwargs: Any) -> None:
    """前台启动服务；-d / --daemon 时后台运行。"""
    foreground = kwargs.pop("foreground")
    daemon = kwargs.pop("daemon")
    _apply_data_dir(kwargs.pop("data_dir", None))
    wait = kwargs.pop("wait")
    force = kwargs.pop("force")

    if not daemon or foreground:
        _run_server(**kwargs)
        return

    if kwargs.get("port") is not None:
        settings.port = kwargs["port"]
    port = settings.port
    pid_path = pid_file(port)
    with _pid_lock(pid_path) as fd:
        active = _load_running(pid_path)
        if active:
            if not force:
                _already_running(active["pid"], "use --force to restart or run aimocker stop")
                return
            if not _stop_pid(active["pid"], _TIMEOUT_OPTION.default):
                _error(f"failed to stop previous process (PID {active['pid']})")
                return
            _clear_pid_file(fd)
            time.sleep(0.3)  # 等待端口释放

        child_argv = [sys.executable, "-m", "aimocker", "start", "--foreground", *_forwarded_server_args(_CURRENT_ARGS)]
        _spawn_daemon(
            child_argv,
            pid_file=pid_path,
            port=port,
            lock_fd=fd,
            wait=wait,
        )


def _stop(timeout: float, port: int | None) -> None:
    """停止后台服务。"""
    target_port = port or settings.port
    pid_path = pid_file(target_port)
    with _pid_lock(pid_path) as fd:
        data = _load_running(pid_path)
        if data is None:
            _not_running(pid_path)
            return
        pid = data["pid"]
        if not _stop_pid(pid, timeout):
            _error(f"process {pid} did not exit within {timeout:g}s")
            click.echo(_align_status("PID file", f"{pid_path} (kept, please inspect manually)"), err=True)
            return
        _clear_pid_file(fd)
        _echo(f"stopped (PID {pid})")


def _restart(**kwargs: Any) -> None:
    """重启后台服务；显式参数按项覆盖上次启动规格，未传项沿用快照。"""
    explicit_dir = kwargs.pop("data_dir", None)
    update_env = kwargs.pop("update_env", False)
    wait = kwargs.pop("wait")
    timeout = kwargs.pop("timeout")
    explicit_port = kwargs.get("port") if _has_arg("--port") else None
    target_port = explicit_port or settings.port
    pid_path = pid_file(target_port)

    with _pid_lock(pid_path) as fd:
        active = _load_running(pid_path)
        saved = _read_snapshot(target_port)
        if saved is None and active:
            saved = _snapshot_from_active(active)
        if active and not _stop_pid(active["pid"], timeout):
            _error(f"failed to stop previous process (PID {active['pid']}), restart cancelled")
            return
        if active:
            _clear_pid_file(fd)
            time.sleep(0.3)  # 等待端口释放

        items = _server_arg_items(_forwarded_server_args(_CURRENT_ARGS))
        override_names = {name for name, _ in items if name not in (None, "port", "host", "data_dir")}
        override_tokens = [token for name, tokens in items if name in override_names for token in tokens]
        saved_args = saved.get("args", []) if saved else []
        merged_args = [
            token for name, tokens in _server_arg_items(saved_args) if name not in override_names for token in tokens
        ] + override_tokens

        explicit_host = kwargs.get("host")
        if explicit_host is not None:
            host = explicit_host
        elif saved and isinstance(saved.get("host"), str):
            host = saved["host"]
        else:
            host = settings.host

        if explicit_dir is not None:
            _apply_data_dir(explicit_dir)
        elif saved and saved.get("data_dir"):
            _apply_data_dir(saved["data_dir"])

        saved_env = saved.get("env") if saved else None
        env_base = saved_env if isinstance(saved_env, dict) and not update_env else None
        cwd = saved.get("cwd") if saved else None

        child_argv = [
            sys.executable,
            "-m",
            "aimocker",
            "start",
            "--foreground",
            "--host",
            host,
            "--port",
            str(target_port),
            *merged_args,
        ]
        _spawn_daemon(
            child_argv,
            pid_file=pid_path,
            port=target_port,
            lock_fd=fd,
            wait=wait,
            env_base=env_base,
            cwd=cwd,
        )


def _status(port: int | None) -> None:
    """查看后台服务状态。"""
    target_port = port or settings.port
    pid_path = pid_file(target_port)
    with _pid_lock(pid_path):
        data = _load_running(pid_path)
    if data is None:
        _not_running(pid_path)
        return
    saved_dir = str(data.get("data_dir") or DEFAULT_DATA_DIR)
    saved_log = data.get("log_file") or str(
        Path(saved_dir) / str(data.get("port", target_port)) / "logs" / "aimocker.log"
    )
    _echo(f"running (PID {data['pid']})")
    click.echo(_align_status("Address", f"http://{data.get('host', settings.host)}:{data.get('port', target_port)}"))
    click.echo(_align_status("Started", _format_time(data.get("started_at", "-"))))
    click.echo(_align_status("PID file", str(pid_path)))
    click.echo(_align_status("Log file", saved_log))
    click.echo(_align_status("Data dir", saved_dir))


start_command = click.Command(
    name="start",
    callback=_start,
    params=[*_SERVER_PARAMS, *_START_OPTIONS],
    help="Start the aimocker service in the foreground (default; use -d / --daemon for background). "
    "Extra uvicorn options are forwarded; see aimocker --help.",
)
stop_command = click.Command(
    name="stop",
    callback=_stop,
    params=[_PORT_OPTION, _TIMEOUT_OPTION],
    help="Stop the background aimocker service.",
)
restart_command = click.Command(
    name="restart",
    callback=_restart,
    params=[*_SERVER_PARAMS, *_RESTART_OPTIONS],
    help="Restart the background service; reuses the saved startup spec and overrides only the options passed on the "
    "command line (launch environment and working directory are preserved; --update-env refreshes the environment). "
    "Extra uvicorn options are forwarded; see aimocker --help.",
)
status_command = click.Command(
    name="status",
    callback=_status,
    params=[_PORT_OPTION],
    help="Show the status of the background aimocker service.",
)
cli.add_command(start_command)
cli.add_command(stop_command)
cli.add_command(restart_command)
cli.add_command(status_command)


def main(argv: Sequence[str] | None = None) -> None:
    """控制台入口。"""
    global _CURRENT_ARGS
    args = list(argv) if argv is not None else sys.argv[1:]
    _CURRENT_ARGS = args
    cli(args=args, prog_name="aimocker")
