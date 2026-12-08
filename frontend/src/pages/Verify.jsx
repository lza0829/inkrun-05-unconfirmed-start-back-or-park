import { useEffect, useState } from "react";
import { api } from "../api";

export default function Verify() {
  const [seam, setSeam] = useState(null);
  const [err, setErr] = useState("");

  async function refresh() {
    setErr("");
    try {
      setSeam(await api.verify());
    } catch (ex) {
      setErr(ex.message);
    }
  }

  useEffect(() => {
    refresh();
  }, []);

  return (
    <>
      <h2>印程合缝</h2>
      <p className="lead">
        对照确认席、假脱机列、机头态、独占闩、未决占机台账与事记，查出占闩空闲、开打无纸道、
        未决占机却写机头完全空闲一类撕裂。
      </p>
      <div className="panel">
        <button type="button" onClick={refresh}>
          重新合缝
        </button>
        {seam && (
          <>
            <p className={seam["一致"] ? "okmsg" : "msg"}>
              {seam["一致"] ? "五本账一次对齐，合缝一致" : "发现撕裂"}
            </p>
            <p>
              作业数 {seam["作业数"]} · 开打中 {seam["开打中"]} · 纸道卡纸{" "}
              {seam["纸道卡纸"] ? "是" : "否"} · 未决确认 {seam["未决确认数"] ?? 0} ·
              半开口档{" "}
              <b>{seam["半口档"] === "hold" ? "未决占机(hold)" : "退回排队(rollback)"}</b> ·
              未决占机头：
              {seam["未决占机头"]?.length ? seam["未决占机头"].join("、") : "无"}
            </p>
            <table>
              <thead>
                <tr>
                  <th>机头</th>
                  <th>机头态</th>
                  <th>开打闩</th>
                  <th>闩作业</th>
                  <th>未决作业</th>
                </tr>
              </thead>
              <tbody>
                {(seam["机头占用"] || []).map((h) => (
                  <tr key={h.head_id}>
                    <td>{h.head_id}</td>
                    <td>
                      <span
                        className={`tag ${
                          h["机头态"] === "空闲"
                            ? "ok"
                            : h["机头态"] === "卡纸"
                              ? "bad"
                              : h["机头态"] === "未决占机"
                                ? "bad"
                                : "warn"
                        }`}
                      >
                        {h["机头态"]}
                      </span>
                    </td>
                    <td>{h["开打闩占"] ? "已占" : "未占"}</td>
                    <td>{h["闩作业"] ?? "—"}</td>
                    <td>{h["未决作业"] ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!!seam["问题"]?.length && (
              <ul>
                {seam["问题"].map((x) => (
                  <li key={x}>{x}</li>
                ))}
              </ul>
            )}
          </>
        )}
        {err && <p className="msg">{err}</p>}
      </div>
    </>
  );
}
