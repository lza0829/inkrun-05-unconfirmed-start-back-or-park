#!/usr/bin/env python3
"""confirm_ok_bag.py —— 「点确认成功，两档都须进开打中」的结果袋。

矩阵：口档 {rollback, hold} × 机头 {half-start-jia@head-a, half-start-yi@head-b}
      × 路径 {直达确认, 未决打断后再进再确认}，共 8 组，逐组校验：
      - POST /作业/{id}/开打（确认席上的“确认开打”）返回 200；
      - 作业 status=开打中、机头态=开打中、独占闩指本笔；
      - 该笔恰好一条 kind=开打 事记（崩溃/打断阶段不得有半截成功事记）；
      - /合缝 一致；随后收口释放。

默认为本脚本自启两个临时库后端（每档一个，避免口档互相干扰）；
设置 INKRUN_API 时则挂到外部栈，用带后缀的标题区分各路径。
"""
from __future__ import annotations

import json
import os
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # fixtures/

from _harness import Client, Report, Server, get_events, head_row, lock_row, seam, set_mode, start_events_for, wiring_inventory  # noqa: E402

KEYS = [("half-start-jia", "head-a"), ("half-start-yi", "head-b")]


def assert_confirm_success(rep: Report, cli: Client, label: str, jid: int, head_id: str) -> bool:
    st, started = cli.post(f"/作业/{jid}/开打")
    if not rep.check(f"[{label}] 确认开打 200", st == 200, f"status={st} body={str(started)[:300]}"):
        return False
    rep.check(f"[{label}] 作业进开打中", started.get("status") == "开打中", str(started.get("status")))
    rep.check(f"[{label}] 机头态=开打中", head_row(cli, head_id)["state"] == "开打中")
    lk = lock_row(cli, head_id)
    rep.check(f"[{label}] 独占闩指本笔 #{jid}", lk.get("held") and lk.get("job_id") == jid, str(lk))
    ev = get_events(cli)
    hits = start_events_for(ev, jid)
    rep.check(f"[{label}] 恰好一条开打成功事记", len(hits) == 1, f"{len(hits)} 条")
    sm = seam(cli)
    rep.check(f"[{label}] 合缝一致", sm["一致"], ";".join(sm["问题"]))
    st, fin = cli.post(f"/作业/{jid}/收口")
    rep.check(f"[{label}] 收口释放 200", st == 200, str(fin)[:200])
    return True


def run_path(rep: Report, cli: Client, mode: str, key: str, head_id: str, path: str) -> dict:
    label = f"{mode}/{key}/{path}"
    set_mode(cli, mode)
    title = key if path == "fresh" else f"{key}-{mode}-reenter"
    st, job = cli.post("/作业", {"title": title, "head_id": head_id, "pages": 1})
    rep.require(f"[{label}] 入队", st == 200, str(job)[:200])
    jid = job["id"]

    st, opened = cli.post(f"/作业/{jid}/确认席", {"session_id": f"bag-{label}", "mode": mode})
    rep.require(f"[{label}] 开确认席", st == 200, str(opened)[:300])
    tk = opened["席位"]["token"]

    if path == "fresh":
        pass  # 不打断，直接点确认。
    else:
        # 先制造未决打断收口。
        st, ir = cli.post(f"/确认席/{tk}/打断", {"reason": f"confirm_ok_bag {label} 打断"})
        rep.require(f"[{label}] 打断收口", st == 200 and ir.get("收口档") == mode, str(ir)[:300])
        if mode == "rollback":
            # 退回档：再进对账 + 同笔重新弹席。
            st, re = cli.post("/半重进", {"session_id": f"bag-reopen-{label}"})
            rep.check(f"[{label}] 再进对账 200", st == 200, str(re)[:200])
            st, opened2 = cli.post(f"/作业/{jid}/确认席", {"session_id": f"bag-{label}-2"})
            rep.require(f"[{label}] 退回档再开席", st == 200, str(opened2)[:300])
        else:
            # 占机档：再点冲突 → 续接同一席。
            st, conflict = cli.post(f"/作业/{jid}/确认席", {})
            rep.check(f"[{label}] 占机再点 409 冲突", st == 409 and conflict["detail"]["code"] == "HALF_HOLD_CONFLICT", f"st={st}")
            st, rs = cli.post(f"/确认席/{tk}/续接", {})
            rep.require(f"[{label}] 续接同席", st == 200, str(rs)[:200])

    ok = assert_confirm_success(rep, cli, label, jid, head_id)
    return {"mode": mode, "key": key, "head": head_id, "path": path, "job_id": jid, "ok": ok}


def main() -> int:
    rep = Report("confirm_ok_bag")
    wiring_inventory(rep)

    api_env = os.environ.get("INKRUN_API")
    servers: list[Server] = []
    clients: dict[str, Client] = {}
    try:
        if api_env:
            cli = Client(api_env)
            st, data = cli.get("/健康")
            rep.require("INKRUN_API 健康", st == 200, str(data))
            clients = {"rollback": cli, "hold": cli}
        else:
            for mode in ("rollback", "hold"):
                srv = Server().start()
                servers.append(srv)
                clients[mode] = Client(srv.origin)

        bag = []
        for mode in ("rollback", "hold"):
            for key, head_id in KEYS:
                for path in ("fresh", "reenter"):
                    bag.append(run_path(rep, clients[mode], mode, key, head_id, path))
        print("\nBAG_JSON " + json.dumps(bag, ensure_ascii=False))
        rep.check("回袋 8 组全部确认进开打中", all(x["ok"] for x in bag) and len(bag) == 8, json.dumps(bag, ensure_ascii=False))
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        rep.check("脚本主体无异常", False, repr(e))
    finally:
        for srv in servers:
            srv.cleanup()

    return 0 if rep.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
