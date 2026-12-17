import { $, h } from "./ui.js";
// ---------- 資料 ----------
class ApiError extends Error {
  constructor(status, body) { super(body.detail || body.error || `HTTP ${status}`); this.status = status; this.body = body; }
}
export async function api(path, signal) {
  const r = await fetch(path, { signal, headers: { Accept: "application/json" }, cache: "no-store" });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new ApiError(r.status, body);
  return body;
}
// ---------- 狀態 ----------
export const state = {
  route: { view: "projects" },
  projects: [], pending: [], updates: [], visited: [], pins: new Set(),
  drafts: new Map(), assistant: {mode:"工作總覽", scope:"", preview:null},
  filters: { q: "", status: "全部", sort: "recent" },
  detail: null,
  live: null,
  stamp: null,
};
// ---------- 寫入：每次啟動的隨機權杖，請求一律帶上 ----------
export const session = { token: null, demo: false };
export async function loadSession() {
  const next = await api("/api/session");
  if (session.token && (session.demo !== next.demo || next.station!==session.station)) throw new Error("執行模式已變更，請重新整理。");
  Object.assign(session, next);
  if ($(".demo-bar")) return;
  if(session.station){
    document.body.classList.add("demo");
    document.body.prepend(h("div",{class:"demo-bar",role:"note",text:session.station==="Moodle"?
      "Moodle 唯讀驗證 · 需本人授權 · 不使用模型、不通知":
      "真實串接測試 · "+session.station+" · 僅合成資料 · NT$0 · 模型授權請至設定核對"}));
  }
  if (session.demo) {
    document.body.classList.add("demo");
    const bar = h("div", { class: "demo-bar", role: "note" },
      h("strong", { text: "展示模式" }), "：所有資料都是模擬的，審核是模擬審核（未呼叫模型），不會發通知、不會讀寫你的正式資料。");
    document.body.prepend(bar);
  }
  const tag = document.querySelector(".proto-tag");
  if (tag) { tag.textContent = session.demo ? "展示模式" : session.formal ? "正式個人工作區" : "開發中"; tag.title = session.demo ? "模擬資料" : session.formal ? "持續保存的本人工作區" : "新前端開發中，部分頁面尚未實作"; }
}
const pendingWrites = new Set();
export async function post(path,body){
  if(pendingWrites.has(path)) throw new Error("此項操作處理中，請稍候。");
  pendingWrites.add(path);
  try {
    const result=await send(path,body,true);
    if(/^\/api\/(memory|preferences|skills|confirmations|projects\/\d+\/rules)\//.test(path))
      window.dispatchEvent(new Event("records-changed"));
    return result;
  }
  finally { pendingWrites.delete(path); }
}
async function send(path, body, retry) {
  if (writeBlock()) throw new Error(writeBlock());
  const r = await fetch(path, { method: "POST", cache: "no-store",
    headers: { "Content-Type": "application/json", "X-TeamLead-Token": session.token || "" }, body: JSON.stringify(body || {}) });
  const data = await r.json().catch(() => ({}));
  if (r.status === 403 && retry && !path.startsWith("/api/station/") && !path.startsWith("/api/intake/")) {
    await loadSession();
    return send(path, body, false);
  }
  if (r.status === 403) throw new Error("寫入權限不足，請重新整理頁面。");
  if (!r.ok) throw new ApiError(r.status, data);
  return data;
}

export function writeBlock() {
  const s = state.live;
  if (state.connectionError) return state.connectionError;
  if (!state.connected || !state.checked || Date.now()-state.checked >= 30000 || Date.now()<state.checked)
    return "服務狀態已過期，暫停寫入，正在重新確認。";
  if (s?.demo !== undefined && s.demo !== session.demo) return "模式已變更，請重新整理。";
  if (s?.maintenance) return "維護中：" + s.maintenance;
  if (s?.needs_migration || s?.schema_problem) return (s.schema_problem || "資料庫版本不相容") + "，請使用遷移工具。";
  if (!session.token || !s || s.error || !s.db_exists || !Number.isInteger(s.schema) || s.schema!==s.latest) return "尚未確認服務狀態，暫停寫入。";
  return "";
}

export async function download(id,name,hash){
  const request=()=>fetch("/api/exports/"+Number(id)+"/download",{headers:{"X-TeamLead-Token":session.token},cache:"no-store",redirect:"error"});
  let r=await request();
  if(r.status===403){await loadSession();r=await request();}
  if(!r.ok)throw new ApiError(r.status,await r.json().catch(()=>({})));
  const blob=await r.blob();
  const sha=Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",await blob.arrayBuffer())),x=>x.toString(16).padStart(2,"0")).join("");
  if(sha!==hash)throw Error("下載內容與清單不符，未儲存。");
  const href=URL.createObjectURL(blob),a=h("a",{href,download:name});
  document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(href),30000);
}
