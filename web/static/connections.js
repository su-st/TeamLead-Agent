import {api,post,session} from "./api.js";
import {h,fill,Modal} from "./ui.js";
import {note,button,paneView,listRows} from "./components.js";
import {action,field,decision} from "./actions.js";
import {row,fold,records,propose,preferences} from "./records.js";

export function sourcePane(d){
  const path="/api/projects/"+d.id+"/data-source";
  let draft;
  return records("專題資料來源",async load=>{
    const x=await api(path),c=x.current;
    const kind=field("評估資料來源",draft?.kind??c.data_type,x.types);
    const reason=field("來源理由",draft?.reason);
    reason.input.maxLength=300;
    return [row("目前來源",c.data_type),row("判定依據",c.basis),row("原因",c.reason),note(x.rules.join("。")),
      draft&&note("來源已變更。已取回最新版本並保留草稿，請比對後再儲存。"),
      kind,reason,action("儲存來源",async()=>{
        const v=kind.read(),r=reason.read();
        if(v==="真實"&&!r)throw Error("標示真實須填寫來源理由。");
        try{
          await post(path+"/update",{data_type:v,reason:r,rev:c.rev});
          draft=null;await load("已記錄來源，既有事件不會因此成為真實證據。");
        }catch(e){
          if(e.status!==409)throw e;
          draft={kind:v,reason:r};await load("版本衝突，未重送。");
        }
      },"btn primary"),
      h("h3",{text:"來源歷史"}),listRows([...x.history].reverse(),r=>fold(r.data_type+" · "+r.set_at+" · #"+r.rev,
        row("設定者",r.set_by),row("依據",r.basis),row("原因",r.reason)))];
  });
}

export async function requireLiveMode(){
  if(session.demo)throw Error("展示模式不允許連線或讀取外部資料。");
  const {roles}=await api("/api/agents/status");
  const flags=roles.map(r=>r.dependencies?.["模擬模式"]).filter(v=>v!==undefined);
  if(!flags.length||flags.some(v=>v!==false))throw Error("模擬模式或執行狀態未確認，已停止對外傳輸。");
}
export const statusPath=name=>"/api/integrations/"+encodeURIComponent(name)+"/status";
export const permitted=s=>s.currently_authorized===true&&s.can_connect_now===true&&!s.blocked_reason;
async function checkAccess(name){
  const s=await api(statusPath(name));
  if(!s.currently_authorized)throw Error("請先完成平台與實際連線兩層授權。");
  if(!permitted(s))throw Error(s.blocked_reason||"目前無法確認連線條件。");
  await requireLiveMode();
}
export function connectionInfo(name,s,refresh){
  const path="/api/integrations/"+encodeURIComponent(name),a=s.authorization;
  const supported=["Moodle","Crossref","GitHub"].includes(name);
  const state=(label,x)=>row(label,x?.at?[x.at,x.detail]:x?.detail||"尚無紀錄");
  return h("section",{class:"edit-row"},
    row("平台授權",[a.mode,a.authorized_at,a.revoked_at&&"撤回 "+a.revoked_at].filter(Boolean)),
    state("模擬測試",s.simulation),state("連線紀錄",s.connection),state("查證紀錄",s.verification),
    supported&&row("兩層授權",s.currently_authorized===true?"已核准":"未核准"),
    supported&&row("曾經實際連線成功",s.ever_connected_ok===true?"是":"無成功紀錄"),
    supported&&row("目前能否連線",permitted(s)?"可提出檢查":"不可連線"),
    supported&&!permitted(s)&&row("阻礙原因",s.blocked_reason||"連線條件尚未確認"),
    supported&&a.mode==="已授權"&&!a.real_connection_allowed&&propose("申請實際連線授權",path+"/real/request",()=>({}),refresh),
    supported&&a.real_connection_allowed&&fold("實際連線操作",note("手動檢查會送出最小查詢。授權本身不代表已通過檢查。"),
      permitted(s)?action("檢查實際連線",async()=>{await checkAccess(name);await post(path+"/connection-check",{});await refresh();}):h("button",{type:"button",class:"btn",disabled:true,text:"檢查實際連線"}),
      action("撤回實際連線授權",async()=>{await post(path+"/real/revoke",{});await refresh();})),
    name==="LINE"&&button("LINE 通知權限與管道",()=>Modal.push(lineSettings())));
}
export function lineSettings(){
  return records("LINE 通知權限與管道",async load=>{
    const [p,s,prefs]=await Promise.all([api("/api/permissions"),api(statusPath("LINE")),api("/api/preferences")]);
    const active=p.grants.some(g=>g.scope==="notify:line"&&g.active&&g.resource==="*");
    return [row("LINE 平台",s.authorization.mode),row("本人通知權限",active?"已授權":"未授權"),
      row("通知管道偏好",prefs.preferences.find(x=>x.key==="notify.channels")?.value),
      note("僅發送給組長本人。實際發送需要本機設定與通知權限，平台接受不表示已讀。撤回通知權限可停止後續推播。"),
      active?action("撤回 LINE 通知權限",async()=>{await post("/api/permissions/revoke",{scope:"notify:line",resource:"*"});await load();}):
      s.authorization.mode==="已授權"?fold("授權本人通知",note("允許後，背景通知可能送出標題與說明。"),
        action("允許 LINE 本人通知",async()=>{await post("/api/permissions/grant",{scope:"notify:line",resource:"*"});await load();})):
      note("請先在外部平台與工具完成 LINE 授權。"),
      button("設定通知管道",()=>Modal.push(preferences()))];
  });
}
export function syncResult(x){
  return h("section",{class:"edit-row"},note(x.simulated?"模擬讀取 · 不代表真實連線":x.changes?"本機掃描 "+x.scanned+" 個檔案":"本次讀取結果"),
    x.changes&&listRows(x.changes,c=>row(c.file,[c.state,c.note].filter(Boolean)),"沒有檔案異動。"),
    x.skipped&&fold("略過項目 · "+x.skipped.length+" 筆",listRows(x.skipped,c=>row(c.path,c.reason),"無略過項目。")),
    x.note&&note(x.note),
    x.results&&listRows(x.results,c=>row("PR #"+c.number,[c.state,c.task,c.job_id&&"送審工作 #"+c.job_id,c.note].filter(Boolean))),
    x.candidates&&listRows(x.candidates,c=>row(c.title,[c.kind,c.due_date])),
    x.confirmation_id&&button("確認匯入 #"+x.confirmation_id,()=>Modal.push(decision(x.confirmation_id))));
}
export function sharedControls(base,current,tasks,names,load){
  const stage=current.stage,docs=current.tracking.shared||[];
  const send=body=>post(base+"/shared-word",{...body,stage});
  function authorize(old){
    const path=h("input",{type:"text","aria-label":"共編 Word 本機路徑",autocomplete:"off",style:"width:100%",
      placeholder:"貼上檔案總管複製的 .docx 路徑"});
    return fold(old?"提供新版文件":"新增共編 Word",
      note("在 OneDrive 對文件選「永遠保留在此裝置上」，同步完成再選「複製為路徑」。不要貼分享網址。"),
      path,action(old?"提出版本切換":"提出單檔授權",async()=>{
        const x=await send({op:"propose",path:path.value,rev:old?.rev});
        path.value="";
        const view=decision(x.confirmation_id);
        view.unmount=()=>load();
        Modal.push(view);
      }));
  }
  function chapter(doc,s){
    const checks=tasks.map(t=>h("input",{type:"checkbox",checked:s.ids.includes(t.id),value:t.id}));
    const show=names(s.ids)||(s.manual?"已排除":"需核對");
    return fold(s.title+" · "+show,note(s.reason),
      note("首次觀察 "+s.first+"　最近變更 "+(s.changed||"尚未觀察到變更")),
      doc.granted&&!s.missing&&fold("調整章節對應",note("可勾選多項任務。全部取消代表排除此章，不影響正式驗收。"),
        ...tasks.map((t,i)=>h("div",{},h("label",{},checks[i],t.code+" "+t.name))),
        action("儲存章節對應",async()=>{
          await send({op:"map",rev:doc.rev,key:s.key,ids:checks.filter(x=>x.checked).map(x=>Number(x.value))});
          await load("已儲存章節對應。");
        })));
  }
  return [h("h3",{text:"共編 Word 單檔追蹤"}),
    note("依進度排程唯讀本機同步版本。只比對章節內容，無法判定編輯者或雲端上傳時間。"),
    !current.completed&&tasks.length>0&&authorize(null),
    ...docs.map(doc=>h("section",{class:"edit-row"},
      h("strong",{text:doc.name+" · "+(!doc.active?"已停止":!doc.granted?"授權已失效":doc.error?"暫時無法讀取":"追蹤中")}),
      doc.active&&doc.error&&note(doc.error+" 下方為上次成功的結果。"),
      row("上次檢查",doc.checked),row("本機文件修改",doc.modified),
      doc.history.length>0&&fold("舊版紀錄",...doc.history.map(v=>row(v.name,v.first+" 至 "+v.until))),
      ...doc.sections.map(s=>chapter(doc,s)),
      doc.active&&!current.completed&&authorize(doc),
      doc.active&&action("停止追蹤共編文件",async()=>{
        await send({op:"stop",rev:doc.rev});await load("已撤銷單檔授權，保留歷次紀錄。");
      })))];
}

export function trackingPane(d){
  const base="/api/projects/"+d.id;
  return records("交件來源與進度追蹤",async load=>{
    const current=await api(base+"?stage="+encodeURIComponent(d.stage));
    if(!current.tracking||current.stage!==d.stage)throw Error("此階段的追蹤資料無法取得。");
    const tasks=current.tasks, files=current.tracking.files;
    const names=ids=>ids.map(id=>tasks.find(t=>t.id===id)?.code||"任務已移除").join("、");
    function correct(x){
      const checks=tasks.map(t=>h("input",{type:"checkbox",checked:x.task_ids.includes(t.id),value:t.id}));
      return fold("更正任務對應",...tasks.map((t,i)=>h("div",{},h("label",{},checks[i],t.code+" "+t.name))),
        action("儲存更正",async()=>{
          const task_ids=checks.filter(o=>o.checked).map(o=>Number(o.value));
          if(!task_ids.length)throw Error("請選擇任務。");
          await post(base+"/tracking",{stage:d.stage,change:x.rev,task_ids});
          await load("已更正對應，下次檢查將沿用。");
        }));
    }
    const input=h("input",{type:"file",multiple:true,"aria-label":"選取交件檔案",accept:".docx,.pptx,.pdf,.txt,.md,.ipynb"});
    const folder=h("input",{"aria-label":"負責線或子資料夾名稱",placeholder:"負責線或子資料夾名稱（選填）",maxlength:120});
    const pending=h("div");
    const apply=action("授權本站分析所選檔案",async()=>{
      const batch=Array.from(input.files);
      if(!batch.length)throw Error("請先選擇交件檔案。");
      if(new Set(batch.map(f=>f.name.toLowerCase())).size!==batch.length)throw Error("同名檔案請分開選取並填寫不同的子資料夾名稱。");
      const group=folder.value.trim();
      input.disabled=folder.disabled=true;
      fill(pending);
      try{
        for(const f of batch){
          const box=h("section",{class:"edit-row"},h("strong",{text:f.name}));
          pending.append(box);
          try{
            if(!f.size||f.size>15*1024*1024)throw Error("限非空白、15 MB 以內的檔案。");
            const send=async ids=>{
              const file_b64=await new Promise((resolve,reject)=>{
                const r=new FileReader();
                r.onerror=()=>reject(Error("檔案讀取失敗。"));
                r.onload=()=>resolve(r.result.split(",")[1]);
                r.readAsDataURL(f);
              });
              return post(base+"/tracking",{stage:d.stage,filename:f.name,folder:group,modified:f.lastModified||null,
                file_b64,allow:true,task_ids:ids});
            };
            const result=await send([]);
            if(!result.needs_choice){box.append(note(result.state+" · "+names(result.task_ids)));continue;}
            const checks=tasks.map(t=>h("input",{type:"checkbox",value:t.id}));
            box.append(note("無法唯一判定或與原對應衝突，請選擇適用任務。"),
              ...tasks.map((t,i)=>h("div",{},h("label",{},checks[i],t.code+" "+t.name))),
              action("確認任務對應",async()=>{
                const ids=checks.filter(x=>x.checked).map(x=>Number(x.value));
                if(!ids.length)throw Error("請選擇任務。");
                const saved=await send(ids);
                fill(box,note(f.name+" · "+saved.state+" · "+names(saved.task_ids)));
              }));
          }catch(e){box.append(note(e.message));}
        }
        pending.append(button("更新追蹤清單",()=>load()));
      }finally{input.disabled=folder.disabled=false;}
    });
    return [note(d.name+" · "+d.stage+"。只在本站比對，保留檔名、指紋、時間及任務對應，不保存本文、不自動送審。"),
      ...sharedControls(base,current,tasks,names,load),
      h("h3",{text:"手動選檔"}),
      note("資料夾掃描停用。手選檔案只代表選取當下，更新後請再次選取。"),
      !current.completed&&tasks.length>0?h("div",{},folder,input,apply,pending):note("需有有效任務並且階段尚未結束。"),
      h("h3",{text:"任務與正式交件"}),
      ...tasks.map(t=>row(t.code+" "+t.name,[
        current.tracking.shared?.some(doc=>doc.granted&&!doc.error&&doc.sections.some(s=>s.ids.includes(t.id)&&s.chars))?"已發現成果（共編章節）":"",
        files.some(x=>x.task_ids.includes(t.id))?"已發現成果（手選）":"",
        t.reported?"組長回報完成":"",t.submitted_at?"已提交 "+t.submitted_at:"尚無站內提交版本",
        t.accepted?"正式驗收通過":t.state==="需要重新核驗"?t.state:t.status==="修改中"?"修改中":t.reported||t.submitted_at?"等待驗收":t.state
      ].filter(Boolean).join(" · "))),
      h("h3",{text:"已授權追蹤的選檔紀錄"}),
      !files.length&&note("尚未選取檔案。"),
      ...files.map(x=>fold([x.folder,x.filename].filter(Boolean).join("/")+" · "+names(x.task_ids),
        row("首次發現",x.first),row("最後修改（瀏覽器提供）",x.modified||"未知"),
        row("最近內容變更被發現",x.changed_at||"尚未觀察到變更"),row("雲端上傳時間","未知"),
        note(x.manual?"本人確認對應":"依分工及檔案線索自動對應"),
        !current.completed&&correct(x),
        action("停止追蹤此檔",async()=>{await post(base+"/tracking",{stage:d.stage,stop:x.rev});await load("已停止沿用此檔，歷次快照保留。");})))];
  });
}

export function linkPane(d){
  const path="/api/projects/"+d.id+"/links",last=new Map();
  return records("專題讀取範圍",async load=>{
    const {links}=await api(path);
    const platform=field("讀取平台","GitHub",session.formal?["GitHub","Moodle"]:["GitHub","Moodle","OneDrive"]),target=field("讀取目標");
    return [session.formal&&button("交件來源與進度追蹤",()=>Modal.push(trackingPane(d))),
      note(d.name+" · "+d.stage+"。GitHub 填擁有者/儲存庫，Moodle 填課程編號。"+(session.formal?"OneDrive 資料夾掃描暫停。":"OneDrive 填限縮的同步資料夾完整路徑。")),
      platform,target,action("加入讀取範圍",async()=>{
        if(!target.read())throw Error("請指定讀取目標。");
        if(session.demo&&platform.read()==="OneDrive")throw Error("展示模式不存取本機路徑。");
        await post(path+"/add",{platform:platform.read(),target:target.read(),stage:d.stage});await load("已加入，尚未讀取。");
      }),h("h3",{text:"有效範圍"}),listRows(links,l=>{
        const base="/api/links/"+l.id,out=h("div");
        if(last.has(l.id))out.append(syncResult(last.get(l.id)));
        return h("section",{class:"edit-row"},row(l.platform,l.target),note([l.stage,l.added_at,l.added_by].join(" · ")),
          button("讀取與送審紀錄",()=>Modal.push(records(l.platform+" 讀取紀錄",async()=>{
            const {items}=await api(base+"/intake");
            return [note(l.target),listRows(items,c=>fold(c.title+" · "+c.state,
              row("資料來源",c.simulated?"模擬":l.platform==="OneDrive"?"本機讀取，並非雲端連線":"外部讀取紀錄"),row("版本",c.item_version),row("讀取時間",c.seen_at),
              row("任務編號",c.task_id),row("送審工作",c.job_id),row("說明",c.note)))];
          }))),
          fold("管理範圍",note({Moodle:"只取候選，核准後才會匯入。",GitHub:"讀取 PR 及差異，唯一對應時會送審。",OneDrive:"只讀本機已下載的檔案。"}[l.platform]),
            l.platform==="OneDrive"?note("已暫停主動掃描。等待 Windows 符號連結與真實雲端檔驗證，可查閱既有紀錄。"):action("立即讀取",async()=>{
              fill(out);
              await checkAccess(l.platform);
              const x=await post(base+"/sync",{});
              last.set(l.id,x);fill(out,syncResult(x));
            }),action("停用此範圍",async()=>{await post(base+"/disable",{});last.delete(l.id);await load("已停用");})),out);
      })];
  });
}
