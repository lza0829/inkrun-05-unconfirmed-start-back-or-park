#!/usr/bin/env python3
"""twin_interrupt_open.py —— 两条线程对打：打断请求未返回时再点开打。

每场竞速恰好两条线程、一个屏障同时发请求：
- 线程 A：POST /api/确认席/{token}/打断（未决打断收口，可能进入 rollback/hold 包）；
- 线程 B：同一笔上“再点开打”——
    * reopen_seat：POST /api/作业/{id}/确认席（开打手按钮的真实第一跳）；
    * confirm_start：POST /api/作业/{id}/开打（确认席上的确认成功）。

要求（多轮 × 两档 × 两动作）：
- 两个请求都有 HTTP 响应，绝不出现 5xx / 连接异常；
- 口档不被对打改写（竞速前后 /半口 仍等于本轮 mode）；
- 不双占、不丢收口：竞速后 /半态 活动未决台账至多一条、/合缝 一致；
- 收尾驱动到开打中后，该笔恰好一条「开打」事记（并发不得产生重复成功事记）。

运行：
    python3 twin_interrupt_open.py
    INKRUN_API=http://127.0.0.1:14000 python3 twin_interrupt_open.py
"""
from __future__ import annotations

import os
import sys
import threading
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from _harness import (  # noqa: E402
    Client,
    Report,
    Server,
    get_events,
    half_state,
    seam,
    set_mode,
    start_events_for,
    wiring_inventory,
)

ITERS = 3
ACTIONS = ("reopen_seat", "confirm_start")
MODES = ("rollback", "hold")


def two_thread_race(origin: str, mode: str, action: str, jid: int, tk: str) -> dict:
    """启动恰好两条线程并发打，回收各自结果。"""
    barrier = threading.Barrier(2)
    outcomes: dict[str, dict] = {}
    errors: dict[str, str] = {}

    def thread_interrupt():
        cli = Client(origin)
        try:
            barrier.wait(timeout=15)
            st, data = cli.post(f"/确认席/{tk}/打断", {"reason": f"twin-{mode}-{action}"})
            outcomes["interrupt"] = {"status": st, "data": data}
        except Exception as e:  # noqa: BLE001
            errors["interrupt"] = repr(e)

    def thread_reopen():
        cli = Client(origin)
        try:
            barrier.wait(timeout=15)
            if action == "reopen_seat":
                st, data = cli.post(f"/作业/{jid}/确认席", {})
            else:
                st, data = cli.post(f"/作业/{jid}/开打")
            outcomes["open"] = {"status": st, "data": data}
        except Exception as e:  # noqa: BLE001
            errors["open"] = repr(e)

    t1 = threading.Thread(target=thread_interrupt, name="twin-interrupt", daemon=True)
    t2 = threading.Thread(target=thread_reopen, name="twin-reopen", daemon=True)
    t1.start()
    t2.start()
    t1.join(timeout=40)
    t2.join(timeout=40)
    alive = [t.name for t in (t1, t2) if t.is_alive()]
    return {"outcomes": outcomes, "errors": errors, "alive": alive}


def drive_to_confirmed(rep: Report, cli: Client, label: str, jid: int, tk: str, mode: str) -> None:
    """竞速后把本笔收敛到确定的“开打中”，并校验开打事记唯一。"""
    st, jobs = cli.get("/作业")
    job = next((j for j in jobs if j["id"] == jid), None)
    rep.require(f"[{label}] 竞速后作业仍存在", job is not None)

    if job["status"] == "未决确认":
        # 占机档留下的未决：续接原席（若已被二次开席取代，用半态里的活动席 token）。
        state = half_state(cli)
        active = [h for h in state["活动未决"] if h["job_id"] == jid]
        token_to_resume = tk
        if active:
            seat = next(
                (s for s in state["确认席"] if s["id"] == active[0]["seat_id"]), None
            )
            if seat:
                token_to_resume = seat["token"]
        st, rs = cli.post(f"/确认席/{token_to_resume}/续接", {})
        rep.check(f"[{label}] 收尾续接未决 200", st == 200, str(rs)[:200])
        st, started = cli.post(f"/作业/{jid}/开打")
        rep.check(f"[{label}] 收尾确认开打 200", st == 200, str(started)[:250])
    elif job["status"] == "排队":
        st, started = cli.post(f"/作业/{jid}/开打")
        rep.check(f"[{label}] 排队态收尾确认开打 200", st == 200, str(started)[:250])
    elif job["status"] == "开打中":
        rep.check(f"[{label}] 竞速中的确认线程已把笔打进开打中", True)
    else:
        rep.check(f"[{label}] 竞速后作业处于可收敛状态", False, f"status={job['status']}")

    st, jobs2 = cli.get("/作业")
    final_job = next(j for j in jobs2 if j["id"] == jid)
    rep.check(f"[{label}] 最终作业=开打中", final_job["status"] == "开打中", final_job["status"])
    ev = get_events(cli)
    hits = start_events_for(ev, jid)
    rep.check(f"[{label}] 并发后恰好一条开打成功事记", len(hits) == 1, f"{len(hits)}: {[e['detail'][:60] for e in hits]}")
    sm = seam(cli)
    rep.check(f"[{label}] 竞速收敛后合缝一致", sm["一致"], ";".join(sm["问题"]))
    st, fin = cli.post(f"/作业/{jid}/收口")
    rep.check(f"[{label}] 收口清理 200", st == 200, str(fin)[:150])


def main(rep: Report, cli: Client, origin: str) -> None:
    wiring_inventory(rep)

    race_no = 0
    for mode in MODES:
        for action in ACTIONS:
            for i in range(ITERS):
                race_no += 1
                label = f"race#{race_no} {mode}/{action}/iter{i+1}"
                rep.section(label)
                set_mode(cli, mode)

                st, job = cli.post("/作业", {"title": f"half-start-twin-{mode}-{action}-{i+1}", "head_id": "head-a", "pages": 1})
                rep.require(f"[{label}] 入队", st == 200, str(job)[:200])
                jid = job["id"]
                st, opened = cli.post(f"/作业/{jid}/确认席", {"session_id": f"twin-setup-{race_no}", "mode": mode})
                rep.require(f"[{label}] 预置确认席", st == 200, str(opened)[:250])
                tk = opened["席位"]["token"]

                race = two_thread_race(origin, mode, action, jid, tk)
                oc = race["outcomes"]
                rep.check(f"[{label}] 两线程均无异常且已结束", not race["errors"] and not race["alive"], f"errors={race['errors']} alive={race['alive']}")
                rep.require(f"[{label}] 打断线程有响应", "interrupt" in oc, str(race))
                rep.require(f"[{label}] 再点开打线程有响应", "open" in oc, str(race))

                si, so = oc["interrupt"]["status"], oc["open"]["status"]
                rep.check(f"[{label}] 打断响应非 5xx（{si}）", 200 <= si < 500, f"status={si} body={str(oc['interrupt']['data'])[:200]}")
                rep.check(f"[{label}] 再开响应非 5xx（{so}）", 200 <= so < 500, f"status={so} body={str(oc['open']['data'])[:200]}")
                # 再开的合法状态集合：200（幂等回席/新开/续接返回）或 409（占机冲突）。
                rep.check(f"[{label}] 再开状态 ∈ {{200,409}}", so in (200, 409), f"status={so}")
                rep.check(f"[{label}] 打断状态=200", si == 200, f"status={si}")

                # 口档不得被对打改写。
                st, mb = cli.get("/半口")
                rep.check(f"[{label}] 竞速后口档仍是 {mode}（不对打口档）", st == 200 and mb.get("口档") == mode, str(mb)[:150])

                # 不双占：活动未决台账对本笔至多一条；合缝一致。
                hs = half_state(cli)
                mine = [h for h in hs["活动未决"] if h["job_id"] == jid]
                rep.check(f"[{label}] 本笔活动未决台账至多一条", len(mine) <= 1, str(mine))
                sm = seam(cli)
                rep.check(f"[{label}] 竞速后合缝一致", sm["一致"], ";".join(sm["问题"]))

                drive_to_confirmed(rep, cli, label, jid, tk, mode)


def run() -> int:
    rep = Report("twin_interrupt_open")
    api_env = os.environ.get("INKRUN_API")
    server = None
    try:
        if api_env:
            cli = Client(api_env)
            st, data = cli.get("/健康")
            rep.require("INKRUN_API 健康", st == 200, str(data))
            origin = cli.origin
        else:
            server = Server().start()
            cli = Client(server.origin)
            origin = server.origin
        main(rep, cli, origin)
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        rep.check("脚本主体无异常", False, repr(e))
    finally:
        if server is not None:
            server.cleanup()
    return 0 if rep.summary() else 1


if __name__ == "__main__":
    sys.exit(run())
