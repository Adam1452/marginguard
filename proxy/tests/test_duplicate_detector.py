import time

from marginguard.core.duplicate_detector import DuplicateDetector, hash_request_body


def test_hash_is_stable_for_identical_bodies():
    a = hash_request_body(customer_id="cust_1", model="gpt-4o-mini", messages=[{"role": "user", "content": "hi"}])
    b = hash_request_body(customer_id="cust_1", model="gpt-4o-mini", messages=[{"role": "user", "content": "hi"}])
    assert a == b


def test_hash_differs_for_different_messages():
    a = hash_request_body(customer_id="cust_1", model="gpt-4o-mini", messages=[{"role": "user", "content": "hi"}])
    b = hash_request_body(customer_id="cust_1", model="gpt-4o-mini", messages=[{"role": "user", "content": "bye"}])
    assert a != b


def test_first_request_is_not_a_duplicate():
    detector = DuplicateDetector(window_seconds=60)
    decision = detector.check_and_record(customer_id="cust_1", body_hash="abc")
    assert decision.is_duplicate is False
    assert decision.count_in_window == 1


def test_burst_of_identical_requests_is_flagged_from_the_second_one_on():
    detector = DuplicateDetector(window_seconds=60)

    first = detector.check_and_record(customer_id="cust_1", body_hash="abc")
    second = detector.check_and_record(customer_id="cust_1", body_hash="abc")
    third = detector.check_and_record(customer_id="cust_1", body_hash="abc")

    assert first.is_duplicate is False
    assert second.is_duplicate is True
    assert second.count_in_window == 2
    assert third.is_duplicate is True
    assert third.count_in_window == 3


def test_different_bodies_from_same_customer_are_not_duplicates():
    detector = DuplicateDetector(window_seconds=60)

    a = detector.check_and_record(customer_id="cust_1", body_hash="abc")
    b = detector.check_and_record(customer_id="cust_1", body_hash="xyz")

    assert a.is_duplicate is False
    assert b.is_duplicate is False


def test_same_body_from_different_customers_are_not_duplicates():
    detector = DuplicateDetector(window_seconds=60)

    a = detector.check_and_record(customer_id="cust_1", body_hash="abc")
    b = detector.check_and_record(customer_id="cust_2", body_hash="abc")

    assert a.is_duplicate is False
    assert b.is_duplicate is False


def test_entries_older_than_window_are_pruned():
    detector = DuplicateDetector(window_seconds=0.05)

    detector.check_and_record(customer_id="cust_1", body_hash="abc")
    time.sleep(0.1)
    decision = detector.check_and_record(customer_id="cust_1", body_hash="abc")

    assert decision.is_duplicate is False
