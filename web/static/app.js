import {density} from "./records.js";
import {leaveChat} from "./chat.js";
import {post as recordOpen} from "./api.js";
import {renderSchedule} from "./schedule.js";
import {renderSettings} from "./settings.js";
import {renderMemory} from "./memory.js";
import { api, state, session, loadSession, writeBlock } from "./api.js";
import { renderAssistant } from "./assistant.js";
import { button, enter, note, noticePane } from "./components.js";
import { notificationPane, loadFeeds } from "./events.js";
import { renderProjects, renderProjectCards, renderRecent, renderDetailBody } from "./projects.js";
import { $, h, fill, Modal, closeDrawer, errorBanner } from "./ui.js";
// ---------- 即時狀態（SSE） ----------
function setLive(cls, text) {
  const el = $("#live");
  el.className = `live ${cls}`;
  $(".live-text", el).textContent = text;
  el.title = text;
}
// SSE comment pings are invisible to EventSource. Recheck via GET before the lease expires.
let stream, sequence=0, checking=false;
function invalidate(reason){
  sequence++;
  state.checked=0;
  state.live=null;
  state.connectionError=reason;
  updateLocks();
  setLive("bad", reason);
}
// Save once per route, after both project and connection have been verified.
// Do not replay a submitted request when SSE or another tab refreshes the page.
let openPending=null;
function recordVisit(){
  const r=openPending;
  if(!r||r!==state.route||writeBlock())return;
  openPending=null;
  recordOpen("/api/projects/"+r.pid+"/opened").catch(e=>{
    if(r===state.route)$("#detail")?.prepend(errorBanner(e));
  });
}
function acceptStatus(st){
  sequence++;
  if(st?.demo!==session.demo || st.error || typeof st.db_exists!=="boolean"){
    invalidate("無法核對服務狀態，暫停寫入。");
    return;
  }
  const changed = st.stamp!==state.stamp || !!writeBlock() || state.syncError;
  state.live=st;
  state.stamp=st.stamp;
  state.checked=Date.now();
  state.connectionError="";
  updateLocks();
  recordVisit();
  setLive(writeBlock()?"warn":"ok",writeBlock()||"即時連線");
  if(!writeBlock() && changed) refreshQuietly();
}
export async function verifyStatus(){
  if(checking || !state.connected) return;
  checking=true;
  const ticket=sequence;
  try {
    const st=await api("/api/status",AbortSignal.timeout(5000));
    if(ticket===sequence && state.connected) acceptStatus(st);
  } catch {
    if(ticket===sequence) invalidate("無法重新確認服務狀態，暫停寫入。");
  } finally { checking=false; }
}
function connectEvents(){
  stream?.close();
  const es=stream=new EventSource("/api/events");
  let refreshTimer;
  function queueSync(){
    clearTimeout(refreshTimer);
    refreshTimer=setTimeout(()=>{if(es===stream&&state.connected)refreshQuietly();},350);
  }
  es.addEventListener("pending",queueSync);
  es.addEventListener("job",queueSync);
  es.onopen=()=>{
    if(es!==stream)return;
    state.connected=true;
    verifyStatus();
  };
  es.addEventListener("status",ev=>{
    if(!state.connected || es!==stream) return;
    try { acceptStatus(JSON.parse(ev.data)); }
    catch { invalidate("狀態格式有誤，暫停寫入。"); }
  });
  es.onerror=()=>{
    if(es!==stream)return;
    state.connected=false;
    invalidate("即時連線中斷，暫停寫入，正在重連。");
    if(es.readyState===EventSource.CLOSED) setTimeout(()=>{if(es===stream) connectEvents();},3000);
  };
}
setInterval(()=>{
  if(!state.connected) return;
  const age=Date.now()-state.checked;
  if(state.checked && (age>=30000 || age<0)) invalidate("服務狀態過期，暫停寫入。");
  if(age>=15000 || !state.checked) verifyStatus();
},3000);
document.addEventListener("visibilitychange",()=>{
  if(!document.hidden && state.connected) { updateLocks(); verifyStatus(); }
});
window.addEventListener("offline",()=>{
  if(!stream) return;
  stream.close();
  state.connected=false;
  invalidate("瀏覽器離線，暫停寫入。");
});
window.addEventListener("online",()=>{if(stream) connectEvents();});

function updateLocks() {
  const reason=writeBlock();
  $("#service").hidden=!reason;
  if($("#service").textContent!==reason) $("#service").textContent=reason;
  const text=reason || "已於 "+new Date(state.checked).toLocaleTimeString("zh-TW")+" 查詢本機服務";
  document.querySelectorAll("[data-live-details]").forEach(el=>el.hidden=!!reason);
  document.querySelectorAll("[data-health]").forEach(el=>{if(el.textContent!==text) el.textContent=text;});
  document.querySelectorAll("[data-write]").forEach(el=>{
    if(reason && !el.disabled) { el.disabled=true; el.dataset.locked=""; }
    if(!reason && el.hasAttribute("data-locked")) { el.disabled=false; delete el.dataset.locked; }
  });
}
new MutationObserver(updateLocks).observe($("#modalBody"),{childList:true,subtree:true});

export let revision=0;
async function syncPage(main, initial) {
  const ticket=++revision;
  const r=state.route;
  const [projects,detail]=await Promise.all([api("/api/projects"),
    r.view==="project"?api("/api/projects/"+r.pid+(r.stage?"?stage="+encodeURIComponent(r.stage):"")):null]);
  if(ticket!==revision) return;
  state.projects=projects;
  state.pins=new Set(projects.filter(p=>p.pinned).map(p=>p.id));
  state.detail=detail;
  if(detail) state.visited=[detail.id,...state.visited.filter(id=>id!==detail.id)];
  renderRecent();
  if(r.view==="projects") {
    if(initial || !$("#cards")) renderProjects(main);
    else renderProjectCards();
  } else if(detail) {
    if(initial || !$("#detail")) fill(main,h("div",{id:"detail"}));
    renderDetailBody();
    if(!r.visitQueued&&detail?.id===r.pid){
      r.visitQueued=true;
      openPending=r;
      recordVisit();
    }
  } else if(r.page==="schedule") await renderSchedule(main,()=>ticket===revision);
  else if(r.page==="memory" && (initial || !$(".grid2",main))) renderMemory(main);
  else if(r.page==="settings" && (initial || !$(".grid2",main))) renderSettings(main);
  else if(!["assistant","memory","settings"].includes(r.page)) fill(main,note("找不到頁面。"));
  updateLocks();
  await loadFeeds(r);
  if(ticket!==revision) return;
  if(r.page==="assistant") await renderAssistant(main, initial, ticket);
  if(!initial && ticket===revision) await Modal.refresh();
  if(ticket===revision) state.syncError=false;
}
// Serialize background snapshots so event bursts cannot starve a page transition.
let syncing=false,dirty=false;
export async function refreshQuietly(){
  if(syncing){dirty=true;return;}
  syncing=true;
  try{
    do{
      dirty=false;
      await syncPage($("#main"),false);
    }while(dirty&&state.connected);
  }catch(e){
    state.syncError=true;
    invalidate("同步失敗，暫停寫入，等待重新確認。");
  }finally{syncing=false;}
}

// ---------- 路由 ----------
function parseRoute() {
  const parts = (location.hash || "#/projects").slice(2).split("/");
  if (parts[0] === "project" && parts[1]) return { view: "project", pid: Number(parts[1]), stage: parts[2] ? decodeURIComponent(parts[2]) : null };
  if (parts[0] === "page") return { view: "page", page: parts[1] };
  return { view: "projects" };
}
function markNav() {
  const key = state.route.view === "page" ? state.route.page : "projects";
  document.querySelectorAll(".nav a").forEach((a) => a.classList.toggle("active", a.dataset.nav === key));
  document.querySelectorAll(".nav a").forEach((a) => a.toggleAttribute("aria-current", a.dataset.nav === key));
}

export async function render() {
  leaveChat();
  Modal.close(false);
  closeDrawer();
  state.route = parseRoute();
  openPending=null;
  markNav();
  const main = $("#main");
  fill(main, h("p", { class: "muted", text: "載入中…" }));
  const r=state.route;
  try {
    await syncPage(main,true);
  } catch (e) {
    if (r===state.route) fill(main,errorBanner(e),button("重新載入",render));
  }
}
$("#bell").onclick=e=>enter(e,notificationPane());
$("#help").onclick=e=>enter(e,noticePane("使用說明","由「我的專題」進入任務與分工，選擇任務後送審。待處理可接續審核。草稿只保留在本頁記憶體，重新整理後清除。"));
window.addEventListener("hashchange", render);
async function start(){
  try {
    await loadSession();
    state.live=await api("/api/status");
    state.stamp=state.live.stamp;
    state.checked=Date.now();
    if(state.live.demo!==session.demo) throw new Error("模式已變更，請重新整理。");
    updateLocks();
    connectEvents();
    api("/api/preferences").then(x=>density(x.preferences)).catch(()=>{});
    await render();
  } catch(e) { fill($("#main"),errorBanner(e),button("重試",start)); }
}
start();
