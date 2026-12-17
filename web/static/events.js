import {locateChat} from "./chat.js";
import {action,pages,decision,jobStatus} from "./actions.js";
import { api, state,post } from "./api.js";
import { tabs, button, paneView, enter, note, listRows, line, searchable } from "./components.js";
import { contextPane } from "./workspace.js";
import { taskPane } from "./projects.js";
import { jobPane } from "./review.js";
import { $, h, fill, icon, Modal, errorBanner } from "./ui.js";

function destinations(r){
  const l=r.link;
  if(!l)return null;
  const targets={
    message:l.message_id&&l.conversation_id&&["定位訊息",()=>locateChat(r.project_id,l.conversation_id,l.message_id)],
    conversation:l.conversation_id&&["開啟對話",()=>locateChat(r.project_id,l.conversation_id)],
    task:l.task_id&&["開啟任務",e=>enter(e,taskPane(l.task_id))],
    job:l.job_id&&["查看工作",e=>enter(e,jobStatus(l.job_id))],
    confirmation:l.confirmation_id&&["查看確認",e=>enter(e,decision(l.confirmation_id,"通知"))]
  };
  const buttons=[l.target,...Object.keys(targets).filter(k=>k!==l.target)].filter(k=>targets[k]).map(k=>{
    const [name,fn]=targets[k];
    const b=button(name,fn,k===l.target?"chip primary":"chip");
    b.dataset.destination=k;
    return b;
  });
  return buttons.length?h("div",{class:"actions destinations"},...buttons):null;
}
function pendingView(row) {
  if(row.confirmation_id&&row.kind!=="審核結果待確認")return decision(row.confirmation_id,"通知");
  return row.job_id ? jobPane(row.job_id) : paneView(row.title,el=>{
    el.append(note([row.project,row.kind,row.at].join(" · ")), h("p",{text:row.detail || row.title}));
    el.append(button("討論此事項",()=>Modal.push(contextPane(row.project_id,{event_id:row.id,task_id:row.task_id},row.title))));
    if(row.task_id) el.append(button("開啟任務",()=>Modal.push(taskPane(row.task_id))));
  });
}
export function pendingList(rows) {
  return listRows(rows,r=>h("div",{},line(r.title,r.project+" · "+r.at,e=>enter(e,pendingView(r))),destinations(r)),"目前沒有待處理事項。");
}
export function feedPane(pending,onlyConfirm=false) {
  const title = pending ? (onlyConfirm ? "需你確認" : "待處理") : "最近更新";
  let box;
  const filters={};
  let previous;
  return {title,mount(el){box=el;this.refresh();},refresh(){
    const error=pending?state.pendingError:state.updatesError;
    if(error){previous=null;fill(box,errorBanner(error));return;}
    const rows = pending ? state.pending.filter(r=>!onlyConfirm || needsDecision(r)) : groupUpdates(state.updates);
    const fingerprint=JSON.stringify(rows);
    if(previous===fingerprint && !$(".banner",box)) return;
    previous=fingerprint;
    const old=[...box.querySelectorAll("input,select")];
    old.forEach(x=>filters[x.getAttribute("aria-label")]=x.value);
    const view=searchable(rows,"搜尋內容或日期",r=>pending ?
      h("div",{},line(r.title,[r.project,r.kind,r.at].join(" · "),()=>Modal.push(pendingView(r))),destinations(r)) :
      updateRow(r),r=>[r.title,r.detail,r.action,r.actor,r.at,r.ts,r.project].join(" "),
      [["專題",r=>r.project],["日期",r=>(r.at||r.ts).slice(0,10)],[pending?"類型":"操作",r=>r.kind||r.action]]);
    view.querySelectorAll("input,select").forEach(x=>{
      const value=filters[x.getAttribute("aria-label")];
      if(value) x.value=value;
    });
    $("input",view).dispatchEvent(new Event("input"));
    fill(box,view,note(pending?"依優先順序載入全部分頁。":"顯示後端提供的近期紀錄。"));
  }};
}
export function needsDecision(row) { return row.requires_decision; }
export function groupUpdates(rows) {
  const groups=new Map();
  for(const row of rows){
    if(/^(通知組長|發送通知|輪詢|心跳|讀取資料|更新快取|寫入日誌)$/.test(row.action)) continue;
    const key=JSON.stringify([row.project_id,row.action,row.ts.slice(0,16)]);
    if(!groups.has(key)) groups.set(key,{...row,count:0});
    groups.get(key).count++;
  }
  const verbs={"建立專題":"已建立專題","更新成員":"已更新成員名單","確認進度基準":"已確認任務權重","確認任務正式完成":"已確認任務達成驗收標準","更新目標":"已調整專題目標"};
  return [...groups.values()].map(r=>({...r,display:(verbs[r.action]||r.action)+(r.count>1?"（"+r.count+" 次）":"")}));
}
export function updateRow(r) {
  return line(r.display||r.action,r.project+" · "+r.ts,e=>enter(e,paneView(r.action,el=>{
    el.append(note([r.actor,r.ts,r.project].join(" · ")));
    if(r.project_id) el.append(h("a",{class:"btn",href:"#/project/"+r.project_id,onclick:()=>Modal.close()},"開啟專題"));
  })));
}
function eventPane(row){
  return paneView(row.title,async el=>{
    const path="/api/events/"+row.event_id;
    function draw(x){
      const ref=state.pending.find(r=>r.id===row.event_id);
      fill(el,destinations(row),note(row.created_at),h("p",{text:x.event.detail||x.title}),
        note([["已送出",x.sent],["平台接受",x.accepted],["已讀",x.read],["已處理",x.handled]].map(([k,v])=>k+" "+(v?"是":"否")).join(" · ")),
        ...x.notifications.map(n=>note(n.channel+" · "+n.status+" "+(n.last_error||""))),
        ref&&button("查看待處理事項",()=>Modal.push(pendingView(ref))),
        !x.read&&action("標為已讀",async()=>draw(await post(path+"/read"))),
        !x.handled&&!ref?.confirmation_id&&["已處理","已忽略"].map(status=>action(status,async()=>draw(await post(path+"/resolve",{status})))));
    }
    draw(await api(path));
  });
}
export function notificationPane() {
  let box,mode="全部",ticket=0,prev;
  const names=["全部","未讀","需確認","重要","系統"];
  return {title:"通知中心",mount(el){box=el;this.refresh();},async refresh(){
    const t=++ticket;
    try{
      const data=await pages("/api/notifications?limit=20");
      if(ticket!==t)return;
      const fingerprint=JSON.stringify([data,state.pending]);
      if(prev===fingerprint)return;
      prev=fingerprint;
      const body=h("div");
      const reload=()=>{prev=null;return this.refresh();};
      function draw(name){
        mode=name;
        const rows=data.filter(r=>name==="全部"||name==="未讀"&&!r.read||name==="重要"&&r.importance==="高"||name==="系統"&&r.kind.includes("系統"));
        const selected=new Set();
        fill(body,name==="需確認"?pendingList(state.pending.filter(needsDecision)):searchable(rows,"搜尋通知",r=>h("div",{},
          !r.read&&h("input",{type:"checkbox","aria-label":"選取 "+r.title,onchange:e=>e.target.checked?selected.add(r.event_id):selected.delete(r.event_id)}),
          line(r.title,[r.read?"已讀":"未讀",r.importance,r.created_at,r.handled?"已處理":""].join(" · "),()=>Modal.push(eventPane(r))),destinations(r)),
          r=>r.title+" "+r.kind,[["日期",r=>r.created_at.slice(0,10)],["類型",r=>r.kind]]),
          name!=="需確認"&&action("選取標已讀",async()=>{if(!selected.size)throw Error("請選擇未讀通知");await post("/api/notifications/read",{event_ids:[...selected]});await reload();}));
      }
      draw(mode);
      fill(box,note("通知 "+data.length+" · 未讀 "+data.filter(r=>!r.read).length),tabs(names,mode,draw),body,
        button("查看全部待處理",()=>Modal.push(feedPane(true,mode==="需確認"))),
        action("全部標已讀",async()=>{await post("/api/notifications/read",{all:true});await reload();}),
        button("討論通知",()=>Modal.push(contextPane(null,{section:"通知中心"},"通知中心"))));
    }catch(e){prev=null;fill(box,errorBanner(e));}
  }};
}
export function drawFeeds() {
  for (const pending of [true,false]) {
    const ul=$(pending?"#pending":"#updates");
    if(!ul) continue;
    const rows=pending?state.pending:state.updates;
    const err=pending?state.pendingError:state.updatesError;
    const limit=pending?3:5;
    const heading=ul.previousElementSibling;
    fill(heading,icon(pending?"calendar":"clock"),pending?"待處理":"最近更新",
      pending&&!err ? "（"+rows.length+"）" : "",
      rows.length>limit && !err ? button("查看全部 ›",e=>enter(e,feedPane(pending)),"link-btn small"):null);
    if(err){ fill(ul,h("li",{},errorBanner(err)));continue; }
    const preview=pending?rows:groupUpdates(rows);
    fill(ul,...preview.slice(0,limit).map(r=>h("li",{},pending ?
      [h("button",{class:"link-btn pending-item","data-opener":"pending-"+r.id,onclick:e=>enter(e,pendingView(r))},r.title),
       h("div",{class:"when",text:r.project+" · "+r.at})] : updateRow(r))),
      !preview.length?h("li",{class:"empty",text:pending?"目前沒有待處理事項。":"近期沒有重要工作事件。"}):null);
  }
}
export async function loadFeeds(route) {
  const responses=await Promise.allSettled([pages("/api/inbox?limit=20"),api("/api/updates"),api("/api/overview"),api("/api/notifications?limit=1")]);
  if(route!==state.route) return;
  state.overview=responses[2].value;
  state.overviewError=responses[2].reason;
  const unread=responses[3].value?.unread_total;
  $("#bell").title=unread==null?"未讀數量載入失敗":"未讀 "+unread;
  $("#bell").dataset.count=unread?String(unread):"";
  for(const [i,key] of ["pending","updates"].entries()){
    const res=responses[i];
    state[key+"Error"]=res.reason;
    if(res.status!=="fulfilled") continue;
    const previous=state[key];
    state[key]=i?res.value:[...new Map(res.value.map(r=>[r.id,{...r,at:r.created_at}])).values()];
    if(!i && state.hasPending){
      const fresh=state.pending.filter(r=>!previous.some(p=>p.id===r.id));
      if(fresh.length) toast("新增待處理 "+fresh.length+" 項",notificationPane);
    }
    if(!i) state.hasPending=true;
  }
  drawFeeds();
}
function toast(text,view) {
  $(".toast")?.remove();
  const el=h("aside",{class:"toast panel",role:"status"},button(text,e=>{enter(e,view());el.remove();},"link-btn"),
    button("收起",()=>el.remove(),"link-btn small"));
  document.body.append(el);
  setTimeout(()=>el.remove(),8000);
}
