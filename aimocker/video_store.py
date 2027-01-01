"""视频任务 SQLite 持久化"""

from __future__ import annotations

import copy
import json
import os
import sqlite3
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

from aimocker.logging import logger

_UNFINISHED = frozenset({"queued", "in_progress"})
_ACTIVE_JOB_IDS: set[str] = set()
_ACTIVE_LOCK = threading.Lock()
_STILL_ACTIVE = 259


def _pid_alive(pid: int) -> bool:
    """判断进程是否存活，用于区分仍在生成的任务与重启遗留任务。"""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == _STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    if sys.platform.startswith("linux"):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="ignore")
            if stat.rsplit(")", 1)[1].split()[0] == "Z":
                return False
        except (OSError, IndexError):
            pass
    return True


def mark_job_active(job_id: str) -> None:
    """登记当前进程正在生成的任务。"""
    with _ACTIVE_LOCK:
        _ACTIVE_JOB_IDS.add(job_id)


def unmark_job_active(job_id: str) -> None:
    """移除已完成或中止的任务登记。"""
    with _ACTIVE_LOCK:
        _ACTIVE_JOB_IDS.discard(job_id)


def _is_job_active(job_id: str) -> bool:
    with _ACTIVE_LOCK:
        return job_id in _ACTIVE_JOB_IDS


class VideoJobStore:
    """视频任务存储：SQLite 持久化，不可用时自动降级为内存字典。"""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._opened = False
        self._memory: dict[str, dict[str, Any]] = {}

    def _connect(self) -> sqlite3.Connection | None:
        """懒连接数据库；首次失败后固定使用内存存储。调用方需持有锁。"""
        if self._opened:
            return self._conn
        self._opened = True
        last_exc: Exception | None = None
        for attempt in range(5):
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(str(self._path), timeout=5.0, check_same_thread=False, isolation_level=None)
                try:
                    conn.execute("PRAGMA busy_timeout=5000")
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.execute("PRAGMA synchronous=NORMAL")
                    conn.execute(
                        "CREATE TABLE IF NOT EXISTS video_jobs ("
                        "id TEXT PRIMARY KEY, created_at INTEGER NOT NULL, data TEXT NOT NULL)"
                    )
                except sqlite3.Error:
                    conn.close()
                    raise
                self._conn = conn
                return conn
            except (OSError, sqlite3.Error) as exc:
                last_exc = exc
                if attempt < 4:
                    time.sleep(0.05 * (attempt + 1))
        logger.warning("video job store unavailable, fallback to memory: %s", last_exc)
        self._conn = None
        return None

    @staticmethod
    def _dumps(job: dict[str, Any]) -> str:
        return json.dumps(job, ensure_ascii=False, separators=(",", ":"), default=str)

    def add(self, job: dict[str, Any]) -> None:
        """新增任务记录。"""
        with self._lock:
            conn = self._connect()
            if conn is None:
                self._memory[str(job["id"])] = copy.deepcopy(job)
                return
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO video_jobs(id, created_at, data) VALUES(?,?,?)",
                    (str(job["id"]), int(job.get("created_at") or time.time()), self._dumps(job)),
                )
            except sqlite3.Error as exc:
                logger.warning("video job insert failed: %s", exc)

    def update(self, job: dict[str, Any]) -> bool:
        """更新已存在任务；返回 False 表示记录已被删除（数据库异常时返回 True 避免误清理）。"""
        with self._lock:
            conn = self._connect()
            job_id = str(job["id"])
            if conn is None:
                if job_id not in self._memory:
                    return False
                self._memory[job_id] = copy.deepcopy(job)
                return True
            try:
                cur = conn.execute("UPDATE video_jobs SET data=? WHERE id=?", (self._dumps(job), job_id))
                return cur.rowcount > 0
            except sqlite3.Error as exc:
                logger.warning("video job update failed: %s", exc)
                return True

    def get(self, job_id: str) -> dict[str, Any] | None:
        """按 ID 读取任务。"""
        with self._lock:
            conn = self._connect()
            if conn is None:
                job = self._memory.get(job_id)
                return copy.deepcopy(job) if job is not None else None
            try:
                row = conn.execute("SELECT data FROM video_jobs WHERE id=?", (job_id,)).fetchone()
            except sqlite3.Error as exc:
                logger.warning("video job read failed: %s", exc)
                return None
            if row is None:
                return None
            try:
                return json.loads(row[0])
            except (TypeError, ValueError):
                return None

    def exists(self, job_id: str) -> bool:
        """判断任务是否仍存在（用于后台生成轮询取消，避免每次解析完整 JSON）。"""
        with self._lock:
            conn = self._connect()
            if conn is None:
                return job_id in self._memory
            try:
                row = conn.execute("SELECT 1 FROM video_jobs WHERE id=? LIMIT 1", (job_id,)).fetchone()
            except sqlite3.Error as exc:
                logger.warning("video job exists failed: %s", exc)
                return True
            return row is not None

    def list(self, limit: int) -> list[dict[str, Any]]:
        """按创建顺序返回最近 limit 条任务。"""
        with self._lock:
            conn = self._connect()
            if conn is None:
                return copy.deepcopy(list(self._memory.values())[-limit:])
            try:
                rows = conn.execute("SELECT data FROM video_jobs ORDER BY rowid DESC LIMIT ?", (int(limit),)).fetchall()
            except sqlite3.Error as exc:
                logger.warning("video job list failed: %s", exc)
                return []
            jobs: list[dict[str, Any]] = []
            for (raw,) in reversed(rows):
                try:
                    jobs.append(json.loads(raw))
                except (TypeError, ValueError):
                    continue
            return jobs

    def all(self) -> list[dict[str, Any]]:
        """按创建顺序返回全部任务（启动恢复用）。"""
        with self._lock:
            conn = self._connect()
            if conn is None:
                return copy.deepcopy(list(self._memory.values()))
            try:
                rows = conn.execute("SELECT data FROM video_jobs ORDER BY rowid ASC").fetchall()
            except sqlite3.Error as exc:
                logger.warning("video job load failed: %s", exc)
                return []
            jobs: list[dict[str, Any]] = []
            for (raw,) in rows:
                try:
                    jobs.append(json.loads(raw))
                except (TypeError, ValueError):
                    continue
            return jobs

    def delete(self, job_id: str) -> dict[str, Any] | None:
        """删除任务并返回原任务，不存在返回 None。"""
        with self._lock:
            conn = self._connect()
            if conn is None:
                job = self._memory.pop(job_id, None)
                return copy.deepcopy(job) if job is not None else None
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    row = conn.execute("SELECT data FROM video_jobs WHERE id=?", (job_id,)).fetchone()
                    if row is None:
                        conn.execute("ROLLBACK")
                        return None
                    conn.execute("DELETE FROM video_jobs WHERE id=?", (job_id,))
                    conn.execute("COMMIT")
                except sqlite3.Error:
                    with suppress(sqlite3.Error):
                        conn.execute("ROLLBACK")
                    raise
            except sqlite3.Error as exc:
                logger.warning("video job delete failed: %s", exc)
                return None
            try:
                job = json.loads(row[0])
            except (TypeError, ValueError):
                return {}
            return job if isinstance(job, dict) else {}

    def close(self) -> None:
        """关闭数据库连接。"""
        with self._lock:
            if self._conn is not None:
                with suppress(sqlite3.Error):
                    self._conn.close()
                self._conn = None
                self._opened = False


def job_media_missing(job: dict[str, Any], media_root: str | Path) -> bool:
    """判断已完成任务关联的媒体文件是否已缺失。"""
    rel = str(job.get("rel") or "")
    return not rel or not (Path(media_root) / rel).is_file()


def prune_completed_jobs(db_path: str | Path, media_root: str | Path) -> int:
    """清理已完成但媒体文件缺失的任务记录，返回删除数量（媒体裁剪后运行时同步）。"""
    path = Path(db_path)
    if not path.exists():
        return 0
    store = VideoJobStore(path)
    removed = 0
    try:
        for job in store.all():
            if job.get("status") != "completed" or not job_media_missing(job, media_root):
                continue
            job_id = str(job.get("id") or "")
            if job_id and store.delete(job_id) is not None:
                removed += 1
    finally:
        store.close()
    return removed


def recover_jobs(db_path: str | Path, media_root: str | Path) -> None:
    """启动恢复：中断任务标记失败并清半成品；已完成但媒体缺失的任务记录移除。"""
    path = Path(db_path)
    if not path.exists():
        return
    store = VideoJobStore(path)
    media = Path(media_root)
    try:
        for job in store.all():
            job_id = str(job.get("id") or "")
            status = job.get("status")
            if status in _UNFINISHED:
                owner_pid = job.get("owner_pid")
                alive = (
                    isinstance(owner_pid, int)
                    and owner_pid > 0
                    and (
                        (owner_pid == os.getpid() and _is_job_active(job_id))
                        or (owner_pid != os.getpid() and _pid_alive(owner_pid))
                    )
                )
                if alive:
                    continue
                rel = str(job.get("rel") or "")
                if rel:
                    with suppress(OSError):
                        (media / rel).unlink()
                job.update(
                    status="failed",
                    progress=100,
                    completed_at=int(time.time()),
                    error={"code": "server_error", "message": "video generation interrupted by server restart"},
                    rel="",
                )
                store.update(job)
            elif status == "completed" and job_media_missing(job, media):
                store.delete(job_id)
    finally:
        store.close()
