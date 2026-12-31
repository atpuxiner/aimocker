"""生成结果磁盘缓存"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
import threading
import time
from contextlib import suppress
from pathlib import Path

from aimocker.config import DEFAULT_CACHE_LIMIT, cache_dir

CACHE_VERSION = 1
_LOCK = threading.Lock()
_TMP_PREFIX = ".tmp-"
_TMP_MAX_AGE_NS = 3600 * 10**9


def cache_key(*parts: object) -> str:
    """按生成参数计算稳定缓存键；内置版本号，生成逻辑变更时可整体失效。"""
    raw = json.dumps([CACHE_VERSION, *parts], ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


class MediaCache:
    """固定在默认数据目录下的磁盘 LRU 缓存；每类达到上限时删除最旧一半。"""

    def __init__(self, limit: int = DEFAULT_CACHE_LIMIT) -> None:
        self.root = cache_dir()
        self.limit = limit

    def _path(self, kind: str, key: str, ext: str) -> Path:
        return self.root / kind / f"{key}.{ext}"

    def get_bytes(self, kind: str, key: str, ext: str) -> bytes | None:
        """读取缓存字节，命中时刷新访问时间；空文件视为损坏并移除。"""
        with _LOCK:
            path = self._path(kind, key, ext)
            try:
                data = path.read_bytes()
            except OSError:
                return None
            if not data:
                with suppress(OSError):
                    path.unlink()
                return None
            self._touch(path)
            return data

    def get_file(self, kind: str, key: str, ext: str, dest: str | Path) -> bool:
        """复制缓存文件到目标路径，命中时刷新访问时间；空文件视为损坏并移除。"""
        with _LOCK:
            src = self._path(kind, key, ext)
            try:
                if src.stat().st_size == 0:
                    with suppress(OSError):
                        src.unlink()
                    return False
                shutil.copyfile(src, dest)
            except OSError:
                return False
            self._touch(src)
            return True

    def put_bytes(self, kind: str, key: str, ext: str, data: bytes) -> None:
        """原子写入字节缓存，达到上限时淘汰该类型最久未使用的一半条目。"""
        with _LOCK:
            try:
                self._write_atomic(self._path(kind, key, ext), data)
                self._trim(kind)
            except OSError:
                return

    def put_file(self, kind: str, key: str, ext: str, src: str | Path) -> None:
        """原子写入文件缓存，达到上限时淘汰该类型最久未使用的一半条目。"""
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

    def trim_all(self) -> None:
        """清理所有类型缓存目录中过期的临时文件与超出上限的条目（服务启动时调用）。"""
        with _LOCK:
            try:
                with os.scandir(self.root) as entries:
                    kinds = [entry.name for entry in entries if entry.is_dir()]
            except OSError:
                return
            for kind in kinds:
                self._trim(kind)

    def _trim(self, kind: str) -> None:
        """清理过期临时文件；条目达到上限时按最近访问时间删除最旧一半。"""
        now = time.time_ns()
        base = self.root / kind
        try:
            names = os.listdir(base)
        except OSError:
            return
        cache_names: list[str] = []
        for name in names:
            if name.startswith(_TMP_PREFIX):
                path = base / name
                with suppress(OSError):
                    if path.is_file() and now - path.stat().st_mtime_ns > _TMP_MAX_AGE_NS:
                        path.unlink()
            else:
                cache_names.append(name)
        if self.limit <= 0 or len(cache_names) < self.limit:
            return
        stats: list[tuple[int, str]] = []
        for name in cache_names:
            path = base / name
            with suppress(OSError):
                st = path.stat()
                if stat.S_ISREG(st.st_mode):
                    stats.append((st.st_mtime_ns, str(path)))
        keep = (self.limit + 1) // 2
        overflow = len(stats) - keep
        if overflow <= 0:
            return
        stats.sort(key=lambda item: item[0])
        for _, path in stats[:overflow]:
            with suppress(OSError):
                os.unlink(path)
