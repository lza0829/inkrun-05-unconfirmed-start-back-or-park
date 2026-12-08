"""half_leave_hold —— 未决打断「未决占机档」收口。

语义（与 half_leave_rollback 互斥，不得串）：
确认席弹出后，人既不确认也不席内取消就切走/关页，打断收口走本档时：
1. 未决仍占机：作业记为新状态「未决确认」并撤出普通排队（queue_pos=0），
   假脱机列的“可开打”名单不得把它当普通排队笔；
2. 机头态写「未决占机」，并在 half_holds 落一条活动未决台账
   （区别于确认成功才写的 locks 开打闩）；
3. 再进必须能指认这笔未决：再点同笔默认 409 冲突（带席位/台账），
   或显式续接同一确认席；点确认成功后两档都进「开打中」。
合缝必须能读到这份占用，绝不能把该机头写成完全空闲。
"""
from __future__ import annotations

from app.db import log, one

MODE = "hold"
MODE_LABEL = "未决占机"


def settle(con, seat: dict, reason: str = "未决打断") -> dict:
    """在调用方事务内执行占机档收口（幂等：重复打断只刷新同一条 hold）。"""
    job_id = seat["job_id"]
    head_id = seat["head_id"]
    seat_id = seat["id"]
    job = one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))
    if not job:
        raise ValueError(f"确认席#{seat_id} 指向的作业#{job_id} 不存在")

    # 竞态兜底：确认成功先赢则不得再占机。
    if job["status"] == "开打中":
        con.execute(
            "UPDATE half_seats SET state='已确认', resolved_at=datetime('now'), "
            "updated_at=datetime('now') WHERE id=? AND state IN ('待确认','未决占机')",
            (seat_id,),
        )
        return one(con, "SELECT * FROM half_seats WHERE id=?", (seat_id,))

    # 同一机头同时只允许一笔活动未决（单席独占模型）。
    other = one(
        con,
        "SELECT * FROM half_holds WHERE head_id=? AND state='未决' AND seat_id<>?",
        (head_id, seat_id),
    )
    if other:
        raise ValueError(
            f"机头 {head_id} 已有其它未决占机席#{other['seat_id']}，不能重复占机"
        )

    # 1) 作业撤出普通排队，记为可指认的未决确认笔。
    con.execute(
        "UPDATE jobs SET status='未决确认', queue_pos=0, note=? WHERE id=?",
        ("确认席未决占机：再点同笔须冲突或续接，确认后才开打", job_id),
    )
    # 2) 机头写未决占机（不是空闲，也不是开打中）。
    con.execute("UPDATE heads SET state='未决占机' WHERE id=?", (head_id,))

    # 3) 未决占用台账：一席一条，重复收口幂等刷新。
    existing_hold = one(con, "SELECT * FROM half_holds WHERE seat_id=?", (seat_id,))
    if existing_hold:
        con.execute(
            "UPDATE half_holds SET job_id=?, head_id=?, state='未决', "
            "released_at=NULL WHERE id=?",
            (job_id, head_id, existing_hold["id"]),
        )
    else:
        con.execute(
            "INSERT INTO half_holds(seat_id, job_id, head_id, state) "
            "VALUES (?,?,?, '未决')",
            (seat_id, job_id, head_id),
        )

    con.execute(
        "UPDATE half_seats SET state='未决占机', resolved_at=datetime('now'), "
        "updated_at=datetime('now') WHERE id=?",
        (seat_id,),
    )
    log(
        con,
        "半占留席",
        f"确认席#{seat_id} 未决打断（{reason}）→ 占机档：作业#{job_id}"
        f"《{job['title']}》记为未决确认并占住机头 {head_id}（机头态=未决占机），"
        f"列上不作普通排队笔，再点须冲突或续接",
    )
    return one(con, "SELECT * FROM half_seats WHERE id=?", (seat_id,))


def release_to_queue(con, seat: dict, reason: str = "操作员释放未决") -> dict:
    """占机档的显式出口：释放未决占用，走退回档把作业送回排队位。

    供“放弃未决·退回排队”使用；与取消栏的中止放闩、席内取消都是不同入口。
    """
    from app.services.half_leave_rollback import rollback as rollback_mod

    return rollback_mod.settle(con, seat, reason)
