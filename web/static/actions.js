import {api,post,state} from "./api.js";
import {h,fill,Modal,errorBanner} from "./ui.js";
import {button,note,line,paneView,enter} from "./components.js";
import {jobPane} from "./review.js";

export function action(label,run,cls="btn",write=true){
  const error=h("div",{role:"alert"});
  const control=button(label,async e=>{
    if(control.busy)return;
    control.busy=true;
    control.setAttribute("aria-busy","true");
    fill(error);
    try {await run(e);} catch(err){fill(error,errorBanner(err));}
    finally {control.busy=false;control.removeAttribute("aria-busy");}
  },cls);
  if(write)control.dataset.write="";
  return h("div",{class:"operation"},control,error);
}
export function field(label,value="",choices=null){
  const input=choices?h("select",{},...choices.map(x=>h("option",{text:x}))):
    h("textarea",{rows:1});
  input.value=value??"";
  input.setAttribute("aria-label",label);
  const node=h("label",{class:"edit-field"},label,input);
  return Object.assign(node,{read:()=>input.value.trim(),input});
}
export function decision(id,via="任務頁"){
  let box,prev,ticket=0;
  const reason=field("決定原因");
  return {title:"整合確認",mount(el){box=el;return this.refresh();},async refresh(){
    const t=++ticket;
    try {
      const c=await api("/api/confirmations/"+id);
      if(t!==ticket||JSON.stringify(c)===prev)return;
      prev=JSON.stringify(c);
      const review=c.action==="review.confirm";
      const category=field("退回分類","缺漏",["缺漏","偏題","其他"]),due=h("input",{type:"date","aria-label":"回覆期限"});
      const decide=approve=>action(approve?"核准":review?"確定退回":"拒絕",async()=>{
        try {
          const create=c.action==="project.create"&&approve;
          const res=await post(create?"/api/projects/create":"/api/confirmations/"+id+"/decide",
            create?{preview_id:id,rev:c.rev}:{approve,rev:c.rev,reason:reason.read(),via,...(review&&!approve?{return:{category:category.read(),note:reason.read(),reply_due:due.value||null}}:{})});
          if(res.project_id&&create){state.drafts.delete("create");Modal.close();location.hash="#/project/"+res.project_id;}
          else {await this.refresh();await this.onDecision?.();}
        }catch(e){await this.refresh();box.append(errorBanner(e));}
      },approve?"btn primary":"btn");
      fill(box,h("h3",{text:c.label}),note((c.result?.pending?"已核准 · 處理中，尚未全部完成":c.status)+" · "+c.requested_at),h("p",{text:c.summary}),
        h("details",{},h("summary",{text:"追溯資訊"}),note("確認 #"+id)),
        ...c.impact.map(x=>note("影響 · "+x)),...c.alternatives.map(x=>note("其他選擇 · "+x)),
        c.reason&&note(c.reason),c.expired&&note("資料已變動，請重新提出。"),
        c.action==="tasks.lottery"&&note("抽籤核准後需重新確認分工。"),
        ["stage.freeze","project.retention"].includes(c.action)&&note("不可逆。請核對處理範圍及備份。"),
        c.action==="integration.real"&&note("允許對外讀取，仍須另行檢查連線結果。"),
        c.action==="moodle.import"&&note("核准後匯入列出的課程文件。"),
        c.action==="integration.authorize"&&note("僅記錄授權，未連線。"),
        c.action==="project.retention"&&c.result?.run_id&&button("查看逐檔結果",async()=>{
          const {retentionRun}=await import("./stage.js");
          Modal.push(retentionRun(c.result.run_id,()=>this.refresh()));
        }),
        review&&c.job_id&&button("查看審核與更正",()=>Modal.push(jobPane(c.job_id))),
        review&&c.decidable?h("details",{class:"fold"},h("summary",{text:"退回修改…"}),category,reason,h("label",{},"回覆期限",due),decide(false)):
        review?null:
        c.decidable&&!c.expired&&!c.result?.pending?h("div",{},reason,h("div",{class:"actions"},decide(true),decide(false))):null);
    }catch(e){prev=null;fill(box,errorBanner(e));}
  }};
}
export function confirmLink(id,via,label="查看確認 #"+id){
  const b=button(label,e=>enter(e,decision(id,via)),"chip");
  b.title="查看確認 #"+id;
  return b;
}
export function jobStatus(id){
  let timer;
  return {title:"背景工作",mount(el){
    async function poll(){
      try{
        const {job,result,steps}=await api("/api/jobs/"+id);
        if(!el.isConnected)return;
        const running=["待執行","執行中"].includes(job.status);
        fill(el,h("h3",{text:job.title}),note(job.status),h("details",{},h("summary",{text:"追溯資訊"}),note("工作 #"+id)),job.error&&note(job.error),
          ...steps.map(s=>note([s.name,s.status].filter(Boolean).join(" "))),
          result?.confirmation_id&&confirmLink(result.confirmation_id,"任務頁"),
          job.kind==="風格潤飾"&&result?.suggestions&&button("查看潤飾建議",async()=>{
            const {polishReview}=await import("./versions.js");
            Modal.push(polishReview(id));
          }),
          running&&action("取消工作",()=>post("/api/jobs/"+id+"/cancel")),
          job.status==="失敗"&&job.attempts<job.max_attempts&&action("重試",async()=>{await post("/api/jobs/"+id+"/retry");poll();}));
        if(running)timer=setTimeout(poll,1500);
      }catch(e){fill(el,errorBanner(e));}
    }
    poll();
  },unmount(){clearTimeout(timer);}};
}
export async function pages(path,key=x=>x){
  const all=[],seen=new Set();
  let cursor=null;
  do{
    const r=key(await api(path+(cursor==null?"":(path.includes("?")?"&":"?")+"cursor="+encodeURIComponent(cursor))));
    all.push(...r.items);
    cursor=r.next_cursor;
    if(seen.has(cursor))throw Error("分頁游標重複，請重新讀取。");
    seen.add(cursor);
  }while(cursor!=null&&cursor!=="");
  return all;
}
