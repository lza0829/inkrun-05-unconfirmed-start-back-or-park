"""半开打断流程的进程内串行锁。

FastAPI 的同步端点跑在线程池里，twin 夹具会用两条线程同时打
“打断收口”和“再点开打”。SQLite 连接各自独立，靠这把 RLock 把
同一进程内的确认席/未决占机/开打临界区串行化，再配合库级
busy_timeout 与唯一约束，保证不双占、不丢收口。
"""
from __future__ import annotations
import threading

HALF_LOCK = threading.RLock()
