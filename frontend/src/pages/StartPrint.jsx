import { useCallback, useEffect, useRef, useState } from "react";
import { api, sessionId } from "../api";
import ConfirmSeat from "./ConfirmSeat";

export default function StartPrint() {
  const [jobs, setJobs] = useState([]);
  const [policy, setPolicy] = useState(null);
  const [half, setHalf] = useState(null);
  const [sid] = useState(() => sessionId());
  const [seat, setSeat] = useState(null); // 当前打开的确认席 bundle
  const [notice, setNotice] = useState("");
  const [err, setErr] = useState("");
  const [busyJob, setBusyJob] = useState("");
  const noticedRef = useRef(false);

  const refresh = useCallback(async () => {
    const [j, p, h] = await Promise.all([api.jobs(), api.policy(), api.halfState()]);
    setJobs(j);
    setPolicy(p);
    setHalf(h);
  }, []);

  useEffect(() => {
    // 再进：新会话先对账旧会话遗留的待确认席，按各自口档收口。
    api
      .reenter(sid)
      .then((r) => {
        const closed = r["本次收口"] || [];
        if (closed.length) {
          const desc = closed
            .map((c) => `作业#${c.job_id} 按${c["收口档"] === "hold" ? "未决占机" : "退回排队"}收口（${c["席位态"]}）`)
            .join("；");
          setNotice(`再进对账：${desc}`);
        }
        return refresh();
      })
      .catch((e) => setErr(e.message));
  }, [sid, refresh]);

  // 轻量轮询，让多标签/夹具式再进后的口档与占用保持可读。
  useEffect(() => {
    const t = setInterval(() => {
      if (document.visibilityState === "visible") refresh().catch(() => {});
    }, 4000);
    return () => clearInterval(t);
  }, [refresh]);

  function notify(text) {
    setNotice(text);
  }

  async function openSeatFor(j) {
    setErr("");
    setNotice("");
    setBusyJob(`open-${j.id}`);
    try {
      const res = await api.openSeat(j.id, { session_id: sid });
      setSeat(res["席位"]);
      await refresh();
    } catch (ex) {
      if (ex.status === 409 && ex.payload?.detail?.code === "HALF_HOLD_CONFLICT") {
        // 再点同笔的冲突：直接把可指认的未决席摆进确认席面板，供续接/释放。
        setSeat(ex.payload.detail["席位"]);
        setNotice(`作业#${j.id} 有未决占机：已指认确认席#${ex.payload.detail["席位"].id}，可续接或释放`);
        await refresh();
      } else if (ex.status === 409 && ex.payload?.detail?.code === "HALF_HEAD_SEAT_BUSY") {
        setErr(ex.message);
        const bundle = ex.payload.detail["席位"];
        if (bundle) setSeat(bundle);
      } else {
        setErr(ex.message);
      }
    } finally {
      setBusyJob("");
    }
  }

  async function finish(id) {
    setErr("");
    setNotice("");
    setBusyJob(`finish-${id}`);
    try {
      await api.finish(id);
      setNotice(`作业#${id} 已收口，释放机头`);
      await refresh();
    } catch (ex) {
      setErr(ex.message);
    } finally {
      setBusyJob("");
    }
  }

  async function resumeHeld(token) {
    setErr("");
    try {
      const res = await api.resumeSeat(token);
      setSeat(res["席位"]);
      await refresh();
    } catch (ex) {
      setErr(ex.message);
    }
  }

  async function releaseHeld(jobId) {
    setErr("");
    setBusyJob(`release-${jobId}`);
    try {
      await api.releaseHold(jobId);
      setNotice(`作业#${jobId} 未决已释放并退回排队位`);
      await refresh();
    } catch (ex) {
      setErr(ex.message);
    } finally {
      setBusyJob("");
    }
  }

  const ready = jobs.filter((j) => j.status === "排队" || j.status === "挂起");
  const active = jobs.filter((j) => j.status === "开打中");
  const pendingJobs = jobs.filter((j) => j.status === "未决确认");
  const activeHolds = half?.["活动未决"] || [];
  const modeLabel = half?.["口档标签"] || policy?.exclusive_mode || "…";

  return (
    <>
      <h2>开打手</h2>
      <p className="lead">
        当前未决打断口档：<b className="port-readout">{modeLabel}</b>
        {half ? `（${half["口档"]}）` : ""} · 独占模式：{policy ? policy.exclusive_mode : "…"}。
        点“开打”先弹确认席；确认成功才落独占闩进开打中，切走/关页按口档收口。
      </p>

      {notice && <p className="okmsg banner-msg">{notice}</p>}
      {err && <p className="msg banner-msg">{err}</p>}

      <div className="panel">
        <h3 style={{ marginTop: 0, fontFamily: "var(--display)" }}>可开打（点开打先弹确认席）</h3>
        <table>
          <thead>
            <tr>
              <th>编号</th>
              <th>标题</th>
              <th>机头</th>
              <th>状态</th>
              <th>位次</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {ready.map((j) => (
              <tr key={j.id}>
                <td>{j.id}</td>
                <td>{j.title}</td>
                <td>{j.head_id}</td>
                <td>
                  <span className="tag warn">{j.status}</span>
                </td>
                <td>{j.queue_pos}</td>
                <td>
                  <button
                    type="button"
                    disabled={busyJob === `open-${j.id}`}
                    onClick={() => openSeatFor(j)}
                  >
                    {busyJob === `open-${j.id}` ? "弹席中…" : "开打"}
                  </button>
                </td>
              </tr>
            ))}
            {!ready.length && (
              <tr>
                <td colSpan={6}>没有排队或挂起作业（未决占机笔在下方专列指认）</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <div className="panel panel-hold">
        <h3 style={{ marginTop: 0, fontFamily: "var(--display)" }}>
          未决确认席 / 未决占机{activeHolds.length ? `（${activeHolds.length}）` : ""}
        </h3>
        <p className="lead" style={{ marginBottom: ".6rem" }}>
          占机档打断后，笔不回普通排队：这里能指认未决，再点同笔会冲突或续接；退回档打断后笔已回上面的可开打名单。
        </p>
        <table>
          <thead>
            <tr>
              <th>作业</th>
              <th>标题</th>
              <th>机头</th>
              <th>口档</th>
              <th>席位/token</th>
              <th>机头态</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {pendingJobs.map((j) => {
              const hold = activeHolds.find((h) => h.job_id === j.id);
              const seatBundle = half?.["确认席"]?.find(
                (s) => s.job_id === j.id && (s.state === "未决占机" || s.state === "待确认")
              );
              return (
                <tr key={j.id} className="row-hold">
                  <td>#{j.id}</td>
                  <td>{j.title}</td>
                  <td>{j.head_id}</td>
                  <td>
                    <span className="tag bad">{seatBundle?.mode_label || "未决占机"}</span>
                  </td>
                  <td>
                    {seatBundle ? (
                      <button
                        type="button"
                        className="token-link"
                        title="指认并续接该确认席"
                        onClick={() => setSeat(seatBundle)}
                      >
                        席#{seatBundle.id} · {seatBundle.token.slice(0, 10)}…
                      </button>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td>
                    <span className="tag bad">{hold?.head_state || "未决占机"}</span>
                  </td>
                  <td>
                    <button
                      type="button"
                      className="ghost"
                      onClick={() => seatBundle && resumeHeld(seatBundle.token)}
                    >
                      续接
                    </button>
                    <button
                      type="button"
                      className="ghost warn-btn"
                      disabled={busyJob === `release-${j.id}`}
                      onClick={() => releaseHeld(j.id)}
                    >
                      {busyJob === `release-${j.id}` ? "释放中…" : "释放退回"}
                    </button>
                  </td>
                </tr>
              );
            })}
            {!pendingJobs.length && (
              <tr>
                <td colSpan={7}>当前没有未决占机笔</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <div className="panel">
        <h3 style={{ marginTop: 0, fontFamily: "var(--display)" }}>开打中</h3>
        <table>
          <thead>
            <tr>
              <th>编号</th>
              <th>标题</th>
              <th>机头</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {active.map((j) => (
              <tr key={j.id}>
                <td>{j.id}</td>
                <td>{j.title}</td>
                <td>{j.head_id}</td>
                <td>
                  <button
                    type="button"
                    className="ghost"
                    disabled={busyJob === `finish-${j.id}`}
                    onClick={() => finish(j.id)}
                  >
                    收口
                  </button>
                </td>
              </tr>
            ))}
            {!active.length && (
              <tr>
                <td colSpan={4}>当前没有开打中作业</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {seat && (
        <ConfirmSeat
          initialSeat={seat}
          sessionId={sid}
          notify={notify}
          onChanged={refresh}
          onClose={() => setSeat(null)}
        />
      )}
    </>
  );
}
