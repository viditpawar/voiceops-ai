import pytest

from voiceops.domain.classification import Outcome, classify, reason_category


@pytest.mark.parametrize(
    ("status", "reason", "successful", "expected"),
    [
        ("ongoing", None, None, Outcome.IN_PROGRESS),
        ("registered", None, None, Outcome.IN_PROGRESS),
        ("ended", "user_hangup", None, Outcome.SUCCESSFUL),
        ("ended", "agent_hangup", True, Outcome.SUCCESSFUL),
        ("ended", "user_hangup", False, Outcome.UNSUCCESSFUL),
        ("ended", "error_llm_websocket_lost_connection", None, Outcome.FAILED),
        ("error", None, None, Outcome.FAILED),
        ("ended", "concurrency_limit_reached", True, Outcome.FAILED),
        ("not_connected", "dial_no_answer", None, Outcome.NOT_CONNECTED),
        (None, "dial_busy", None, Outcome.NOT_CONNECTED),
        ("ended", "some_new_reason", None, Outcome.SUCCESSFUL),
        (None, "error_some_new_failure", None, Outcome.FAILED),
    ],
)
def test_classify(status: str | None, reason: str | None, successful: bool | None, expected: Outcome) -> None:
    assert classify(status, reason, successful) is expected


def test_reason_category_unknown() -> None:
    assert reason_category("brand_new_value") == "unknown"
    assert reason_category(None) == "none"
