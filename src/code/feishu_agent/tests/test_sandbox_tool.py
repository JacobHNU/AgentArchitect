"""第 11 课 × 第 10 课：sandbox.run_python 挂载后的行为测试（离线为主 + 真跑 skipif）。

会话隔离是结构性的：动作签名只有 (code, description)，
不接收 SessionRef——会话目录对容器不可见。
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest

from src.code.action_manager.manager import ActionManager
from src.code.feishu_agent.contracts import SessionData
from src.code.feishu_agent.tools import SessionRef, build_manager
from src.code.research_agent.contracts import Observation


def _make_manager() -> tuple[ActionManager, SessionRef]:
    ref = SessionRef(key="feishu:t:c:u", data=SessionData())
    return build_manager(ref), ref


def _set_ready(ready: bool):
    """直接设置就绪缓存，绕开真实 docker 检查（离线确定性）。"""
    import src.code.feishu_agent.tools as tools

    tools._SANDBOX_STATE.clear()
    tools._SANDBOX_STATE.update({"ready": ready, "hint": "" if ready else "引擎未就绪"})


def test_sandbox_registered_and_model_view():
    manager, _ = _make_manager()
    assert "sandbox.run_python" in manager.names()
    info = manager.get_infos(["sandbox.run_python"])[0]
    assert "沙盒" in info["description"]
    props = info["parameters"].get("properties", {})
    assert set(props) == {"code", "description"}          # 会话 ref 不在参数里（结构性隔离）


def test_signature_never_takes_session_ref():
    manager, _ = _make_manager()
    func = manager.get("sandbox.run_python").func
    params = set(inspect.signature(func).parameters)
    assert params == {"code", "description"}


def test_unavailable_engine_returns_guidance(monkeypatch):
    import src.code.feishu_agent.tools as tools

    _set_ready(False)
    manager, _ = _make_manager()
    obs = run(manager.call("sandbox.run_python", {"code": "2 + 2"}))
    assert obs.ok is False
    assert "sandbox_unavailable" in (obs.error or "")


def test_rejected_candidate_returns_rule_and_rewrite_hint(monkeypatch):
    _set_ready(True)
    manager, _ = _make_manager()
    bad = "import os\nos.remove('x')"
    obs = run(manager.call("sandbox.run_python", {"code": bad}))
    assert obs.ok is False
    assert "check_rejected" in (obs.error or "")
    assert "WL_NODE" in (obs.error or "")
    assert obs.meta["layer"] == "validation"
    assert obs.meta.get("fingerprint")                    # 指纹进 meta（可追溯）


def _canned_evidence(**overrides):
    evidence = {
        "fingerprint": "abc123def456", "check_verdict": "allow", "check_error": None,
        "timed_out": False, "exit_code": 0, "oom_killed": False,
        "result_file_ok": True, "parsed_ok": True, "status": "ok",
        "error": None, "stdout_tail": "", "result": 4,
    }
    evidence.update(overrides)
    return evidence


def test_accepted_run_maps_result(monkeypatch):
    import src.code.sandbox as sandbox_pkg

    _set_ready(True)
    monkeypatch.setattr(sandbox_pkg, "run_in_sandbox",
                        lambda src, timeout_s=15: _canned_evidence(result=4))
    manager, _ = _make_manager()
    obs = run(manager.call("sandbox.run_python", {"code": "2 + 2"}))
    assert obs.ok is True
    assert obs.data["result"] == 4
    assert "passed" in obs.data["reason"]
    assert obs.meta["exit_code"] == 0


def test_timeout_run_maps_failure_reason(monkeypatch):
    import src.code.sandbox as sandbox_pkg

    _set_ready(True)
    monkeypatch.setattr(sandbox_pkg, "run_in_sandbox",
                        lambda src, timeout_s=15: _canned_evidence(
                            exit_code=None, timed_out=True,
                            result_file_ok=False, parsed_ok=False, status=None, result=None))
    manager, _ = _make_manager()
    obs = run(manager.call("sandbox.run_python", {"code": "while True:\n    pass"}))
    assert obs.ok is False
    assert obs.error == "timed_out: host 超时，容器已 rm -f"


# ---------- 真跑（需要 Docker 引擎 + agent-sandbox:3.12 镜像，缺失自动 skip） ----------

def _docker_ready() -> bool:
    import subprocess

    try:
        if subprocess.run(["docker", "info"], capture_output=True, timeout=8).returncode != 0:
            return False
        return subprocess.run(
            ["docker", "images", "-q", "agent-sandbox:3.12"],
            capture_output=True, text=True, timeout=10,
        ).stdout.strip() != ""
    except (OSError, subprocess.TimeoutExpired):
        return False


def test_live_sandbox_prime(monkeypatch):
    if not _docker_ready():
        pytest.skip("Docker 引擎或 agent-sandbox:3.12 镜像不可用")
    _set_ready(True)
    manager, _ = _make_manager()
    obs = run(manager.call(
        "sandbox.run_python",
        {"code": "total = 1000\nshare_a = round(total * 0.6, 2)\n(share_a, total - share_a)",
         "description": "预算分摊"},
    ))
    assert obs.ok is True
    assert obs.data["result"] == [600.0, 400.0]


# ---------- 公共 ----------

def run(coro):
    import asyncio

    return asyncio.run(coro)


def test_json_serializable_observation(monkeypatch):
    """Observation 必须可 JSON 序列化（会话投影/审计都吃它）。"""
    import src.code.sandbox as sandbox_pkg

    _set_ready(True)
    monkeypatch.setattr(sandbox_pkg, "run_in_sandbox",
                        lambda src, timeout_s=15: _canned_evidence(result=(600.0, 400.0)))
    manager, _ = _make_manager()
    obs = run(manager.call("sandbox.run_python", {"code": "total = 1000\n(0.6, 0.4)"}))
    json.dumps(obs.model_dump(), ensure_ascii=False)     # 不抛即通过
