"""11 课：TaskWorkspace——每个会话一个隔离目录，管 data.json / meta.json。

三个动作：定位 → 读取 → 写入。

- 定位：会话 key 只允许安全字符，目录恒在根目录内（防路径穿越）；
- 读取：文件缺失 → 全新会话；损坏 / schema 不符 → 降级为全新会话并带 issue 标记
  （绝不因为一份坏文件让整条 IM 通道挂掉）；
- 写入：先写同目录临时文件，再 `os.replace` 原子替换——半截文件不会覆盖好文件。

Agent 不直接 `open()` 会话文件：统一走本模块（07/09 的口径——能力进 ActionManager，
文件访问进 TaskWorkspace），路径校验、schema 校验、原子写都收在这里。
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from .contracts import SessionData, SessionMeta

_KEY_RE = re.compile(r"^[A-Za-z0-9_:-]{1,160}$")
_DATA_FILE = "data.json"
_META_FILE = "meta.json"
DATA_SCHEMA_VERSION = 3
META_SCHEMA_VERSION = 1


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def session_key(tenant_id: str, chat_id: str, user_id: str, thread_id: str | None = None) -> str:
    """飞书事件 → 会话 key。同一群的两个用户得到不同 key（会话隔离）；
    群聊消息可再按话题 thread 细分（notebook 7.1.3：key 可加 thread）。"""
    parts = [tenant_id or "-", chat_id or "-", user_id or "-"]
    if thread_id:
        parts.append(thread_id)
    key = "feishu:" + ":".join(parts)
    if not _KEY_RE.match(key):
        raise ValueError(f"会话 key 含非法字符（只允许字母数字 _ : -）: {key!r}")
    if ".." in key:
        raise ValueError(f"会话 key 非法: {key!r}")
    return key


class TaskWorkspace:
    """会话文件读写。一个进程一个实例，内部按 key 分目录。"""

    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------------- 定位

    def dir_for(self, key: str) -> Path:
        """会话 key → 目录。key 合法性 + 目录必须落在根目录内双重校验。

        Windows 目录名不允许 `:`，目录名把 key 里的 `:` 替换为 `_`；
        逻辑 key 本身保持 `feishu:tenant:chat:user` 的形状（data/meta 里的
        session_id 仍是它）。
        """
        if not _KEY_RE.match(key) or ".." in key:
            raise ValueError(f"会话 key 非法: {key!r}")
        dirname = key.replace(":", "_")
        path = (self.root / dirname).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError(f"会话目录越界: {path}")
        return path

    # ---------------------------------------------------------------- 读取

    @staticmethod
    def new_session(key: str, *, tenant_id: str = "", chat_id: str = "", user_id: str = "") -> tuple[SessionData, SessionMeta]:
        data = SessionData()
        meta = SessionMeta(
            session_id=key,
            tenant_id=tenant_id,
            chat_id=chat_id,
            user_id=user_id,
            created_at=now_iso(),
        )
        return data, meta

    def load(self, key: str) -> tuple[SessionData, SessionMeta, list[str]]:
        """读取会话。返回 (data, meta, issues)；issues 非空表示发生过降级。"""
        issues: list[str] = []
        directory = self.dir_for(key)
        data, meta = self.new_session(key)

        data_path = directory / _DATA_FILE
        meta_path = directory / _META_FILE
        if data_path.exists():
            try:
                payload = json.loads(data_path.read_text(encoding="utf-8"))
                if payload.get("version") != DATA_SCHEMA_VERSION:
                    issues.append(f"data_schema_mismatch: version={payload.get('version')!r}")
                else:
                    data = SessionData.model_validate(payload)
            except (json.JSONDecodeError, ValueError, OSError) as exc:
                issues.append(f"data_corrupted: {type(exc).__name__}: {str(exc)[:80]}")
        if meta_path.exists():
            try:
                payload = json.loads(meta_path.read_text(encoding="utf-8"))
                if payload.get("schema_version") != META_SCHEMA_VERSION:
                    issues.append(f"meta_schema_mismatch: schema_version={payload.get('schema_version')!r}")
                else:
                    meta = SessionMeta.model_validate(payload)
            except (json.JSONDecodeError, ValueError, OSError) as exc:
                issues.append(f"meta_corrupted: {type(exc).__name__}: {str(exc)[:80]}")
        return data, meta, issues

    # ---------------------------------------------------------------- 写入

    @staticmethod
    def _atomic_write(path: Path, payload: str) -> None:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(payload, encoding="utf-8", newline="\n")
        os.replace(tmp, path)  # 同目录原子替换：进程崩溃也不会留下半截正式文件

    def save(self, key: str, data: SessionData, meta: SessionMeta) -> None:
        """先写临时文件再原子替换；data 与 meta 各自独立落盘。"""
        directory = self.dir_for(key)
        directory.mkdir(parents=True, exist_ok=True)
        data.updated_at = now_iso()
        meta.updated_at = data.updated_at
        self._atomic_write(directory / _DATA_FILE, data.model_dump_json(indent=2))
        self._atomic_write(directory / _META_FILE, meta.model_dump_json(indent=2))

    # ---------------------------------------------------------------- 清理

    def prune_expired(self, max_age_days: float) -> list[str]:
        """TTL 清理（notebook 7.1.3：避免磁盘无限增长）。

        删除"最近一次写入"早于 max_age_days 的会话目录；返回被清理的 key。
        目录 mtime 由原子写维护，等价于 meta.updated_at 的粗粒度版本。
        """
        import shutil
        import time

        cutoff = time.time() - max_age_days * 86400
        removed: list[str] = []
        for directory in self.root.iterdir():
            if not directory.is_dir():
                continue
            try:
                if directory.stat().st_mtime < cutoff:
                    shutil.rmtree(directory, ignore_errors=True)
                    removed.append(directory.name)
            except OSError:
                continue
        return removed
