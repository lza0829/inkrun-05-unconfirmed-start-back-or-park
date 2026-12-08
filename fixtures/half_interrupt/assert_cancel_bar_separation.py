#!/usr/bin/env python3
"""assert_cancel_bar_separation.py —— 取消栏「中止放闩」与确认席旁未决打断的入口隔离。

工单明确：「取消栏中止放闩不在本选择里」。本夹具锁定两条入口各自的语义：

1. 设置/取消页保存 PUT /api/策略（只写 exclusive_mode/jam_fate/cancel_releases/
   requeue_front 四列）不得冲掉 policy.half_leave_mode 口档；
2. 占机档(hold)未决占机中的作业，走取消栏 POST /api/作业/{id}/取消：
   - 作业=已取消（取消栏语义），关联确认席=已取消、活动未决台账=已释放；
   - 机头按取消放闩回到干净空闲，合缝一致且未决占机头名单不含该机；
   - 有「取消」事记与「取消栏中止放闩」关联事记，绝无开打成功事记；
   - 终态重复取消 400；
3. 普通排队笔走取消栏：原语义不变（作业已取消、机头本就空闲、闩不占）；
4. 开打中笔走取消栏：既有放闩释放语义不被半开改造破坏，开打事记保留一条。

运行：
    python3 fixtures/half_interrupt/assert_cancel_bar_separation.py
    INKRUN_API=http://127.0.0.1:14000 python3 fixtures/half_interrupt/assert_cancel_bar_separation.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # fixtures/

from _harness import (  # noqa: E402
    Report,
    get_events,
    half_state,
    head_row,
    lock_row,
    run_script,
    seam,
    set_mode,
    start_events_for,
    wiring_inventory,
)

POLICY_BODY = {
    "exclusive_mode": "独占开打",
    "jam_fate": "卡纸挂起",
    "cancel_releases": True,
    "requeue_front": False,
}


def main(rep: Report, cli) -> None:
    wiring_inventory(rep)

    # —— 1) 保存策略不得回写口档 ——
    rep.section("策略保存与半口档互不覆盖")
    set_mode(cli, "hold")
    st, pol = cli.put("/策略", POLICY_BODY)
    rep.require("PUT /策略 200", st == 200, f"st={st} {pol}")
    st, mb = cli.get("/半口")
    rep.check("保存取消策略后口档仍是 hold", st == 200 and mb.get("口档") == "hold", str(mb)[:200])
    st, pol_now = cli.get("/策略")
    rep.check("策略四字段落库（cancel_releases=True）", pol_now.get("cancel_releases") == 1 or pol_now.get("cancel_releases") is True, str(pol_now)[:200])

    set_mode(cli, "rollback")
    st, _ = cli.put("/策略", {**POLICY_BODY, "cancel_releases": False, "requeue_front": True})
    rep.require("再次保存策略 200", st == 200)
    st, mb = cli.get("/半口")
    rep.check("第二次保存策略后口档仍是 rollback（列互不覆盖）", mb.get("口档") == "rollback", str(mb)[:200])
    cli.put("/策略", POLICY_BODY)  # 还原默认，便于后续断言

    # —— 2) 占机档未决笔 → 取消栏中止放闩 ——
    rep.section("取消栏取消 hold 未决占机笔（独立入口对齐五本账）")
    set_mode(cli, "hold")
    st, job = cli.post("/作业", {"title": "cancel-bar-hold-jia", "head_id": "head-a", "pages": 2})
    rep.require("未决试验笔入队", st == 200, str(job)[:200])
    jid = job["id"]
    st, opened = cli.post(f"/作业/{jid}/确认席", {"session_id": "cancel-bar-sess", "mode": "hold"})
    rep.require("弹确认席", st == 200, str(opened)[:300])
    tk = opened["席位"]["token"]
    st, ir = cli.post(f"/确认席/{tk}/打断", {"reason": "cancel-bar 夹具制造未决占机"})
    rep.require("前置：打断收口为 hold", st == 200 and ir.get("收口档") == "hold", str(ir)[:200])

    st, cancelled = cli.post(f"/作业/{jid}/取消")
    rep.require("取消栏 POST /作业/{id}/取消 200", st == 200, f"st={st} body={cancelled}")
    rep.check("作业经取消栏=已取消", cancelled.get("status") == "已取消", str(cancelled.get("status")))

    st, seat = cli.get(f"/确认席/{tk}")
    rep.check(
        "关联确认席被取消栏关闭=已取消（不写成已退回/未决占机）",
        st == 200 and seat.get("state") == "已取消",
        f"st={st} state={seat.get('state') if isinstance(seat, dict) else seat}",
    )
    hs = half_state(cli)
    rep.check("该笔活动未决台账已清空", all(h["job_id"] != jid for h in hs["活动未决"]), str(hs["活动未决"]))
    occ_a = next(o for o in hs["机头占用"] if o["head_id"] == "head-a")
    rep.check(
        "head-a 占用视图：干净空闲且无未决作业",
        occ_a["机头态"] == "空闲" and occ_a["未决作业"] is None,
        str(occ_a),
    )
    rep.check("机头态=空闲（取消放闩）", head_row(cli, "head-a")["state"] == "空闲")
    rep.check("独占闩未占", not lock_row(cli, "head-a")["held"], str(lock_row(cli, "head-a")))

    sm = seam(cli)
    rep.check("取消栏收口后五本账合缝一致", sm["一致"], ";".join(sm["问题"]))
    rep.check("合缝未决占机头名单不含 head-a", "head-a" not in sm["未决占机头"], str(sm["未决占机头"]))

    ev = get_events(cli)
    rep.check(
        "事记有取消栏「取消」记录点名本笔",
        any(e.get("kind") == "取消" and f"作业#{jid}" in (e.get("detail") or "") for e in ev),
    )
    rep.check(
        "事记有「取消栏中止放闩」关联确认席关闭记录",
        any("取消栏中止放闩" in (e.get("detail") or "") and f"作业#{jid}" in (e.get("detail") or "") for e in ev),
        "",
    )
    rep.check("取消栏路径没有任何开打成功事记", not start_events_for(ev, jid))

    st, again = cli.post(f"/作业/{jid}/取消")
    rep.check("终态作业重复取消返回 400", st == 400, f"st={st}")

    # —— 3) 普通排队笔走取消栏：原语义 ——
    rep.section("取消栏取消普通排队笔（既有语义保留）")
    set_mode(cli, "rollback")
    st, qjob = cli.post("/作业", {"title": "cancel-bar-queue-yi", "head_id": "head-b", "pages": 1})
    rep.require("排队笔入队", st == 200, str(qjob)[:200])
    qid = qjob["id"]
    rep.check("入队即排队", qjob["status"] == "排队", qjob["status"])
    st, qc = cli.post(f"/作业/{qid}/取消")
    rep.check("排队笔取消 200 且=已取消", st == 200 and qc.get("status") == "已取消", f"st={st} {qc}")
    rep.check("head-b 仍空闲", head_row(cli, "head-b")["state"] == "空闲")
    rep.check("head-b 独占闩未占", not lock_row(cli, "head-b")["held"])
    rep.check("合缝一致", seam(cli)["一致"], ";".join(seam(cli)["问题"]))

    # —— 4) 开打中笔走取消栏：放闩释放不被破坏 ——
    rep.section("取消栏中止开打中笔（既有放闩语义回归）")
    st, pjob = cli.post("/作业", {"title": "cancel-bar-print-jia", "head_id": "head-a", "pages": 1})
    rep.require("开打中回归笔入队", st == 200, str(pjob)[:200])
    pid = pjob["id"]
    st, started = cli.post(f"/作业/{pid}/开打")
    rep.require("无确认席直达开打仍 200（开打端点是唯一正式入口）", st == 200 and started.get("status") == "开打中", f"st={st} {started}")
    lk = lock_row(cli, "head-a")
    rep.check("开打后独占闩指本笔且 held", lk.get("held") and lk.get("job_id") == pid, str(lk))

    st, pc = cli.post(f"/作业/{pid}/取消")
    rep.check("开打中笔取消 200 且=已取消", st == 200 and pc.get("status") == "已取消", f"st={st} {pc}")
    rep.check("取消后独占闩释放", not lock_row(cli, "head-a")["held"], str(lock_row(cli, "head-a")))
    rep.check("取消后机头回空闲", head_row(cli, "head-a")["state"] == "空闲")
    hits = start_events_for(get_events(cli), pid)
    rep.check("取消不删事记：该笔保留恰好一条开打记录", len(hits) == 1, f"{len(hits)}")
    sm2 = seam(cli)
    rep.check("最终合缝一致", sm2["一致"], ";".join(sm2["问题"]))


if __name__ == "__main__":
    sys.exit(run_script("assert_cancel_bar_separation", main))
