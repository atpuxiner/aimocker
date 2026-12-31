"""PID 文件与跨平台锁的单元测试"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from aimocker import cli


def test_read_pid_file_rejects_invalid(tmp_path: Path) -> None:
    pid_file = tmp_path / "aimocker.pid"
    for raw in (
        "{bad json",
        "[]",
        '{"pid": "123"}',
        '{"pid": true}',
        '{"pid": 0}',
        '{"pid": -1}',
        '{"pid": 123, "cmdline": "not a list"}',
    ):
        pid_file.write_text(raw, encoding="utf-8")
        assert cli._read_pid_file(pid_file) is None, raw
    pid_file.write_text(' {"pid": 123, "cmdline": ["python", "-m", "aimocker"]}', encoding="utf-8")
    data = cli._read_pid_file(pid_file)
    assert data is not None and data["pid"] == 123
    pid_file.unlink()
    assert cli._read_pid_file(pid_file) is None


def test_load_running_readonly_on_corrupt(tmp_path: Path) -> None:
    pid_file = tmp_path / "aimocker.pid"
    pid_file.write_text("not json", encoding="utf-8")
    assert cli._load_running(pid_file) is None
    assert pid_file.exists()


def test_load_running_checks_stale_and_reused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pid_file = tmp_path / "aimocker.pid"
    pid_file.write_text(json.dumps({"pid": 424242, "cmdline": ["python", "-m", "aimocker"]}), encoding="utf-8")

    monkeypatch.setattr(cli, "_pid_alive", lambda pid: False)
    assert cli._load_running(pid_file) is None
    assert pid_file.exists()

    pid_file.write_text(json.dumps({"pid": 424242, "cmdline": ["python", "-m", "aimocker"]}), encoding="utf-8")
    monkeypatch.setattr(cli, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(cli, "_cmdline", lambda pid: "C:\\Windows\\System32\\svchost.exe")
    assert cli._load_running(pid_file) is None
    assert pid_file.exists()

    monkeypatch.setattr(cli, "_cmdline", lambda pid: "python.exe -m aimocker start --foreground")
    assert cli._load_running(pid_file) is not None


def test_pid_alive_current_and_nonexistent() -> None:
    assert cli._pid_alive(os.getpid()) is True
    assert cli._pid_alive(2**30) is False


def test_pid_lock_serializes_processes(tmp_path: Path) -> None:
    pid_path = tmp_path / "aimocker.pid"
    popen_kwargs: dict[str, object] = {"text": True}
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys, time; from pathlib import Path; from aimocker import cli; "
            "cm = cli._pid_lock(Path(sys.argv[1]), timeout=1); cm.__enter__(); "
            "print('LOCKED', flush=True); time.sleep(1.0); cm.__exit__(None, None, None)",
            str(pid_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **popen_kwargs,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "LOCKED"
        start = time.monotonic()
        with cli._pid_lock(pid_path, timeout=3):
            elapsed = time.monotonic() - start
        assert elapsed >= 0.4, f"锁未生效：{elapsed:.2f}s"
    finally:
        holder.terminate()
        holder.wait(timeout=5)


def test_pid_lock_per_port_and_pid_file_write(tmp_path: Path) -> None:
    pid_a, pid_b = tmp_path / "8900" / "aimocker.pid", tmp_path / "8901" / "aimocker.pid"
    with cli._pid_lock(pid_a) as fd_a, cli._pid_lock(pid_b) as fd_b:
        assert fd_a != fd_b
        cli._write_pid_file(fd_a, {"pid": 123})
        assert cli._read_pid_file(pid_a) == {"pid": 123}
        cli._clear_pid_file(fd_a)
        assert cli._read_pid_file(pid_a) is None
        assert pid_a.exists()


def test_media_rel_path_is_flat(tmp_path: Path) -> None:
    from aimocker.utils import media_file_path, media_rel_path

    rel = media_rel_path("img", "png")
    assert "/" not in rel and "\\" not in rel
    assert rel.startswith("img_") and rel.endswith(".png")
    path = media_file_path(str(tmp_path), rel)
    assert Path(path) == tmp_path / rel
    assert tmp_path.is_dir()


def test_settings_reads_env_aimocker_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from aimocker.config import Settings

    for key in list(os.environ):
        if key.startswith("AIMOCKER_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("AIMOCKER_PORT=1111\nAIMOCKER_API_KEY=sk-old\n", encoding="utf-8")
    (tmp_path / ".env.aimocker").write_text(
        'AIMOCKER_PORT=2222\nAIMOCKER_IMAGE_CONFIG={"width": 64}\n', encoding="utf-8"
    )
    s = Settings()
    assert s.port == 2222
    assert s.api_key == ""
    assert s.image_config.width == 64
    assert (s.cache_limit, s.media_limit) == (200, 2000)
    monkeypatch.setenv("AIMOCKER_PORT", "3333")
    monkeypatch.setenv("AIMOCKER_CACHE_LIMIT", "180")
    monkeypatch.setenv("AIMOCKER_MEDIA_LIMIT", "600")
    s2 = Settings()
    assert (s2.port, s2.cache_limit, s2.media_limit) == (3333, 180, 600)


def test_run_server_cli_overrides_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from aimocker import cli
    from aimocker.config import settings

    captured: dict[str, object] = {}
    monkeypatch.setattr(cli, "init_logger", lambda **_: None)
    monkeypatch.setattr(cli, "uvicorn_run", lambda app, **kw: captured.update(kw))
    for name, value in (
        ("host", "1.1.1.1"),
        ("port", 1111),
        ("api_key", "sk-env"),
        ("disable_docs", False),
        ("log_level", "INFO"),
        ("data_dir", ""),
        ("cache_limit", 200),
        ("media_limit", 2000),
    ):
        monkeypatch.setattr(settings, name, value)
    snapshot = dict(os.environ)
    try:
        cli._run_server(
            api_key="sk-cli",
            disable_docs=True,
            host="127.0.0.1",
            port=2222,
            log_level="debug",
            cache_limit=150,
            media_limit=500,
            text_config='{"chars": 12}',
            image_config=None,
            audio_config=None,
            video_config=None,
        )
    finally:
        os.environ.clear()
        os.environ.update(snapshot)
    assert (settings.host, settings.port, settings.api_key) == ("127.0.0.1", 2222, "sk-cli")
    assert settings.disable_docs is True and settings.log_level == "DEBUG"
    assert (settings.cache_limit, settings.media_limit) == (150, 500)
    assert settings.text_config.chars == 12
    assert (captured["host"], captured["port"], captured["log_level"]) == ("127.0.0.1", 2222, "debug")


def test_limit_range_constraints(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from click.testing import CliRunner
    from pydantic import ValidationError

    from aimocker.config import MAX_CACHE_LIMIT, MAX_MEDIA_LIMIT, MIN_CACHE_LIMIT, MIN_MEDIA_LIMIT, Settings

    for key in list(os.environ):
        if key.startswith("AIMOCKER_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    low = Settings(cache_limit=MIN_CACHE_LIMIT, media_limit=MIN_MEDIA_LIMIT)
    assert (low.cache_limit, low.media_limit) == (100, 100)
    high = Settings(cache_limit=MAX_CACHE_LIMIT, media_limit=MAX_MEDIA_LIMIT)
    assert (high.cache_limit, high.media_limit) == (10_000, 10_000)
    for kwargs in (
        {"cache_limit": 0},
        {"cache_limit": MIN_CACHE_LIMIT - 1},
        {"media_limit": 0},
        {"media_limit": MIN_MEDIA_LIMIT - 1},
        {"cache_limit": MAX_CACHE_LIMIT + 1},
        {"media_limit": MAX_MEDIA_LIMIT + 1},
    ):
        with pytest.raises(ValidationError):
            Settings(**kwargs)
    options = {opt.name: opt for opt in cli._SERVER_PARAMS}
    assert (options["cache_limit"].type.min, options["cache_limit"].type.max) == (MIN_CACHE_LIMIT, MAX_CACHE_LIMIT)
    assert (options["media_limit"].type.min, options["media_limit"].type.max) == (MIN_MEDIA_LIMIT, MAX_MEDIA_LIMIT)
    runner = CliRunner()
    for args in (
        ["start", "--cache-limit", "0"],
        ["start", "--cache-limit", "10001"],
        ["start", "--media-limit", "99"],
        ["start", "--media-limit", "10001"],
    ):
        result = runner.invoke(cli.cli, args)
        assert result.exit_code != 0, args


def test_instance_paths_are_port_scoped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from aimocker import config

    root = tmp_path / "default"
    data = tmp_path / "data"
    monkeypatch.setattr(config, "DEFAULT_DATA_DIR", root)
    monkeypatch.setattr(config.settings, "data_dir", str(data))
    monkeypatch.setattr(config.settings, "port", 8900)
    assert config.instance_dir() == data / "8900"
    assert config.pid_file() == root / "8900" / "aimocker.pid"
    assert config.pid_file(8902) == root / "8902" / "aimocker.pid"
    assert config.snapshot_file() == root / "8900" / "aimocker.state.json"
    assert config.snapshot_file(8902) == root / "8902" / "aimocker.state.json"
    assert config.log_dir(8901) == data / "8901" / "logs"
    assert config.daemon_log_file(8901) == data / "8901" / "logs" / "aimocker.log"
    assert config.media_dir() == data / "8900" / "media"
    assert config.media_dir(8901) == data / "8901" / "media"
    assert config.app_db() == data / "8900" / "aimocker.db"
    assert config.app_db(8901) == data / "8901" / "aimocker.db"


def test_snapshot_args_excludes_locator_fields() -> None:
    argv = [
        sys.executable,
        "-m",
        "aimocker",
        "start",
        "--foreground",
        "--data-dir",
        "D",
        "--host",
        "127.0.0.1",
        "--port",
        "8901",
        "--workers",
        "2",
        "--image-config",
        '{"format": "jpg"}',
    ]
    assert cli._snapshot_args(argv) == ["--workers", "2", "--image-config", '{"format": "jpg"}']


def test_snapshot_roundtrip_and_validation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from aimocker import config

    monkeypatch.setattr(config, "DEFAULT_DATA_DIR", tmp_path)
    data = {
        "version": 1,
        "host": "127.0.0.1",
        "port": 8901,
        "data_dir": str(tmp_path),
        "args": ["--workers", "2"],
        "env": {"A": "1"},
        "cwd": str(tmp_path),
    }
    cli._write_snapshot(8901, data)
    assert cli._read_snapshot(8901) == data
    path = config.snapshot_file(8901)
    for raw in ("{bad", "[]", '{"args": "no"}', '{"args": [], "env": {"A": 1}}', '{"args": [], "host": 1}'):
        path.write_text(raw, encoding="utf-8")
        assert cli._read_snapshot(8901) is None, raw
    path.unlink()
    assert cli._read_snapshot(8901) is None


def test_restart_merges_saved_spec_and_overrides(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from aimocker import config

    monkeypatch.setattr(config, "DEFAULT_DATA_DIR", tmp_path / "default")
    monkeypatch.setattr(config.settings, "port", 8900)
    monkeypatch.setattr(config.settings, "host", "0.0.0.0")
    monkeypatch.setattr(config.settings, "data_dir", "")
    saved_dir = str(tmp_path / "data")
    saved_cwd = tmp_path / "work"
    saved_cwd.mkdir()
    saved_env = {"AIMOCKER_IMAGE_CONFIG": '{"width": 64}', "AIMOCKER_TEST_ENV": "old"}
    cli._write_snapshot(
        8900,
        {
            "version": 1,
            "host": "127.0.0.1",
            "port": 8900,
            "data_dir": saved_dir,
            "args": ["--image-config", '{"format": "webp"}', "--workers", "2", "--cache-limit", "150"],
            "env": saved_env,
            "cwd": str(saved_cwd),
        },
    )
    captured: list[dict[str, object]] = []

    def fake_spawn(child_argv: object, **kwargs: object) -> None:
        captured.append({"argv": list(child_argv), **kwargs})  # type: ignore[arg-type]

    monkeypatch.setattr(cli, "_spawn_daemon", fake_spawn)
    monkeypatch.setattr(cli, "_load_running", lambda path: None)

    monkeypatch.setattr(cli, "_CURRENT_ARGS", ["restart", "--port", "8900"])
    cli._restart(port=8900, host=None, data_dir=None, wait=0, timeout=1, update_env=False)
    first = captured[-1]
    argv = first["argv"]
    assert isinstance(argv, list)
    assert argv[argv.index("--host") + 1] == "127.0.0.1"
    assert argv[argv.index("--port") + 1] == "8900"
    assert argv.count("--port") == 1
    assert '{"format": "webp"}' in argv and "2" in argv and "150" in argv
    assert first["env_base"] == saved_env
    assert first["cwd"] == str(saved_cwd)
    assert config.settings.data_dir == saved_dir

    monkeypatch.setattr(
        cli,
        "_CURRENT_ARGS",
        [
            "restart",
            "--port",
            "8900",
            "--host",
            "0.0.0.0",
            "--image-config",
            '{"format": "jpg"}',
            "--media-limit",
            "500",
        ],
    )
    cli._restart(port=8900, host="0.0.0.0", data_dir=None, wait=0, timeout=1, update_env=False)
    argv = captured[-1]["argv"]
    assert isinstance(argv, list)
    assert argv[argv.index("--host") + 1] == "0.0.0.0"
    assert argv.count("--image-config") == 1
    assert '{"format": "jpg"}' in argv and '{"format": "webp"}' not in argv
    assert "--workers" in argv and "--cache-limit" in argv
    assert argv[argv.index("--media-limit") + 1] == "500"

    new_dir = str(tmp_path / "newdata")
    monkeypatch.setattr(cli, "_CURRENT_ARGS", ["restart", "--port", "8900", "--update-env", "--data-dir", new_dir])
    monkeypatch.setenv("AIMOCKER_TEST_ENV", "new")
    cli._restart(port=8900, host=None, data_dir=new_dir, wait=0, timeout=1, update_env=True)
    assert captured[-1]["env_base"] is None
    assert config.settings.data_dir == new_dir


def test_spawn_daemon_writes_snapshot(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from aimocker import config

    monkeypatch.setattr(config, "DEFAULT_DATA_DIR", tmp_path / "default")
    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path / "data"))
    monkeypatch.setattr(config.settings, "port", 8902)
    monkeypatch.setenv("AIMOCKER_TEST_ENV", "launched")

    class FakeProc:
        pid = 43210

    monkeypatch.setattr(cli.subprocess, "Popen", lambda *args, **kwargs: FakeProc())
    pid_path = config.pid_file(8902)
    with cli._pid_lock(pid_path) as fd:
        cli._spawn_daemon(
            [sys.executable, "-m", "aimocker", "start", "--foreground", "--port", "8902", "--workers", "2"],
            pid_file=pid_path,
            port=8902,
            lock_fd=fd,
            wait=0,
        )
    snapshot = cli._read_snapshot(8902)
    assert snapshot is not None
    assert snapshot["port"] == 8902
    assert snapshot["host"] == config.settings.host
    assert snapshot["data_dir"] == str(config.data_dir())
    assert snapshot["args"] == ["--workers", "2"]
    assert snapshot["env"]["AIMOCKER_TEST_ENV"] == "launched"
    assert "AIMOCKER_DAEMON_LOG" not in snapshot["env"]
    assert snapshot["cwd"] == os.getcwd()


def test_state_files_have_private_permissions(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """POSIX 下 PID 文件与启动快照仅当前用户可读写，实例目录仅当前用户可进入。"""
    import stat

    if sys.platform == "win32":
        pytest.skip("POSIX permissions only")
    from aimocker import config

    monkeypatch.setattr(config, "DEFAULT_DATA_DIR", tmp_path / "default")
    cli._write_snapshot(8900, {"version": 1, "args": [], "env": {"AIMOCKER_TEST": "1"}})
    pid_path = config.pid_file(8900)
    with cli._pid_lock(pid_path) as fd:
        cli._write_pid_file(fd, {"pid": 123})
    snapshot_path = config.snapshot_file(8900)
    assert stat.S_IMODE(snapshot_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(pid_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(snapshot_path.parent.stat().st_mode) == 0o700

    # 旧版本遗留的宽松权限在下次管理操作/写快照时会被收紧
    old_dir = config.pid_file(8901).parent
    old_dir.mkdir(parents=True)
    os.chmod(old_dir, 0o755)
    old_pid = config.pid_file(8901)
    old_pid.write_text("", encoding="utf-8")
    os.chmod(old_pid, 0o644)
    old_snapshot = config.snapshot_file(8901)
    old_snapshot.write_text('{"version": 1, "args": []}', encoding="utf-8")
    os.chmod(old_snapshot, 0o644)
    with cli._pid_lock(old_pid):
        pass
    cli._write_snapshot(8901, {"version": 1, "args": []})
    assert stat.S_IMODE(old_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(old_pid.stat().st_mode) == 0o600
    assert stat.S_IMODE(old_snapshot.stat().st_mode) == 0o600


def test_rotating_file_stream_rotates_and_caps_backups(tmp_path: Path) -> None:
    path = tmp_path / "aimocker.log"
    stream = cli._RotatingFileStream(path, max_bytes=10, backup_count=2)
    for chunk in ("12345", "67890", "abcde", "fghij", "12345"):
        stream.write(chunk)
    stream.close()
    assert path.read_text(encoding="utf-8") == "12345"
    assert (tmp_path / "aimocker.log.1").read_text(encoding="utf-8") == "abcdefghij"
    assert (tmp_path / "aimocker.log.2").read_text(encoding="utf-8") == "1234567890"
    assert not (tmp_path / "aimocker.log.3").exists()
