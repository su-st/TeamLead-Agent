import {roleStatus,roleLabel} from "./monitor.js";
import {pages} from "./actions.js";
import {conversation,history,leaveChat} from "./chat.js";
import {pairs,proposal,talk,waiting,sections,unavailable} from "./controls.js";
import { api, state } from "./api.js";
import { revision, render } from "./app.js";
import { button, picker, tabs, paneView, enter, note, empty, listRows, line, noticePane } from "./components.js";
import { pendingList, feedPane, needsDecision, groupUpdates, updateRow } from "./events.js";
import { taskPane } from "./projects.js";
import { $, h, fill, icon, daysLeft, progressView, Modal, errorBanner } from "./ui.js";
import { draft, editor, exportPane, documentView, filesPane } from "./workspace.js";
export function agentPane(name){
  return paneView(name.replace(/Agent$/," Agent"),el=>{
    el.append(sections(["運行詳情","健康與診斷"],tab=>tab==="運行詳情"?roleStatus(name,false):
      h("div",{},roleStatus(name,true),h("details",{class:"fold"},h("summary",{text:"補充診斷需求"}),
        proposal("diagnose:"+name,"診斷需求",[["遇到的問題","textarea"],["檢查範圍",["目前工作","依賴與資源","復原紀錄"]]],{action:"開始診斷"})))));
  });
}
function panel(ic,title,...items){
  return h("section",{class:"panel"},h("h2",{},icon(ic),title),...items);
}
function snapshot(details){
  const open=details.filter(d=>!d.completed);
  const tasks=open.flatMap(d=>d.tasks.map(t=>({...t,project:d.name})));
  const deadlines=[
    ...open.map(d=>({name:d.name,due:d.deadline,view:()=>{location.hash="#/project/"+d.id;}})),
    ...tasks.filter(t=>t.state!=="已完成").map(t=>({...t,view:e=>enter(e,taskPane(t.id))}))
  ].filter(t=>daysLeft(t.due)!==null).sort((a,b)=>a.due.localeCompare(b.due));
  const today=new Date();
  const week=deadlines.filter(t=>daysLeft(t.due)>=0&&daysLeft(t.due)<=6-today.getDay());
  const deadlineRow=t=>line(t.name,[t.project,t.due,daysLeft(t.due)<0?"已逾期":""].filter(Boolean).join(" · "),t.view);
  const totals=state.overview?.counts;
  const counts=[
    ["待處理事項",totals?.pending,()=>feedPane(true)],
    ["進行中任務",totals?.in_progress_tasks,()=>paneView("進行中任務",async el=>el.append(listRows(await pages("/api/overview",x=>x.in_progress),t=>line(t.name,t.due,()=>Modal.push(taskPane(t.task_id))))))],
    ["本週截止",week.length,()=>paneView("本週剩餘截止",el=>el.append(listRows(week,deadlineRow)))],
    ["需你確認",totals?.requires_decision,()=>feedPane(true,true)]
  ];
  return h("aside",{class:"side summary"},
    panel("calendar","今日概況",note(today.toLocaleDateString("zh-TW",{month:"long",day:"numeric",weekday:"short"})),
      ...counts.map(([label,count,view],i)=>h("button",{class:"entry",onclick:e=>enter(e,view())},label,
        h("strong",{text:count??"載入失敗"}))),
      state.overviewError?errorBanner(state.overviewError):note("逾期任務 "+(totals?.overdue_tasks??"未知")+" · 本週截止依目前階段")),
    panel("clock","近期截止",listRows(deadlines.slice(0,3),deadlineRow,"尚無截止日。"),
      deadlines.length>3&&button("查看全部",e=>enter(e,paneView("截止安排",el=>el.append(listRows(deadlines,deadlineRow)))),"link-btn")),
    panel("flag","專題進度總覽",listRows(open,d=>h("a",{class:"progress-link",href:"#/project/"+d.id},d.name,progressView(d.progress)))),
    panel("people","Agent 運行狀態",state.rolesError?errorBanner(state.rolesError):
      h("div",{"data-live-details":true},note("查詢時間 "+state.roles.generated_at),
        h("div",{class:"agents"},...state.roles.roles.map(r=>button(roleLabel(r),e=>enter(e,agentPane(r.role)),"chip"))))));
}

function chat(d){
  const a=state.assistant;
  const key="chat:"+(d?.id||"");
  const form=editor(key,"對話草稿","輸入你的需求或問題…",true);
  const context=a.context;
  const attached=h("div");
  if(context){
    attached.append(h("strong",{text:context.label}),context.draftKey?note(draft(context.draftKey).text):"",
      button("移除情境",()=>{a.context=null;fill(attached);},"link-btn small"));
  }
  const attach=$("button.btn",form);
  const compose=$("textarea",form);
  compose.rows=2;
  const tools=h("div",{class:"compose-tools"},attach,
    d&&button("選專題檔",e=>enter(e,filesPane(d,doc=>{
      const docs=draft(key).docs;
      if(!docs.some(x=>x.id===doc.id)) docs.push(doc);
      form.redraw(); Modal.close();
    }))),
    button("生成文件",e=>enter(e,paneView("生成文件",el=>{
      el.append(proposal("generate:"+key,"文件需求",[["格式",["Word","簡報","Markdown","PDF"]],["內容與用途","textarea"]],{
        action:"開始生成",onSave:v=>{
          if(!v["內容與用途"]) return;
          const data=draft(key);
          data.text=[data.text,"請生成 "+v["格式"]+" 文件："+v["內容與用途"]].filter(Boolean).join("\n");
          compose.value=data.text;
        },hint:"保留草稿會把需求帶入輸入框，尚未生成或送出。"}));
    }))),
    h("button",{class:"btn primary",disabled:true,title:"對話服務待串接"},icon("send"),"送出"));
  form.append(tools);
  const scope=d?.name||"全域對話";
  const work=d?d.tasks.filter(t=>t.state!=="已完成").slice(0,3):[];
  const view=h("section",{class:"chat"},
    h("header",{},h("h2",{},icon("chat"),scope),
      button("對話歷史",e=>enter(e,history(d?.id||null)),"link-btn")),
    h("div",{class:"transcript"},attached,
      h("div",{class:"chat-start"},icon("cap"),h("h3",{text:context?"接續討論":"想先處理什麼？"}),
      note("輸入需求、加入附件或選取工作，先整理對話草稿。")),
      work.length?h("div",{class:"suggestions"},...work.map(t=>button(t.name,()=>{
        a.context={label:t.code+" "+t.name,task_id:t.id};
        const next=chat(d);next.dataset.scope=a.scope;$(".chat").replaceWith(next);$("textarea",next).focus();
      },"chip"))):null),
    h("footer",{},form,note("送出後保留歷史 · 專題可附五份檔案。明確輸入「確認 #編號」會執行該決定。")));
  conversation(d,compose,draft(key),$(".primary",tools),$(".transcript",view),$(".chat-start",view),form.redraw);
  return view;
}
export async function renderAssistant(main,initial,ticket){
  const a=state.assistant;
  const details=[];
  try{const r=await api("/api/agents/status");if(ticket!==revision)return;state.roles=r;state.rolesError=null;
    setTimeout(()=>{
      if(state.roles!==r)return;
      document.querySelectorAll(".agents button").forEach((el,i)=>{if(r.roles[i])el.textContent=r.roles[i].role+" · 資料過期";});
      state.rolesError=new Error("角色資料過期，請重新開啟總覽。");
    },r.snapshot_seconds*1000);}
  catch(e){if(ticket!==revision)return;state.rolesError=e;}
  // Limit concurrent requests until the aggregate overview endpoint is available.
  const projects=state.projects;
  for(let i=0;i<projects.length;i+=4){
    details.push(...await Promise.all(projects.slice(i,i+4).map(p=>api("/api/projects/"+p.id))));
    if(ticket!==revision) return;
  }
  const d=details.find(x=>String(x.id)===a.scope);
  if(!d && a.scope){a.scope="";a.context=null;a.preview=null;}
  function draw(keep=false){
    const switcher=tabs(["工作總覽","對話"],a.mode,v=>{a.mode=v;leaveChat();draw();});
    const select=picker("對話範圍",[["","全域"],...details.map(p=>[p.id,p.name])],id=>{
      Object.assign(a,{scope:id,context:null,preview:null});
      render();
    },a.scope);
    const tools=h("div",{class:"toolbar"},select,d&&button("管理專題",()=>{location.hash="#/project/"+d.id;}),d&&button("匯出",e=>enter(e,exportPane(d,a.mode))),
      d&&button("專題檔案",e=>enter(e,filesPane(d,doc=>{a.preview=doc.id;Modal.close();draw(true);}))));
    const doc=d?.documents.find(x=>x.id===a.preview);
    const preview=h("section",{class:"panel preview",hidden:!doc},h("h2",{},icon("file"),"文件預覽",
      button("關閉預覽",()=>{a.preview=null;draw(true);},"link-btn")),doc?documentView(d,doc):null);
    const rows=state.pending.filter(r=>!d||r.project_id===d.id);
    const updates=groupUpdates(state.updates.filter(r=>!d||r.project_id===d.id));
    const center=a.mode==="對話"? (keep&&$(".chat",main)?.dataset.scope===a.scope?$(".chat",main):chat(d)):
      h("div",{class:"overview"},panel("list","接續工作",state.pendingError?errorBanner(state.pendingError):pendingList(rows.slice(0,5)),rows.length>5&&button("全部待處理",e=>enter(e,feedPane(true)))),
        panel("clock","最近更新",state.updatesError?errorBanner(state.updatesError):listRows(updates.slice(0,5),updateRow)),
        button("開啟對話",()=>{a.mode="對話";draw();},"btn primary"));
    if(keep && $(".chat",main) && a.mode==="對話" && $(".chat",main).dataset.scope===a.scope){
      $(".summary",main).replaceWith(snapshot(details));
      if($(".preview",main)?.snapshot!==JSON.stringify([a.preview,d?.documents,d?.tasks])) {
        preview.snapshot=JSON.stringify([a.preview,d?.documents,d?.tasks]);
        $(".preview",main).replaceWith(preview);
      }
      return;
    }
    center.dataset.scope=a.scope;
    preview.snapshot=JSON.stringify([a.preview,d?.documents,d?.tasks]);
    fill(main,h("div",{class:"desk"},h("section",{},h("div",{class:"desk-head"},switcher,tools),
      h("div",{class:"workspace"},center,preview)),snapshot(details)));
  }
  draw(!initial);
}
