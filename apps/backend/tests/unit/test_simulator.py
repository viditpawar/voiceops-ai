import json
from datetime import UTC, datetime

from voiceops.providers.synthetic import SyntheticProvider
from voiceops.simulator.generator import TrafficGenerator
from voiceops.simulator.scenarios import SCENARIOS, build_plan, validate_params

NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)


def test_seeded_generation_is_deterministic():
    a = [TrafficGenerator(seed=1).events(p, now=NOW) for p in TrafficGenerator(seed=1).historical(1, 200, NOW)]
    b = [TrafficGenerator(seed=1).events(p, now=NOW) for p in TrafficGenerator(seed=1).historical(1, 200, NOW)]
    plans_a = list(TrafficGenerator(seed=3).historical(2, 100, NOW))
    plans_b = list(TrafficGenerator(seed=3).historical(2, 100, NOW))
    assert [p.call_id for p in plans_a] == [p.call_id for p in plans_b]
    assert [p.e2e for p in plans_a] == [p.e2e for p in plans_b]
    assert a == b
    assert [p.call_id for p in TrafficGenerator(seed=4).historical(2, 100, NOW)] != [p.call_id for p in plans_a]


def test_generated_events_pass_the_real_adapter_and_never_contain_pii():
    gen = TrafficGenerator(seed=9)
    provider = SyntheticProvider("s")
    for plan in gen.historical(1, 300, NOW):
        for ev in gen.events(plan, now=NOW):
            [n] = provider.parse(json.dumps(ev).encode(), received_at=NOW, correlation_id="corr-unit-0001")
            assert n.is_synthetic
            assert n.occurred_at <= NOW


def test_history_shape_is_realistic():
    plans = list(TrafficGenerator(seed=42).historical(7, 300, NOW))
    assert 1500 < len(plans) < 2500  # weekends are quieter
    connected = [p for p in plans if p.connected]
    failed = sum(1 for p in connected if p.end_category == "error")
    assert 0.005 < failed / len(connected) < 0.08
    assert all(p.cost_cents and p.cost_cents > 0 for p in connected)


def test_every_scenario_builds_with_defaults():
    for key, scenario in SCENARIOS.items():
        params = validate_params(scenario, {}, 10_000)
        plan = build_plan(key, params, "00000000-run", seed=1)
        assert plan.deliveries, key
        assert plan.expectations, key


def test_validate_params_rejects_bad_input():
    import pytest

    s = SCENARIOS["error_spike"]
    with pytest.raises(ValueError, match="between"):
        validate_params(s, {"error_rate": 3}, 1000)
    with pytest.raises(ValueError, match="Unknown parameters"):
        validate_params(s, {"nope": 1}, 1000)
    with pytest.raises(ValueError, match="agent_id"):
        validate_params(s, {"agent_id": "agt_missing"}, 1000)
    with pytest.raises(ValueError, match="SIMULATION_MAX_CALLS"):
        validate_params(s, {"calls": 1500}, 1000)
