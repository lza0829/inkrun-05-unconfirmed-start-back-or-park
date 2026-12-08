#!/usr/bin/env python3
"""crash_session_mid_confirm.py —— 确认席未决时杀掉前端会话再开的崩溃验收。

做法（不依赖浏览器，纯 HTTP + 子进程）：
- 父夹具起后端（临时 INKRUN_DB；或挂 INKRUN_API 指向已起的栈）；
- 以本脚本 `--child` 子进程模拟一个前端会话：入队 half-start-* → 弹确认席
  （不确认、不席内取消）→ 打印 CHILD_READY 后挂起；
- 父进程读到席位凭证后 SIGKILL 子进程——即“杀掉前端会话/关页”，
  子进程没有机会发任何打断请求；
- 父进程以一个全新前端会话调 POST /api/半重进（再进），后端对账旧会话
  遗留的待确认席并按席上口档收口；
- 断言再进后口档与占用可读、台账/合缝一致、崩溃阶段绝无“开打成功”事记，
  且两档（rollback→jia@head-a、hold→yi@head-b）再进后都能走到确认成功开打中。

用法：
    python3 fixtures/crash_session_mid_confirm.py
    INKRUN_API=http://127.0.0.1:14000 python3 fixtures/crash_session_mid_confirm.py
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # fixtures/

from _harness import (  # noqa: E402
    Client,
    Report,
    Server,
    get_events,
    get_job,
    head_row,
    seam,
    set_mode,
    start_events_for,
    wiring_inventory,
)

SCRIPT = Path(__file__).resolve()
PHASES = [
    ("rollback", "half-start-jia", "head-a"),
    ("hold", "half-start-yi", "head-b"),
]


# --------------------------------------------------------------- 模拟前端子会话

def child_main(args) -> int:
    cli = Client(args.base)
    sid = f"crash-child-{args.mode}-{os.getpid()}-{int(time.time())}"
    st, job = cli.post(
        "/作业", {"title": args.key, "head_id": args.head, "pages": 1}
    )
    if st != 200:
        print(f"CHILD_ERROR 入队失败 {st} {job}", flush=True)
        return 2
    st, seat = cli.post(
        f"/作业/{job['id']}/确认席",
        {"session_id": sid, "mode": args.mode},
    )
    if st != 200:
        print(f"CHILD_ERROR 开席失败 {st} {seat}", flush=True)
        return 2
    info = {
        "job_id": job["id"],
        "token": seat["席位"]["token"],
        "seat_id": seat["席位"]["id"],
        "sid": sid,
        "mode": args.mode,
    }
    print("CHILD_READY " + json.dumps(info, ensure_ascii=False), flush=True)
    # 挂起等待父进程强杀；不发打断、不确认。
    while True:
        time.sleep(30)


def spawn_crashed_frontend(base_origin: str, mode: str, key: str, head: str):
    cmd = [
        sys.executable, str(SCRIPT), "--child",
        "--base", base_origin, "--mode", mode, "--key", key, "--head", head,
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        cwd=str(SCRIPT.parent),
    )
    line = proc.stdout.readline()
    if not line:
        out = proc.stdout.read() if proc.stdout else ""
        proc.wait()
        raise RuntimeError(f"前端子会话无输出，退出码 {proc.returncode}：{out[-2000:]}")
    line = line.strip()
    if not line.startswith("CHILD_READY "):
        proc.kill()
        proc.wait()
        raise RuntimeError(f"前端子会话未能开席：{line}")
    info = json.loads(line[len("CHILD_READY "):])
    # 给服务端一点时间确保连接/事务完全落定（响应已在提交后返回，这里仅保守）。
    time.sleep(0.4)
    return proc, info


def kill_frontend_session(proc: subprocess.Popen) -> None:
    # 强杀 = 直接关页/杀前端会话；不保证任何 beacon 送达。
    proc.send_signal(signal.SIGKILL)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
    try:
        proc.stdout.close()
    except Exception:
        pass


# --------------------------------------------------------------- 父进程各阶段

def run_phase(rep: Report, cli: Client, origin: str, mode: str, key: str, head: str) -> bool:
    rep.section(f"崩溃再开阶段：{mode} / {key} @ {head}")
    set_mode(cli, mode)

    proc, info = spawn_crashed_frontend(origin, mode, key, head)
    jid, tk = info["job_id"], info["token"]
    try:
        kill_frontend_session(proc)
    finally:
        if proc.poll() is None:
            proc.kill()

    # 杀掉后、再开前：旧席仍停在待确认（没有干净打断到达）。
    st, before = cli.get(f"/确认席/{tk}")
    rep.check(
        f"[{key}] 前端被杀后旧席仍为待确认（无半截收口）",
        st == 200 and before["state"] == "待确认",
        f"st={st} state={before.get('state') if isinstance(before, dict) else before}",
    )
    rep.check(
        f"[{key}] 崩溃前无开打成功事记",
        not start_events_for(get_events(cli), jid),
    )

    # 全新前端会话再进 → 对账收口。
    new_sid = f"crash-reopen-{mode}-{int(time.time() * 1000)}"
    st, re = cli.post("/半重进", {"session_id": new_sid})
    rep.require(f"[{key}] 再进 /半重进 200", st == 200, str(re)[:400])
    settled = re.get("本次收口", [])
    rep.check(
        f"[{key}] 再进对账恰好收口旧席且档={mode}",
        len(settled) == 1 and settled[0]["job_id"] == jid and settled[0]["收口档"] == mode,
        str(settled),
    )

    # 口档与占用必须可读。
    st, mode_bundle = cli.get("/半口")
    rep.check(f"[{key}] 再进后口档可读且={mode}", st == 200 and mode_bundle.get("口档") == mode, str(mode_bundle)[:200])
    state = cli.get("/半态")[1]
    occ = next(o for o in state["机头占用"] if o["head_id"] == head)
    rep.check(f"[{key}] 再进后机头占用视图可读", occ is not None, str(state)[:300])

    ev = get_events(cli)
    rep.check(
        f"[{key}] 崩溃+收口全程禁半截已开打成功事记",
        not start_events_for(ev, jid),
        str([(e["id"], e["kind"]) for e in start_events_for(ev, jid)]),
    )

    sm = seam(cli)
    rep.require(f"[{key}] 再进收口后合缝一致", sm["一致"], ";".join(sm["问题"]))

    if mode == "rollback":
        job = get_job(cli, jid)
        rep.check(f"[{key}] 退回档：作业回排队位可再点", job["status"] == "排队" and job["queue_pos"] >= 1, str(job))
        rep.check(f"[{key}] 退回档：机头干净空闲", head_row(cli, head)["state"] == "空闲", head_row(cli, head)["state"])
        rep.check(f"[{key}] 退回档：合缝无未决占机头", sm["未决占机头"] == [], str(sm["未决占机头"]))
        rep.check(f"[{key}] 退回档：占用视图无未决作业", occ["未决作业"] is None and occ["机头态"] == "空闲", str(occ))

        # 再进后能再点开并确认成功。
        st, opened = cli.post(f"/作业/{jid}/确认席", {"session_id": new_sid})
        rep.require(f"[{key}] 再进后可再点开确认席", st == 200, str(opened)[:300])
        st, started = cli.post(f"/作业/{jid}/开打")
        rep.check(f"[{key}] 再开后确认成功进开打中", st == 200 and started["status"] == "开打中", str(started)[:200])
    else:
        job = get_job(cli, jid)
        rep.check(f"[{key}] 占机档：作业=未决确认", job["status"] == "未决确认" and job["queue_pos"] == 0, str(job))
        rep.check(f"[{key}] 占机档：机头=未决占机", head_row(cli, head)["state"] == "未决占机")
        rep.check(f"[{key}] 占机档：合缝指认 {head}", sm["未决占机头"] == [head], str(sm["未决占机头"]))
        rep.check(f"[{key}] 占机档：占用视图指认本笔", occ["机头态"] == "未决占机" and occ["未决作业"] == jid, str(occ))
        st, conflict = cli.post(f"/作业/{jid}/确认席", {})
        rep.check(f"[{key}] 再进后再点同笔有冲突", st == 409 and conflict["detail"]["code"] == "HALF_HOLD_CONFLICT", f"st={st}")
        st, rs = cli.post(f"/确认席/{tk}/续接", {})
        rep.require(f"[{key}] 续接未决 200", st == 200, str(rs)[:200])
        st, started = cli.post(f"/作业/{jid}/开打")
        rep.check(f"[{key}] 续接后确认成功进开打中", st == 200 and started["status"] == "开打中", str(started)[:200])

    ev2 = get_events(cli)
    hits = start_events_for(ev2, jid)
    rep.check(f"[{key}] 最终确认后恰好一条开打事记", len(hits) == 1, f"{len(hits)}")
    sm2 = seam(cli)
    rep.check(f"[{key}] 最终合缝一致", sm2["一致"], ";".join(sm2["问题"]))
    st, fin = cli.post(f"/作业/{jid}/收口")
    rep.check(f"[{key}] 收口清理 200", st == 200, str(fin)[:150])
    return rep.ok()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--base", default="")
    parser.add_argument("--mode", default="rollback")
    parser.add_argument("--key", default="half-start-jia")
    parser.add_argument("--head", default="head-a")
    args = parser.parse_args()
    if args.child:
        return child_main(args)

    rep = Report("crash_session_mid_confirm")
    wiring_inventory(rep)

    api_env = os.environ.get("INKRUN_API")
    servers: list[Server] = []
    try:
        if api_env:
            cli = Client(api_env)
            st, data = cli.get("/健康")
            rep.require("INKRUN_API 健康", st == 200, str(data))
            origin = cli.origin
            for mode, key, head in PHASES:
                run_phase(rep, cli, origin, mode, key, head)
        else:
            for mode, key, head in PHASES:
                srv = Server().start()
                servers.append(srv)
                run_phase(rep, Client(srv.origin), srv.origin, mode, key, head)
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        rep.check("脚本主体无异常", False, repr(e))
    finally:
        for srv in servers:
            srv.cleanup()

    return 0 if rep.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
