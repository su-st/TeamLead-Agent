import {specialists} from "./specialists.js";
import {impact} from "./impact.js";
import {uploaded,courseUpload,coursePreview} from "./uploads.js";
import {action,field} from "./actions.js";
import {manage,creation,planning,outputs,packages} from "./planning.js";
import {localPreview} from "./documents.js";
import { api, state } from "./api.js";
import { render } from "./app.js";
import { button, picker, tabs, paneView, enter, note, empty, listRows, line, searchable, noticePane } from "./components.js";
import { renderRecent, taskPane } from "./projects.js";
import { jobPane } from "./review.js";
import { $, h, fill, stateTag, Modal } from "./ui.js";
// Session-only drafts. No chat or planning endpoint is available in D2.
export function draft(key) {
  if(!state.drafts.has(key)) state.drafts.set(key,{text:"",files:[],docs:[]});
  return state.drafts.get(key);
}
export function editor(key,label,placeholder,attachments=false) {
  const data=draft(key);
  const text=h("textarea",{"aria-label":label,rows:4,placeholder,oninput:()=>data.text=text.value});
  text.value=data.text;
  const files=h("div");
  function draw(){
    fill(files,...["files","docs"].flatMap(type=>data[type].map((x,i)=>
      h("div",{class:"attachment"},type==="files" ?
        button(x.name,e=>enter(e,localPreview(x,key.startsWith("chat:")?key.slice(5):null)),"link-btn"):h("span",{text:x.filename}),
        (type==="files"&&uploaded(x,()=>{data[type].splice(i,1);draw();}))||button("移除",()=>{data[type].splice(i,1);draw();},"chip")))));
  }
  draw();
  const input=h("input",{type:"file",multiple:true,hidden:true,onchange:()=>{
    data.files.push(...input.files);input.value="";draw();
  }});
  const pane=h("div",{class:"form"},text,files,input);
  if(attachments) pane.append(button("＋ 附加檔案",()=>input.click()));
  pane.redraw=draw;
  return pane;
}
export function newProjectPane(){
  return paneView("新增專題",el=>{
    const form=editor("create","專題需求","描述想做的專題，或直接選擇課程要求檔案。",true);
    el.append(creation(form,draft("create")),
      button("取消",()=>{state.drafts.delete("create");Modal.close();}));
  });
}
export function discuss(id,context=null) {
  Object.assign(state.assistant,{scope:String(id||""),mode:"對話",main:true,context,preview:null});
  Modal.close();
  if(location.hash==="#/page/assistant") render();
  else location.hash="#/page/assistant";
}
export function contextPane(pid,refs,label) {
  return paneView("情境式對話",async el=>{
    if(!pid && refs.task_id) pid=(await api("/api/tasks/"+refs.task_id)).project_id;
    const context={...refs,label};
    el.append(note(label),editor("chat:"+(pid||""),"對話草稿","輸入問題或希望調整的內容…"),
      note("與專題主對話共用草稿，尚未送出。"),button("接續主對話",()=>discuss(pid,context),"btn primary"));
  });
}
export function planPane(d,kind) {
  return paneView(kind+"草稿",el=>{
    const key=[d.id,d.stage,kind].join(":");
    const rows=kind==="分工"?d.tasks.map(t=>[t.name,t.assignees.join("、")||"未指定",t.due].join(" · ")):
      d.goals.map(g=>[g.code,g.item,g.status].join(" · "));
    el.append(button("管理"+kind,()=>Modal.push(planning(d,kind)),"btn primary"),h("h3",{text:d.name+" · "+d.stage}),listRows(rows,r=>r),
      editor(key,kind+"草稿",kind==="分工"?"描述分工、責任、依賴或抽籤條件…":"記下候選題目、共識、疑問或目標變更…"),
      note("補充文字僅本頁暫存，請進入管理以編輯與定案。"),
      button("帶入專題對話",()=>discuss(d.id,{label:kind+" · "+d.stage,stage:d.stage,draftKey:key})));
  });
}
export const requirements=["老師正式要求","專題目標與研究問題","已確認的研究決策","成果驗收標準"];
export function requirementsPane(d,start=0){
  return paneView("專題要求",el=>{
    const content=h("div");
    function draw(k){
      const i=requirements.indexOf(k);
      fill(content,h("h3",{text:k}),note(d.name+" · "+d.stage));
      if(i===0){
        const q=field("課程要求關鍵字"),results=h("div");
        content.append(impact(d),q,action("檢索要求",async()=>{
          const r=await api("/api/projects/"+d.id+"/search?stage="+encodeURIComponent(d.stage)+"&q="+encodeURIComponent(q.read()));
          fill(results,listRows(r.results,x=>h("div",{},note(x.filename+" · "+x.ref),x.text)));
        },"btn",false),results);
      }
      if(i===0) content.append(note("正式來源與適用範圍待串接。以下為專題檔案，尚未認定為教師要求。"),
        listRows(d.documents,x=>line(x.filename,x.types.join(" · "),()=>Modal.push(documentPane(d,x))),"未取得專題檔案。"));
      if(i===1) content.append(listRows(d.goals,g=>h("div",{},g.code+" "+g.item," ",stateTag(g.status)),"尚無專題目標。"),
        note("請由專題目標管理查閱版本與來源。"));
      if(i===2) content.append(note("題目共識可由下方查閱，其他研究決策待串接。"));
      if(i===3) content.append(listRows(d.tasks,t=>line(t.name,"開啟任務查閱標準與核驗結果",()=>Modal.push(taskPane(t.id)))));
      content.append(button("討論這項要求",()=>Modal.push(contextPane(d.id,{stage:d.stage,section:k},k))));
    }
    el.append(tabs(requirements,requirements[start],draw),content,
      h("div",{class:"actions"},...["題目共識","專題目標","分工"].map(k=>button(k,()=>Modal.push(planPane(d,k))))));
    draw(requirements[start]);
  });
}
export function logsPane(d){
  return paneView("專題近況",el=>el.append(button("委派與協作結果",()=>Modal.push(specialists(d))),searchable(d.logs,"搜尋近況或日期",
    r=>h("details",{},h("summary",{text:[r.ts,r.actor,r.action].join(" · ")}),note(r.result||"無其他紀錄")),
    r=>[r.actor,r.ts,r.action,r.result].join(" "),[["執行者",r=>r.actor],["操作",r=>r.action]])));
}
export const managePane=manage;
export {exportPane} from "./stage.js";
export function documentView(d,doc){
  const body=h("div");
  function draw(tab){
    fill(body,h("h3",{text:doc.filename}),note([d.name,...doc.types].join(" · ")));
    if(tab==="預覽") body.append(coursePreview(doc.id));
    if(tab==="審閱") body.append(note("文件與送審版本關聯待串接。下方是同專題任務，可另查實際核驗結果。"),
      editor("review:"+d.id+":"+doc.id,"審閱備忘","記下需要核對的段落與修改理由，僅暫存於本分頁。"),
      listRows(d.tasks,t=>line(t.name,t.state,e=>enter(e,taskPane(t.id)))));
    if(tab==="版本") body.append(note("正式版本、來源、內容指紋與差異待串接，不依檔名推定最新版本。"),
      h("button",{class:"btn",disabled:true},"比較正式版本（待串接）"));
    body.append(button("討論文件",e=>enter(e,contextPane(d.id,{document_id:doc.id},doc.filename))));
  }
  draw("預覽");
  return h("div",{},tabs(["預覽","審閱","版本"],"預覽",draw),body);
}
export function documentPane(d,doc){return paneView("文件詳情",el=>el.append(documentView(d,doc)));}
export function filesPane(d,onSelect){
  return paneView("專題檔案與成果",el=>el.append(button("加入課程文件",()=>Modal.push(courseUpload(d))),searchable(d.documents,"搜尋檔案名稱或類型",doc=>
    line(doc.filename,doc.types.join(" · "),()=>onSelect?onSelect(doc):Modal.push(documentPane(d,doc))),
    doc=>[doc.filename,...doc.types].join(" "),[["類型",doc=>doc.types]]),note("學習平台與繳交狀態待 D5 串接。")));
}
export function taskNav(t,box){
  const jump=index=>$(".subhead",box) && box.querySelectorAll(".subhead")[index].scrollIntoView({block:"start"});
  const packageView=()=>paneView("任務包",el=>{
    const data=[["目標",t.goals.map(g=>g.item).join("、")],["工作",t.description],["責任",t.assignees.join("、")],
      ["前置任務",t.depends_on.join("、")],["預期成果",t.deliverable],["截止",t.due],["驗收",t.criteria.map(c=>c.content).join("、")]];
    el.append(button("查看分工任務包",()=>Modal.push(packages({id:t.project_id,stage:state.detail?.id===t.project_id?state.detail.stage:state.projects.find(x=>x.id===t.project_id).stage}))),note("依現有任務資料整理。可由分工任務包開啟共同版、個人版及匯出。"),
      listRows(data,([label,value])=>h("div",{},h("strong",{text:label+"　"}),value||"尚未提供")),
      editor("package:"+t.id,"任務包草稿","補充方法、資源或調整責任…"),
      button("帶入專題對話",()=>discuss(t.project_id,{task_id:t.id,label:t.name,draftKey:"package:"+t.id})));
  });
  return h("div",{class:"actions"},button("任務包",()=>Modal.push(packageView())),
    ...["分工與執行情況","驗收標準","成果與版本","審核結果"].map((name,i)=>button(name,()=>i===2?Modal.push(outputs(t.id)):jump([3,0,1,2][i]))),
    button("工作紀錄",()=>Modal.push(paneView("工作紀錄",el=>{
      el.append(listRows(t.reviews,j=>line(j.title,j.status,()=>Modal.push(jobPane(j.id))),"尚無審核工作。"),
        note("完整任務事件待串接，個人來源可於分工詳情查看。"));
    }))),button("討論任務",()=>Modal.push(contextPane(t.project_id,{task_id:t.id},t.name)),"link-btn"));
}
