"""第10课 §10：以执行证据为准的验收条件。

五要件合取，缺一即败：
检查放行 ∧ 退出码 0 ∧ result.json 存在 ∧ 可解析且 status=="ok" ∧ 结果结构存在。
"""

from __future__ import annotations

from typing import Any, Mapping


def accept(evidence: Mapping[str, Any]) -> tuple[bool, str]:
    """五要件合取。返回 (passed, reason)。"""
    if evidence.get("check_verdict") != "allow":
        return False, f"check_rejected: {evidence.get('check_error', '?')}"

    if evidence.get("timed_out"):
        return False, "timed_out: host 超时，容器已 rm -f"

    exit_code = evidence.get("exit_code")
    if exit_code != 0:
        if exit_code == 137:
            reason = "oom_killed" if evidence.get("oom_killed") else "killed_by_host"
        else:
            reason = f"exit_code={exit_code}"
        return False, reason

    if not evidence.get("result_file_ok"):
        return False, "result_missing: 进程退出但结果文件不存在"

    if not evidence.get("parsed_ok"):
        return False, "result_unparsable: result.json 不是合法 JSON"

    if evidence.get("status") != "ok":
        return False, f"status={evidence.get('status')!r}: {str(evidence.get('error'))[:60]}"

    if "result" not in evidence:                 # 第五要件：结果结构校验
        return False, "result_absent: ok 记录里没有 result 键（半截结果）"

    return True, "passed: 五要件全部满足"
