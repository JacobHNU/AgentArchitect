"""11 课：TaskWorkspace——路径安全、原子写、损坏降级、轮次推进。"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from src.code.feishu_agent.contracts import SessionData
from src.code.feishu_agent.workspace import TaskWorkspace, session_key


def make_ws() -> tuple[TaskWorkspace, Path]:
    root = Path(tempfile.mkdtemp(prefix="feishu_ws_"))
    return TaskWorkspace(root), root


def test_session_key_isolates_users_in_same_chat():
    k1 = session_key("t", "oc_1", "ou_a")
    k2 = session_key("t", "oc_1", "ou_b")
    assert k1 != k2
    assert "oc_1" in k1 and "ou_a" in k1


def test_session_key_rejects_path_traversal():
    with pytest.raises(ValueError):
        session_key("../etc", "passwd", "x")
    with pytest.raises(ValueError):
        session_key("t", "oc/1", "u")  # 分隔符不允许


def test_dir_for_stays_under_root():
    ws, root = make_ws()
    directory = ws.dir_for(session_key("t", "oc_1", "ou_a"))
    assert directory.is_relative_to(root.resolve())
    with pytest.raises(ValueError):
        ws.dir_for("bad key with space and $")


def test_load_missing_returns_new_session():
    ws, _ = make_ws()
    key = session_key("t", "oc_1", "ou_new")
    data, meta, issues = ws.load(key)
    assert data.version == 3
    assert meta.turn == 0
    assert issues == []


def test_save_and_load_roundtrip_atomic():
    ws, root = make_ws()
    key = session_key("t", "oc_1", "ou_a")
    data, meta, _ = ws.load(key)
    meta.turn = 2
    data.requirements.destination = "杭州"
    ws.save(key, data, meta)

    data2, meta2, issues = ws.load(key)
    assert data2.requirements.destination == "杭州"
    assert meta2.turn == 2
    assert issues == []
    leftovers = list(ws.dir_for(key).glob("*.tmp"))
    assert leftovers == []  # 原子替换后不留临时文件


def test_corrupt_data_degrades_with_issue(tmp_path: Path):
    ws = TaskWorkspace(tmp_path)
    key = session_key("t", "oc_2", "ou_a")
    directory = ws.dir_for(key)
    directory.mkdir(parents=True)
    (directory / "data.json").write_text("{broken json", encoding="utf-8")
    data, meta, issues = ws.load(key)
    assert data.version == 3  # 降级为全新会话
    assert any(issue.startswith("data_corrupted") for issue in issues)
    # 降级后可正常写入，坏文件被原子替换掉
    ws.save(key, data, meta)
    data2, _, issues2 = ws.load(key)
    assert issues2 == []
    assert json.loads((directory / "data.json").read_text(encoding="utf-8"))["version"] == 3


def test_schema_mismatch_degrades(tmp_path: Path):
    ws = TaskWorkspace(tmp_path)
    key = session_key("t", "oc_3", "ou_a")
    directory = ws.dir_for(key)
    directory.mkdir(parents=True)
    (directory / "data.json").write_text(json.dumps({"version": 99}), encoding="utf-8")
    _, _, issues = ws.load(key)
    assert any(issue.startswith("data_schema_mismatch") for issue in issues)


def test_session_key_thread_suffix():
    k1 = session_key("t", "oc_1", "ou_a")
    k2 = session_key("t", "oc_1", "ou_a", thread_id="ro_9")
    assert k1 != k2
    assert k2 == k1 + ":ro_9"


def test_prune_expired_removes_old_sessions(tmp_path):
    import os
    import time

    ws = TaskWorkspace(tmp_path)
    old_key = session_key("t", "oc_old", "u")
    new_key = session_key("t", "oc_new", "u")
    for key in (old_key, new_key):
        data, meta, _ = ws.load(key)
        ws.save(key, data, meta)
    old_dir = ws.dir_for(old_key)
    past = time.time() - 40 * 86400
    os.utime(old_dir, (past, past))

    removed = ws.prune_expired(max_age_days=30)
    assert old_dir.name in removed
    assert not old_dir.exists()
    assert ws.dir_for(new_key).exists()


def test_add_user_note_dedupes_normalized_text():
    data = SessionData()
    assert data.add_user_note("总预算含交通") is True
    assert data.add_user_note("  总预算含交通  ") is False   # 前后空白不产生新条目
    assert data.add_user_note("BUDGET OK") is True
    assert data.add_user_note("budget   ok") is False        # 折叠空白 + 忽略大小写
    assert data.add_user_note("   ") is False                # 空串拒收
    assert data.user_notes == ["总预算含交通", "BUDGET OK"]


def test_add_user_note_drops_oldest_when_full():
    data = SessionData()
    for i in range(25):
        assert data.add_user_note(f"note-{i}") is True
    assert len(data.user_notes) == 20
    assert data.user_notes[0] == "note-5"     # 满额丢最旧，避免 max_length 校验失败
    assert data.user_notes[-1] == "note-24"


def test_add_evidence_dedupes_tool_and_summary():
    data = SessionData()
    assert data.add_evidence("amap.maps_weather", "周六小雨 10~15℃") is True
    assert data.add_evidence("amap.maps_weather", " 周六小雨   10~15℃ ") is False
    assert data.add_evidence("amap.maps_route", "周六小雨 10~15℃") is True   # 不同工具不算重复
    assert data.add_evidence("amap.maps_weather", "   ") is False             # 空摘要拒收
    assert [item.tool for item in data.evidence] == ["amap.maps_weather", "amap.maps_route"]


def test_add_evidence_drops_oldest_when_full():
    data = SessionData()
    for i in range(45):
        assert data.add_evidence("amap.tool", f"summary-{i}") is True
    assert len(data.evidence) == 40
    assert data.evidence[0].summary == "summary-5"

