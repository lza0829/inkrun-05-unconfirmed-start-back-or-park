"""half_interrupt 夹具共享底座（仅用 Python 标准库）。

- Client：走 HTTP 打真实运行中的印程 API（中文路径自动 percent-quote）；
- Server：用带 fastapi/uvicorn 的解释器在临时 INKRUN_DB 上自启 uvicorn；
  也可用环境变量 INKRUN_API=http://127.0.0.1:14000 挂到已在跑的栈；
- Report：逐条 PASS/FAIL 收集，脚本以退出码表达总结果；
- 另附接线盘点与事记过滤等小工具。

所有夹具脚本都不 import 后端 app，只通过 HTTP 或子进程验证，
因此可以对着 docker compose 起的 14000 端口跑。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

REPO = Path(__file__).resolve().parents[1]
BACKEND = REPO / "backend"
FIXTURES_DIR = REPO / "fixtures"
HALF_INTERRUPT_DIR = FIXTURES_DIR / "half_interrupt"

REQUIRED_FIXTURES = [
    HALF_INTERRUPT_DIR / "assert_back_to_queue.py",
    HALF_INTERRUPT_DIR / "assert_hold_seat.py",
    HALF_INTERRUPT_DIR / "confirm_ok_bag.py",
    HALF_INTERRUPT_DIR / "peer_head_isolation.py",
    HALF_INTERRUPT_DIR / "assert_cancel_bar_separation.py",
    FIXTURES_DIR / "crash_session_mid_confirm.py",
    REPO / "twin_interrupt_open.py",
]
REQUIRED_SERVICE_FILES = [
    BACKEND / "app/services/half_leave_rollback/__init__.py",
    BACKEND / "app/services/half_leave_rollback/rollback.py",
    BACKEND / "app/services/half_leave_hold/__init__.py",
    BACKEND / "app/services/half_leave_hold/hold.py",
    BACKEND / "app/services/half_interrupt.py",
    BACKEND / "app/services/half_seat.py",
    BACKEND / "app/routers/half.py",
]


# ---------------------------------------------------------------- HTTP client

def _encode_path(path: str) -> str:
    if "?" in path:
        p, q = path.split("?", 1)
        return "/".join(quote(seg, safe="%") for seg in p.split("/")) + "?" + q
    return "/".join(quote(seg, safe="%") for seg in path.split("/"))


class Client:
    def __init__(self, origin: str):
        origin = origin.rstrip("/")
        if origin.endswith("/api"):
            origin = origin[: -len("/api")]
        self.origin = origin

    def call(self, method: str, path: str, body=None, timeout: float = 30.0):
        url = self.origin + "/api" + _encode_path(path)
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8")
                try:
                    payload = json.loads(text) if text else None
                except json.JSONDecodeError:
                    payload = {"_text": text}
                return resp.status, payload
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", errors="replace")
            try:
                payload = json.loads(text) if text else None
            except json.JSONDecodeError:
                payload = {"detail": text}
            return e.code, payload

    def get(self, path):
        return self.call("GET", path)

    def post(self, path, body=None):
        return self.call("POST", path, {} if body is None else body)

    def put(self, path, body=None):
        return self.call("PUT", path, {} if body is None else body)


# ---------------------------------------------------------------- server spawn

def free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return int(port)


def _python_can_serve(py: str) -> bool:
    try:
        r = subprocess.run(
            [py, "-c", "import fastapi, uvicorn, app.main"],
            cwd=str(BACKEND),
            capture_output=True,
            timeout=20,
            env={**os.environ, "INKRUN_DB": "/tmp/inkrun-probe.db"},
        )
        return r.returncode == 0
    except Exception:
        return False


def pick_server_python() -> str:
    candidates = []
    env_py = os.environ.get("INKRUN_PYTHON")
    if env_py:
        candidates.append(env_py)
    candidates += [
        str(REPO / ".venv/bin/python"),
        "/tmp/inkrun-venv/bin/python",
        shutil.which("python3") or "python3",
        sys.executable,
    ]
    seen = set()
    for py in candidates:
        if not py or py in seen:
            continue
        seen.add(py)
        if Path(py).exists() or shutil.which(py) or py == sys.executable:
            if _python_can_serve(py):
                return py
    return sys.executable


class Server:
    def __init__(self, port: int | None = None, db_path: str | Path | None = None):
        self.port = port or free_port()
        self.tmp = tempfile.TemporaryDirectory(prefix="inkrun-half-")
        self.db_path = Path(db_path) if db_path else Path(self.tmp.name) / "inkrun.db"
        self.proc: subprocess.Popen | None = None
        self.log_path = Path(self.tmp.name) / "server.log"
        self._log_f = None

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self, timeout: float = 45.0) -> "Server":
        py = pick_server_python()
        self._log_f = open(self.log_path, "wb")
        env = os.environ.copy()
        env["INKRUN_DB"] = str(self.db_path)
        env["PYTHONUNBUFFERED"] = "1"
        self.proc = subprocess.Popen(
            [
                py, "-m", "uvicorn", "app.main:app",
                "--host", "127.0.0.1", "--port", str(self.port),
            ],
            cwd=str(BACKEND),
            env=env,
            stdout=self._log_f,
            stderr=subprocess.STDOUT,
        )
        cli = Client(self.origin)
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                log = self.log_path.read_text(errors="replace") if self.log_path.exists() else ""
                raise RuntimeError(f"后端进程提前退出（python={py}）。日志尾部：\n{log[-3000:]}")
            try:
                st, data = cli.get("/健康")
                if st == 200 and isinstance(data, dict) and data.get("状态") == "正常":
                    return self
            except Exception:
                pass
            time.sleep(0.25)
        self.stop()
        log = self.log_path.read_text(errors="replace") if self.log_path.exists() else ""
        raise RuntimeError(f"后端在 {timeout}s 内未就绪。日志尾部：\n{log[-3000:]}")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)
        self.proc = None
        if self._log_f:
            try:
                self._log_f.close()
            except Exception:
                pass
            self._log_f = None

    def cleanup(self) -> None:
        self.stop()
        try:
            self.tmp.cleanup()
        except Exception:
            pass

    def __enter__(self) -> "Server":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.cleanup()


def connect():
    """返回 (client, server_or_None)。INKRUN_API 指向外部栈时不自启。"""
    api = os.environ.get("INKRUN_API")
    if api:
        cli = Client(api)
        st, data = cli.get("/健康")
        if st != 200:
            raise RuntimeError(f"INKRUN_API={api} 健康检查失败：{st} {data}")
        return cli, None
    srv = Server().start()
    return Client(srv.origin), srv


# ---------------------------------------------------------------- reporting

class Report:
    def __init__(self, name: str):
        self.name = name
        self.checks: list[tuple[str, bool, str]] = []
        self.sections: list[str] = []

    def section(self, title: str) -> None:
        self.sections.append(title)
        print(f"\n── {title} ──")

    def check(self, label: str, cond: bool, detail: str = "") -> bool:
        self.checks.append((label, bool(cond), detail))
        if cond:
            print(f"  PASS  {label}")
        else:
            print(f"  FAIL  {label}" + (f"  | {detail}" if detail else ""))
        return bool(cond)

    def require(self, label: str, cond: bool, detail: str = "") -> None:
        if not self.check(label, cond, detail):
            raise AssertionError(f"[{self.name}] {label} 未通过：{detail}")

    def ok(self) -> bool:
        return all(c[1] for c in self.checks)

    def summary(self) -> bool:
        failed = [c for c in self.checks if not c[1]]
        print(f"\n==== {self.name}: {len(self.checks) - len(failed)}/{len(self.checks)} 通过 ====")
        if failed:
            print("失败项：")
            for label, _, detail in failed:
                print(f"  - {label} {('| ' + detail) if detail else ''}")
        return not failed


def run_script(name: str, main_fn) -> int:
    rep = Report(name)
    server = None
    try:
        cli, server = connect()
        main_fn(rep, cli)
    except Exception as e:  # noqa: BLE001 - 夹具需要把任何异常变成失败退出码
        import traceback

        traceback.print_exc()
        rep.check("脚本主体无异常", False, repr(e))
    finally:
        if server is not None:
            server.cleanup()
    good = rep.summary()
    return 0 if good else 1


# ---------------------------------------------------------------- domain helpers

def enqueue(cli: Client, title: str, head_id: str, pages: int = 1) -> dict:
    st, job = cli.post(
        "/作业", {"title": title, "head_id": head_id, "pages": pages}
    )
    assert st == 200, f"入队失败 {st}: {job}"
    return job


def find_job(cli: Client, title: str) -> dict | None:
    st, jobs = cli.get("/作业")
    assert st == 200, f"读取作业失败 {st}: {jobs}"
    matches = [j for j in jobs if j.get("title") == title]
    return matches[-1] if matches else None


def get_job(cli: Client, job_id: int) -> dict:
    st, jobs = cli.get("/作业")
    assert st == 200, f"读取作业失败 {st}: {jobs}"
    for j in jobs:
        if j.get("id") == job_id:
            return j
    raise AssertionError(f"作业#{job_id} 不存在")


def head_row(cli: Client, head_id: str) -> dict:
    st, heads = cli.get("/机头")
    assert st == 200, f"读取机头失败 {st}: {heads}"
    for h in heads:
        if h.get("id") == head_id:
            return h
    raise AssertionError(f"机头 {head_id} 不存在")


def lock_row(cli: Client, head_id: str) -> dict:
    st, locks = cli.get("/独占")
    assert st == 200, f"读取独占失败 {st}: {locks}"
    for lk in locks:
        if lk.get("head_id") == head_id:
            return lk
    raise AssertionError(f"独占闩 {head_id} 不存在")


def get_events(cli: Client, limit: int = 500) -> list[dict]:
    st, ev = cli.get(f"/事记?limit={limit}")
    assert st == 200, f"读取事记失败 {st}: {ev}"
    return ev


def start_events_for(events: list[dict], job_id: int) -> list[dict]:
    needle = f"作业#{job_id}"
    return [e for e in events if e.get("kind") == "开打" and needle in (e.get("detail") or "")]


def wiring_inventory(rep: Report) -> None:
    """静态盘点：四个必备夹具 + crash/twin + 两处 half_leave 收口包都在且接线。"""
    rep.section("交付物盘点（缺一即停）")
    for f in REQUIRED_FIXTURES:
        rep.check(f"夹具存在 {f.relative_to(REPO)}", f.exists())
    for f in REQUIRED_SERVICE_FILES:
        rep.check(f"后端收口文件存在 {f.relative_to(REPO)}", f.exists())
    hi = (BACKEND / "app/services/half_interrupt.py").read_text(encoding="utf-8")
    rep.check(
        "打断收口分派器接到 half_leave_rollback",
        "half_leave_rollback" in hi and "rollback_settle" in hi,
    )
    rep.check(
        "打断收口分派器接到 half_leave_hold",
        "half_leave_hold" in hi and "hold_settle" in hi,
    )
    disp = (BACKEND / "app/services/half_seat.py").read_text(encoding="utf-8")
    rep.check("确认席服务调用 rollback 包释放出口", "half_leave_rollback" in disp)

    rep.section("前端确认席入口盘点")
    confirm_jsx = REPO / "frontend/src/pages/ConfirmSeat.jsx"
    start_jsx = REPO / "frontend/src/pages/StartPrint.jsx"
    api_js = REPO / "frontend/src/api.js"
    rep.check("ConfirmSeat 组件存在", confirm_jsx.exists())
    if confirm_jsx.exists():
        txt = confirm_jsx.read_text(encoding="utf-8")
        rep.check("确认席旁有口拨两档", "rollback" in txt and "hold" in txt and "口拨" in txt)
        rep.check("确认席有确认/席内取消/切走三出口", "确认开打" in txt and "席内取消" in txt and "切走" in txt)
        rep.check("切走用 beacon 收口", "beaconInterrupt" in txt)
    if start_jsx.exists():
        txt = start_jsx.read_text(encoding="utf-8")
        rep.check("开打手页接入 ConfirmSeat", "ConfirmSeat" in txt and "确认席" in txt)
        rep.check("开打手页再进对账", "reenter" in txt)
    if api_js.exists():
        txt = api_js.read_text(encoding="utf-8")
        rep.check("API 客户端含半口/确认席/打断/重进", all(k in txt for k in ("halfMode", "openSeat", "interruptSeat", "reenter")))


def set_mode(cli: Client, mode: str) -> dict:
    st, data = cli.put("/半口", {"mode": mode})
    assert st == 200, f"拨口档失败 {st}: {data}"
    assert data.get("口档") == mode, data
    return data


def seam(cli: Client) -> dict:
    st, data = cli.get("/合缝")
    assert st == 200, f"合缝读取失败 {st}: {data}"
    return data


def half_state(cli: Client) -> dict:
    st, data = cli.get("/半态")
    assert st == 200, f"半态读取失败 {st}: {data}"
    return data
