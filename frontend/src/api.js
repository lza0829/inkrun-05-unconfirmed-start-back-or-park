async function req(path, opts = {}) {
  const res = await fetch(`/api${path}`, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { detail: text };
  }
  if (!res.ok) {
    const raw = data && (data.detail || data.message) || res.statusText;
    const msg = typeof raw === "string" ? raw : (raw && raw.message) || JSON.stringify(raw);
    const err = new Error(msg);
    err.status = res.status;
    err.payload = data;
    throw err;
  }
  return data;
}

export function sessionId() {
  let sid = null;
  try {
    sid = sessionStorage.getItem("inkrun-session");
    if (!sid) {
      sid = `web-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
      sessionStorage.setItem("inkrun-session", sid);
    }
  } catch {
    sid = `web-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
  }
  return sid;
}

// 切走/关页时尽量把“未决打断”送达后端；sendBeacon 失败再退回 keepalive fetch。
export function beaconInterrupt(token, reason) {
  const path = `/api/确认席/${encodeURIComponent(token)}/打断`;
  const payload = JSON.stringify({ reason });
  try {
    if (typeof navigator !== "undefined" && navigator.sendBeacon) {
      const blob = new Blob([payload], { type: "application/json" });
      if (navigator.sendBeacon(path, blob)) return;
    }
  } catch {
    /* fall through */
  }
  try {
    fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: payload,
      keepalive: true,
    }).catch(() => {});
  } catch {
    /* 页面已死也无妨：再进时 /半重进 会对账收口 */
  }
}

export const api = {
  heads: () => req("/机头"),
  jobs: () => req("/作业"),
  locks: () => req("/独占"),
  paper: () => req("/纸道"),
  policy: () => req("/策略"),
  savePolicy: (body) => req("/策略", { method: "PUT", body: JSON.stringify(body) }),
  enqueue: (body) => req("/作业", { method: "POST", body: JSON.stringify(body) }),
  start: (id) => req(`/作业/${id}/开打`, { method: "POST" }),
  finish: (id) => req(`/作业/${id}/收口`, { method: "POST" }),
  cancel: (id) => req(`/作业/${id}/取消`, { method: "POST" }),
  requeue: (id) => req(`/作业/${id}/重排队`, { method: "POST" }),
  jam: (body) => req("/纸道/卡纸", { method: "POST", body: JSON.stringify(body) }),
  verify: () => req("/合缝"),
  events: () => req("/事记"),
  health: () => req("/健康"),
  // 半开确认席 / 未决打断
  halfMode: () => req("/半口"),
  setHalfMode: (mode) => req("/半口", { method: "PUT", body: JSON.stringify({ mode }) }),
  halfState: () => req("/半态"),
  openSeat: (jobId, body = {}) =>
    req(`/作业/${jobId}/确认席`, { method: "POST", body: JSON.stringify(body) }),
  getSeat: (token) => req(`/确认席/${encodeURIComponent(token)}`),
  stampSeatMode: (token, mode) =>
    req(`/确认席/${encodeURIComponent(token)}/口档`, {
      method: "POST",
      body: JSON.stringify({ mode }),
    }),
  interruptSeat: (token, reason) =>
    req(`/确认席/${encodeURIComponent(token)}/打断`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  cancelSeat: (token) =>
    req(`/确认席/${encodeURIComponent(token)}/席内取消`, { method: "POST" }),
  resumeSeat: (token) =>
    req(`/确认席/${encodeURIComponent(token)}/续接`, { method: "POST" }),
  releaseHold: (jobId) => req(`/作业/${jobId}/释放未决`, { method: "POST" }),
  reenter: (session) =>
    req("/半重进", { method: "POST", body: JSON.stringify({ session_id: session }) }),
};
