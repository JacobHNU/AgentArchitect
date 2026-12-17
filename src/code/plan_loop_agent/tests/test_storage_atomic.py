"""B1：原子写 helper——同目录临时文件替换，异常不留残留。零凭据离线。"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.code.plan_loop_agent.storage import atomic_write_json, atomic_write_text


def test_atomic_write_text_replaces_and_cleans_temp(tmp_path: Path):
    target = tmp_path / "out.json"
    atomic_write_text(target, "第一版")
    atomic_write_text(target, "第二版")
    assert target.read_text(encoding="utf-8") == "第二版"
    leftovers = [p for p in tmp_path.iterdir() if p.name != "out.json"]
    assert leftovers == []


def test_atomic_write_json_writes_payload(tmp_path: Path):
    target = tmp_path / "nested" / "board.json"
    atomic_write_json(target, '{"schema_version": 1}')
    assert target.read_text(encoding="utf-8") == '{"schema_version": 1}'
    assert (tmp_path / "nested").is_dir()


def test_atomic_write_failure_leaves_original(tmp_path: Path, monkeypatch):
    import src.code.plan_loop_agent.storage as storage
    target = tmp_path / "keep.txt"
    atomic_write_text(target, "原文")

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(storage.os, "replace", boom)
    with pytest.raises(OSError):
        atomic_write_text(target, "新文")
    assert target.read_text(encoding="utf-8") == "原文"
    assert [p for p in tmp_path.iterdir() if p.name != "keep.txt"] == []
