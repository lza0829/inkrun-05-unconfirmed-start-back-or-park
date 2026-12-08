"""half_leave_rollback —— 未决打断「退回排队档」收口。

语义（与 half_leave_hold 互斥，不得串）：
确认席弹出后，人既不确认也不席内取消就切走/关页，打断收口走本档时：
1. 作业退回一个可再点的排队位（status=排队, queue_pos>0），
   重新进开打手仍能再弹确认席；
2. 机头干净空闲（heads.state=空闲，无活动 half_holds，独占闩不被本席写入）；
3. 绝不写“已开打/开打成功”事记——真正的开打只由确认成功后的
   spool.start_print 落。
"""
from __future__ import annotations

from app.db import log, one

MODE = "rollback"
MODE_LABEL = "退回排队"


def _tail_pos(con) -> int:
    mx = one(con, "SELECT COALESCE(MAX(queue_pos),0) AS m FROM jobs WHERE status='排队'")
    return int((mx or {}).get("m") or 0) + 1


def settle(con, seat: dict, reason: str = "未决打断") -> dict:
    """在调用方事务内执行退回档收口，返回更新后的席位行。"""
    job_id = seat["job_id"]
    head_id = seat["head_id"]
    job = one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))
    if not job:
        raise ValueError(f"确认席#{seat['id']} 指向的作业#{job_id} 不存在")

    # 竞态兜底：若确认成功已先赢（作业已开打中、席位应已被置已确认），
    # 退回档不得把在打作业拖回队列。
    if job["status"] == "开打中":
        con.execute(
            "UPDATE half_seats SET state='已确认', resolved_at=datetime('now'), "
            "updated_at=datetime('now') WHERE id=? AND state IN ('待确认','未决占机')",
            (seat["id"],),
        )
        return one(con, "SELECT * FROM half_seats WHERE id=?", (seat["id"],))

    # 1) 作业回到可再点的排队位。
    if job["status"] != "排队":
        pos = _tail_pos(con)
        con.execute(
            "UPDATE jobs SET status='排队', queue_pos=?, note=? WHERE id=?",
            (pos, "确认席未决打断，退回排队位，可再点开确认席", job_id),
        )
    else:
        pos = int(job["queue_pos"] or 0)
        if pos <= 0:
            pos = _tail_pos(con)
            con.execute("UPDATE jobs SET queue_pos=? WHERE id=?", (pos, job_id))
        con.execute(
            "UPDATE jobs SET note=? WHERE id=?",
            ("确认席未决打断，作业仍在排队位，可再点开确认席", job_id),
        )

    # 2) 机头干净空闲：清掉本席可能留下的占机痕迹（退回档正常路径从未写 hold，
    #    这里对“先拨过占机档又改回”等边界做幂等清理）。
    con.execute(
        "UPDATE half_holds SET state='已释放', released_at=datetime('now') "
        "WHERE seat_id=? AND state='未决'",
        (seat["id"],),
    )
    con.execute(
        "UPDATE heads SET state='空闲' WHERE id=? AND state='未决占机'",
        (head_id,),
    )
    # 防御：本档不写开打独占闩；若闩却指向这笔且作业已回到排队，视为陈旧闩，摘掉。
    lk = one(con, "SELECT * FROM locks WHERE head_id=?", (head_id,))
    if lk and lk["held"] and lk["job_id"] == job_id:
        con.execute(
            "UPDATE locks SET job_id=NULL, held=0, since=NULL WHERE head_id=?",
            (head_id,),
        )

    con.execute(
        "UPDATE half_seats SET state='已退回', resolved_at=datetime('now'), "
        "updated_at=datetime('now') WHERE id=?",
        (seat["id"],),
    )
    log(
        con,
        "半退收口",
        f"确认席#{seat['id']} 未决打断（{reason}）→ 退回档：作业#{job_id}"
        f"《{job['title']}》回到排队位 {pos}，机头 {head_id} 干净空闲、无未决占用",
    )
    return one(con, "SELECT * FROM half_seats WHERE id=?", (seat["id"],))
