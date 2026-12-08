#!/usr/bin/env bash
# run_half_suite.sh —— 印程「半开确认席 / 未决打断两档」验收套件一键跑。
#
# 七个脚本全部是 stdlib-only 客户端 + 自启临时后端（自动发现
# /workspace/.venv 或 /tmp/inkrun-venv 里带 fastapi/uvicorn 的解释器），
# 也可以用 INKRUN_API=http://127.0.0.1:14000 挂到 docker compose 起的栈：
#
#   bash fixtures/run_half_suite.sh
#   INKRUN_API=http://127.0.0.1:14000 bash fixtures/run_half_suite.sh
#   INKRUN_PYTHON=/path/to/python bash fixtures/run_half_suite.sh
#
# 任一脚本退出码非 0，整套最终退出码非 0。
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

# 跑夹具脚本本身只需标准库；若仓库 venv 存在则优先用它（子进程后端也会
# 经 _harness.pick_server_python 再次自动发现同一 venv）。
PY="${INKRUN_PYTHON:-}"
if [ -z "$PY" ]; then
  if [ -x "$REPO_ROOT/.venv/bin/python" ]; then
    PY="$REPO_ROOT/.venv/bin/python"
  else
    PY="python3"
  fi
fi

SUITE=(
  "fixtures/half_interrupt/assert_back_to_queue.py|退回排队档：jia/yi 双机头 + 防串档 + 再开确认"
  "fixtures/half_interrupt/assert_hold_seat.py|未决占机档：409 冲突/续接/幂等 + 双机头同构"
  "fixtures/half_interrupt/confirm_ok_bag.py|结果袋：两档 × 两机头 × 直达/再进 = 8 组确认成功"
  "fixtures/half_interrupt/peer_head_isolation.py|机头对等隔离 + 口拨对调 yi 同构"
  "fixtures/half_interrupt/assert_cancel_bar_separation.py|取消栏中止放闩是独立入口、策略保存不冲口档"
  "fixtures/crash_session_mid_confirm.py|杀前端会话(SIGKILL)再开：两档崩溃再进 + 禁半截开打事记"
  "twin_interrupt_open.py|两线程竞速：打断未返回时再点开打/确认，12 场无对打损坏"
)

FAILED=0
PASSED_SCRIPTS=0
for entry in "${SUITE[@]}"; do
  path="${entry%%|*}"
  title="${entry#*|}"
  echo
  echo "################################################################"
  echo "# RUN  $path"
  echo "#      $title"
  echo "################################################################"
  "$PY" "$path"
  rc=$?
  if [ "$rc" -eq 0 ]; then
    PASSED_SCRIPTS=$((PASSED_SCRIPTS + 1))
    echo "# OK   $path (exit 0)"
  else
    FAILED=$((FAILED + 1))
    echo "# FAIL $path (exit $rc)"
  fi
done

echo
echo "================================================================"
if [ "$FAILED" -eq 0 ]; then
  echo "HALF SUITE ALL GREEN: $PASSED_SCRIPTS/${#SUITE[@]} scripts passed"
  exit 0
else
  echo "HALF SUITE RED: $FAILED script(s) failed, $PASSED_SCRIPTS/${#SUITE[@]} passed"
  exit 1
fi
