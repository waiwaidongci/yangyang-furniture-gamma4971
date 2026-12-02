"""Ledger lifecycle tests: stop, commit-at-start, shortfall, order-of-confirmation."""

import pytest

from src.domain import ledger


def record(identifier, portion, *, fabric="weave", queue_hours=1.0, tier_qualified=True):
    return {
        "id": identifier, "fabric": fabric, "queue_hours": queue_hours,
        "portion_ml": portion, "multiplier": 1.05, "coverage": 0.9,
        "tier_qualified": tier_qualified, "review": not tier_qualified,
    }


def status(result):
    return {chair["id"]: chair["status"] for chair in result["chairs"]}


def issued(result):
    return {chair["id"]: chair["issued_ml"] for chair in result["chairs"]}


def test_whole_cups_and_queue_priority():
    rows = [record("late", 100, queue_hours=5), record("old", 100, queue_hours=50)]
    result = ledger.reconcile(rows, 10)  # 250 mL
    assert result["issued_ml"] == 200
    assert result["remaining_ml"] == 50
    assert status(result) == {"old": ledger.STATUS_ISSUED, "late": ledger.STATUS_ISSUED}
    assert result["deferred_portion_ids"] == []


def test_deferred_shortfall_is_paid_before_new_order():
    rows = [record("a", 100, queue_hours=9), record("b", 100, queue_hours=8), record("c", 200, queue_hours=1)]
    first = ledger.reconcile(rows, 10)  # 250 mL: a gets 100, b gets 100, c deferred
    assert first["shortfall_ml"] == 200
    assert first["deferred_portion_ids"] == ["c"]
    assert first["remaining_ml"] == 50

    second = ledger.reconcile(rows, 6, state=first["state"])  # +150 = 200 free
    # The leftover 200 pays c's shortfall before nothing else can open.
    assert status(second)["c"] == ledger.STATUS_ISSUED
    assert second["shortfall_ml"] == 0


def test_late_record_stops_unstarted_old_order_and_reissues():
    rows = [record("a", 100, queue_hours=9), record("b", 100, queue_hours=8)]
    first = ledger.reconcile(rows, 10)
    state = first["state"]
    # b's late record raises its portion before its wash starts.
    second = ledger.reconcile(rows, 0, state=state, confirmed=[
        {"id": "b", "action": "late", "portion_ml": 150},
    ])
    assert second["stopped_ids"] == ["b"]
    assert second["reissued_ids"] == ["b"]
    assert issued(second)["b"] == 150
    # a kept its reservation.
    assert status(second)["a"] == ledger.STATUS_ISSUED


def test_started_claim_keeps_cups_at_start_when_calibration_later_changes():
    rows = [record("a", 100, queue_hours=9)]
    first = ledger.reconcile(rows, 10)
    started = ledger.reconcile(rows, 0, state=first["state"], confirmed=[
        {"id": "a", "action": "start"},
    ])
    assert status(started)["a"] == ledger.STATUS_STARTED
    assert started["chairs"][0]["committed_ml"] == 100
    # A later higher-portion record must not change a started wash.
    changed = [record("a", 300, queue_hours=9)]
    after = ledger.reconcile(changed, 0, state=started["state"])
    chair = after["chairs"][0]
    assert chair["status"] == ledger.STATUS_STARTED
    assert chair["committed_ml"] == 100
    assert chair["portion_ml"] == 100


def test_started_wash_can_draw_its_remaining_cups():
    rows = [record("a", 200, queue_hours=9)]
    first = ledger.reconcile(rows, 10)
    started = ledger.reconcile(rows, 0, state=first["state"], confirmed=[
        {"id": "a", "action": "start"}, {"id": "a", "action": "claim", "cups": 2},
    ])
    chair = started["chairs"][0]
    assert chair["claimed_ml"] == 50
    assert chair["remaining_ml"] == 150


def test_confirmation_order_decides_concurrent_late_and_start():
    rows = [record("a", 100, queue_hours=9)]
    issued_state = ledger.reconcile(rows, 10)["state"]
    # Late confirmed first, then start: the start uses the updated portion.
    late_first = ledger.reconcile(rows, 0, state=issued_state, confirmed=[
        {"id": "a", "action": "late", "portion_ml": 150},
        {"id": "a", "action": "start"},
    ])
    assert late_first["chairs"][0]["committed_ml"] == 150
    # Start confirmed first, then late: the start locks the original cups.
    start_first = ledger.reconcile(rows, 0, state=issued_state, confirmed=[
        {"id": "a", "action": "start"},
        {"id": "a", "action": "late", "portion_ml": 150},
    ])
    assert start_first["chairs"][0]["committed_ml"] == 100


def test_trial_chairs_never_draw_cups():
    rows = [record("a", 100, queue_hours=9), record("t", 50, queue_hours=99, tier_qualified=False)]
    result = ledger.reconcile(rows, 10)
    trial = [chair for chair in result["chairs"] if chair["id"] == "t"][0]
    assert trial["status"] == ledger.STATUS_TRIAL
    assert trial["issued_ml"] == 0
    assert result["trial_application_ids"] == ["t"]
    assert result["issued_ml"] == 100


def test_readback_reports_remaining_cups_and_basis():
    rows = [record("a", 100, queue_hours=9)]
    first = ledger.reconcile(rows, 10)
    answer = ledger.readback(rows, "a", state=first["state"])
    assert answer["chair"]["remaining_cups"] == 4
    assert answer["chair"]["basis"].startswith("issued")


def test_unknown_chair_readback_raises():
    with pytest.raises(ledger.LedgerError):
        ledger.readback([record("a", 100)], "missing")


def test_negative_capacity_is_rejected():
    with pytest.raises(ledger.LedgerError):
        ledger.reconcile([record("a", 100)], -1)


def test_duplicate_ids_are_rejected():
    with pytest.raises(ledger.LedgerError):
        ledger.reconcile([record("a", 100), record("a", 200)], 10)
