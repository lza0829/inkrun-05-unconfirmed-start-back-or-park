"""未决打断「退回排队档」收口包。

打断收口（app.services.half_interrupt）按确认席拍下的 mode 分派到这里；
本包只负责 rollback 语义：作业退回可再点排队位、机头干净空闲。
"""
from __future__ import annotations

from app.services.half_leave_rollback import rollback

MODE = rollback.MODE
MODE_LABEL = rollback.MODE_LABEL
settle = rollback.settle

__all__ = ["rollback", "MODE", "MODE_LABEL", "settle"]
