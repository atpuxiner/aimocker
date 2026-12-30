"""生成结果磁盘缓存"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import threading
import time
from contextlib import suppress
from pathlib import Path

from aimocker.config import cache_dir

CACHE_LIMIT = 100  # 每种媒体类型（video / audio）各自的上限
CACHE_VERSION = 1
_LOCK = threading.Lock()
_TMP_PREFIX = ".tmp-"
_TMP_MAX_AGE_NS = 3600 * 10**9


def cache_key(*parts: object) -> str:
    """按生成参数计算稳定缓存键；内置版本号，生成逻辑变更时可整体失效。"""
    raw = json.dumps([CACHE_VERSION, *parts], ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


class MediaCache:
    """固定在默认数据目录下的磁盘 LRU 缓存，音视频各自限 100 条。"""

    def __init__(self) -> None:
        self.root = cache_dir()

    def _path(self, kind: str, key: str, ext: str) -> Path:
        return self.root / kind / f"{key}.{ext}"

    def get_bytes(self, kind: str, key: str, ext: str) -> bytes | None:
        """读取缓存字节，命中时刷新访问时间。"""
        with _LOCK:
            path = self._path(kind, key, ext)
            try:
                data = path.read_bytes()
            except OSError:
                return None
            self._touch(path)
            return data

    def get_file(self, kind: str, key: str, ext: str, dest: str | Path) -> bool:
        """复制缓存文件到目标路径，命中时刷新访问时间。"""
        with _LOCK:
            src = self._path(kind, key, ext)
            try:
                shutil.copyfile(src, dest)
            except OSError:
                return False
            self._touch(src)
            return True

    def put_bytes(self, kind: str, key: str, ext: str, data: bytes) -> None:
        """原子写入字节缓存，超限时淘汰该类型最久未使用的条目。"""
        with _LOCK:
            try:
                self._write_atomic(self._path(kind, key, ext), data)
                self._trim(kind)
            except OSError:
                return

    def put_file(self, kind: str, key: str, ext: str, src: str | Path) -> None:
        """原子写入文件缓存，超限时淘汰该类型最久未使用的条目。"""
        with _LOCK:
            try:
                self._write_atomic(self._path(kind, key, ext), src)
                self._trim(kind)
            except OSError:
                return

    @staticmethod
    def _write_atomic(target: Path, source: bytes | str | Path) -> None:
        """写入同目录临时文件后原子替换，避免并发读到半成品。"""
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=_TMP_PREFIX, dir=str(target.parent))
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as dst:
                if isinstance(source, bytes):
                    dst.write(source)
                else:
                    with open(source, "rb") as src:
                        shutil.copyfileobj(src, dst)
            os.replace(tmp, target)
        finally:
            with suppress(OSError):
                tmp.unlink()

    @staticmethod
    def _touch(path: Path) -> None:
        now = time.time_ns()
        with suppress(OSError):
            os.utime(path, ns=(now, now))

    def _trim(self, kind: str) -> None:
        """按最近访问时间保留该类型最近 CACHE_LIMIT 条，并清理过期临时文件。"""
        now = time.time_ns()
        entries: list[tuple[int, Path]] = []
        for path in (self.root / kind).rglob("*"):
            with suppress(OSError):
                if not path.is_file():
                    continue
                mtime = path.stat().st_mtime_ns
                if path.name.startswith(_TMP_PREFIX):
                    if now - mtime > _TMP_MAX_AGE_NS:
                        path.unlink()
                    continue
                entries.append((mtime, path))
        overflow = len(entries) - CACHE_LIMIT
        if overflow <= 0:
            return
        entries.sort(key=lambda item: item[0])
        for _, path in entries[:overflow]:
            with suppress(OSError):
                path.unlink()
