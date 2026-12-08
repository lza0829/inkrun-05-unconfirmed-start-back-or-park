# half_interrupt 验收夹具

印程（inkrun）「开打手确认席 · 未决打断两档口」的验收脚本。全部仅用 Python
标准库写 HTTP 客户端，**不 import 后端代码**：默认每个脚本自启一个真实
uvicorn 子进程（临时 `INKRUN_DB`、随机端口），也可以挂到已经在跑的栈。

## 一键跑全套

```bash
bash fixtures/run_half_suite.sh
# 或挂 docker compose / 现有栈：
INKRUN_API=http://127.0.0.1:14000 bash fixtures/run_half_suite.sh
```

单个脚本也可直接跑：

```bash
python3 fixtures/half_interrupt/assert_back_to_queue.py
python3 fixtures/half_interrupt/assert_hold_seat.py
python3 fixtures/half_interrupt/confirm_ok_bag.py
python3 fixtures/half_interrupt/peer_head_isolation.py
python3 fixtures/half_interrupt/assert_cancel_bar_separation.py
python3 fixtures/crash_session_mid_confirm.py
python3 twin_interrupt_open.py
```

退出码 0 = 全部检查通过；非 0 = 有 FAIL，输出里逐条列出。

后端解释器发现顺序（`fixtures/_harness.py: pick_server_python`）：
`INKRUN_PYTHON` → `/workspace/.venv/bin/python` → `/tmp/inkrun-venv/bin/python`
→ `python3` → 当前解释器；候选必须能 `import fastapi, uvicorn, app.main`
（在 `backend/` 下探测）。

## 口档模型（两档互斥、不可串）

| 口档 | 席位快照 `mode` | 未决打断后作业 | 机头 | 台账 | 再进/再点 |
| --- | --- | --- | --- | --- | --- |
| 退回排队 `rollback`（默认） | `rollback` | 回 `排队`，`queue_pos` 接到队尾可再点 | `空闲`（干净、无未决占用） | `half_holds` 释放/无活动 | 重新弹席即可再开 |
| 未决占机 `hold` | `hold` | `未决确认`，`queue_pos=0`，不进普通可开打名单 | `未决占机`（合缝绝不写完全空闲） | `half_holds` 一条活动台账 | 再点同笔 → `409 HALF_HOLD_CONFLICT`（带原席位）；`/确认席/{token}/续接` 后可确认 |

关键防串机制：

- **口档是席位快照**：开席时把当前全局 `policy.half_leave_mode` 盖到
  `half_seats.mode`；打断收口分派器
  `backend/app/services/half_interrupt.py: dispatch` 只按**该席快照**路由到
  `half_leave_rollback/` 或 `half_leave_hold/` 包。
- 确认席旁的「口拨」`POST /api/确认席/{token}/口档` 只改写**仍在待确认的
  本席**快照（同时更新全局默认，影响后续新席）；已收口席位永不回改。
  `PUT /api/半口` 只改全局默认。
- 取消栏 `POST /api/作业/{id}/取消`（中止放闩）是**另一条入口**，由
  `half_seat.cleanup_on_job_cancelled` 对齐席位/台账；与确认席旁的未决
  打断选择互不替代。

## 脚本清单与覆盖条款

| 脚本 | 检查数（参考） | 覆盖 |
| --- | --- | --- |
| `assert_back_to_queue.py` | 81 | rollback 档对 `half-start-jia@head-a` 与 `half-start-yi@head-b` 双机头同构：打断后作业回排队位、机头空闲、闩空、无 hold、合缝一致、有「半退收口」事记且无开打事记；拨档不回改已退席；`/半重进` 幂等空收口；再开席→确认成功恰好一条开打事记 |
| `assert_hold_seat.py` | 97 | hold 档双机头同构：作业 `未决确认` 撤出队列、机头 `未决占机`、hold 台账唯一、半态/合缝可指认、`半占留席` 事记、409 负载带原 token、防串拨档、续接→二次打断幂等（不产生第二条 hold）、再 409、续接→确认成功、席 `已确认`、开打事记唯一 |
| `confirm_ok_bag.py` | 108 | 8 组结果袋（2 档 × 2 机头 × 直达/打断再进）全部 `BAG_JSON ... "ok": true`：点确认成功两档都进 `开打中`，闩/机头/事记/合缝全对齐 |
| `peer_head_isolation.py` | 63 | 同一库内甲 rollback 收口 + 留一张活甲席作证 → 拨 hold 对乙做整套试验；断言乙的收口/事记/合缝绝不清掉甲（位次、活席 token、head-a 空闲、无甲台账、新事记不点名甲）；随后乙释放、口拨回 rollback，**同一 half-start-yi 对调为退回结果**（证明两档对两机头是同一分派，不会只做退回）；席内取消甲活席与取消栏区分；终局合缝一致 |
| `assert_cancel_bar_separation.py` | 58 | `PUT /策略` 不覆盖 `half_leave_mode`；取消栏取消 hold 未决笔 → 席 `已取消`、hold 释放、机头放闩空闲、合缝一致、有取消栏事记无开打事记、重复取消 400；普通排队笔与开打中笔取消的既有放闩语义回归 |
| `../crash_session_mid_confirm.py` | 58 | 以 `--child` 子进程模拟前端会话：开席后打印 `CHILD_READY` 即被 `SIGKILL`（无 beacon 送达）；父进程以新会话 `POST /api/半重进` 对账孤儿待确认席；rollback→jia 与 hold→yi 两阶段分别断言口档/占用可读、崩溃期无开打成功事记、再进后可走到确认成功且恰好一条开打事记 |
| `../../twin_interrupt_open.py` | 242 | 每场恰好两条线程 + `Barrier(2)`：线程 A 打断，线程 B 对同笔「再开席」或「直接开打」；2 档 × 2 动作 × 3 轮 = 12 场。断言无异常/无 5xx、再开状态 ∈ {200,409}、口档不被对打改写、每笔活动 hold ≤1、合缝一致；收敛到开打中后恰好一条开打事记 |

## 五本账对齐

每次收口/确认/取消后，`GET /api/合缝`（`spool.verify_seam`）校验：

1. **确认席** `half_seats`（待确认/已确认/已取消/已退回/未决占机）；
2. **假脱机列** `jobs.status` / `queue_pos`；
3. **机头态** `heads.state`（空闲/开打中/卡纸/未决占机）；
4. **事记** `events`（入队/确认席/半退收口/半占留席/开打/取消…）；
5. **合缝**本身：`half_holds` 活动台账 ↔ 作业 `未决确认` ↔ 机头 `未决占机`
   ↔ 席位 `未决占机` 四者同进同退；任何「有未决台账却把机头写成完全空闲」
   都会报问题。

`GET /api/半态` 给出前端所需的完整快照：口档选项、确认席列表、活动未决、
逐机头占用视图（机头态/开打闩/闩作业/未决作业/确认席 token）、未决作业。
