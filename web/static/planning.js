import {personalCreation} from "./personal-intake.js";
import {session} from "./api.js";
import {service} from "./station.js";
import {intake,short} from "./intake.js";
import {sourcePane,linkPane} from "./connections.js";
import {pulls,evaluation} from "./evaluation.js";
import {chain} from "./versions.js";
import {freeze,carry,lottery,packagePane,retention} from "./stage.js";
import {upload} from "./uploads.js";
import {api,post,state} from "./api.js";
import {Modal,h,fill,errorBanner} from "./ui.js";
import {button,note,paneView,listRows} from "./components.js";
import {action,field,decision,confirmLink,jobStatus} from "./actions.js";
import {jobPane} from "./review.js";
import {consents} from "./access.js";

const url=d=>"/api/projects/"+d.id;
const stage=d=>"?stage="+encodeURIComponent(d.stage);
const describe=x=>Array.isArray(x)?x.map(describe).join("、"):typeof x==="object"&&x!==null?Object.values(x).map(describe).join(" · "):String(x??"");
export function creation(form,data){
  return session.formal?personalCreation(form,data,manualCreation):manualCreation(form,data);
}
function manualCreation(form,data,showFields=false,savedIds=()=>[],course=""){
  const fields={course:"課程名稱",teacher:"老師",topic:"題目",term_label:"學期",kind:"專題類型",non_course:"課程類別"};
  const inputs=Object.fromEntries(Object.entries(fields).map(([k,label])=>[k,short(label,"",
    k==="kind"?[["","自動辨識"],["小組","小組"],["個人","個人"]]:k==="non_course"?[["","課程專題"],["是","非課程專題"]]:null)]));
  const box=h("div",{class:"intake-work"}),result=h("div",{"aria-live":"polite"});
  let generation=0;
  const reset=()=>{generation++;fill(result);};
  const layout=intake(inputs,reset);
  if(course)inputs.course.input.value=course;
  box.oninput=box.onchange=reset;
  form.addEventListener("click",e=>{if(e.target.closest(".attachment"))reset();});
  if(showFields)layout.panel.hidden=false;
  const edit=button(showFields?"收合欄位":"手動補充",()=>{
    layout.panel.hidden=!layout.panel.hidden;
    edit.textContent=layout.panel.hidden?"手動補充":"收合欄位";
  });
  async function preview(ai){
    const version=++generation;
    fill(result,note("整理建立方案中…"));
    const overrides=Object.fromEntries(Object.entries(inputs).map(([k,x])=>[k,x.read()]).filter(([,v])=>v));
    if(overrides.non_course)overrides.non_course=true;
    overrides.layout=layout.read();
    const attachment_ids=savedIds();
    const text=data.text;
    try{
      for(const f of data.files)attachment_ids.push(await upload(f,"專題預覽"));
      const path="/api/projects/preview",payload={text,overrides,attachment_ids:[...new Set(attachment_ids)]};
      const dry=()=>post(path,{...payload,dry_run:true});
      let p=await dry();
      if(ai){
        for(const k of ["course","teacher"])if(!p.fields[k]&&ai[k])overrides[k]=ai[k];
        const b=p.layout.brief;
        if(!overrides.layout.brief)overrides.layout.brief={...b,requirement:b.requirement||ai.requirement,outputs:b.outputs.length?b.outputs:ai.outputs};
        p=await dry();
      }
      if(version!==generation)return;
      const {layout:l,fields:f}=p,b=l.brief;
      let id;
      fill(result,h("h3",{text:"建立前核對"}),h("strong",{text:l.title}),
        note([f.course,f.term_label,f.teacher,f.kind,b.team_size&&"預計 "+b.team_size+" 人",f.topic||"題目探索中"].filter(Boolean).join(" · ")),
        f.members?.length>0&&note("成員 · "+describe(f.members)),
        attachment_ids.length>0&&note("建立後加入要求文件 · "+payload.attachment_ids.length+" 份 "+data.files.map(x=>x.name).join("、")),
        l.courses.length>1&&note("跨課程 · "+l.courses.slice(1).map(x=>x.course).join("、")),
        b.requirement&&note("老師要求 · "+b.requirement),b.outputs.length?note("成果 · "+b.outputs.join("、")):"",
        ...l.stages.map(st=>note(st.name+(st.completed?" · 已完成":l.current_stage===st.name?" · 進行中":"")+" · "+(st.areas.map(a=>a.name+" 正式 "+(a.official||"待確認")+" 內部 "+(a.internal||"待確認")).join("、")||"無繳交區"))),
        note(p.recommendation),!l.extend&&p.candidates.length>0&&note("同課既有專題 · "+p.candidates.map(x=>"#"+x.project_id+" "+(x.topic||x.course)+"（"+x.stage+"）").join("、")),
        ai?note("本機模型建議（待核對） · "+(ai.advice||"僅取得摘錄")+"  "+[ai.stage,ai.date,ai.topic].filter(Boolean).join(" · ")):note("本機規則預覽 · 未使用模型"),
        !p.ready&&note("需補上 "+p.missing_required.map(k=>fields[k]).join("、")),
        h("div",{class:"actions"},button("補充或修改",()=>{layout.apply(p);edit.textContent="收合欄位";}),
          p.ready&&action("確認建立",async()=>{
            if(!id)id=(await post(path,payload)).preview_id;
            if(version===generation&&id)Modal.push(decision(id,"任務頁"));
          },"btn primary")));
      result.scrollIntoView({block:"nearest"});
    }catch(err){if(version===generation)fill(result,errorBanner(err));}
    finally{form.redraw();}
  }
  const analyze=action("本機模型分析",async()=>{
    const version=++generation,text=data.text,path="/api/intake/analysis";
    fill(result);
    try{
      const r=await post(path,{text});
      if(version!==generation)return;
      if(session.formal){await preview(r.result);return;}
      fill(result,note(r.model+" · 僅本次合成文字與分析指令，不含附件。限一次，NT$0。"),
        h("details",{},h("summary",{text:"查看分析指令"}),note(r.instructions)),
        action("同意分析一次",async()=>{
          fill(result,note("本機分析中…"));
          try{
            const ai=await post(path,{text,ticket:r.ticket});
            if(version===generation)await preview(ai);
          }catch(err){if(version===generation)fill(result,errorBanner(err));}
        }));
    }catch(err){if(version===generation)fill(result,errorBanner(err),button("設定 Ollama",()=>Modal.push(service("Ollama"))));}
  });
  box.append(form,layout.panel,h("div",{class:"actions"},edit,(session.station==="Ollama"||session.formal)&&analyze,
    action("預覽專題",()=>preview(null),"btn primary")),result);
  return box;
}
export function manage(d){
  return paneView("專題管理",el=>{
    const project=state.projects.find(x=>x.id===d.id);
    const term=field("學期名稱",project.term_label),course=field("非課程專題",project.non_course?"是":"否",["是","否"]);
    el.append(h("div",{class:"actions"},...[["階段凍結",freeze],["跨階段延續",carry],["共同與個人任務包",packagePane],["抽籤分工",lottery],["專題資料來源",sourcePane],["專題讀取範圍",linkPane],["PR 與任務對應",pulls],["七項成效指標",d=>evaluation(d.id,d.stage)],["學期結束資料處理",retention]].map(([name,view])=>button(name,()=>Modal.push(view(d))))),...["題目共識","專題目標","分工"].map(x=>button(x,()=>Modal.push(planning(d,x)))),
      button("成員管理",()=>Modal.push(planning(d,"成員"))),button("組員同意",()=>Modal.push(consents(d.id))),
      term,course,action("儲存分類",async()=>{await post(url(d)+"/flags",{term_label:term.read(),non_course:course.read()==="是"});Modal.close();}),
      action(project.pinned?"取消置頂":"置頂",async()=>{await post(url(d)+"/flags",{pinned:!project.pinned});Modal.close();}),
      note("封存與刪除專題待串接。"));
  });
}
const specs={
  members:{name:"姓名",role:"身分"},
  goals:{item:"目標內容",criteria:"驗收標準",source:"來源",basis:"依據"},
  tasks:{name:"任務名稱",code:"編號",task_type:"任務類型",line:"主線",phase:"階段",goal_refs:"目標編號",description:"工作說明",criteria:"驗收標準",deliverable:"預期成果",assignee:"負責人",due_date:"日期 YYYY-MM-DD",workload:"工作量",workload_basis:"工作量依據"}
};
function rowEditor(key,row={}){
  const node=h("div",{class:"edit-row"});
  const fields=Object.entries(specs[key]).map(([k,label])=>{
    const choices=k==="role"?["組員","組長"]:k==="workload"?["","1","2","3"]:null;
    const entry=field(label,row[k]??(k==="role"?"組員":""),choices);
    if(["criteria","description","item"].includes(k))entry.input.rows=3;
    return [k,entry];
  });
  if(row.workload_basis_missing)node.append(note("尚未提供工作量依據"));
  if(row.carried_from)node.append(note("延續自 "+describe(row.carried_from)));
  if(row.id)node.append(note([row.code,"#"+row.id,"版本 "+row.rev,row.status].filter(Boolean).join(" · ")));
  node.append(...fields.map(x=>x[1]),button("從清單移除",()=>node.remove(),"link-btn"));
  node.read=()=>{
    const result=row.id?{id:row.id}:{};
    for(const [k,entry] of fields){
      if(k==="workload"){if(entry.read())result[k]=Number(entry.read());}
      else result[k]=entry.read();
    }
    return result;
  };
  return node;
}
export function planning(d,kind){
  const key=({"成員":"members","分工":"tasks","專題目標":"goals","題目共識":"topic"})[kind];
  const members=key==="members",basePath=url(d),path=basePath+(members?"/members":"/plan"+stage(d));
  return paneView(kind,async el=>{
    const main=h("div"),message=h("div",{role:"status"});
    el.append(h("h3",{text:d.name+" · "+d.stage}),main,message);
    const ask=async route=>{
      const r=await post(basePath+"/"+route,{stage:d.stage});
      Modal.push(decision(r.confirmation_id));
    };
    function draw(p){
      const feedback=field("補充意見");
      const run=(text,route)=>action(text,async()=>{
        const r=await post(basePath+"/"+route,{stage:d.stage,feedback:feedback.read()});
        Modal.push(jobStatus(r.job_id));
      });
      fill(main,...(p.pending_confirmations||[]).map(c=>confirmLink(c.id,"任務頁")),
        button("重新讀取最新資料",()=>Modal.push(planning(d,kind))));
      if(key==="topic"){
        const topic=field("共識題目",p.topic.topic),memo=field("題目備註",p.topic.note);
        main.append(feedback,run("取得題目建議","topic/suggest"),...p.topic.candidates.map(x=>button(describe(x),()=>topic.input.value=x['題目']||x.title||x.topic||describe(x),"chip")),
          ...[...p.topic.questions,...p.topic.risks].map(x=>note(describe(x))),topic,memo,
          action("提出題目確認",async()=>Modal.push(decision((await post(basePath+"/topic",{stage:d.stage,topic:topic.read(),note:memo.read()})).confirmation_id))));
        return;
      }
      const rows=h("div",{},...p[key].map(row=>rowEditor(key,row)));
      const base=members?p.base:p[key+"_base"];
      if(!members){
        main.append(...[note("定案時間 · "+(p[key+"_confirmed_at"]||"尚未確認")),feedback,
          key==="tasks"?run("規劃分工","tasks/split"):run("產生目標","goals/generate"),
          key==="tasks"&&button("查看任務包",()=>Modal.push(packages(d))),
          key==="tasks"&&p.uncovered_goals.length>0&&note("尚未覆蓋 "+p.uncovered_goals.join("、")),
          key==="goals"&&p.goals_confirmed_at&&action("重新開放目標",async()=>{await post(basePath+"/goals/reopen",{stage:d.stage});draw(await api(path));})].filter(Boolean));
      }else main.append(note("歷史移出成員 · "+(p.removed.map(x=>x.name).join("、")||"無")),button("組員同意",()=>Modal.push(consents(d.id))));
      const current=()=>Array.from(rows.children,x=>x.read());
      const original=JSON.stringify(current());
      main.append(note("儲存會套用整份清單，移出的項目將離開目前清單。"),rows,
        button("新增"+kind,()=>rows.append(rowEditor(key))),
        action("儲存"+kind,async()=>{
          const payload={[key]:current(),base};
          if(!members)payload.stage=d.stage;
          try{
            const r=await post(basePath+"/"+(members?"members/update":key),payload);
            fill(main,note("已寫入，重新讀取版本…"));
            const changes=Array.isArray(r.impact)?r.impact.map(describe):Object.entries(r.impact)
              .filter(([,v])=>Array.isArray(v)?v.length:v)
              .map(([k,v])=>(({changed_goals:"更新目標",removed_goals:"移除目標",affected_tasks:"受影響任務",recheck_completions:"需重新核驗",tasks_need_reconfirm:"分工需重新確認",removed_tasks:"移除任務",added_tasks:"新增任務",uncovered_goals:"未覆蓋目標"})[k]||k)+" "+describe(v));
            try { draw(await api(path)); }
            catch(e){fill(main,errorBanner(e),button("重新讀取",async()=>draw(await api(path))));}
            fill(message,h("strong",{text:"已儲存"+kind}),note("異動影響 · "+(changes.join("、")||"無")));
          }catch(e){
            if(e.body?.code!=="stale_write")throw e;
            const fresh=await api(path);
            fill(message,errorBanner(e),note("保留上方草稿，未自動重送。最新清單如下。"),
              ...fresh[key].map(x=>note([x.code,x.name||x.item,x.role,x.assignee,"版本 "+x.rev].filter(Boolean).join(" · "))),
              button("捨棄草稿並載入新版",()=>{draw(fresh);fill(message);}));
          }
          message.scrollIntoView({block:"nearest"});
        },"btn primary"),
        !members&&action("提出"+kind+"確認",()=>{
          if(original!==JSON.stringify(current()))throw Error("請先儲存修改。");
          return ask(key+"/confirm");
        }));
    }
    draw(await api(path));
  });
}
export function packages(d){
  return paneView("分工任務包",async el=>{
    const p=await api(url(d)+"/packages"+stage(d));
    el.append(button("共同與個人任務包",()=>Modal.push(packagePane(d))),note(p.confirmed?"分工已確認":"尚未定案"),note(p.reason||""),...p.packages.map(r=>h("details",{class:"fold"},h("summary",{text:r.member}),h("div",{class:"preserve",text:r.markdown}))));
  });
}
export function outputs(id){
  return paneView("成果與版本",async el=>{
    const r=await api("/api/tasks/"+id+"/outputs");
    el.append(listRows(r.deliverables,d=>h("section",{class:"edit-row"},
      h("h3",{text:d.name+" #"+d.deliverable_id}),note(d.status+" · 任務 "+d.task_ids.join("、")),button("版本鏈與差異",()=>Modal.push(chain(d.deliverable_id))),
      ...d.versions.map(v=>h("div",{},h("strong",{text:"第 "+v.version_no+" 版 · #"+v.version_id}),
        note([v.file_name,v.source,v.created_at,v.author,v.uploaded_by||v.uploaded_by_note,v.sha256].filter(Boolean).join(" · ")),
        v.review&&note((v.review.mock?"模擬審核（未呼叫模型）":"審核")+" · "+v.review.status),
        ...v.job_ids.map(j=>button("審核 #"+j,()=>Modal.push(jobPane(j)))),
        ...v.acceptance.map(a=>note("標準 #"+a.criterion_id+" · "+a.result+" · "+a.decided_by)))))));
  });
}
