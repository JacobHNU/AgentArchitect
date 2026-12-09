import subprocess
from pathlib import Path

import pytest

from src.code.sandbox.accept import accept
from src.code.sandbox.docker_runner import (
    DEFAULT_IMAGE,
    build_argv,
    docker_info,
    run_in_sandbox,
)


def _docker_ready() -> bool:
    rc, _, _ = docker_info(timeout=5)
    if rc != 0:
        return False
    process = subprocess.run(
        ["docker", "image", "inspect", DEFAULT_IMAGE],
        capture_output=True,
    )
    return process.returncode == 0


DOCKER_READY = _docker_ready()


def test_build_argv_contains_boundary_contract():
    argv = build_argv(Path("/tmp/task"), "abc123")
    text = " ".join(argv)
    assert "--name sb-abc123" in text
    assert "--network none" in text
    assert "--read-only" in text
    assert "--cap-drop ALL" in text
    assert "--security-opt no-new-privileges" in text
    assert "--user 65534:65534" in text
    assert "--memory 256m --memory-swap 256m" in text
    assert "--cpus 0.5 --pids-limit 64" in text
    assert "--tmpfs /tmp:rw,size=32m,noexec,nosuid" in text
    assert "/tmp/task:/sandbox" in text
    assert "-w /sandbox" in text
    assert (
        f"{DEFAULT_IMAGE} python -I -X utf8 "
        "/sandbox/runner.py /sandbox/candidate.py /sandbox/out"
    ) in text


def test_docker_info_returns_shape():
    rc, out, err = docker_info(timeout=5)
    assert rc is None or isinstance(rc, int)
    assert isinstance(out, str)
    assert isinstance(err, str)


@pytest.mark.skipif(not DOCKER_READY, reason="Docker 引擎或镜像不可用")
def test_run_in_sandbox_normal_task():
    source = (
        "n = 200\n"
        "primes = [p for p in range(2, n + 1) "
        "if all(p % d for d in range(2, int(p ** 0.5) + 1))]\n"
        "(len(primes), sum(primes))"
    )
    evidence = run_in_sandbox(source, timeout_s=25)
    assert evidence["exit_code"] == 0, evidence
    assert evidence["result_file_ok"] is True
    assert evidence["parsed_ok"] is True
    assert evidence["status"] == "ok"
    assert evidence["result"] == [46, 4227]

    passed, reason = accept(evidence)
    assert passed is True, reason
