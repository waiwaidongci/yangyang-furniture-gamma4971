"""Cup-by-cup claim ledger for one upholstery workbench.

The station hands out whole 25 mL cups.  A *record* is the current per-chair
calibration (portion, fabric, queue priority, tier evidence).  A *state* is
the JSON snapshot returned by a previous round; feeding it back lets the
station continue where it stopped instead of recomputing every claim.

Status of one chair's claim:

* ``issued``   - cups are reserved for the chair but its wash has not started.
* ``started``  - the wash began; the chair keeps the cups it held at that
                 moment (``committed_ml``) and a later calibration change
                 cannot take them away.  It can still draw the rest of its
                 committed cups one ``claim`` at a time.
* ``stopped``  - the chair's fabric tier was invalidated before its wash
                 started; its old reservation is withdrawn and it is re-issued
                 at the new portion, or left waiting for cups.
* ``deferred`` - eligible, but the station ran out of cups; its unmet portion
                 is the carried shortfall ("欠量").
* ``trial``    - outside model support or no qualifying fabric tier; it goes
                 to the small-trial queue and never draws cups.

One ``reconcile`` round, in order:

1. adds this round's ``capacity`` in cups to any carried-over free fluid;
2. adopts the new calibration, withdrawing reservations only from washes that
   have not started;
3. replays ``confirmed`` decisions in list order, so a late (补录) record and a
   wash start confirmed together resolve in confirmation order: whoever is
   listed first takes effect first;
4. pays carried shortfall before opening any brand-new order;
5. issues the rest in queue priority, whole cups only, never splitting a chair
   across rounds.
"""

import math

CUP_ML = 25

STATUS_ISSUED = "issued"
STATUS_STARTED = "started"
STATUS_STOPPED = "stopped"
STATUS_DEFERRED = "deferred"
STATUS_TRIAL = "trial"

_ORDER_FIELDS = (
    "id", "fabric", "queue_hours", "queue_sequence", "portion_ml", "issued_ml",
    "committed_ml", "claimed_ml", "status", "started", "multiplier", "coverage",
    "tier_qualified", "shortfall_ml",
)


class LedgerError(ValueError):
    """Raised for malformed records, state or confirmed decisions."""


def cups(ml):
    return int(ml) // CUP_ML


def portion_ml(estimate_ml, multiplier=1.0):
    """Round an estimate up to whole cups, never less than one cup."""
    multiplier = 1.0 if multiplier is None else float(multiplier)
    value = math.ceil(max(0.0, float(estimate_ml)) * multiplier / CUP_ML) * CUP_ML
    return max(CUP_ML, int(value))


def _sequence(record, index):
    for key in ("queue_sequence", "sequence", "queue_position"):
        if record.get(key) is not None:
            return int(record[key])
    return index


def _normalize_record(record, index):
    identifier = record.get("id")
    if not identifier:
        raise LedgerError("Every record needs an id.")
    portion = record.get("portion_ml")
    if portion is None:
        raise LedgerError(f"Record {identifier!r} has no portion_ml.")
    return {
        "id": identifier,
        "fabric": record.get("fabric"),
        "queue_hours": float(record.get("queue_hours") or 0.0),
        "queue_sequence": _sequence(record, index),
        "portion_ml": max(CUP_ML, int(portion)),
        "multiplier": record.get("multiplier"),
        "coverage": record.get("coverage"),
        "tier_qualified": bool(record.get("tier_qualified", not record.get("review", False))),
        "review": bool(record.get("review", False)),
    }


def _normalize(records):
    current, seen = {}, set()
    for index, record in enumerate(records):
        item = _normalize_record(record, index)
        if item["id"] in seen:
            raise LedgerError(f"Duplicate record id {item['id']!r}.")
        seen.add(item["id"])
        current[item["id"]] = item
    return current


def _priority(order):
    # Oldest queue first, then the smaller portion, then id.
    return (-order["queue_hours"], order["portion_ml"], order["id"])


def _eligible(record):
    return record is not None and not record["review"] and record["tier_qualified"]


def _refresh(order, record):
    order.update({
        "fabric": record["fabric"], "queue_hours": record["queue_hours"],
        "queue_sequence": record["queue_sequence"], "portion_ml": record["portion_ml"],
        "multiplier": record["multiplier"], "coverage": record["coverage"],
        "tier_qualified": record["tier_qualified"],
    })


def _new_order(record):
    order = {
        "id": record["id"], "fabric": record["fabric"],
        "queue_hours": record["queue_hours"], "queue_sequence": record["queue_sequence"],
        "portion_ml": record["portion_ml"], "issued_ml": 0, "committed_ml": 0,
        "claimed_ml": 0, "status": STATUS_DEFERRED, "started": False,
        "multiplier": record["multiplier"], "coverage": record["coverage"],
        "tier_qualified": record["tier_qualified"], "shortfall_ml": 0,
    }
    if _eligible(record):
        order["shortfall_ml"] = record["portion_ml"]
    else:
        order["status"] = STATUS_TRIAL
    return order


def _readback(order):
    if order["started"]:
        claimable = max(0, order["committed_ml"] - order["claimed_ml"])
        basis = "started:cups-locked-at-start"
    elif order["status"] == STATUS_ISSUED:
        claimable = max(0, order["issued_ml"] - order["claimed_ml"])
        basis = "issued:qualifying-holdout-tier"
    elif order["status"] == STATUS_STOPPED:
        claimable = 0
        basis = "stopped:old-tier-invalidated"
    elif order["status"] == STATUS_DEFERRED:
        claimable = 0
        basis = "deferred:waiting-for-free-cups"
    else:
        claimable = 0
        basis = "trial:outside-support-or-unqualified"
    return {
        "id": order["id"], "fabric": order["fabric"],
        "queue_hours": order["queue_hours"], "queue_sequence": order["queue_sequence"],
        "status": order["status"], "portion_ml": order["portion_ml"],
        "issued_ml": order["issued_ml"], "committed_ml": order["committed_ml"],
        "claimed_ml": order["claimed_ml"],
        "remaining_ml": claimable, "remaining_cups": cups(claimable),
        "multiplier": order["multiplier"], "coverage": order["coverage"],
        "tier_qualified": order["tier_qualified"], "basis": basis,
    }


def _snapshot(orders, free, shortfall_ids):
    return {
        "version": 1,
        "remaining_ml": free,
        "shortfall_ids": shortfall_ids,
        "orders": [{key: order.get(key) for key in _ORDER_FIELDS} for order in orders],
    }


def _same_tier(left, right):
    if left is None or right is None:
        return left == right
    return abs(float(left) - float(right)) <= 1e-9


def reconcile(records, capacity, state=None, confirmed=()):
    """Apply one capacity round and return the updated claim ledger.

    ``capacity`` is this round's allowance in whole 25 mL cups.  ``state`` is a
    previous return value's ``state`` field (``None`` starts fresh).
    ``confirmed`` is an ordered list of this round's decisions; each entry is
    a chair id, or a dict:

    * ``{"id": ..., "action": "start"}`` - begin the wash now; the chair is
      committed to the cups it holds at this instant.
    * ``{"id": ..., "action": "late", <record fields>}`` - a late measurement
      takes effect here.  Include ``portion_ml``, or ``estimate_ml`` plus the
      chair's ``multiplier``; omitted fields are taken from the current record.
      The whole new calibration is adopted at this point in the log.
    * ``{"id": ..., "action": "new"}`` - open an order at this point.
    * ``{"id": ..., "action": "claim", "cups": n}`` or ``"ml": n`` - a started
      wash takes cups it already holds.

    A bare id confirms as-is: start a reserved chair, otherwise open an order.
    """
    capacity = int(capacity)
    if capacity < 0:
        raise LedgerError("capacity must not be negative.")
    current = _normalize(records)
    previous = state or {}
    orders = {}
    for item in previous.get("orders", []):
        if item.get("id") is None:
            raise LedgerError("State orders need an id.")
        orders[item["id"]] = {key: item.get(key) for key in _ORDER_FIELDS}
        orders[item["id"]]["shortfall_ml"] = int(item.get("shortfall_ml") or 0)
    free = int(previous.get("remaining_ml") or 0) + capacity * CUP_ML

    stopped_ids, reissued_ids, late_ids = [], [], []
    adopted = [False]

    def release(order):
        nonlocal free
        free += order["issued_ml"]
        order["issued_ml"] = 0
        order["committed_ml"] = 0

    def mark_trial(order):
        release(order)
        order["status"] = STATUS_TRIAL
        order["shortfall_ml"] = 0

    def mark_waiting(order, record, *, invalidated):
        release(order)
        order["shortfall_ml"] = order["portion_ml"]
        order["status"] = STATUS_STOPPED if invalidated else STATUS_DEFERRED

    def fund(order, record):
        nonlocal free
        _refresh(order, record)
        order["issued_ml"] = record["portion_ml"]
        order["status"] = STATUS_ISSUED
        order["shortfall_ml"] = 0
        free -= record["portion_ml"]
        if order["id"] in stopped_ids and order["id"] not in reissued_ids:
            reissued_ids.append(order["id"])

    def claim(order, amount):
        if not order["started"] or amount <= 0:
            return
        order["claimed_ml"] = min(order["committed_ml"], order["claimed_ml"] + amount)

    def start_order(order, record):
        if not _eligible(record):
            mark_trial(order)
            return
        if order["status"] != STATUS_ISSUED:
            if free < record["portion_ml"]:
                mark_waiting(order, record, invalidated=False)
                return
            fund(order, record)
        order["started"] = True
        order["status"] = STATUS_STARTED
        order["committed_ml"] = order["issued_ml"]
        order["shortfall_ml"] = 0
        if order["id"] in stopped_ids and order["id"] not in reissued_ids:
            reissued_ids.append(order["id"])

    def bring_in_new_records():
        for identifier, record in current.items():
            if identifier not in orders:
                orders[identifier] = _new_order(record)

    def adopt_calibration():
        """Switch unstarted claims to the current calibration."""
        released = []
        for identifier, order in orders.items():
            if order["started"]:
                continue
            record = current.get(identifier)
            if record is None:
                continue
            tier_changed = not _same_tier(order["multiplier"], record["multiplier"])
            if tier_changed or order["portion_ml"] != record["portion_ml"]:
                held = order["issued_ml"] > 0 or order["status"] in (STATUS_ISSUED, STATUS_STOPPED)
                _refresh(order, record)
                if not _eligible(record):
                    mark_trial(order)
                elif held or order["status"] == STATUS_ISSUED:
                    mark_waiting(order, record, invalidated=True)
                    if identifier not in stopped_ids:
                        stopped_ids.append(identifier)
                else:
                    order["status"] = STATUS_DEFERRED
                    order["shortfall_ml"] = order["portion_ml"]
            elif not _eligible(record):
                mark_trial(order)
            else:
                order["multiplier"] = record["multiplier"]
                order["coverage"] = record["coverage"]
                order["fabric"] = record["fabric"]
                order["queue_hours"] = record["queue_hours"]
        return released

    def apply_record(identifier, payload):
        base = dict(current.get(identifier, {"id": identifier}))
        for key in ("fabric", "queue_hours", "queue_sequence", "portion_ml",
                    "multiplier", "coverage", "tier_qualified", "review"):
            if key in payload:
                base[key] = payload[key]
        if "portion_ml" not in base:
            estimate = payload.get("estimate_ml")
            if estimate is None:
                raise LedgerError(f"Late record {identifier!r} needs portion_ml or estimate_ml.")
            base["portion_ml"] = portion_ml(estimate, base.get("multiplier"))
        record = _normalize_record(base, len(current))
        current[identifier] = record
        if identifier not in orders:
            orders[identifier] = _new_order(record)
        return record

    def decide(entry):
        if isinstance(entry, str):
            identifier, action, payload = entry, "auto", {}
        elif isinstance(entry, dict):
            identifier = entry.get("id")
            if identifier is None:
                raise LedgerError("Each confirmed entry needs an id.")
            action, payload = entry.get("action", "auto"), entry
        else:
            raise LedgerError("Confirmed entries must be ids or objects.")

        if action == "late":
            apply_record(identifier, payload)
            if not adopted[0]:
                adopt_calibration()
                adopted[0] = True
            late_ids.append(identifier)
            order = orders[identifier]
            if not order["started"] and _eligible(current.get(identifier)):
                if order["status"] in (STATUS_STOPPED, STATUS_DEFERRED) and free >= order["portion_ml"]:
                    fund(order, current[identifier])
            return
        if action == "new":
            apply_record(identifier, payload)
            order = orders[identifier]
            if not order["started"] and _eligible(current[identifier]) and free >= order["portion_ml"]:
                fund(order, current[identifier])
            return

        order = orders.get(identifier)
        record = current.get(identifier)
        if order is None:
            if record is None:
                raise LedgerError(f"Confirmed action for unknown chair {identifier!r}.")
            order = _new_order(record)
            orders[identifier] = order
        if action == "claim":
            amount = payload.get("ml")
            if amount is None:
                amount = float(payload.get("cups", 0)) * CUP_ML
            claim(order, int(round(float(amount))))
            return
        if order["started"]:
            return
        if action == "auto":
            action = "start" if order["status"] == STATUS_ISSUED else "new"
        if action == "new":
            if _eligible(record) and free >= order["portion_ml"]:
                fund(order, record)
            return
        if action != "start":
            raise LedgerError(f"Unknown confirmed action {action!r}.")
        start_order(order, record)

    has_late = any(
        (isinstance(entry, dict) and entry.get("action") == "late") for entry in confirmed
    )

    # 1. Adopt the calibration now unless a late record must be replayed in
    #    confirmation order first.
    bring_in_new_records()
    if not has_late:
        adopt_calibration()
        adopted[0] = True

    # 2. Replay decisions in confirmation order.
    for entry in confirmed:
        decide(entry)
    if not adopted[0]:
        adopt_calibration()
        adopted[0] = True
    bring_in_new_records()

    previous_ids = {item["id"] for item in previous.get("orders", [])}

    def unfunded(order):
        return (
            order["id"] in current and not order["started"]
            and order["status"] in (STATUS_DEFERRED, STATUS_STOPPED)
            and order["issued_ml"] == 0 and _eligible(current[order["id"]])
        )

    # 3. Leftover first makes up the shortfall (欠量).  Each owed chair is paid
    #    in queue priority; when the oldest one no longer fits, funding stops
    #    and the leftover is held for it rather than spent on younger chairs.
    debts = sorted(
        (order for order in orders.values()
         if unfunded(order) and (order["id"] in previous_ids or order["shortfall_ml"] > 0)),
        key=_priority,
    )
    blocked = False
    for order in debts:
        record = current[order["id"]]
        if free >= record["portion_ml"]:
            fund(order, record)
        else:
            blocked = True
            break

    # 4. Brand-new orders only after every old shortfall is covered.
    if not blocked and not any(unfunded(order) for order in orders.values()):
        fresh = sorted(
            (order for order in orders.values() if unfunded(order)),
            key=_priority,
        )
        for order in fresh:
            record = current[order["id"]]
            if free < record["portion_ml"]:
                break
            fund(order, record)

    shortfall_ids = sorted(
        order["id"] for order in orders.values()
        if order["id"] in current and not order["started"]
        and order["status"] in (STATUS_DEFERRED, STATUS_STOPPED)
        and order["issued_ml"] == 0 and _eligible(current[order["id"]])
    )
    shortfall_ml = sum(
        current[identifier]["portion_ml"] for identifier in shortfall_ids
    )

    ordered = sorted(orders.values(), key=_priority)
    chairs = [_readback(order) for order in ordered]
    issued = [chair for chair in chairs if chair["status"] in (STATUS_ISSUED, STATUS_STARTED)]
    by_fabric = {}
    for chair in issued:
        by_fabric[chair["fabric"]] = by_fabric.get(chair["fabric"], 0) + chair["issued_ml"]

    return {
        "capacity_unit": "quarter_deciliter_portions",
        "capacity": capacity,
        "capacity_ml": capacity * CUP_ML,
        "issued_ml": sum(chair["issued_ml"] for chair in chairs),
        "portioned_ml": sum(chair["issued_ml"] for chair in chairs),
        "remaining_ml": free,
        "remaining_cups": cups(free),
        "reserved_for_shortfall_ml": shortfall_ml,
        "shortfall_ml": shortfall_ml,
        "milliliters_by_fabric": dict(sorted(by_fabric.items())),
        "chairs": chairs,
        "items": issued,
        "deferred_portion_ids": [
            order["id"] for order in ordered
            if order["id"] in current and not order["started"]
            and order["status"] in (STATUS_DEFERRED, STATUS_STOPPED)
            and order["issued_ml"] == 0 and _eligible(current[order["id"]])
        ],
        "trial_application_ids": sorted(
            order["id"] for order in orders.values() if order["status"] == STATUS_TRIAL
        ),
        "stopped_ids": sorted(set(stopped_ids)),
        "reissued_ids": sorted(set(reissued_ids)),
        "late_ids": sorted(set(late_ids)),
        "state": _snapshot(ordered, free, shortfall_ids),
    }


def readback(records, chair_id, capacity=0, state=None, confirmed=()):
    """Reconcile one round, then report a single chair's remaining cups."""
    result = reconcile(records, capacity, state=state, confirmed=confirmed)
    for chair in result["chairs"]:
        if chair["id"] == chair_id:
            return {
                "chair": chair,
                "remaining_ml": result["remaining_ml"],
                "remaining_cups": result["remaining_cups"],
                "state": result["state"],
            }
    raise LedgerError(f"Unknown chair {chair_id!r}.")


def plan(records, capacity):
    """Stateless single-round allocation used by the read-only release route."""
    result = reconcile(records, capacity)
    return {
        "capacity_unit": result["capacity_unit"],
        "items": [
            {
                "id": chair["id"], "fabric": chair["fabric"],
                "portion_ml": chair["issued_ml"], "expected_fluid_ml": chair["portion_ml"],
                "multiplier": chair["multiplier"], "coverage": chair["coverage"],
                "review": False,
            }
            for chair in result["items"]
        ],
        "chairs": result["chairs"],
        "portioned_ml": result["portioned_ml"],
        "remaining_ml": result["remaining_ml"],
        "milliliters_by_fabric": result["milliliters_by_fabric"],
        "deferred_portion_ids": result["deferred_portion_ids"],
        "trial_application_ids": result["trial_application_ids"],
    }
