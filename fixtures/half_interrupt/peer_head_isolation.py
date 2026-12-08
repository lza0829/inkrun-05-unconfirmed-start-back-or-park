#!/usr/bin/env python3
"""peer_head_isolation.py —— 机头对等隔离 + 口拨对调同构验收。

剧情（同一后端、同一临时库，甲/乙两机头同时在册）：
1. 口档=退回，half-start-jia@head-a 弹席 → 未决打断走 rollback：
   jia 回到排队位 P、head-a 干净空闲、旧席已退回；
   随后为 jia 再开一张“活着的”确认席（不处理，留作隔离证人）。
2. 把口拨到对面 hold，对 half-start-yi@head-b 做同构未决打断 → 走 hold：
   yi 未决确认、head-b 未决占机、half_holds 只记 head-b。
3. 核心隔离断言：乙机头的整套未决试验（收口、事记、合缝）绝不能清掉/改写
   甲的 half-start-jia —— 作业位次不变、活着的甲席仍待确认、head-a 仍空闲、
   无 head-a 台账、新事记不点名甲。
4. 对调同构：释放 yi 的占机并把口拨回 rollback，同一 half-start-yi 再走一次，
   必须得到退回档结果（排队位 + head-b 空闲），证明两档对两机头是同一套分派，
   只会退回不算做完。
5. 收尾：席内取消甲的活席（证明该入口不动机头），yi 再确认收口，最终合缝一致。

运行：
    python3 fixtures/half_interrupt/peer_head_isolation.py
    INKRUN_API=http://127.0.0.1:14000 python3 fixtures/half_interrupt/peer_head_isolation.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # fixtures/

from _harness import (  # noqa: E402
    Report,
    get_events,
    get_job,
    half_state,
    head_row,
    lock_row,
    run_script,
    seam,
    set_mode,
    wiring_inventory,
)

JIA_KEY, JIA_HEAD = "half-start-jia", "head-a"
YI_KEY, YI_HEAD = "half-start-yi", "head-b"

# 精确指认甲：作业引用一律是「作业#<id>」；机头 id 用边界匹配，
# 避免裸 str(jia_id) 撞进随机 token hex（如 HS-...1...）或其它数字。
JIA_HEAD_RE = re.compile(r"head-a(?![A-Za-z0-9-])")


def names_jia(detail: str, jia_id: int) -> bool:
    return f"作业#{jia_id}" in detail or bool(JIA_HEAD_RE.search(detail))


def main(rep: Report, cli) -> None:
    wiring_inventory(rep)

    # —— 1) 甲：退回档收口 ——
    rep.section("甲 half-start-jia：rollback 未决打断")
    set_mode(cli, "rollback")
    st, jia_job = cli.post("/作业", {"title": JIA_KEY, "head_id": JIA_HEAD, "pages": 3})
    rep.require("甲入队 200", st == 200, str(jia_job)[:200])
    jia_id = jia_job["id"]
    jia_pos = jia_job["queue_pos"]

    st, jia_open = cli.post(f"/作业/{jia_id}/确认席", {"session_id": "peer-jia-sess-1"})
    rep.require("甲弹确认席", st == 200, str(jia_open)[:300])
    jia_tk1 = jia_open["席位"]["token"]
    st, _ = cli.post(f"/确认席/{jia_tk1}/打断", {"reason": "peer isolation 甲切走"})
    rep.require("甲退回收口", st == 200, f"st={st}")
    jia_after_rb = get_job(cli, jia_id)
    rep.check("甲已回排队位且位次记录在案", jia_after_rb["status"] == "排队" and jia_after_rb["queue_pos"] == jia_pos, str(jia_after_rb))
    rep.check("甲机头干净空闲", head_row(cli, JIA_HEAD)["state"] == "空闲")

    # 再开一张活着的甲席作为“另一会话仍在确认席”的隔离证人。
    st, jia_live_open = cli.post(f"/作业/{jia_id}/确认席", {"session_id": "peer-jia-live-sess"})
    rep.require("甲再开活席", st == 200, str(jia_live_open)[:300])
    jia_live = jia_live_open["席位"]
    jia_live_tk = jia_live["token"]
    rep.check("甲活席待确认且快照 rollback", jia_live["state"] == "待确认" and jia_live["mode"] == "rollback", str(jia_live)[:200])

    # —— 2) 口拨到对面 hold，乙做同构占机试验 ——
    rep.section("口拨到对面 hold：乙 half-start-yi 同构占机")
    set_mode(cli, "hold")
    events_before_yi = get_events(cli)
    marker = max(e["id"] for e in events_before_yi)

    st, yi_job = cli.post("/作业", {"title": YI_KEY, "head_id": YI_HEAD, "pages": 2})
    rep.require("乙入队 200", st == 200, str(yi_job)[:200])
    yi_id = yi_job["id"]
    st, yi_open = cli.post(f"/作业/{yi_id}/确认席", {"session_id": "peer-yi-sess"})
    rep.require("乙弹确认席", st == 200, str(yi_open)[:300])
    yi_tk = yi_open["席位"]["token"]
    st, yi_ir = cli.post(f"/确认席/{yi_tk}/打断", {"reason": "peer isolation 乙关页"})
    rep.require("乙占机收口", st == 200 and yi_ir.get("收口档") == "hold", str(yi_ir)[:300])
    rep.check("乙作业=未决确认", get_job(cli, yi_id)["status"] == "未决确认")
    rep.check("乙机头=未决占机", head_row(cli, YI_HEAD)["state"] == "未决占机")

    # —— 3) 核心：乙试验不得清掉甲 ——
    rep.section("跨机头隔离断言：甲 half-start-jia 原样保留")
    jia_now = get_job(cli, jia_id)
    rep.check(
        "甲作业仍是同一排队笔、位次未被乙试验改动",
        jia_now["status"] == "排队" and jia_now["queue_pos"] == jia_pos and jia_now["title"] == JIA_KEY,
        f"now={jia_now['status']} pos={jia_now['queue_pos']} expect_pos={jia_pos}",
    )
    st, jia_seat_now = cli.get(f"/确认席/{jia_live_tk}")
    rep.check(
        "甲的活确认席仍待确认、token 不变（未被乙收口连坐）",
        st == 200 and jia_seat_now["state"] == "待确认" and jia_seat_now["token"] == jia_live_tk,
        str(jia_seat_now)[:250],
    )
    rep.check("甲机头仍空闲", head_row(cli, JIA_HEAD)["state"] == "空闲", head_row(cli, JIA_HEAD)["state"])
    rep.check("甲独占闩仍未占", not lock_row(cli, JIA_HEAD)["held"], str(lock_row(cli, JIA_HEAD)))

    hs = half_state(cli)
    occ_a = next(o for o in hs["机头占用"] if o["head_id"] == JIA_HEAD)
    occ_b = next(o for o in hs["机头占用"] if o["head_id"] == YI_HEAD)
    rep.check(
        "半态：甲机头占用视图无未决作业、活席仍挂着",
        occ_a["机头态"] == "空闲" and occ_a["未决作业"] is None and occ_a["确认席token"] == jia_live_tk,
        str(occ_a),
    )
    rep.check(
        "半态：乙机头占用视图指认乙笔",
        occ_b["机头态"] == "未决占机" and occ_b["未决作业"] == yi_id,
        str(occ_b),
    )
    rep.check(
        "活动未决台账全部属于乙 head-b/yi",
        len(hs["活动未决"]) == 1
        and hs["活动未决"][0]["job_id"] == yi_id
        and hs["活动未决"][0]["head_id"] == YI_HEAD,
        str(hs["活动未决"]),
    )

    sm = seam(cli)
    rep.require("隔离期间合缝仍一致", sm["一致"], ";".join(sm["问题"]))
    rep.check("合缝未决占机头恰为 [head-b]，不含甲", sm["未决占机头"] == [YI_HEAD], str(sm["未决占机头"]))

    ev_after = get_events(cli)
    new_events = [e for e in ev_after if e["id"] > marker]
    leaked = [e for e in new_events if names_jia(e.get("detail") or "", jia_id)]
    rep.check(
        "乙阶段新增事记无一提及甲作业/甲机头",
        not leaked,
        "泄漏事记：" + "; ".join(f"#{e['id']} {e['kind']} {e['detail'][:60]}" for e in leaked),
    )
    hold_events = [e for e in ev_after if e["kind"] == "半占留席"]
    rep.check(
        "半占留席事记只点乙",
        len(hold_events) == 1 and f"作业#{yi_id}" in hold_events[0]["detail"] and JIA_KEY not in hold_events[0]["detail"],
        str([e["detail"][:100] for e in hold_events]),
    )
    jia_events = [e for e in ev_after if f"作业#{jia_id}" in e["detail"]]
    rep.check(
        "甲的事记序列里没有被乙阶段追加的占机/取消记录",
        all(e["kind"] in ("入队", "确认席", "半退收口") for e in jia_events),
        str([(e["id"], e["kind"]) for e in jia_events]),
    )

    # —— 4) 对调同构：乙释放占机 → 拨回 rollback → 同一 half-start-yi 走退回 ——
    rep.section("口拨回对面 rollback：同一 half-start-yi 对调为退回档")
    st, rel = cli.post(f"/作业/{yi_id}/释放未决", {})
    rep.require("乙释放未决 200", st == 200, str(rel)[:300])
    rep.check("释放后乙回排队", get_job(cli, yi_id)["status"] == "排队")
    rep.check("释放后乙机头空闲", head_row(cli, YI_HEAD)["state"] == "空闲")
    set_mode(cli, "rollback")

    st, yi_rb_open = cli.post(f"/作业/{yi_id}/确认席", {"session_id": "peer-yi-rb-sess"})
    rep.require("乙按 rollback 再开席", st == 200, str(yi_rb_open)[:300])
    yi_rb_tk = yi_rb_open["席位"]["token"]
    rep.check("乙新席快照已随拨档为 rollback", yi_rb_open["席位"]["mode"] == "rollback", yi_rb_open["席位"]["mode"])
    st, yi_rb_ir = cli.post(f"/确认席/{yi_rb_tk}/打断", {"reason": "peer 对调后乙再切走"})
    rep.require("乙退回收口", st == 200 and yi_rb_ir.get("收口档") == "rollback", str(yi_rb_ir)[:300])
    yi_rb_job = get_job(cli, yi_id)
    rep.check(
        "对调后同一 half-start-yi 得到退回结果：排队位>0",
        yi_rb_job["status"] == "排队" and yi_rb_job["queue_pos"] >= 1,
        str(yi_rb_job),
    )
    rep.check("对调后乙机头干净空闲", head_row(cli, YI_HEAD)["state"] == "空闲")
    hs2 = half_state(cli)
    rep.check("乙无活动未决", all(h["job_id"] != yi_id for h in hs2["活动未决"]))
    sm2 = seam(cli)
    rep.check("对调后合缝一致且无未决占机头", sm2["一致"] and sm2["未决占机头"] == [], ";".join(sm2["问题"]) or str(sm2["未决占机头"]))

    # —— 5) 收尾：甲活席走席内取消（独立入口），乙再确认收口 ——
    rep.section("收尾：席内取消甲活席；乙确认成功收口")
    st, canc = cli.post(f"/确认席/{jia_live_tk}/席内取消", {})
    rep.require("甲席内取消 200", st == 200, str(canc)[:200])
    rep.check("席内取消后甲作业仍排队、甲机头仍空闲（取消栏放闩不在本选择）",
              get_job(cli, jia_id)["status"] == "排队" and head_row(cli, JIA_HEAD)["state"] == "空闲")

    st, yi_confirm_open = cli.post(f"/作业/{yi_id}/确认席", {"session_id": "peer-yi-final"})
    rep.require("乙终局开席", st == 200, str(yi_confirm_open)[:200])
    st, started = cli.post(f"/作业/{yi_id}/开打")
    rep.check("乙确认成功进开打中", st == 200 and started["status"] == "开打中", str(started)[:200])
    st, fin = cli.post(f"/作业/{yi_id}/收口")
    rep.check("乙收口完成", st == 200 and fin["status"] == "已完成", str(fin)[:200])

    sm3 = seam(cli)
    rep.check("最终五本账一次对齐", sm3["一致"], ";".join(sm3["问题"]))


if __name__ == "__main__":
    sys.exit(run_script("peer_head_isolation", main))
