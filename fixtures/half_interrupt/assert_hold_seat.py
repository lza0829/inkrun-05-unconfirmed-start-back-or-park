#!/usr/bin/env python3
"""assert_hold_seat.py —— 未决打断「未决占机档(hold)」验收。

覆盖条款：
- half-start-jia / half-start-yi 确认席未决打断后，未决仍占机：
  作业记「未决确认」并撤出普通排队（queue_pos=0，可开打名单不含它）；
  机头态=未决占机，half_holds 有活动台账；
- 再进后口档与占用可读（/api/半态、/api/合缝），合缝一致且绝不把该机头写成完全空闲；
- 再点同笔默认 409 冲突，负载里带可指认的席位/token/台账（HALF_HOLD_CONFLICT）；
- 显式续接同一 token → 席回待确认、台账保留；再次打断幂等不产生第二条 hold；
- 口档拨到对面(rollback)不回改已收口占机席，两档不串；
- 续接后点确认成功，hold 档同样进开打中，且只有一条开打事记。

运行：
    python3 fixtures/half_interrupt/assert_hold_seat.py
    INKRUN_API=http://127.0.0.1:14000 python3 fixtures/half_interrupt/assert_hold_seat.py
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
    rep.section(f"占机档同构 {key} @ {head_id}")

    st, job = cli.post("/作业", {"title": key, "head_id": head_id, "pages": 1})
    rep.require(f"[{key}] 入队 200", st == 200, str(job))
    jid = job["id"]

    st, opened = cli.post(
        f"/作业/{jid}/确认席", {"session_id": f"hd-{key}-sess-open", "mode": "hold"}
    )
    rep.require(f"[{key}] 弹出确认席 200", st == 200, str(opened)[:400])
    seat = opened["席位"]
    tk = seat["token"]
    rep.check(f"[{key}] 开席快照=hold/待确认", seat["mode"] == "hold" and seat["state"] == "待确认", str(seat)[:200])

    # 开席本身仍不占机（确认前一切未决都还没落）。
    rep.check(f"[{key}] 开席时作业仍排队", get_job(cli, jid)["status"] == "排队")
    rep.check(f"[{key}] 开席时机头仍空闲", head_row(cli, head_id)["state"] == "空闲")

    # —— 未决打断收口 → hold 包 ——
    st, ir = cli.post(f"/确认席/{tk}/打断", {"reason": f"assert_hold_seat 模拟 {key} 关页"})
    rep.require(f"[{key}] 打断收口 200", st == 200, str(ir)[:400])
    rep.check(f"[{key}] 分派到占机档", ir.get("收口档") == "hold", str(ir.get("收口档")))
    rep.check(f"[{key}] 席位态=未决占机", ir["席位"]["state"] == "未决占机", ir["席位"]["state"])

    job_after = get_job(cli, jid)
    rep.check(
        f"[{key}] 作业=未决确认且撤出排队(queue_pos=0)",
        job_after["status"] == "未决确认" and job_after["queue_pos"] == 0,
        str(job_after),
    )
    # 列上不能当普通排队笔：复刻前端“可开打”过滤谓词。
    st, all_jobs = cli.get("/作业")
    ready_like = [j for j in all_jobs if j["status"] in ("排队", "挂起")]
    rep.check(
        f"[{key}] 普通可开打名单不含本笔",
        all(j["id"] != jid for j in ready_like),
        f"ready ids={[j['id'] for j in ready_like]}",
    )

    h_after = head_row(cli, head_id)
    rep.check(f"[{key}] 机头态=未决占机（不是空闲）", h_after["state"] == "未决占机", f"head={h_after['state']}")
    lk = lock_row(cli, head_id)
    rep.check(f"[{key}] 开打闩尚未落（未决占用≠开打闩）", not lk["held"], str(lk))

    state = cli.get("/半态")[1]
    occ = next(o for o in state["机头占用"] if o["head_id"] == head_id)
    rep.check(
        f"[{key}] 半态占用可读：未决作业/席位指认一致",
        occ["机头态"] == "未决占机" and occ["未决作业"] == jid and occ["确认席token"] == tk,
        str(occ),
    )
    holds = [h for h in state["活动未决"] if h["job_id"] == jid]
    rep.check(f"[{key}] 恰好一条活动未决台账", len(holds) == 1 and holds[0]["head_id"] == head_id, str(holds))
    hold_id = holds[0]["id"] if holds else None

    sm = seam(cli)
    rep.require(f"[{key}] 五本账合缝一致", sm["一致"], ";".join(sm["问题"]))
    rep.check(f"[{key}] 合缝未决占机头包含 {head_id}", head_id in sm["未决占机头"], str(sm["未决占机头"]))
    seam_occ = next(o for o in sm["机头占用"] if o["head_id"] == head_id)
    rep.check(
        f"[{key}] 合缝机头占用写明未决作业且不写完全空闲",
        seam_occ["机头态"] == "未决占机" and seam_occ["未决作业"] == jid,
        str(seam_occ),
    )
    ev = get_events(cli)
    rep.check(f"[{key}] 事记有「半占留席」点名本笔", any(e["kind"] == "半占留席" and f"作业#{jid}" in e["detail"] for e in ev))
    rep.check(f"[{key}] 占机收口没有写开打成功事记", not start_events_for(ev, jid))

    # —— 再点同笔：默认冲突，负载可指认 ——
    st, conflict = cli.post(f"/作业/{jid}/确认席", {})
    rep.check(f"[{key}] 再点同笔返回 409", st == 409, f"status={st} body={str(conflict)[:300]}")
    detail = conflict.get("detail") if isinstance(conflict, dict) else None
    rep.check(
        f"[{key}] 冲突码 HALF_HOLD_CONFLICT 且带原席位/token",
        isinstance(detail, dict)
        and detail.get("code") == "HALF_HOLD_CONFLICT"
        and detail.get("席位", {}).get("token") == tk
        and detail.get("席位", {}).get("id") == seat["id"],
        str(detail)[:400],
    )

    # —— 防串档：拨到 rollback，旧占机席与台账不变 ——
    if anti_mix:
        set_mode(cli, "rollback")
        st, old = cli.get(f"/确认席/{tk}")
        rep.check(
            f"[{key}] 拨到退回档后旧席仍是 hold/未决占机（快照不回改）",
            st == 200 and old["mode"] == "hold" and old["state"] == "未决占机",
            str(old)[:250],
        )
        state2 = cli.get("/半态")[1]
        rep.check(
            f"[{key}] 拨档不清未决：台账仍在、机头仍未决占机",
            any(h["job_id"] == jid and h["state"] == "未决" for h in state2["活动未决"])
            and head_row(cli, head_id)["state"] == "未决占机",
        )
        set_mode(cli, "hold")

    # —— 显式续接同一席 ——
    st, rs = cli.post(f"/确认席/{tk}/续接", {})
    rep.require(f"[{key}] 续接 200", st == 200, str(rs)[:300])
    rep.check(f"[{key}] 续接后席回待确认、token 不变", rs["席位"]["state"] == "待确认" and rs["席位"]["token"] == tk, str(rs["席位"])[:200])

    # 续接后若又切走：再次打断必须幂等，不产生第二条 hold。
    st, ir2 = cli.post(f"/确认席/{tk}/打断", {"reason": f"{key} 续接后再次切走"})
    rep.check(f"[{key}] 二次打断 200", st == 200, str(ir2)[:200])
    state3 = cli.get("/半态")[1]
    holds2 = [h for h in state3["活动未决"] if h["job_id"] == jid]
    rep.check(f"[{key}] 重复收口后仍恰好一条未决台账（幂等）", len(holds2) == 1 and holds2[0]["id"] == hold_id, str(holds2))
    rep.check(f"[{key}] 席位回到未决占机", cli.get(f"/确认席/{tk}")[1]["state"] == "未决占机")

    # 再冲突一次，然后续接并确认成功。
    st, conflict2 = cli.post(f"/作业/{jid}/确认席", {})
    rep.check(f"[{key}] 再次再点仍 409 冲突", st == 409 and conflict2["detail"]["code"] == "HALF_HOLD_CONFLICT", f"st={st}")
    st, rs2 = cli.post(f"/确认席/{tk}/续接", {})
    rep.require(f"[{key}] 二次续接 200", st == 200, str(rs2)[:200])

    st, started = cli.post(f"/作业/{jid}/开打")
    rep.require(f"[{key}] hold 档确认成功开打 200", st == 200, str(started)[:300])
    rep.check(f"[{key}] 确认后作业=开打中", started["status"] == "开打中", started["status"])
    rep.check(f"[{key}] 确认后机头=开打中且闩指本笔", head_row(cli, head_id)["state"] == "开打中" and lock_row(cli, head_id)["job_id"] == jid)
    st, seat_done = cli.get(f"/确认席/{tk}")
    rep.check(f"[{key}] 席位收口=已确认", st == 200 and seat_done["state"] == "已确认", str(seat_done)[:200])
    state4 = cli.get("/半态")[1]
    rep.check(f"[{key}] 未决台账转已确认、活动未决清空", all(h["job_id"] != jid for h in state4["活动未决"]))
    ev2 = get_events(cli)
    rep.check(f"[{key}] 确认后恰好一条开打事记", len(start_events_for(ev2, jid)) == 1)
    sm2 = seam(cli)
    rep.check(f"[{key}] 确认后合缝一致", sm2["一致"], ";".join(sm2["问题"]))

    st, fin = cli.post(f"/作业/{jid}/收口")
    rep.check(f"[{key}] 收尾收口 200", st == 200, str(fin)[:200])


def main(rep: Report, cli) -> None:
    wiring_inventory(rep)
    set_mode(cli, "hold")
    for idx, (key, head_id) in enumerate(CASES):
        exercise(rep, cli, key, head_id, anti_mix=(idx == 0))


if __name__ == "__main__":
    sys.exit(run_script("assert_hold_seat", main))
