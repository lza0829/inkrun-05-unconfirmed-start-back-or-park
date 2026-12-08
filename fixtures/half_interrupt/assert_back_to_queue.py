#!/usr/bin/env python3
"""assert_back_to_queue.py —— 未决打断「退回排队档(rollback)」验收。

覆盖条款：
- 开打手对 half-start-jia / half-start-yi 弹出确认席后，人不确认、不席内取消，
  直接切走（夹具用打断收口请求确定性模拟；崩溃强杀另见 crash_session_mid_confirm.py）；
- 收口后作业退回“可再点的排队位”（status=排队、queue_pos>0、在可开打名单）；
- 机头干净空闲（heads=空闲、无活动 half_holds、开打闩未占）；
- 再进后能再点开确认席，点确认成功两档都进开打中（本档验证 rollback）；
- 全程不得出现半截“开打成功”事记；
- 口档事后拨到对面(hold)不回改已收口旧席，两档不串；
- jia(head-a) 与 yi(head-b) 同构同结果。

运行：
    python3 fixtures/half_interrupt/assert_back_to_queue.py
    # 或对着已起的栈：INKRUN_API=http://127.0.0.1:14000 python3 ...
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # fixtures/

from _harness import (  # noqa: E402
    Report,
    get_events,
    get_job,
    head_row,
    lock_row,
    run_script,
    seam,
    set_mode,
    start_events_for,
    wiring_inventory,
)

CASES = [
    ("half-start-jia", "head-a"),
    ("half-start-yi", "head-b"),
]


def exercise(rep: Report, cli, key: str, head_id: str, anti_mix: bool) -> None:
    rep.section(f"退回档同构 {key} @ {head_id}")

    job = enqueue_safe(cli, key, head_id)
    jid = job["id"]
    rep.check(f"[{key}] 入队成功 #{jid}", job["status"] == "排队" and job["queue_pos"] >= 1, str(job))

    st, opened = cli.post(
        f"/作业/{jid}/确认席", {"session_id": f"rb-{key}-sess-open", "mode": "rollback"}
    )
    rep.require(f"[{key}] 点开打弹出确认席 200", st == 200, str(opened)[:400])
    seat = opened["席位"]
    tk = seat["token"]
    rep.check(
        f"[{key}] 确认席=待确认且口档快照=rollback",
        seat["state"] == "待确认" and seat["mode"] == "rollback",
        f"state={seat['state']} mode={seat['mode']}",
    )

    job_now = get_job(cli, jid)
    h = head_row(cli, head_id)
    rep.check(f"[{key}] 开席不改作业：仍排队且有位次", job_now["status"] == "排队" and job_now["queue_pos"] >= 1, str(job_now))
    rep.check(f"[{key}] 开席时机头干净空闲", h["state"] == "空闲", f"head={h['state']}")
    rep.check(f"[{key}] 开席不写开打成功事记", not start_events_for(get_events(cli), jid))

    # —— 未决打断收口（入口：确认席旁的未决打断选择 → half_interrupt → rollback 包）——
    st, ir = cli.post(f"/确认席/{tk}/打断", {"reason": f"assert_back_to_queue 模拟 {key} 切走"})
    rep.require(f"[{key}] 打断收口 200", st == 200, str(ir)[:400])
    rep.check(f"[{key}] 分派到退回档", ir.get("收口档") == "rollback", str(ir.get("收口档")))
    rep.check(f"[{key}] 席位收口态=已退回", ir["席位"]["state"] == "已退回", ir["席位"]["state"])

    job_after = get_job(cli, jid)
    rep.check(
        f"[{key}] 作业退回可再点排队位（排队且位次>0）",
        job_after["status"] == "排队" and job_after["queue_pos"] >= 1,
        str(job_after),
    )
    h_after = head_row(cli, head_id)
    rep.check(f"[{key}] 机头回到干净空闲", h_after["state"] == "空闲", f"head={h_after['state']}")
    lk = lock_row(cli, head_id)
    rep.check(
        f"[{key}] 开打独占闩未被本席占用",
        not lk["held"] and lk["job_id"] is None,
        str(lk),
    )

    state = cli.get("/半态")[1]
    occ = next(o for o in state["机头占用"] if o["head_id"] == head_id)
    rep.check(
        f"[{key}] 半态可读：该头无未决占用且态空闲",
        occ["机头态"] == "空闲" and occ["未决作业"] is None and occ["未决席位"] is None,
        str(occ),
    )
    rep.check(f"[{key}] 活动未决台账不含本笔", all(x["job_id"] != jid for x in state["活动未决"]))

    sm = seam(cli)
    rep.require(f"[{key}] 合缝一致", sm["一致"], ";".join(sm["问题"]))
    rep.check(f"[{key}] 合缝未把该机头列为未决占机", head_id not in sm["未决占机头"], str(sm["未决占机头"]))

    ev = get_events(cli)
    rep.check(
        f"[{key}] 事记有「半退收口」且点名本笔",
        any(e["kind"] == "半退收口" and f"作业#{jid}" in e["detail"] for e in ev),
    )
    rep.check(f"[{key}] 收口后仍无半截开打成功事记", not start_events_for(ev, jid))

    # —— 防串档：口拨到对面 hold，已退回的旧席/旧作业不得被改写 ——
    if anti_mix:
        set_mode(cli, "hold")
        st, old_seat = cli.get(f"/确认席/{tk}")
        rep.check(
            f"[{key}] 拨到 hold 后旧席快照仍是 rollback/已退回",
            st == 200 and old_seat["mode"] == "rollback" and old_seat["state"] == "已退回",
            str(old_seat)[:300],
        )
        job_mix = get_job(cli, jid)
        h_mix = head_row(cli, head_id)
        state_mix = cli.get("/半态")[1]
        rep.check(
            f"[{key}] 拨档不回改：作业仍排队、机头仍空闲、无 hold 台账",
            job_mix["status"] == "排队"
            and h_mix["state"] == "空闲"
            and all(x["job_id"] != jid for x in state_mix["活动未决"]),
            f"job={job_mix['status']} head={h_mix['state']}",
        )
        set_mode(cli, "rollback")

    # —— 再进：新会话重放对账；已收口席不应被重复处理 ——
    st, re = cli.post("/半重进", {"session_id": f"rb-{key}-reopen-session"})
    rep.require(f"[{key}] 再进 /半重进 200", st == 200, str(re)[:300])
    rep.check(f"[{key}] 已收口席不被重复收口", re.get("本次收口") == [], str(re.get("本次收口")))

    # —— 退回档再进必须能再点开 ——
    st, opened2 = cli.post(f"/作业/{jid}/确认席", {"session_id": f"rb-{key}-sess-second"})
    rep.require(f"[{key}] 再进后同笔可再点开确认席", st == 200, str(opened2)[:400])
    seat2 = opened2["席位"]
    rep.check(
        f"[{key}] 新席待确认且仍按当前 rollback 档",
        seat2["state"] == "待确认" and seat2["mode"] == "rollback",
        f"state={seat2['state']} mode={seat2['mode']}",
    )

    # —— 点确认成功 → 进开打中 ——
    st, started = cli.post(f"/作业/{jid}/开打")
    rep.require(f"[{key}] 确认成功调用开打 200", st == 200, str(started)[:300])
    rep.check(f"[{key}] 确认后作业=开打中", started["status"] == "开打中", started["status"])
    h_run = head_row(cli, head_id)
    lk_run = lock_row(cli, head_id)
    rep.check(f"[{key}] 确认后机头=开打中且闩指本笔", h_run["state"] == "开打中" and lk_run["held"] and lk_run["job_id"] == jid, f"head={h_run['state']} lock={lk_run}")
    ev2 = get_events(cli)
    se = start_events_for(ev2, jid)
    rep.check(f"[{key}] 确认后恰好一条开打成功事记", len(se) == 1, f"got {len(se)}: {[e['detail'] for e in se]}")
    sm2 = seam(cli)
    rep.check(f"[{key}] 确认后合缝一致", sm2["一致"], ";".join(sm2["问题"]))

    # 收口清理，避免影响同库其它用例（夹具各自也可用 INKRUN_API 共享库）。
    st, fin = cli.post(f"/作业/{jid}/收口")
    rep.check(f"[{key}] 收尾收口 200", st == 200, str(fin)[:200])


def enqueue_safe(cli, title: str, head_id: str) -> dict:
    st, job = cli.post("/作业", {"title": title, "head_id": head_id, "pages": 2})
    assert st == 200, f"入队失败 {st}: {job}"
    return job


def main(rep: Report, cli) -> None:
    wiring_inventory(rep)
    set_mode(cli, "rollback")
    for idx, (key, head_id) in enumerate(CASES):
        exercise(rep, cli, key, head_id, anti_mix=(idx == 0))


if __name__ == "__main__":
    sys.exit(run_script("assert_back_to_queue", main))
