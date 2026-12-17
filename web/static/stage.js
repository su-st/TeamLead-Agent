import {records,row} from "./records.js";
import {api,post,download} from "./api.js";
import {h,fill,Modal,errorBanner} from "./ui.js";
import {button,note,line,paneView,listRows,picker} from "./components.js";
import {field,action,decision} from "./actions.js";
import {sections} from "./controls.js";
const root=d=>"/api/projects/"+d.id;
const at=d=>"?stage="+encodeURIComponent(d.stage);
export const words=v=>Array.isArray(v)?v.map(words).join("、"):typeof v==="object"&&v?Object.values(v).map(words).filter(Boolean).join(" · "):String(v??"");
const show=(title,value)=>h("section",{class:"edit-row"},h("strong",{text:title}),h("div",{class:"preserve",text:words(value)||"無"}));
const open=view=>Modal.push(view);
function choose(rows,title){
  const inputs=rows.map(r=>h("input",{type:"checkbox",value:r.id,disabled:!!r.carried}));
  const node=h("section",{class:"edit-row"},h("strong",{text:title}),...rows.map((r,i)=>h("p",{},h("label",{},inputs[i]," ",r.label,r.carried?" · 已延續":""))));
  node.ids=()=>inputs.filter(i=>i.checked).map(i=>Number(i.value));
  return node;
}
export function freeze(d){
  return paneView("階段凍結",async el=>{
    const path=root(d)+"/freeze",r=await api(path+at(d));
    el.append(note(d.name+" · "+r.stage));
    if(r.frozen)return el.append(note("已凍結 · "+r.frozen_at+" · "+r.frozen_by));
    const x=r.preview;
    el.append(note("凍結不可逆。核准後不能修改本階段目標、分工或新增成果版本。"),
      ...[["目標",x.goals],["任務",x.tasks],["成果版本",x.versions],["執行中工作",x.running_jobs]].map(([k,v])=>show(k,v)),
      action("提出凍結確認",async()=>open(decision((await post(path+"/request",{stage:d.stage})).confirmation_id))));
  });
}
export function carry(d){
  return paneView("跨階段延續",async el=>{
    if(d.stages.length<2){el.append(note("請先從新增專題選擇延續，加入其他階段。"));return;}
    const path=root(d)+"/carry-over",body=h("div"),items=d.stages.map(s=>[s,s]);
    const from=picker("原階段",items,refresh,d.stages[0]),to=picker("新階段",items,refresh,d.stages[1]);
    el.append(from,to,body);
    let epoch=0;
    async function refresh(){
      const ticket=++epoch;
      fill(body,note("核對階段中…"));
      try{
        const r=await api(path+"?from_stage="+encodeURIComponent(from.value)+"&to_stage="+encodeURIComponent(to.value));
        if(ticket!==epoch)return;
    const goals=choose(r.goals.map(x=>({...x,label:x.item})),r.from_stage+"目標");
    const tasks=choose(r.tasks.map(x=>({...x,label:x.code+" "+x.name+" · "+x.goal_refs})),r.from_stage+"任務");
    const memo=field("延續說明");
    fill(body,note("保留原件，新增到新階段待確認清單。截止日不延續。"),goals,tasks,memo,
      action("新增到"+r.to_stage,async()=>{
        const result=await post(path+"/apply",{from_stage:r.from_stage,to_stage:r.to_stage,goals_base:r.goals_base,tasks_base:r.tasks_base,
          goal_ids:goals.ids(),task_ids:tasks.ids(),note:memo.read()});
        fill(el,note(result.note),show("新增目標編號",result.goals),show("新增任務編號",result.tasks),show("待補對應",result.unmapped_goal_refs));
      }));
      }catch(err){if(ticket===epoch)fill(body,errorBanner(err));}
    }
    await refresh();
  });
}
export function lottery(d){
  return paneView("抽籤分工",async el=>{
    const p=root(d),r=await api(p+"/plan"+at(d)),m=await api(p+"/members");
    const tasks=choose(r.tasks.filter(t=>!t.assignee?.trim()).map(t=>({...t,label:t.code+" "+t.name})),"未指派任務");
    const members=choose(m.members.map(x=>({...x,label:x.name})),"參與成員");
    const seed=field("亂數種子"),out=h("div");
    el.append(note("未勾選時由後端選用全部可用對象。核准後須重新確認分工。"),tasks,members,seed,
      action("產生抽籤結果",async()=>{
        const x=await post(p+"/tasks/lottery",{stage:d.stage,task_ids:tasks.ids(),member_ids:members.ids(),seed:seed.read()});
        fill(out,note("種子 "+x.seed),...x.result.map(a=>note(a.code+" → "+a.member)),button("查看抽籤確認",()=>open(decision(x.confirmation_id))));
      }),out);
  });
}
function exportResult(id){
  let timer;
  return {title:"匯出紀錄 #"+id,mount(el){
    async function poll(){
      if(!el.isConnected)return;
      try{
        const r=await api("/api/exports/"+id);
        fill(el,h("h3",{text:r.scope+" · "+r.status}),note(r.note||r.error||""),note(r.file_name||""),note(r.sha256||""),
          r.manifest&&show("來源",r.manifest.sources),...(r.manifest?.files||[]).map(f=>note(f.name+" · "+f.sha256)),
          r.status==="完成"&&action("下載 "+r.format.toUpperCase(),()=>download(id,r.file_name,r.sha256),"btn primary"),
          button("重新查詢",()=>{clearTimeout(timer);poll();}));
        if(r.status==="待產生")timer=setTimeout(poll,1500);
      }catch(e){fill(el,errorBanner(e),button("重新查詢",poll));}
    }
    poll();
  },unmount(){clearTimeout(timer);}};
}
export function exportPane(d,scope="專題摘要",targets={}){
  return paneView("匯出",el=>{
    const format=field("格式",targets.package_id||targets.version_ids?"zip":"docx",targets.version_ids?["zip"]:["docx","zip"]),mode=field("輸出內容","全部",targets.package_id?["全部","變更"]:["全部"]),since=field("比較版本編號");
    const target=targets.package_id?"任務包":targets.version_ids?"成果版本":"專題摘要";
    const choices={"Word 與 Markdown":"both","僅 Markdown":"md","僅 Word":"docx"};
    const zipType=targets.package_id?field("ZIP 內檔案格式","Word 與 Markdown",Object.keys(choices)):null;
    if(zipType)format.input.addEventListener("change",()=>{zipType.hidden=format.read()!=="zip";});
    el.append(note(d.name+" · "+d.stage+" · "+target),note("背景產生 Word 或 ZIP，不代寄。"),format,zipType||"",mode,targets.package_id?since:"",
      action("開始匯出",async()=>{
        const r=await post(root(d)+"/exports",{stage:d.stage,scope:target,format:format.read(),mode:mode.read(),target_ids:zipType&&format.read()==="zip"?{...targets,package_format:choices[zipType.read()]}:targets,
          ...(mode.read()==="變更"&&since.read()?{since_rev:Number(since.read())}:{})});
        open(exportResult(r.export_id));
      },"btn primary"));
    if(!targets.package_id&&!targets.version_ids)el.append(button("選擇任務包版本",()=>open(packagePane(d))),
      button("選擇成果版本",()=>open(paneView("選擇成果版本",async box=>{
        const versions=new Map();
        for(const task of d.tasks)for(const item of (await api("/api/tasks/"+task.id+"/outputs")).deliverables)
          for(const v of item.versions)versions.set(v.version_id,{id:v.version_id,label:item.name+" · 第 "+v.version_no+" 版 #"+v.version_id});
        const selected=choose([...versions.values()],"選擇要匯出的版本");
        box.append(selected,action("使用所選版本",()=>{
          if(!selected.ids().length)throw Error("請至少選擇一個版本。");
          open(exportPane(d,"成果版本",{version_ids:selected.ids()}));
        },"btn",false));
      }))));
  });
}
function content(x){
  const c=x.common;
  return sections(["共同版","個人版"],tab=>tab==="共同版"?
    h("div",{},show("專題",c.project),show("目標",c.goals),show("分工",c.tasks),show("階段",c.phases),show("文件",c.documents),show("規則",c.rules)):
    listRows(x.parts,p=>h("details",{class:"fold"},h("summary",{text:p.member}),show("任務",p.tasks),show("責任",p.responsibilities),
      show("方法",p.methods),show("資源",p.resources),show("依賴",p.dependencies))));
}
function published(d,id,member){
  return paneView("已發布任務包",async el=>{
    const x=await api("/api/packages/"+id+(member?"?member="+member:""));
    el.append(note("第 "+x.version_no+" 版 · "+x.created_at+(x.outdated?" · 分工已變動":"")),content(x),
      button("匯出此版",()=>open(exportPane(d,"任務包",{package_id:id,...(member?{member_ids:[member]}:{})}))),
      ...x.exports.map(r=>button(r.format+" · "+r.status+" #"+r.id,()=>open(exportResult(r.id)))));
    if(!member)el.append(...x.parts.map(p=>button("只看 "+p.member,()=>open(published(d,id,p.member_id)))));
  });
}
export function packagePane(d){
  return paneView("共同與個人任務包",async el=>{
    const path=root(d)+"/packages",x=await api(path+"/v2"+at(d));
    el.append(note(d.stage+" · 預覽"),...x.problems.map(note),content(x),
      ...x.versions.map(v=>line("第 "+v.version_no+" 版",v.created_at,()=>open(published(d,v.package_id)))));
    if(x.ready)el.append(action("發布任務包",async()=>open(published(d,(await post(path+"/publish",{stage:d.stage})).package_id)),"btn primary"));
  });
}
export function retentionRun(id,refresh){
  const path="/api/retention-runs/"+id;
  return records("處理紀錄 #"+id,async load=>{
    const r=await api(path),files=r.files;
    const reappeared=files?.residual?.some(f=>f.reappeared);
    // Windows 檔案錯誤可能含使用者目錄。保留錯誤代碼，隱藏完整路徑。
    const reason=e=>String(e||"待處理").replace(/(?:[A-Za-z]:[\\/]|\\\\).*$/,"（路徑已隱藏）");
    function counts(x){
      return h("section",{},row("逐檔核對",x.done+" / "+x.total+(x.complete?" · 操作日誌已完成":" · 尚未全部完成")),
        ...x.failed.map(f=>row("#"+f.seq+" "+f.kind,reason(f.error)+" · 嘗試 "+f.attempts+" 次")),row("核對時間",x.checked_at),note(x.scope_note),
        ...x.residual.map(f=>row("#"+f.seq+" "+f.kind,f.reappeared?"已刪除的檔案重新出現":reason(f.problem))));
    }
    return [note(r.mode+" · "+r.created_at),row("後端狀態",reappeared?"發現殘留，請處理":r.status),row("資料庫處理時間",r.db_done_at),
      row("檔案階段",r.file_phase),files?counts(files):note("尚無檔案核對紀錄。"),
      ...r.ops.map(o=>row("#"+o.seq+" "+o.kind+" · "+o.op,[o.status,"嘗試 "+o.attempts+" 次",o.error&&reason(o.error),o.done_at].filter(Boolean))),
      files&&action("重新核對檔案",async()=>{
        const x=await api(path+"/verify");
        await load(x.complete?"核對範圍內未發現殘留":"仍有未完成檔案");
      },"btn",false),
      files&&!files.complete&&(reappeared||r.file_phase==="部分失敗")&&h("section",{},note(reappeared?"重試會刪除原位置重新出現的檔案，無法復原。":"先關閉占用檔案的程式，再重試。"),
        action(reappeared?"確認重試刪除殘留":"重試未完成檔案",async()=>{
          const result=await post(path+"/retry",{});
          await load(result.busy?"另一個工作正在處理":result.complete?"已核對操作日誌":"仍有未完成檔案");refresh?.();
        })),show("處理結果",r.result)];
  });
}
export function retention(d){
  return paneView("學期結束資料處理",el=>{
    const mode=field("處理方式","去識別",["去識別","刪除附件與檔案"]),result=h("div");
    const path=root(d)+"/retention";
    const include=h("input",{type:"checkbox"});
    mode.input.onchange=()=>{fill(result);include.checked=false;include.disabled=mode.read()!=="去識別";};
    include.onchange=()=>fill(result);
    const preview=x=>h("div",{},note("不可逆。先核對以下影響及備份，去識別也會移除附件、成果與匯出檔。"),
      ...Object.entries(x.files||x.rows_by_table||{}).map(([k,v])=>note(k+" · "+v)),show("成員",x.members),show("執行中",x.running_jobs),
      show("備份",x.backups),note(x.backup_note),note("核准後請在處理紀錄中逐檔核對，部分失敗時可重試。"));
    el.append(mode,h("label",{},include," 包含組長"),action("預覽處理影響",async()=>{
      const choice=mode.read(),leader=include.checked;
      const x=await api(path+"/preview?mode="+encodeURIComponent(choice));
      if(choice!==mode.read()||leader!==include.checked)return;
      fill(result,preview(x),action("建立不可逆處理確認",async()=>{
        const r=await post(path,{mode:choice,include_leader:leader});
        fill(result,preview(r.preview),button("查看確認 #"+r.confirmation_id,()=>open(decision(r.confirmation_id))),
          button("查詢執行結果",()=>open(retentionRun(r.run_id))));
      }));
    },"btn",false),result);
  });
}
