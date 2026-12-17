"""B1：统一原子落盘（设计稿 §7.3）——同目录临时文件 + os.replace。

落盘失败时保留最后一份有效快照，不产生半截文件；调用方捕获异常后
按「最后有效快照恢复」语义处理，本模块只保证不破坏旧文件。
"""

from __future__ import annotations

import os
from pathlib import Path


def atomic_write_text(path: Path, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return path


def atomic_write_json(path: Path, payload: str) -> Path:
    return atomic_write_text(path, payload)
