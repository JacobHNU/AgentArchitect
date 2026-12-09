"""第10课 §6 / §9：Docker 独立执行环境。

`build_argv` 把边界合同翻译成 docker run 参数；
`run_in_sandbox` 在临时任务目录里准备 candidate.py / runner.py / out/，
执行容器，并把退出码、OOM、result.json 等整理成验收证据。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .preprocess import fingerprint

DEFAULT_IMAGE = "agent-sandbox:3.12"
RUNNER_PATH = Path(__file__).with_name("runner.py")


def docker_info(timeout: int = 8) -> tuple[int | None, str, str]:
    """探测 Docker 引擎状态。返回 (rc, stdout, stderr)；超时/无 CLI 时 rc=None。"""
    try:
        process = subprocess.run(
            [
                "docker", "info", "--format",
                "{{.ServerVersion}} | {{.OperatingSystem}} | NCPU={{.NCPU}}",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return process.returncode, (process.stdout or "").strip(), (process.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return None, "", f"docker info {timeout}s 无响应（引擎未就绪或正在启动）"
    except FileNotFoundError:
        return None, "", "找不到 docker CLI，请先安装并启动 Docker Desktop"


def build_argv(
    task_dir: Path,
    fp: str,
    *,
    image: str = DEFAULT_IMAGE,
) -> list[str]:
    """§6.1 的边界合同 → docker run 命令行。"""
    return [
        "docker", "run",
        "--name", f"sb-{fp}",
        "--network", "none", "--read-only",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--user", "65534:65534",
        "--memory", "256m", "--memory-swap", "256m",
        "--cpus", "0.5", "--pids-limit", "64",
        "--tmpfs", "/tmp:rw,size=32m,noexec,nosuid",
        "-v", task_dir.as_posix() + ":/sandbox",
        "-w", "/sandbox",
        image,
        "python", "-I", "-X", "utf8",
        "/sandbox/runner.py", "/sandbox/candidate.py", "/sandbox/out",
    ]


def run_in_sandbox(
    source: str,
    *,
    timeout_s: int = 15,
    image: str = DEFAULT_IMAGE,
    check_verdict: str = "allow",
    check_error: str | None = None,
    keep_task_dir: bool = False,
) -> dict[str, Any]:
    """在容器里运行候选源码，返回可直接交给 accept() 的证据。

    注意：`check_verdict` 由调用方在运行前设置；默认 "allow" 只用于
    已经通过检查的候选。超时后必须 `docker rm -f`，因为 docker CLI
    被 kill 不等于容器被 kill。
    """
    fp = fingerprint(source)
    container_name = f"sb-{fp}"
    task_dir = Path(tempfile.mkdtemp(prefix="lesson10_sandbox_"))
    evidence: dict[str, Any] = {
        "fingerprint": fp,
        "check_verdict": check_verdict,
        "check_error": check_error,
        "timed_out": False,
        "exit_code": None,
        "oom_killed": False,
        "result_file_ok": False,
        "parsed_ok": False,
        "status": None,
        "error": None,
        "stdout_tail": "",
        "runner_stdout": "",
        "runner_stderr": "",
        "task_dir": str(task_dir) if keep_task_dir else None,
    }

    try:
        (task_dir / "candidate.py").write_text(source, encoding="utf-8", newline="\n")
        shutil.copyfile(RUNNER_PATH, task_dir / "runner.py")
        (task_dir / "out").mkdir()

        argv = build_argv(task_dir, fp, image=image)
        try:
            process = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
            )
            evidence["exit_code"] = process.returncode
            evidence["runner_stdout"] = (process.stdout or "")[-2000:]
            evidence["runner_stderr"] = (process.stderr or "")[-2000:]

            if process.returncode == 137:
                # OOM 证据要在删除容器之前取
                inspect = subprocess.run(
                    [
                        "docker", "inspect", "--format",
                        "{{.State.OOMKilled}} {{.State.ExitCode}}",
                        container_name,
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                token = (inspect.stdout or "").strip().split(" ")[0].lower()
                evidence["oom_killed"] = token == "true"
        except subprocess.TimeoutExpired:
            evidence["timed_out"] = True
            evidence["exit_code"] = None
            subprocess.run(["docker", "rm", "-f", container_name], capture_output=True)
        except FileNotFoundError:
            evidence["error"] = "找不到 docker CLI，请先安装并启动 Docker Desktop"

        result_file = task_dir / "out" / "result.json"
        if result_file.exists():
            evidence["result_file_ok"] = True
            try:
                payload = json.loads(result_file.read_text(encoding="utf-8"))
                evidence["parsed_ok"] = True
                evidence["status"] = payload.get("status")
                evidence["error"] = payload.get("error")
                evidence["stdout_tail"] = payload.get("stdout_tail", "")
                if "result" in payload:
                    evidence["result"] = payload["result"]
            except (json.JSONDecodeError, OSError) as exc:
                evidence["error"] = f"result.json 解析失败: {type(exc).__name__}: {exc}"
    finally:
        subprocess.run(["docker", "rm", "-f", container_name], capture_output=True)
        if not keep_task_dir:
            shutil.rmtree(task_dir, ignore_errors=True)

    return evidence
