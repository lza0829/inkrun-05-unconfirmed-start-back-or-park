import { useEffect, useRef, useState } from "react";
import { api, beaconInterrupt } from "../api";

const MODE_HINT = {
  rollback:
    "退回档：你若不确认也不席内取消就切走/关页，这笔作业会退回可再点的排队位，机头保持干净空闲；再进可重新点开。",
  hold:
    "占机档：你若切走/关页，这笔未决仍占住机头（机头态=未决占机），假脱机列不把它当普通排队笔；再点同笔会冲突或续接。",
};

export default function ConfirmSeat({ initialSeat, sessionId, onClose, onChanged, notify }) {
  const [seat, setSeat] = useState(initialSeat);
  const [mode, setMode] = useState(initialSeat.mode);
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  const settledRef = useRef(false);
  const seatRef = useRef(seat);
  seatRef.current = seat;

  // 切走路由（组件卸载）或关页/隐藏：尽力把未决打断送到收口分派。
  useEffect(() => {
    const onHide = () => {
      if (!settledRef.current) {
        beaconInterrupt(seatRef.current.token, "页面关闭或切走（pagehide），人未确认");
      }
    };
    window.addEventListener("pagehide", onHide);
    window.addEventListener("beforeunload", onHide);
    document.addEventListener("visibilitychange", onVis);
    function onVis() {
      if (document.visibilityState === "hidden") onHide();
    }
    return () => {
      window.removeEventListener("pagehide", onHide);
      window.removeEventListener("beforeunload", onHide);
      document.removeEventListener("visibilitychange", onVis);
      if (!settledRef.current) {
        beaconInterrupt(seatRef.current.token, "确认席随页面切走卸载，未决打断");
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function markSettled() {
    settledRef.current = true;
  }

  async function changeMode(next) {
    if (next === mode || busy) return;
    setErr("");
    setMsg("");
    setBusy("mode");
    try {
      const res = await api.stampSeatMode(seat.token, next);
      setMode(res["口档"]);
      setSeat((s) => ({ ...s, mode: res["口档"], mode_label: res["口档标签"] }));
      setMsg(`口档已拨为「${res["口档标签"]}」，本席按此档收口`);
    } catch (ex) {
      setErr(ex.message);
    } finally {
      setBusy("");
    }
  }

  async function confirm() {
    setErr("");
    setMsg("");
    setBusy("confirm");
    try {
      const job = await api.start(seat.job_id);
      markSettled();
      notify(`作业#${seat.job_id} 确认成功，已进开打中并落独占闩（口档=${mode === "hold" ? "未决占机" : "退回排队"}）`);
      onChanged?.();
      onClose?.();
      return job;
    } catch (ex) {
      setErr(ex.message);
    } finally {
      setBusy("");
    }
  }

  async function inSeatCancel() {
    setErr("");
    setBusy("cancel");
    try {
      await api.cancelSeat(seat.token);
      markSettled();
      notify(`确认席#${seat.id} 已席内取消，作业#${seat.job_id} 仍在假脱机、机头未占`);
      onChanged?.();
      onClose?.();
    } catch (ex) {
      setErr(ex.message);
    } finally {
      setBusy("");
    }
  }

  async function resume() {
    setErr("");
    setMsg("");
    setBusy("resume");
    try {
      const res = await api.resumeSeat(seat.token);
      setSeat(res["席位"]);
      setMode(res["席位"].mode);
      setMsg("已续接同一确认席，未决占用台账保留；确认后即进开打中");
      onChanged?.();
    } catch (ex) {
      setErr(ex.message);
    } finally {
      setBusy("");
    }
  }

  async function releaseHold() {
    setErr("");
    setBusy("release");
    try {
      const res = await api.releaseHold(seat.job_id);
      markSettled();
      notify(`作业#${seat.job_id} 未决已释放，按退回档回到排队位，机头 ${seat.head_id} 干净空闲`);
      onChanged?.();
      onClose?.();
      return res;
    } catch (ex) {
      setErr(ex.message);
    } finally {
      setBusy("");
    }
  }

  function leaveUnresolved() {
    // 不确认也不席内取消：直接关席切走。卸载清理会发打断；
    // 即便请求没送达，再进时 /半重进 也会按口档对账收口。
    onClose?.();
  }

  const held = seat.state === "未决占机" || !!seat["未决占用"];
  const job = seat["作业"] || {};
  const head = seat["机头"] || {};

  return (
    <div className="seat-mask" role="presentation">
      <div className="seat-card" role="dialog" aria-modal="true" aria-label="开打手确认席">
        <div className="seat-head">
          <h3>确认席 · 半开打断</h3>
          <span className={`tag ${held ? "bad" : "warn"}`}>{seat.state}</span>
        </div>
        <p className="seat-job">
          作业 <b>#{seat.job_id}</b>《{job.title || "…"}》 → 机头{" "}
          <b>{head.name || seat.head_id}</b>（{seat.head_id}）· {job.pages ?? "?"} 页 ·
          作业态 {job.status || "…"} · 前端会话 {sessionId || "—"}
        </p>

        <div className="port-switch" role="group" aria-label="未决打断口档">
          <span className="port-label">未决打断口拨（切走/关页后按此收口）：</span>
          <div className="port-buttons">
            <button
              type="button"
              className={`port-btn ${mode === "rollback" ? "port-on" : ""}`}
              aria-pressed={mode === "rollback"}
              disabled={!!busy}
              onClick={() => changeMode("rollback")}
            >
              退回排队
              <small>作业回排队位 · 机头干净空闲 · 可再点开</small>
            </button>
            <button
              type="button"
              className={`port-btn ${mode === "hold" ? "port-on" : ""}`}
              aria-pressed={mode === "hold"}
              disabled={!!busy}
              onClick={() => changeMode("hold")}
            >
              未决占机
              <small>未决仍占机头 · 列上非普通排队 · 再点冲突/续接</small>
            </button>
          </div>
          <p className={mode === "hold" ? "seat-hint warn" : "seat-hint ok"}>{MODE_HINT[mode]}</p>
        </div>

        {held && (
          <div className="seat-conflict">
            <p>
              该笔已有未决占机台账（hold#{seat["未决占用"]?.id ?? "—"}），机头态=未决占机。
              再点同笔已被后端判为冲突；你可以续接本席继续确认，或释放未决退回排队。
            </p>
            <div className="seat-actions">
              <button type="button" className="ghost" disabled={busy === "resume"} onClick={resume}>
                {busy === "resume" ? "续接中…" : "续接同一确认席"}
              </button>
              <button type="button" className="ghost warn-btn" disabled={!!busy} onClick={releaseHold}>
                {busy === "release" ? "释放中…" : "放弃未决 · 退回排队"}
              </button>
            </div>
          </div>
        )}

        <div className="seat-actions primary-actions">
          <button type="button" disabled={!!busy} onClick={confirm}>
            {busy === "confirm" ? "确认中…" : "确认开打（两档都进开打中）"}
          </button>
          <button type="button" className="ghost" disabled={!!busy} onClick={inSeatCancel}>
            {busy === "cancel" ? "取消中…" : "席内取消"}
          </button>
          <button type="button" className="ghost" disabled={!!busy} onClick={leaveUnresolved}>
            直接切走（留未决）
          </button>
        </div>

        {msg && <p className="okmsg">{msg}</p>}
        {err && <p className="msg">{err}</p>}
        <p className="seat-foot">
          席内取消只关确认席、不动机头；取消栏的“取消/中止放闩”是另一条入口，不在本选择里。
        </p>
      </div>
    </div>
  );
}
