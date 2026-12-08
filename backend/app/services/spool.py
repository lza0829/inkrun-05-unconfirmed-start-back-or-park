from __future__ import annotations
from app.db import db, rows, one, log
from app.services.half_lock import HALF_LOCK


def list_heads():
    with db() as con:
        return rows(con, "SELECT * FROM heads ORDER BY id")


def list_jobs():
    with db() as con:
        return rows(con, "SELECT * FROM jobs ORDER BY queue_pos, id")


def list_locks():
    with db() as con:
        return rows(
            con,
            """SELECT l.head_id, l.job_id, l.held, l.since, h.name AS head_name, h.state AS head_state
               FROM locks l JOIN heads h ON h.id = l.head_id ORDER BY l.head_id""",
        )


def get_paper():
    with db() as con:
        return one(con, "SELECT * FROM paper_path WHERE id = 1")


def get_policy():
    with db() as con:
        return one(con, "SELECT * FROM policy WHERE id = 1")


def save_policy(body: dict):
    with db() as con:
        con.execute(
            """UPDATE policy SET exclusive_mode=?, jam_fate=?, cancel_releases=?, requeue_front=?
               WHERE id=1""",
            (
                body.get("exclusive_mode", "独占开打"),
                body.get("jam_fate", "卡纸挂起"),
                1 if body.get("cancel_releases", True) else 0,
                1 if body.get("requeue_front", False) else 0,
            ),
        )
        log(con, "策略", "假脱机策略已保存")
        return one(con, "SELECT * FROM policy WHERE id = 1")


def enqueue(title: str, head_id: str, pages: int):
    with db() as con:
        head = one(con, "SELECT * FROM heads WHERE id=?", (head_id,))
        if not head:
            raise ValueError("机头不存在")
        mx = one(con, "SELECT COALESCE(MAX(queue_pos),0) AS m FROM jobs WHERE status IN ('排队','挂起')")
        pos = int(mx["m"]) + 1
        cur = con.execute(
            "INSERT INTO jobs(title, head_id, pages, status, queue_pos) VALUES (?,?,?,?,?)",
            (title, head_id, max(1, pages), "排队", pos),
        )
        jid = cur.lastrowid
        log(con, "入队", f"作业#{jid}《{title}》进假脱机，位次 {pos}")
        return one(con, "SELECT * FROM jobs WHERE id=?", (jid,))


def start_print(job_id: int):
    """确认席点“确认开打”后的唯一正式开打入口。

    与半开打断收口共用 HALF_LOCK 串行化，保证“打断未返回时再点开打”
    的并发对打不会写出双占或半截账。
    """
    from app.services import half_seat

    with HALF_LOCK:
        with db() as con:
            return _start_print_in_con(con, job_id, half_seat)


def _start_print_in_con(con, job_id: int, half_seat_module=None):
    if half_seat_module is None:
        from app.services import half_seat as half_seat_module
    job = one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))
    if not job:
        raise ValueError("作业不存在")
    # 未决确认（占机档再进续接后确认）也是合法的开打起点。
    if job["status"] not in ("排队", "挂起", "未决确认"):
        raise ValueError(f"作业状态为{job['status']}，不能开打")
    paper = one(con, "SELECT * FROM paper_path WHERE id=1")
    if paper and paper["jammed"]:
        raise ValueError("纸道卡纸，禁止开打")
    lock = one(con, "SELECT * FROM locks WHERE head_id=?", (job["head_id"],))
    if lock and lock["held"] and lock["job_id"] not in (None, job_id):
        raise ValueError("机头已被其它作业独占")
    # 同一事务内对齐确认席/未决占机台账：确认成功，两档都进开打中。
    half_seat_module.resolve_on_confirm(con, job_id)
    con.execute(
        "UPDATE locks SET job_id=?, held=1, since=datetime('now') WHERE head_id=?",
        (job_id, job["head_id"]),
    )
    con.execute("UPDATE heads SET state=? WHERE id=?", ("开打中", job["head_id"]))
    con.execute(
        "UPDATE jobs SET status=?, queue_pos=0, note=? WHERE id=?",
        ("开打中", "确认成功，机头独占已落闩", job_id),
    )
    con.execute(
        "UPDATE paper_path SET sheet_in_path=1, note=? WHERE id=1",
        ("纸道有张在途",),
    )
    log(con, "开打", f"作业#{job_id} 确认成功开打，独占机头 {job['head_id']}")
    return one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))


def finish_print(job_id: int):
    with db() as con:
        job = one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))
        if not job:
            raise ValueError("作业不存在")
        if job["status"] != "开打中":
            raise ValueError("仅开打中作业可收口")
        paper = one(con, "SELECT * FROM paper_path WHERE id=1")
        if paper and paper["jammed"]:
            raise ValueError("卡纸未清，不能收口成功")
        con.execute(
            "UPDATE jobs SET status=?, note=? WHERE id=?",
            ("已完成", "假脱机收口", job_id),
        )
        con.execute(
            "UPDATE heads SET state=?, pages_done=pages_done+? WHERE id=?",
            ("空闲", job["pages"], job["head_id"]),
        )
        con.execute(
            "UPDATE locks SET job_id=NULL, held=0, since=NULL WHERE head_id=?",
            (job["head_id"],),
        )
        con.execute(
            "UPDATE paper_path SET sheet_in_path=0, note=? WHERE id=1",
            ("纸道清空",),
        )
        log(con, "收口", f"作业#{job_id} 完成，释放独占")
        return one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))


def set_jam(jammed: bool, note: str = ""):
    with db() as con:
        policy = one(con, "SELECT * FROM policy WHERE id=1")
        con.execute(
            "UPDATE paper_path SET jammed=?, note=? WHERE id=1",
            (1 if jammed else 0, note or ("卡纸检出" if jammed else "卡纸已清")),
        )
        if jammed:
            active = rows(con, "SELECT * FROM jobs WHERE status='开打中'")
            fate = (policy or {}).get("jam_fate") or "卡纸挂起"
            for j in active:
                if fate == "卡纸作废":
                    con.execute(
                        "UPDATE jobs SET status=?, note=? WHERE id=?",
                        ("已作废", "卡纸作废", j["id"]),
                    )
                    con.execute(
                        "UPDATE locks SET job_id=NULL, held=0, since=NULL WHERE head_id=?",
                        (j["head_id"],),
                    )
                    con.execute("UPDATE heads SET state=? WHERE id=?", ("空闲", j["head_id"]))
                else:
                    con.execute(
                        "UPDATE jobs SET status=?, note=? WHERE id=?",
                        ("挂起", "卡纸挂起待清", j["id"]),
                    )
                    con.execute("UPDATE heads SET state=? WHERE id=?", ("卡纸", j["head_id"]))
            log(con, "卡纸", f"纸道卡纸 · 命运={fate}")
        else:
            for h in rows(con, "SELECT * FROM heads WHERE state='卡纸'"):
                lock = one(con, "SELECT * FROM locks WHERE head_id=?", (h["id"],))
                if lock and lock["held"]:
                    con.execute("UPDATE heads SET state=? WHERE id=?", ("开打中", h["id"]))
                else:
                    con.execute("UPDATE heads SET state=? WHERE id=?", ("空闲", h["id"]))
            log(con, "清卡", "纸道卡纸已清除")
        return one(con, "SELECT * FROM paper_path WHERE id=1")


def cancel_job(job_id: int):
    from app.services import half_seat

    with HALF_LOCK:
        with db() as con:
            job = one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))
            if not job:
                raise ValueError("作业不存在")
            if job["status"] in ("已完成", "已取消", "已作废"):
                raise ValueError("终态作业不能取消")
            policy = one(con, "SELECT * FROM policy WHERE id=1")
            release = bool((policy or {}).get("cancel_releases", 1))
            was_half_pending = job["status"] == "未决确认"
            con.execute(
                "UPDATE jobs SET status=?, note=? WHERE id=?",
                ("已取消", "操作员取消", job_id),
            )
            # 取消栏的中止放闩是独立入口：连带对齐确认席/未决台账。
            half_seat.cleanup_on_job_cancelled(con, job_id)
            if release or job["status"] == "开打中" or was_half_pending:
                con.execute(
                    "UPDATE locks SET job_id=NULL, held=0, since=NULL WHERE head_id=? AND (job_id=? OR held=1)",
                    (job["head_id"], job_id),
                )
                con.execute("UPDATE heads SET state=? WHERE id=?", ("空闲", job["head_id"]))
                con.execute(
                    "UPDATE paper_path SET sheet_in_path=0, note=? WHERE id=1",
                    ("取消后纸道清空",),
                )
            log(con, "取消", f"作业#{job_id} 已取消 · 释放独占={1 if release else 0}")
            return one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))


def requeue_job(job_id: int):
    with db() as con:
        job = one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))
        if not job:
            raise ValueError("作业不存在")
        if job["status"] not in ("挂起", "已取消", "已作废"):
            raise ValueError("仅挂起/取消/作废可重排队")
        policy = one(con, "SELECT * FROM policy WHERE id=1")
        front = bool((policy or {}).get("requeue_front", 0))
        if front:
            con.execute("UPDATE jobs SET queue_pos = queue_pos + 1 WHERE status='排队'")
            pos = 1
        else:
            mx = one(con, "SELECT COALESCE(MAX(queue_pos),0) AS m FROM jobs WHERE status='排队'")
            pos = int(mx["m"]) + 1
        con.execute(
            "UPDATE jobs SET status=?, queue_pos=?, note=? WHERE id=?",
            ("排队", pos, "重排队入列", job_id),
        )
        lock = one(con, "SELECT * FROM locks WHERE head_id=? AND job_id=?", (job["head_id"], job_id))
        if lock and lock["held"]:
            con.execute(
                "UPDATE locks SET job_id=NULL, held=0, since=NULL WHERE head_id=?",
                (job["head_id"],),
            )
            con.execute("UPDATE heads SET state=? WHERE id=?", ("空闲", job["head_id"]))
        log(con, "重排", f"作业#{job_id} 重回假脱机 · 位次={pos} · 插队={1 if front else 0}")
        return one(con, "SELECT * FROM jobs WHERE id=?", (job_id,))


def verify_seam():
    with db() as con:
        jobs = rows(con, "SELECT * FROM jobs ORDER BY id")
        locks = rows(
            con,
            """SELECT l.head_id, l.job_id, l.held, h.state AS head_state
               FROM locks l JOIN heads h ON h.id = l.head_id""",
        )
        heads = rows(con, "SELECT * FROM heads ORDER BY id")
        paper = one(con, "SELECT * FROM paper_path WHERE id=1")
        policy = one(con, "SELECT half_leave_mode FROM policy WHERE id=1")
        half_mode = (policy or {}).get("half_leave_mode") or "rollback"

        seats = rows(con, "SELECT * FROM half_seats ORDER BY id")
        holds = rows(con, "SELECT * FROM half_holds ORDER BY id")
        active_holds = [h for h in holds if h["state"] == "未决"]
        hold_by_head = {h["head_id"]: h for h in active_holds}
        hold_by_seat = {h["seat_id"]: h for h in active_holds}
        seat_by_id = {s["id"]: s for s in seats}
        head_by_id = {h["id"]: h for h in heads}

        issues = []
        for lk in locks:
            if lk["held"] and lk["job_id"]:
                j = one(con, "SELECT * FROM jobs WHERE id=?", (lk["job_id"],))
                if not j:
                    issues.append(f"独占闩挂着不存在的作业#{lk['job_id']}")
                elif j["status"] not in ("开打中", "挂起"):
                    issues.append(f"机头 {lk['head_id']} 仍占作业#{lk['job_id']}，但作业已是{j['status']}")
                if lk["head_state"] == "空闲":
                    issues.append(f"机头 {lk['head_id']} 闩仍占，态却是空闲")
            if not lk["held"] and lk["head_state"] == "开打中":
                issues.append(f"机头 {lk['head_id']} 无闩却显示开打中")

        # —— 半开确认席 / 未决占机台账合缝 ——
        for h in active_holds:
            j = one(con, "SELECT * FROM jobs WHERE id=?", (h["job_id"],))
            hd = head_by_id.get(h["head_id"])
            seat = seat_by_id.get(h["seat_id"])
            if not j:
                issues.append(f"未决占机台账#{h['id']} 挂着不存在的作业#{h['job_id']}")
                continue
            if j["status"] != "未决确认":
                issues.append(
                    f"机头 {h['head_id']} 有未决占机台账（作业#{h['job_id']}），"
                    f"作业态却是{j['status']}，两档串账"
                )
            if not hd or hd["state"] != "未决占机":
                issues.append(
                    f"机头 {h['head_id']} 有未决占机台账，但机头态是"
                    f"{hd['state'] if hd else '缺失'}；合缝不得把该机头写成完全空闲"
                )
            if not seat or seat["state"] != "未决占机":
                issues.append(
                    f"未决占机台账#{h['id']} 关联确认席#{h['seat_id']} 不在未决占机态"
                )
            if seat and seat["mode"] not in ("rollback", "hold"):
                issues.append(f"确认席#{seat['id']} 口档快照非法：{seat['mode']}")

        for hd in heads:
            if hd["state"] == "未决占机" and hd["id"] not in hold_by_head:
                issues.append(f"机头 {hd['id']} 写未决占机，却没有活动未决占机台账")
            if hd["state"] == "空闲" and hd["id"] in hold_by_head:
                issues.append(
                    f"机头 {hd['id']} 有活动未决占机，合缝却显示机头完全空闲"
                )

        for s in seats:
            if s["state"] == "待确认":
                j = one(con, "SELECT * FROM jobs WHERE id=?", (s["job_id"],))
                if not j:
                    issues.append(f"待确认席#{s['id']} 指向不存在的作业#{s['job_id']}")
                elif s["id"] in hold_by_seat:
                    # 续接后的席：席回到待确认，但占机台账保留、作业仍是未决确认。
                    if j["status"] != "未决确认":
                        issues.append(
                            f"续接确认席#{s['id']} 有占机台账，作业却是{j['status']}"
                        )
                elif j["status"] not in ("排队", "挂起"):
                    issues.append(
                        f"待确认席#{s['id']} 对应作业#{s['job_id']} 态为{j['status']}，"
                        f"确认席与假脱机列不对齐"
                    )

        printing = [j for j in jobs if j["status"] == "开打中"]
        if printing and paper and not paper["sheet_in_path"] and not paper["jammed"]:
            issues.append("有开打中作业，纸道却无在途张")

        head_occupancy = []
        for hd in heads:
            lk = next((l for l in locks if l["head_id"] == hd["id"]), {})
            hh = hold_by_head.get(hd["id"])
            head_occupancy.append(
                {
                    "head_id": hd["id"],
                    "机头态": hd["state"],
                    "开打闩占": bool(lk.get("held")),
                    "闩作业": lk.get("job_id"),
                    "未决作业": hh["job_id"] if hh else None,
                }
            )

        return {
            "一致": len(issues) == 0,
            "问题": issues,
            "作业数": len(jobs),
            "开打中": len(printing),
            "纸道卡纸": bool(paper and paper["jammed"]),
            "半口档": half_mode,
            "未决确认数": len([j for j in jobs if j["status"] == "未决确认"]),
            "未决占机头": [h["head_id"] for h in active_holds],
            "机头占用": head_occupancy,
        }


def list_events(limit: int = 80):
    with db() as con:
        return rows(con, "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))
