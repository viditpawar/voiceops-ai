import json

import pytest

from voiceops.queue.sqs import MAX_MESSAGE_ATTRIBUTES, _attrs, carried, failure_details

WORST_CASE = {
    # gateway attributes + full W3C trace context + baggage
    "correlation_id": "req-1",
    "dedup_key": "k" * 64,
    "provider": "generic",
    "event_type": "call_ended",
    "traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
    "tracestate": "vendor=1",
    "baggage": "user=x",
    # previous dead-letter and replay metadata
    "replay": "true",
    "replayed_from": "m-0",
    "error_type": "Old",
    "failure": "{}",
    "error_message": "legacy",
    "attempts": "5",
}


def test_dead_letter_and_replay_copies_fit_the_sqs_attribute_limit():
    dlq = carried(WORST_CASE) | {"error_type": "X", "failure": json.dumps({"attempts": 5})}
    replay = carried(WORST_CASE) | {"replay": "true", "replayed_from": "m-1"}
    assert len(_attrs(dlq)) <= MAX_MESSAGE_ATTRIBUTES
    assert len(_attrs(replay)) <= MAX_MESSAGE_ATTRIBUTES


def test_too_many_attributes_fail_loudly():
    with pytest.raises(ValueError, match="SQS limit"):
        _attrs({f"a{i}": "v" for i in range(11)})


def test_failure_details_tolerates_native_redrive_and_garbage():
    assert failure_details({}) == {}
    assert failure_details({"failure": "not json"}) == {}
    assert failure_details({"failure": '{"attempts": 3}'}) == {"attempts": 3}
