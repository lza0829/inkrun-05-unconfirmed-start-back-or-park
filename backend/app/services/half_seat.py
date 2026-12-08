"""半开确认席生命周期与“半态”只读快照。

确认席是“开打”前的一道人确认闸：
- 开席只登记 half_seats（状态 待确认），不动 jobs.status / heads.state / locks，
  也不写“开打”事记；
- 未决打断的收口分派在 app.services.half_interrupt，按席位拍下的 mode
  交给 half_leave_rollback / half_leave_hold 两个包；
- 确认成功仍走 spool.start_print（唯一落开打闩、写开打中、记开打事记的地方），
  并通过 resolve_on_confirm 在同一事务里把席位/未决台账对齐。
"""
from __future__ import annotations

import secrets

from app.db import db, log, one, rows
from app.services.half_lock import HALF_LOCK
from app.services.half_leave_rollback import rollback as rollback_mod

MODES = ("rollback", "hold")
MODE_LABEL = {"rollback": "退回排队", "hold": "未决占机"}

# 席位仍具活动性的状态：刚弹出待确认，或占机档收口后等待再进指认。
ACTIVE_SEAT_STATES = ("待确认", "未决占机")
TERMINAL_SEAT_STATES = ("已确认", "已取消", "已退回")


class HalfConflict(Exception):
    """同笔/同机头已有未决确认席，需要冲突上报或显式续接。"""

    def __init__(self, message: str, payload: dict | None = None):
        super().__init__(message)
        self.payload = payload or {}


def token() -> str:
    return "HS-" + secrets.token_hex(8)


def current_mode(con) -> str:
    p = one(con, "SELECT half_leave_mode FROM policy WHERE id=1")
    mode = (p or {}).get("half_leave_mode") or "rollback"
    return mode if mode in MODES else "rollback"


def mode_bundle(con) -> dict:
    mode = current_mode(con)
    return {
        "口档": mode,
        "口档标签": MODE_LABEL[mode],
        "口档选项": [{"value": m, "label": MODE_LABEL[m]} for m in MODES],
    }


def seat_bundle(con, seat: dict) -> dict:
    job = one(
        con,
        "SELECT id,title,head_id,pages,status,queue_pos,note FROM jobs WHERE id=?",
        (seat["job_id"],),
    )
    head = one(con, "SELECT id,name,media,state FROM heads WHERE id=?", (seat["head_id"],))
    hold = one(con, "SELECT * FROM half_holds WHERE seat_id=?", (seat["id"],))
    d = dict(seat)
    d["mode_label"] = MODE_LABEL.get(seat["mode"], seat["mode"])
    d["作业"] = job
    d["机头"] = head
    d["未决占用"] = hold
    d["可续接"] = seat["state"] == "未决占机"
    return d


def half_state(con) -> dict:
    """再进后必须可读的“口档 + 确认席 + 未决占用 + 机头态”一次对齐快照。"""
    seats = rows(con, "SELECT * FROM half_seats ORDER BY id DESC LIMIT 200")
    holds = rows(
        con,
        """SELECT h.*, j.title AS job_title, j.status AS job_status,
                  hd.name AS head_name, hd.state AS head_state
             FROM half_holds h
             JOIN jobs j ON j.id = h.job_id
             JOIN heads hd ON hd.id = h.head_id
            ORDER BY h.id DESC""",
    )
    heads = rows(con, "SELECT * FROM heads ORDER BY id")
    locks = rows(con, "SELECT * FROM locks ORDER BY head_id")
    lock_map = {l["head_id"]: l for l in locks}
    active_holds = [h for h in holds if h["state"] == "未决"]
    hold_by_head = {h["head_id"]: h for h in active_holds}

    head_occupancy = []
    for h in heads:
        lk = lock_map.get(h["id"]) or {}
        hh = hold_by_head.get(h["id"])
        active_seat = one(
            con,
            "SELECT * FROM half_seats WHERE head_id=? AND state IN ('待确认','未决占机') "
            "ORDER BY id DESC LIMIT 1",
            (h["id"],),
        )
        head_occupancy.append(
            {
                "head_id": h["id"],
                "机头名称": h["name"],
                "机头态": h["state"],
                "开打闩占": bool(lk.get("held")),
                "闩作业": lk.get("job_id"),
                "未决作业": hh["job_id"] if hh else None,
                "未决席位": hh["seat_id"] if hh else None,
                "确认席态": active_seat["state"] if active_seat else None,
                "确认席token": active_seat["token"] if active_seat else None,
            }
        )

    return {
        **mode_bundle(con),
        "确认席": [seat_bundle(con, s) for s in seats],
        "未决占机": holds,
        "活动未决": active_holds,
        "机头占用": head_occupancy,
        "未决作业": rows(con, "SELECT * FROM jobs WHERE status='未决确认' ORDER BY id"),
    }


def set_mode(mode: str) -> dict:
    if mode not in MODES:
        raise ValueError(f"未知口档：{mode}（只支持 rollback/hold）")
    with HALF_LOCK:
        with db() as con:
            con.execute("UPDATE policy SET half_leave_mode=? WHERE id=1", (mode,))
            log(con, "半口", f"未决打断口档拨为「{MODE_LABEL[mode]}」({mode})，仅对新确认席生效")
            return mode_bundle(con)


def open_seat(
    job_id: int,
    session_id: str = "",
    mode: str | None = None,
    resume: bool = False,
) -> dict:
    with HALF_LOCK:
        with db() as con:
            job = one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))
            if not job:
                raise ValueError("作业不存在")
            if job["status"] in ("已完成", "已取消", "已作废"):
                raise ValueError(f"作业状态为{job['status']}，不能弹确认席")

            use_mode = mode if mode in MODES else current_mode(con)

            existing = one(
                con,
                "SELECT * FROM half_seats WHERE job_id=? AND state IN ('待确认','未决占机') "
                "ORDER BY id DESC LIMIT 1",
                (job_id,),
            )
            if existing:
                if existing["state"] == "待确认":
                    # 同笔重复点“开打”：幂等回到同一席，不另开。
                    return {
                        "席位": seat_bundle(con, existing),
                        "续接": False,
                        "已存在": True,
                        **mode_bundle(con),
                    }
                # 占机档收口后的未决席：再点同笔 → 默认冲突；resume 才续接。
                hold = one(
                    con,
                    "SELECT * FROM half_holds WHERE seat_id=? AND state='未决'",
                    (existing["id"],),
                )
                payload = {
                    "code": "HALF_HOLD_CONFLICT",
                    "message": (
                        f"作业#{job_id} 有未决确认席#{existing['id']}仍占机头 "
                        f"{existing['head_id']}，再点同笔须冲突或续接"
                    ),
                    "席位": seat_bundle(con, existing),
                    "未决占用": hold,
                }
                if not resume:
                    raise HalfConflict(payload["message"], payload)
                con.execute(
                    "UPDATE half_seats SET state='待确认', updated_at=datetime('now') WHERE id=?",
                    (existing["id"],),
                )
                log(
                    con,
                    "确认席",
                    f"确认席#{existing['id']} token={existing['token']} 再进续接未决："
                    f"作业#{job_id} 仍指认在机头 {existing['head_id']}（占机台账保留）",
                )
                resumed = one(con, "SELECT * FROM half_seats WHERE id=?", (existing["id"],))
                return {"席位": seat_bundle(con, resumed), "续接": True, "已存在": True, **mode_bundle(con)}

            busy = one(
                con,
                "SELECT * FROM half_seats WHERE head_id=? AND state IN ('待确认','未决占机') "
                "AND job_id<>? ORDER BY id DESC LIMIT 1",
                (job["head_id"], job_id),
            )
            if busy:
                raise HalfConflict(
                    f"机头 {job['head_id']} 已有确认席#{busy['id']}（作业#{busy['job_id']}）未决",
                    {
                        "code": "HALF_HEAD_SEAT_BUSY",
                        "message": f"机头 {job['head_id']} 的确认席#{busy['id']} 未决",
                        "席位": seat_bundle(con, busy),
                    },
                )

            tk = token()
            cur = con.execute(
                "INSERT INTO half_seats(token,job_id,head_id,mode,session_id,state) "
                "VALUES (?,?,?,?,?, '待确认')",
                (tk, job_id, job["head_id"], use_mode, session_id or ""),
            )
            seat_id = cur.lastrowid
            log(
                con,
                "确认席",
                f"作业#{job_id}《{job['title']}》对机头 {job['head_id']} 弹出确认席#{seat_id} "
                f"token={tk} · 未决口档={MODE_LABEL[use_mode]} · 前端会话={session_id or '无'}；"
                f"尚未确认，未落开打闩、无开打成功事记",
            )
            seat = one(con, "SELECT * FROM half_seats WHERE id=?", (seat_id,))
            return {"席位": seat_bundle(con, seat), "续接": False, "已存在": False, **mode_bundle(con)}


def get_seat(token_value: str) -> dict:
    with HALF_LOCK:
        with db() as con:
            seat = one(con, "SELECT * FROM half_seats WHERE token=?", (token_value,))
            if not seat:
                raise ValueError("确认席不存在")
            return seat_bundle(con, seat)


def stamp_seat_mode(token_value: str, mode: str) -> dict:
    """确认席旁的口拨开关：同时拨全局口档（影响新席）并拍下本席快照。"""
    if mode not in MODES:
        raise ValueError(f"未知口档：{mode}（只支持 rollback/hold）")
    with HALF_LOCK:
        with db() as con:
            seat = one(con, "SELECT * FROM half_seats WHERE token=?", (token_value,))
            if not seat:
                raise ValueError("确认席不存在")
            if seat["state"] != "待确认":
                raise ValueError("确认席已收口，口档快照不可改；请对新确认席拨档")
            con.execute("UPDATE policy SET half_leave_mode=? WHERE id=1", (mode,))
            con.execute(
                "UPDATE half_seats SET mode=?, updated_at=datetime('now') WHERE id=?",
                (mode, seat["id"]),
            )
            log(
                con,
                "半口",
                f"确认席#{seat['id']} 旁口拨为「{MODE_LABEL[mode]}」({mode})，"
                f"本席按此档收口，全局新席默认同档",
            )
            updated = one(con, "SELECT * FROM half_seats WHERE id=?", (seat["id"],))
            return {"席位": seat_bundle(con, updated), **mode_bundle(con)}


def cancel_seat(token_value: str) -> dict:
    """席内取消：只关确认席，作业与机头一律不动。

    这是确认席自己的取消口，不是取消栏的中止放闩（spool.cancel_job）。
    """
    with HALF_LOCK:
        with db() as con:
            seat = one(con, "SELECT * FROM half_seats WHERE token=?", (token_value,))
            if not seat:
                raise ValueError("确认席不存在")
            if seat["state"] in TERMINAL_SEAT_STATES:
                return {"席位": seat_bundle(con, seat), "已关闭": True}
            if seat["state"] == "未决占机":
                raise ValueError("该席已按未决占机档收口，请续接确认或用“释放未决退回排队”")
            hold = one(
                con,
                "SELECT * FROM half_holds WHERE seat_id=? AND state='未决'",
                (seat["id"],),
            )
            if hold:
                raise ValueError("该席有活动未决占用，请用释放未决入口")
            con.execute(
                "UPDATE half_seats SET state='已取消', resolved_at=datetime('now'), "
                "updated_at=datetime('now') WHERE id=?",
                (seat["id"],),
            )
            log(
                con,
                "确认席",
                f"确认席#{seat['id']} token={token_value} 席内取消：席关闭，"
                f"作业#{seat['job_id']} 仍在假脱机，机头 {seat['head_id']} 未占",
            )
            updated = one(con, "SELECT * FROM half_seats WHERE id=?", (seat["id"],))
            return {"席位": seat_bundle(con, updated), "已关闭": True}


def resume_seat(token_value: str) -> dict:
    with HALF_LOCK:
        with db() as con:
            seat = one(con, "SELECT * FROM half_seats WHERE token=?", (token_value,))
            if not seat:
                raise ValueError("确认席不存在")
            if seat["state"] == "待确认":
                return {"席位": seat_bundle(con, seat), "续接": True, "已存在": True}
            if seat["state"] == "未决占机":
                con.execute(
                    "UPDATE half_seats SET state='待确认', updated_at=datetime('now') WHERE id=?",
                    (seat["id"],),
                )
                log(
                    con,
                    "确认席",
                    f"确认席#{seat['id']} token={token_value} 显式续接，"
                    f"未决占用台账保留，作业#{seat['job_id']} 仍指认机头 {seat['head_id']}",
                )
                updated = one(con, "SELECT * FROM half_seats WHERE id=?", (seat["id"],))
                return {"席位": seat_bundle(con, updated), "续接": True, "已存在": True}
            raise ValueError(f"确认席状态为{seat['state']}，不能续接")


def release_hold_job(job_id: int) -> dict:
    """占机档再进后的显式出口：释放未决 → 退回档收口（作业回排队、机头空闲）。"""
    with HALF_LOCK:
        with db() as con:
            hold = one(
                con,
                "SELECT * FROM half_holds WHERE job_id=? AND state='未决' ORDER BY id DESC LIMIT 1",
                (job_id,),
            )
            if not hold:
                raise ValueError(f"作业#{job_id} 没有活动的未决占机")
            seat = one(con, "SELECT * FROM half_seats WHERE id=?", (hold["seat_id"],))
            if not seat:
                raise ValueError("未决台账指向的确认席不存在")
            updated = rollback_mod.settle(con, seat, "再进后操作员释放未决，选择退回排队")
            return {"席位": seat_bundle(con, updated), "收口档": "rollback"}


def resolve_on_confirm(con, job_id: int) -> None:
    """spool.start_print 同一事务内调用：确认成功，席位/未决台账全部对齐到已确认。"""
    seats = rows(
        con,
        "SELECT * FROM half_seats WHERE job_id=? AND state IN ('待确认','未决占机')",
        (job_id,),
    )
    for s in seats:
        con.execute(
            "UPDATE half_seats SET state='已确认', resolved_at=datetime('now'), "
            "updated_at=datetime('now') WHERE id=?",
            (s["id"],),
        )
        con.execute(
            "UPDATE half_holds SET state='已确认', released_at=datetime('now') "
            "WHERE seat_id=? AND state='未决'",
            (s["id"],),
        )
        log(
            con,
            "确认席",
            f"确认席#{s['id']} 点确认成功（口档={MODE_LABEL.get(s['mode'], s['mode'])}）："
            f"作业#{job_id} 进入开打中，确认席与未决台账收口",
        )


def cleanup_on_job_cancelled(con, job_id: int) -> None:
    """取消栏中止作业时的对齐钩子：连带关闭该作业的确认席/未决台账。

    取消栏走的是 spool.cancel_job 的中止放闩语义，与确认席旁的未决打断
    选择是两条入口；这里只保证五本账不留撕裂。
    """
    seats = rows(
        con,
        "SELECT * FROM half_seats WHERE job_id=? AND state IN ('待确认','未决占机')",
        (job_id,),
    )
    for s in seats:
        con.execute(
            "UPDATE half_seats SET state='已取消', resolved_at=datetime('now'), "
            "updated_at=datetime('now') WHERE id=?",
            (s["id"],),
        )
        con.execute(
            "UPDATE half_holds SET state='已释放', released_at=datetime('now') "
            "WHERE seat_id=? AND state='未决'",
            (s["id"],),
        )
        log(
            con,
            "确认席",
            f"作业#{job_id} 经取消栏中止放闩，关联确认席#{s['id']} 一并关闭、未决占用释放",
        )
