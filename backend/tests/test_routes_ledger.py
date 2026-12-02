"""End-to-end ledger contract through the FastAPI routes, with in-memory doubles."""

import uuid
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from src.app import app
from src.domain import algorithm
from src.domain.contract import Parameters
from src.domain.fixture import sample_rows
from src.enums import Verdict
from src.security import issue_token


class Memory:
    def __init__(self):
        self.datasets = {}
        self.runs = {}
        self.reviews = {}
        self.ledgers = {}
        self.audit = []
        self.users = {
            name: {"id": uuid.uuid4(), "username": name, "role": name}
            for name in ("analyst", "reviewer", "reader")
        }


MEMORY = Memory()


class FakeCursor:
    def __init__(self, memory, statement, args):
        self.memory, self.statement, self.args, self.result = memory, statement, args, None
        self._apply()

    def _apply(self):
        text = " ".join(self.statement.split())
        memory = self.memory
        if text.startswith("SELECT pg_advisory"):
            self.result = None
        elif "INSERT INTO upholstery_ledgers" in text:
            run_id, state = self.args[0], self.args[1]
            memory.ledgers[run_id] = {"run_id": run_id, "state": state.obj if hasattr(state, "obj") else state, "updated_by": self.args[2]}
        elif "FROM upholstery_ledgers" in text:
            self.result = memory.ledgers.get(self.args[0])
        elif "FROM runs WHERE id=%s" in text:
            self.result = memory.runs.get(self.args[0])
        elif "WHERE r.run_id=%s" in text:
            stored = memory.reviews.get(self.args[0])
            self.result = {**stored, "run_id": self.args[0]} if stored else None
        elif "FROM users" in text and "WHERE id=%s" in text:
            wanted = self.args[0]
            self.result = next(
                (user for user in memory.users.values() if str(user["id"]) == str(wanted)), None,
            )
        elif "INSERT INTO audit_events" in text:
            memory.audit.append(self.args)
        else:
            self.result = None

    def fetchone(self):
        return self.result

    def fetchall(self):
        return [self.result] if self.result else []


class FakeConnection:
    def __init__(self, memory):
        self.memory = memory

    def execute(self, statement, args=()):
        return FakeCursor(self.memory, statement, args)


@contextmanager
def fake_connection(*_args, **_kwargs):
    yield FakeConnection(MEMORY)


@pytest.fixture(autouse=True)
def seed(monkeypatch):
    MEMORY.__init__()
    monkeypatch.setattr("src.database.pool.connection", fake_connection)
    rows = algorithm.evaluate(sample_rows(), Parameters())["records"]
    run_id = uuid.uuid4()
    MEMORY.runs[run_id] = {
        "id": run_id, "dataset_id": uuid.uuid4(),
        "report": {
            "dataset_sha256": "a" * 64,
            "artifact": {"columns": list(rows[0]), "records": rows},
            "handoff": {"action": "portion_upholstery_workbench_fluid"},
        },
    }
    MEMORY.reviews[run_id] = {"verdict": Verdict.APPROVE, "note": "ready enough"}
    yield run_id


def client():
    return TestClient(app)


def auth(role):
    return {"Authorization": f"Bearer {issue_token(str(MEMORY.users[role]['id']))}"}


def test_ledger_put_and_readback(seed):
    run_id = seed
    web = client()
    first = web.put(
        f"/api/runs/{run_id}/release/upholstery-station-allocation",
        json={"capacity": 20, "confirmed": []},
        headers=auth("analyst"),
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["issued_ml"] <= 20 * 25
    assert body["remaining_ml"] == 20 * 25 - body["issued_ml"]
    chair = body["items"][0]
    read = web.get(
        f"/api/runs/{run_id}/release/upholstery-station-allocation/chairs/{chair['id']}",
        headers=auth("reader"),
    )
    assert read.status_code == 200, read.text
    assert read.json()["remaining_cups"] == chair["issued_ml"] // 25
    assert read.json()["basis"]


def test_ledger_requires_analyst(seed):
    run_id = seed
    web = client()
    forbidden = web.put(
        f"/api/runs/{run_id}/release/upholstery-station-allocation",
        json={"capacity": 1, "confirmed": []},
        headers=auth("reader"),
    )
    assert forbidden.status_code == 403


def test_ledger_state_persists_between_puts(seed):
    run_id = seed
    web = client()
    first = web.put(
        f"/api/runs/{run_id}/release/upholstery-station-allocation",
        json={"capacity": 30, "confirmed": []},
        headers=auth("analyst"),
    ).json()
    chair_id = first["items"][0]["id"]
    second = web.put(
        f"/api/runs/{run_id}/release/upholstery-station-allocation",
        json={"capacity": 0, "confirmed": [{"id": chair_id, "action": "start"}]},
        headers=auth("analyst"),
    ).json()
    started = [chair for chair in second["chairs"] if chair["id"] == chair_id][0]
    assert started["status"] == "started"
    assert started["committed_ml"] == first["items"][0]["issued_ml"]


def test_invalid_decision_returns_problem(seed):
    run_id = seed
    web = client()
    broken = web.put(
        f"/api/runs/{run_id}/release/upholstery-station-allocation",
        json={"capacity": 1, "confirmed": [{"id": "missing-chair"}]},
        headers=auth("analyst"),
    )
    assert broken.status_code == 422
    assert broken.json()["code"] == "invalid_ledger_decision"


def test_readback_unknown_chair_is_404(seed):
    run_id = seed
    web = client()
    missing = web.get(
        f"/api/runs/{run_id}/release/upholstery-station-allocation/chairs/nope",
        headers=auth("reader"),
    )
    assert missing.status_code == 404
    assert missing.json()["code"] == "chair_missing"
