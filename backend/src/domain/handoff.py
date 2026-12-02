"""Assign measured portions in queue order without splitting individual jobs."""

from src.domain import ledger


def plan(records, capacity: int) -> dict:
    result = ledger.plan(records, capacity)
    ordered = sorted(
        result["items"],
        key=lambda item: (-item.get("queue_hours") or 0.0, item["portion_ml"], item.get("id")),
    )
    return {
        "capacity_unit": result["capacity_unit"],
        "items": ordered,
        "chairs": result["chairs"],
        "portioned_ml": result["portioned_ml"],
        "remaining_ml": result["remaining_ml"],
        "milliliters_by_fabric": result["milliliters_by_fabric"],
        "deferred_portion_ids": result["deferred_portion_ids"],
        "trial_application_ids": result["trial_application_ids"],
    }
