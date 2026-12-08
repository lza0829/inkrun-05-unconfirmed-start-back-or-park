"""未决打断收口（唯一分派口）。

触发来源有三个，最终都走这里的 dispatch：
1. 前端确认席在切走/关页时用 sendBeacon/keepalive 调
   POST /api/确认席/{token}/打断（正常切走，尽量送达）；
2. 崩溃夹具强杀前端会话后，新会话再进调 POST /api/半重进，
   由 reenter 对账旧会话遗留的“待确认”席；
3. 夹具/测试直接调用 interrupt_token 确定性地制造未决打断。

分派规则严格按席位开席时拍下的 mode 快照：
- rollback → app.services.half_leave_rollback.settle（退回可再开 + 机头干净空闲）
- hold     → app.services.half_leave_hold.settle（未决仍占机 + 列上非普通排队笔）
口档事后拨到对面不回改旧席，从根上保证两档不串。
"""
from __future__ import annotations

from app.db import db, one
from app.services import half_seat
from app.services.half_lock import HALF_LOCK
from app.services.half_leave_hold import settle as hold_settle
from app.services.half_leave_rollback import settle as rollback_settle


def dispatch(con, seat: dict, reason: str = "未决打断") -> dict:
    """在调用方事务内按席位口档分派到对应收口包，返回更新后的席位行。"""
    if seat.get("mode") == "hold":
        return hold_settle(con, seat, reason)
    return rollback_settle(con, seat, reason)


def interrupt_token(token_value: str, reason: str = "切走或关页，人未确认") -> dict:
    """对指定确认席执行一次未决打断收口（幂等）。"""
    with HALF_LOCK:
        with db() as con:
            seat = one(con, "SELECT * FROM half_seats WHERE token=?", (token_value,))
            if not seat:
                raise ValueError("确认席不存在")

            if seat["state"] in half_seat.TERMINAL_SEAT_STATES:
                # 确认成功/席内取消/已退回后的重复打断：原样回读，不再动账。
                return {
                    "席位": half_seat.seat_bundle(con, seat),
                    "收口档": seat["mode"],
                    "已收口": False,
                    "幂等noop": True,
                    "状态": half_seat.half_state(con),
                }
            if seat["state"] == "未决占机":
                # 占机档已经收过口；重复打断只回读，避免重复台账。
                return {
                    "席位": half_seat.seat_bundle(con, seat),
                    "收口档": seat["mode"],
                    "已收口": True,
                    "幂等noop": True,
                    "状态": half_seat.half_state(con),
                }

            updated = dispatch(con, seat, reason)
            return {
                "席位": half_seat.seat_bundle(con, updated),
                "收口档": updated["mode"],
                "已收口": True,
                "幂等noop": False,
                "状态": half_seat.half_state(con),
            }


def reenter(session_id: str = "") -> dict:
    """新前端会话再进：对账并收口旧会话遗留的待确认席。

    只处理 session_id 与当前会话不同、且仍停在“待确认”的席；
    已收口（已退回/未决占机/已确认/已取消）的席不在此重复处理。
    """
    with HALF_LOCK:
        with db() as con:
            sid = session_id or ""
            orphans = [
                s
                for s in con.execute(
                    "SELECT * FROM half_seats WHERE state='待确认' "
                    "AND COALESCE(session_id,'')<>? ORDER BY id",
                    (sid,),
                ).fetchall()
            ]
            settled = []
            for row in orphans:
                seat = dict(row)
                updated = dispatch(
                    con, seat, f"前端会话「{sid or '空'}」再进，旧会话确认席未决打断"
                )
                settled.append(
                    {
                        "席位id": updated["id"],
                        "token": updated["token"],
                        "job_id": updated["job_id"],
                        "head_id": updated["head_id"],
                        "收口档": updated["mode"],
                        "席位态": updated["state"],
                    }
                )
            return {
                "会话": sid,
                "本次收口": settled,
                "状态": half_seat.half_state(con),
            }
