from typing import Annotated
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from src.enums import Role, Verdict
from src.security import current_user, require
from src.schemas.runs import LedgerInput, LedgerView, ReadbackView
from src.services import exports, reviews


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    verdict: Verdict
    note: str = Field(min_length=8, max_length=600)


class ReviewItem(ReviewInput):
    run_id: UUID
    reviewer: str
    created_at: datetime


router = APIRouter(prefix="/runs/{run_id}", tags=["Review and handoff"])


@router.put("/review", response_model=ReviewItem)
def submit_review(run_id: UUID, data: ReviewInput, user=Depends(require(Role.REVIEWER))):
    return reviews.decide(run_id, user["id"], data)


@router.get("/release")
def release(run_id: UUID, _user=Depends(current_user)):
    return exports.publication(run_id)


@router.get("/release.csv", response_class=Response)
def download(run_id: UUID, _user=Depends(current_user)):
    release = exports.publication(run_id)
    return Response(
        exports.render_csv(release), media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{release["resource"]}-{run_id}.csv"'},
    )


@router.get("/release/upholstery-station-allocation")
def handoff_plan(
    run_id: UUID,
    capacity: Annotated[int, Query(ge=0, le=500)],
    _user=Depends(current_user),
):
    return exports.allocation(run_id, capacity)


@router.put("/release/upholstery-station-allocation", response_model=LedgerView)
def confirm_claims(run_id: UUID, data: LedgerInput, user=Depends(require(Role.ANALYST))):
    return exports.update_ledger(run_id, data, user["id"])


@router.get("/release/upholstery-station-allocation/chairs/{chair_id}", response_model=ReadbackView)
def chair_readback(
    run_id: UUID,
    chair_id: str,
    capacity: Annotated[int, Query(ge=0, le=500)] = 0,
    _user=Depends(current_user),
):
    return exports.readback(run_id, chair_id, capacity)
