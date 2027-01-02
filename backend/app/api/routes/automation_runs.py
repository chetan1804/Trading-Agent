"""Run history: each scheduled strategy run and automatic fill pass, newest first."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request

from app.services.automation_runs import get_run, list_runs

router = APIRouter(prefix="/api", tags=["automation runs"])


@router.get("/automation-runs")
async def list_automation_runs(
    request: Request,
    kind: Literal["schedules", "fills"] | None = None,
    limit: int = Query(default=20, ge=1, le=200),
    details: bool = Query(default=False, description="Include per-item results"),
) -> dict[str, object]:
    runs = await list_runs(request.app.state, kind=kind, limit=limit)
    if not details:
        runs = [{key: value for key, value in run.items() if key != "details"} for run in runs]
    return {"count": len(runs), "runs": runs}


@router.get("/automation-runs/{run_id}")
async def get_automation_run(run_id: str, request: Request) -> dict[str, object]:
    run = await get_run(request.app.state, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"no automation run {run_id}")
    return run
