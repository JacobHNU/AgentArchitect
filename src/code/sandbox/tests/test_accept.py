from src.code.sandbox.accept import accept


def _base(**overrides):
    evidence = {
        "check_verdict": "allow",
        "timed_out": False,
        "exit_code": 0,
        "result_file_ok": True,
        "parsed_ok": True,
        "status": "ok",
        "result": [46, 4227],
        "oom_killed": False,
    }
    evidence.update(overrides)
    return evidence


def test_all_five_conditions_pass():
    passed, reason = accept(_base())
    assert passed is True
    assert reason.startswith("passed")


def test_check_rejection_short_circuits():
    passed, reason = accept(_base(check_verdict="reject", check_error="WL_NODE"))
    assert passed is False
    assert reason.startswith("check_rejected")


def test_timeout_fails():
    passed, reason = accept(_base(timed_out=True, exit_code=None))
    assert passed is False
    assert reason.startswith("timed_out")


def test_oom_is_distinguished_from_host_kill():
    passed, reason = accept(_base(exit_code=137, oom_killed=True, result_file_ok=False, parsed_ok=False, status=None, result=None))
    assert passed is False
    assert reason == "oom_killed"

    passed, reason = accept(_base(exit_code=137, oom_killed=False, result_file_ok=False, parsed_ok=False, status=None, result=None))
    assert passed is False
    assert reason == "killed_by_host"


def test_missing_result_file_fails():
    passed, reason = accept(_base(result_file_ok=False, parsed_ok=False, status=None, result=None))
    assert passed is False
    assert reason.startswith("result_missing")


def test_unparsable_result_fails():
    passed, reason = accept(_base(parsed_ok=False, status=None, result=None))
    assert passed is False
    assert reason.startswith("result_unparsable")


def test_error_status_fails():
    passed, reason = accept(_base(status="error", error="ZeroDivisionError"))
    assert passed is False
    assert reason.startswith("status='error'")


def test_absent_result_key_fails():
    evidence = _base()
    del evidence["result"]
    passed, reason = accept(evidence)
    assert passed is False
    assert reason.startswith("result_absent")
