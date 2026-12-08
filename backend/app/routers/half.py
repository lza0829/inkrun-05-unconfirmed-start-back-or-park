"""半开确认席 / 未决打断的 HTTP 面。

所有路径沿用项目中文路由风格；并发关键区在服务层用 HALF_LOCK 串行。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.db import db
from app.services import half_interrupt, half_seat

router = APIRouter()


class ModeBody(BaseModel):
    mode: str


class SeatBody(BaseModel):
    session_id: str = ""
    mode: str | None = None
    resume: bool = False


class ReasonBody(BaseModel):
    reason: str = "切走或关页，人未确认"


class ReenterBody(BaseModel):
    session_id: str = ""


def _value_error(e: ValueError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(e))


@router.get("/半口")
def api_half_mode():
    with db() as con:
        return half_seat.mode_bundle(con)


@router.put("/半口")
def api_half_set_mode(body: ModeBody):
    try:
        return half_seat.set_mode(body.mode)
    except ValueError as e:
        raise _value_error(e) from e


@router.get("/半态")
def api_half_state():
    from app.db import db

    with db() as con:
        return half_seat.half_state(con)


@router.post("/作业/{job_id}/确认席")
def api_open_seat(job_id: int, body: SeatBody | None = None):
    body = body or SeatBody()
    try:
        return half_seat.open_seat(
            job_id,
            session_id=body.session_id or "",
            mode=body.mode,
            resume=bool(body.resume),
        )
    except half_seat.HalfConflict as e:
        raise HTTPException(status_code=409, detail=e.payload or str(e)) from e
    except ValueError as e:
        raise _value_error(e) from e


@router.get("/确认席/{token}")
def api_get_seat(token: str):
    try:
        return half_seat.get_seat(token)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.post("/确认席/{token}/口档")
def api_stamp_seat_mode(token: str, body: ModeBody):
    try:
        return half_seat.stamp_seat_mode(token, body.mode)
    except ValueError as e:
        raise _value_error(e) from e


@router.post("/确认席/{token}/打断")
def api_interrupt_seat(token: str, body: ReasonBody | None = None):
    # body 可选：前端 sendBeacon 用 Blob 发 JSON；空体/无体时用默认原因。
    reason = (body.reason if body else None) or "切走或关页，人未确认"
    try:
        return half_interrupt.interrupt_token(token, reason)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.post("/确认席/{token}/席内取消")
def api_cancel_seat(token: str):
    try:
        return half_seat.cancel_seat(token)
    except half_seat.HalfConflict as e:
        raise HTTPException(status_code=409, detail=e.payload or str(e)) from e
    except ValueError as e:
        raise _value_error(e) from e


@router.post("/确认席/{token}/续接")
def api_resume_seat(token: str):
    try:
        return half_seat.resume_seat(token)
    except ValueError as e:
        raise _value_error(e) from e


@router.post("/作业/{job_id}/释放未决")
def api_release_hold(job_id: int):
    try:
        return half_seat.release_hold_job(job_id)
    except ValueError as e:
        raise _value_error(e) from e


@router.post("/半重进")
def api_reenter(body: ReenterBody | None = None):
    body = body or ReenterBody()
    return half_interrupt.reenter(body.session_id or "")
