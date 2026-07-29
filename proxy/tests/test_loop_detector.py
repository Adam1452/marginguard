import time

from marginguard.core.loop_detector import LoopDetector, ToolCallRecord, hash_arguments


def _call(name: str, arguments: dict) -> ToolCallRecord:
    return ToolCallRecord(name=name, args_hash=hash_arguments(arguments))


def test_hash_arguments_is_order_independent():
    a = hash_arguments({"query": "x", "limit": 5})
    b = hash_arguments({"limit": 5, "query": "x"})
    assert a == b


def test_hash_arguments_differs_for_different_values():
    a = hash_arguments({"query": "x"})
    b = hash_arguments({"query": "y"})
    assert a != b


def test_hash_arguments_accepts_json_string_or_dict_equivalently():
    assert hash_arguments('{"query": "x"}') == hash_arguments({"query": "x"})


def test_genuine_loop_same_tool_same_args_five_times_is_flagged():
    detector = LoopDetector(threshold=4, window_seconds=300)
    call = _call("search_web", {"query": "python asyncio bug"})

    # First 4 identical calls arrive via responses; the incoming 5th request
    # is what actually gets checked and blocked.
    for _ in range(4):
        detector.record(customer_id="cust_1", feature="research_agent", tool_calls=[call])

    decision = detector.check(customer_id="cust_1", feature="research_agent")

    assert decision.is_loop is True
    assert decision.tool_name == "search_web"
    assert decision.repeat_count == 4


def test_legitimate_repeated_calls_with_different_arguments_never_trigger():
    detector = LoopDetector(threshold=4, window_seconds=300)

    for i in range(10):
        call = _call("search_web", {"query": f"distinct query {i}"})
        detector.record(customer_id="cust_2", feature="research_agent", tool_calls=[call])
        decision = detector.check(customer_id="cust_2", feature="research_agent")
        assert decision.is_loop is False


def test_below_threshold_is_not_flagged():
    detector = LoopDetector(threshold=4, window_seconds=300)
    call = _call("search_web", {"query": "same query"})

    for _ in range(3):
        detector.record(customer_id="cust_3", feature="research_agent", tool_calls=[call])

    decision = detector.check(customer_id="cust_3", feature="research_agent")
    assert decision.is_loop is False


def test_different_customers_are_isolated():
    detector = LoopDetector(threshold=4, window_seconds=300)
    call = _call("search_web", {"query": "same query"})

    for _ in range(5):
        detector.record(customer_id="cust_a", feature="research_agent", tool_calls=[call])

    decision_a = detector.check(customer_id="cust_a", feature="research_agent")
    decision_b = detector.check(customer_id="cust_b", feature="research_agent")

    assert decision_a.is_loop is True
    assert decision_b.is_loop is False


def test_different_features_for_same_customer_are_isolated():
    detector = LoopDetector(threshold=4, window_seconds=300)
    call = _call("search_web", {"query": "same query"})

    for _ in range(5):
        detector.record(customer_id="cust_x", feature="feature_a", tool_calls=[call])

    decision_a = detector.check(customer_id="cust_x", feature="feature_a")
    decision_b = detector.check(customer_id="cust_x", feature="feature_b")

    assert decision_a.is_loop is True
    assert decision_b.is_loop is False


def test_reset_clears_the_window():
    detector = LoopDetector(threshold=4, window_seconds=300)
    call = _call("search_web", {"query": "same query"})

    for _ in range(5):
        detector.record(customer_id="cust_4", feature="research_agent", tool_calls=[call])
    assert detector.check(customer_id="cust_4", feature="research_agent").is_loop is True

    detector.reset(customer_id="cust_4", feature="research_agent")

    assert detector.check(customer_id="cust_4", feature="research_agent").is_loop is False


def test_entries_older_than_window_are_pruned():
    detector = LoopDetector(threshold=4, window_seconds=0.05)
    call = _call("search_web", {"query": "same query"})

    for _ in range(5):
        detector.record(customer_id="cust_5", feature="research_agent", tool_calls=[call])
    assert detector.check(customer_id="cust_5", feature="research_agent").is_loop is True

    time.sleep(0.1)

    assert detector.check(customer_id="cust_5", feature="research_agent").is_loop is False
