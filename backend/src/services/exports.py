import csv
import io

from src.database import pool
from src.domain import handoff, ledger
from src.domain.contract import RESOURCE
from src.enums import Verdict
from src.errors import Problem
from src.models import ledgers, reviews, runs
from src.models import audit


def publication(run_id):
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        review = reviews.retrieve(conn, run_id)
    if review is None or review["verdict"] != Verdict.APPROVE:
        raise Problem(409, "release_not_approved", "Publication requires reviewer approval.")
    return {
        "release_id": run_id,
        "resource": RESOURCE,
        "dataset_id": run["dataset_id"],
        "dataset_sha256": run["report"]["dataset_sha256"],
        "handoff": run["report"]["handoff"],
        "artifact": run["report"]["artifact"],
        "review": review,
    }


def render_csv(release):
    artifact = release["artifact"]
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=artifact["columns"])
    writer.writeheader()
    for row in artifact["records"]:
        # Untrusted sample IDs and categories must not become spreadsheet formulas.
        safe = {
            key: "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
            for key, value in row.items()
        }
        writer.writerow(safe)
    return buffer.getvalue()


def allocation(run_id, capacity):
    released = publication(run_id)
    plan = handoff.plan(released["artifact"]["records"], capacity)
    return {
        **plan,
        "capacity": capacity,
        "release_id": released["release_id"],
        "dataset_sha256": released["dataset_sha256"],
        "action": released["handoff"]["action"],
    }


def _released_records(run_id):
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        review = reviews.retrieve(conn, run_id)
    if review is None or review["verdict"] != Verdict.APPROVE:
        raise Problem(409, "release_not_approved", "Publication requires reviewer approval.")
    return run, run["report"]["artifact"]["records"]


def _ledger_state(conn, run_id):
    stored = ledgers.retrieve(conn, run_id)
    return stored["state"] if stored else None


def _lock(conn, run_id):
    # Serialise rounds per run even before the first row exists, so two
    # first-time confirmations cannot both reconcile against an empty ledger.
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"upholstery-ledger:{run_id}",))


def _run_ledger(records, capacity, state, confirmed):
    try:
        return ledger.reconcile(records, capacity, state=state, confirmed=confirmed)
    except ledger.LedgerError as error:
        raise Problem(422, "invalid_ledger_decision", str(error)) from None


def update_ledger(run_id, data, actor_id):
    records = _released_records(run_id)[1]
    confirmed = [entry.decision() for entry in data.confirmed]
    with pool.connection() as conn:
        # Whichever round commits first is the one the next round reconciles
        # against, so "先确认的算" holds under concurrency.
        _lock(conn, run_id)
        state = _ledger_state(conn, run_id)
        result = _run_ledger(records, data.capacity, state, confirmed)
        ledgers.save(conn, run_id, result["state"], actor_id)
        audit.record(conn, actor_id, "ledger.updated", run_id, {
            "capacity": data.capacity,
            "confirmed": [entry["id"] for entry in confirmed],
            "stopped": result["stopped_ids"], "reissued": result["reissued_ids"],
        })
    return {**result, "release_id": run_id}


def readback(run_id, chair_id, capacity=0):
    """Report one chair's remaining cups against the persisted ledger.

    Read-only: ``capacity`` is only projected when the station wants to see how
    an extra round would land; nothing is persisted.  By default the persisted
    ledger is replayed as-is (zero new capacity).
    """
    records = _released_records(run_id)[1]
    with pool.connection() as conn:
        state = _ledger_state(conn, run_id)
    result = _run_ledger(records, capacity, state, [])
    for chair in result["chairs"]:
        if chair["id"] == chair_id:
            return {
                "chair": chair,
                "remaining_ml": chair["remaining_ml"],
                "remaining_cups": chair["remaining_cups"],
                "free_ml": result["remaining_ml"],
                "free_cups": result["remaining_cups"],
                "shortfall_ml": result["shortfall_ml"],
                "basis": chair["basis"],
                "state": result["state"],
            }
    raise Problem(404, "chair_missing", f"Unknown chair {chair_id!r}.")
