import pytest

from voiceops.domain.classification import EndCategory, Outcome, classify
from voiceops.providers.retell import end_category as retell_category

N, NC, E, U = EndCategory.NORMAL, EndCategory.NOT_CONNECTED, EndCategory.ERROR, EndCategory.UNKNOWN


@pytest.mark.parametrize(
    ("status", "category", "successful", "expected"),
    [
        ("ongoing", None, None, Outcome.IN_PROGRESS),
        ("registered", None, None, Outcome.IN_PROGRESS),
        ("ended", N, None, Outcome.SUCCESSFUL),
        ("ended", N, True, Outcome.SUCCESSFUL),
        ("ended", None, None, Outcome.SUCCESSFUL),
        ("ended", N, False, Outcome.UNSUCCESSFUL),
        ("ended", E, None, Outcome.FAILED),
        ("error", None, None, Outcome.FAILED),
        ("ended", E, True, Outcome.FAILED),
        ("not_connected", NC, None, Outcome.NOT_CONNECTED),
        (None, NC, None, Outcome.NOT_CONNECTED),
        ("ended", U, None, Outcome.SUCCESSFUL),
    ],
)
def test_classify(status, category, successful, expected) -> None:
    assert classify(status, category, successful) is expected


@pytest.mark.parametrize(
    ("reason", "category"),
    [
        ("user_hangup", N),
        ("voicemail_reached", N),
        ("dial_no_answer", NC),
        ("concurrency_limit_reached", E),
        ("error_llm_websocket_lost_connection", E),
        ("error_brand_new_failure", E),
        ("brand_new_value", U),
        (None, None),
    ],
)
def test_retell_reason_mapping(reason, category) -> None:
    assert retell_category(reason) == category
