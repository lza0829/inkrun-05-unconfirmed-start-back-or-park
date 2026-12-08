"""未决打断「未决占机档」收口包。

打断收口（app.services.half_interrupt）按确认席拍下的 mode 分派到这里；
本包只负责 hold 语义：未决仍占机、列上不作普通排队笔、再点须冲突/续接。
"""
from __future__ import annotations

from app.services.half_leave_hold import hold

MODE = hold.MODE
MODE_LABEL = hold.MODE_LABEL
settle = hold.settle
release_to_queue = hold.release_to_queue

__all__ = ["hold", "MODE", "MODE_LABEL", "settle", "release_to_queue"]
