import {budgetPanel} from "./budget.js";
import {api,post,state} from "./api.js";
import {h,fill,Modal,errorBanner} from "./ui.js";
import {button,note,picker,searchable,paneView,listRows,line} from "./components.js";
import {field,action,decision} from "./actions.js";
import {pairs} from "./controls.js";
import {words,retentionRun} from "./stage.js";

export function roleLabel(r){
  return r.role+" · "+r.health+" · "+r.activity;
}
function jobText(j){
  return [j.project_id&&"專題 #"+j.project_id,j.task_id&&"任務 #"+j.task_id,j.id&&"工作 #"+j.id,
    j.kind,j.activity||j.status,j.parent_job_id&&"上層工作 #"+j.parent_job_id,j.reason,
    j.heartbeat_at&&"心跳 "+j.heartbeat_at,j.lease_until&&"租約至 "+j.lease_until,j.at].filter(Boolean).join(" · ");
}
function localAdvice(name){
  const body=h("section");
  const learning=name==="學習Agent";
  const show=action(learning?"核對候選能力":"核對撞期與額度",async()=>{
    fill(body,note("讀取中…"));
    try{
      const x=await api("/api/agents/advice");
      const rows=learning?x.candidates.map(c=>[c.slug+" v"+c.version_no,c.status+" · "+
        (c.status==="候選"?"先進行隔離測試":c.status==="測試未通過"?"檢查失敗證據":"仍需審核與確認")]):
        [...x.clashes.map(c=>["撞期建議",c.text]),...x.plans.map(p=>["專題 #"+p.project_id,
          [p.mode,p.reason||"本機剩餘上限 "+p.calls_remaining+" 次",p.pending!=null&&"待核對 "+p.pending+" 筆"].filter(Boolean).join(" · ")])];
      fill(body,note("本機規則整理 · 未呼叫模型，未自動調整。"),rows.length?pairs(rows):note("目前沒有符合的紀錄。"),
        learning&&x.more_candidates&&note("只列最近 20 項。"),!learning&&note("供應商餘額與運算資源未知。"));
    }catch(e){fill(body,errorBanner(e));}
  },"btn",false);
  return h("div",{},show,body);
}
export function roleStatus(name,detail){
  const box=h("div",{},note("查詢中…"));
  let seq=0;
  async function check(){
    const n=++seq;
    try{
      const response=await api("/api/agents/status");
      if(n!==seq)return;
      const r=response.roles.find(x=>x.role===name);
      if(!r)throw Error("這個角色沒有監控資料");
      const items=list=>list.map(jobText).join("；")||"無";
      fill(box,note(r.description),pairs([["健康觀測",r.health],["工作活動",r.activity],
        ...(detail?[["最近查詢",r.last_checked],["近一天失敗",r.failures_24h],["近一天復原",r.recovered_24h],
          ["最近失敗",items(r.recent_failures)],["復原紀錄",items(r.recoveries)],["待復原確認",response.confirmations_waiting_recovery],
          ["模型方案",r.dependencies["模型服務方案"]||"未知"],["模型外傳",r.dependencies["外部模型授權"]?"已授權":"未授權"],
          ["獨立 Watchdog","尚未接入"]]:
         [["執行中",items(r.running)],["排隊",items(r.queued)],["等待",items(r.waiting)],["需介入或核對",items(r.attention)],
          ["最後活動",r.last_activity||"沒有可用紀錄"],["近一天模型紀錄",r.calls.map(c=>[c.project_id&&"專題 #"+c.project_id,c.job_id&&"工作 #"+c.job_id,
             c.purpose,c.mock?"模擬":c.model,c.status,c.finished_at].filter(Boolean).join(" · ")).join("；")||"無"],
          ...r.tools.map(x=>["工具 · "+x.name,x.last_activity||"無活動紀錄"])])]),
        note("查詢時間 "+response.generated_at+" · 資料庫快照不代表即時健康檢查。"),button("重新查詢狀態",check),
        !detail&&["學習Agent","資源規劃Agent"].includes(name)&&localAdvice(name));
      setTimeout(()=>{if(n===seq&&box.isConnected)fill(box,note("資料過期"),button("重新查詢狀態",check));},response.snapshot_seconds*1000);
    }catch(e){if(n===seq)fill(box,errorBanner(e),button("重試",check));}
  }
  check();return box;
}
export function resources(){
  return paneView("模型資源紀錄",async el=>{
    const x=await api("/api/resources");
    el.append(note(words(x.profile)||"尚未聲明方案"),h("h3",{text:"最近 24 小時呼叫"}),
      listRows(Object.entries(x.calls_24h),([label,value])=>note(label+" · "+value)),
      note("本月模擬呼叫 "+(x.mock_calls_this_month??"未知")),note(x.quota_remaining??x.quota_note),note(x.cost??x.cost_note),budgetPanel());
  });
}
export function maintenance(){
  return paneView("維護與處理紀錄",async el=>{
    const x=await api("/api/maintenance");
    el.append(note("資料庫結構 "+x.schema+" · 最新 "+x.latest+(x.needs_migration?" · 需要升級":"")),note(x.note),
      h("h3",{text:"備份清單"}),listRows(x.backups,f=>note(f.name+" · "+f.size+" bytes")),
      h("h3",{text:"學期結束紀錄"}),listRows(x.retention_runs,r=>line(r.mode+" #"+r.id,r.status+" · "+r.created_at,()=>Modal.push(retentionRun(r.id)))));
  });
}
function scopeEditor(id,v){
  const origin=state.projects.find(p=>p.id===v.project_id);
  const term=field("適用學期",origin?.term_label||v.scope?.term||""),start=field("開始日（YYYY-MM-DD）"),end=field("截止日（YYYY-MM-DD）");
  const reason=field("適用依據"),form=field("適用形式",v.form||"全部",["全部","書面報告","簡報","程式"]);
  const choices=state.projects.filter(p=>p.id!==v.project_id).map(p=>{
    const box=h("input",{type:"checkbox",checked:Boolean(v.scope?.courses?.[p.id])});
    return {id:p.id,box,node:h("label",{class:"entry"},box," #"+p.id+" "+p.name+" · "+(p.term_label||"未設定學期"))};
  });
  return h("details",{class:"fold"},h("summary",{text:"調整同老師跨課程範圍"}),
    note("來源專題 #"+v.project_id+" 固定保留。學期須與各專題設定一致。重新核對共用專題，未選取的課程不會套用。特殊要求請只留來源專題。"),
    term,start,end,form,reason,...choices.map(c=>c.node),
    action("提出適用範圍確認",async()=>{
      const r=await post("/api/rules/"+id+"/scope",{version_no:v.version_no,term:term.read(),start:start.read(),end:end.read(),
        reason:reason.read(),form:form.read(),projects:choices.filter(c=>c.box.checked).map(c=>c.id)});
      Modal.push(decision(r.confirmation_id));
    }));
}
function ruleHistory(id){
  return paneView("規則版本 #"+id,async el=>{
    const x=await api("/api/rules/"+id+"/versions");
    const current=x.versions.at(-1);
    if(x.exists&&current?.status==="採用"&&current.project_id)el.append(scopeEditor(id,current));
    el.append(note(x.exists?"版本歷程":"規則已刪除"),listRows(x.versions,v=>h("section",{class:"edit-row"},
      h("strong",{text:"第 "+v.version_no+" 版 · "+v.change}),note([v.changed_by,v.created_at,v.layer,v.form,v.status].join(" · ")),
      h("p",{text:v.content}),v.source&&note("來源 · "+v.source),
      v.scope&&note([v.scope.teacher,v.scope.term,v.scope.from+" 至 "+v.scope.until,Object.values(v.scope.courses).join("、"),v.scope.reason].join(" · ")),
      action("提出回滾至第 "+v.version_no+" 版",async()=>{
        const r=await post("/api/rules/"+id+"/rollback",{version_no:v.version_no});
        Modal.push(decision(r.confirmation_id));
      }))));
  });
}
export function rules(){
  return paneView("正式規則與版本",el=>{
    const box=h("div"),id=field("查詢規則編號");
    let seq=0;
    async function load(pid){
      const n=++seq;
      fill(box,note("載入中…"));
      try{
        const x=await api("/api/rules"+(pid?"?project="+pid:""));
        if(n!==seq)return;
        fill(box,note(x.memory_note),searchable(x.rules,"搜尋正式規則",r=>line("#"+r.rule_id+" "+r.content,
          [r.layer,r.form,r.status,r.off_in_project?"此專題停用":"",r.versions+" 版"].join(" · "),()=>Modal.push(ruleHistory(r.rule_id))),
          r=>r.content,[["層級",r=>r.layer],["狀態",r=>r.status]]));
      }catch(e){if(n===seq)fill(box,errorBanner(e));}
    }
    el.append(picker("規則範圍",[["","全部"],...state.projects.map(p=>[p.id,p.name])],load),box,id,
      action("依編號查看歷程",()=>{if(!/^[1-9][0-9]*$/.test(id.read()))throw Error("請輸入規則編號");Modal.push(ruleHistory(id.read()));},"btn",false));
    load("");
  });
}
