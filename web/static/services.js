import {session,api,post,state} from "./api.js";
import {sharedControls} from "./connections.js";
import {action} from "./actions.js";
import {row} from "./records.js";
import {picker} from "./components.js";
import {platform} from "./capabilities.js";
import {h,fill,Modal} from "./ui.js";
import {button,enter,paneView,note,line,searchable} from "./components.js";
import {actions,sections,waiting,talk,proposal,projectChoices,unavailable,details} from "./controls.js";

// Catalogue names are examples from the specification, never connection claims.
export const platforms={
  "學習與通知":["Moodle","LINE"],
  "文件與開發":["Microsoft 365","Canva","GitHub"],
  "MCP 與外部 AI":["ChatGPT","Claude","Grok","其他 MCP 工具"],
  "行事曆":["Google Calendar","Apple iCloud / CalDAV","Outlook Graph","ICS"]
};
const candidates=new Map();
const canon=name=>name.trim().toLowerCase();
const model="模型服務";
function servicePane(name,group){
  if(name==="Moodle"&&(session.station==="Ollama"||session.formal))return platform(name);
  const id=canon(name),ai=group===model;
  const purpose=ai?"模型推理":"外部協作";
  const modes=["評估與連接",ai?"型號與策略":"測試與同步","管理授權","操作紀錄"];
  if(name==="Microsoft 365"&&session.formal)return microsoftPane(modes);
  return paneView(name+" · "+purpose,el=>{
    function draw(tab){
      if(tab===modes[0])return h("div",{},waiting("連接狀態與相容性"),
        proposal("connect:"+id,"評估需求",[["希望用途","textarea"],["連接方式",["依支援情況評估","API","CLI","帳號","唯讀訂閱"]]],
          {hint:"只記錄需求，請勿輸入密碼、金鑰或授權網址。正式連接須先核驗安全、相容性與費用。",action:"評估連接"}),
        actions(unavailable("更新資料"),unavailable("解除連接")));
      if(tab===modes[1])return ai?h("div",{},waiting("型號清單、偵測更新與測試證據"),
        proposal("compare:"+id,"新舊型號比較",[["目前型號"],["候選型號"],["測試目標","textarea"],["使用範圍",projectChoices()]],{action:"開始比較"}),
        actions(unavailable("測試採用"),unavailable("停用型號"))):
        h("div",{},note("外部平台未連接前無法查詢最後同步時間、衝突或可用功能。"),
          proposal("sync:"+id,"同步規劃",[["資料範圍",projectChoices()],["同步方向",["唯讀","雙向（需另授權）"]],
            ["隱私",["僅忙碌時段","指定欄位"]],["欄位限制","textarea"]],{action:"立即同步"}),unavailable("測試連接"));
      if(tab===modes[2])return h("div",{},waiting("有效授權與缺少權限"),
        proposal("grant:"+id+":"+purpose,"最小授權需求",[["專題",projectChoices()],["必要用途","textarea"],["有效期限","date"]],
          {hint:"模型推理與外部協作需分別授權。撤回只能阻止後續存取。",action:"檢查現有授權"}),unavailable("撤回授權"));
      return h("div",{},waiting("評估、連接、授權與同步紀錄"));
    }
    const mapped={"Microsoft 365":["OneDrive","Graph"],"Outlook Graph":["Graph"]};
    if(!ai)for(const key of mapped[name]||(["Moodle","LINE","GitHub","Canva"].includes(name)?[name]:[]))
      el.append(button(key+" 技術審查與授權",()=>Modal.push(platform(key))));
    el.append(sections(modes,draw));
  });
}
function microsoftPane(modes){
  return paneView("Microsoft 365 · 外部協作",el=>{
    const projects=state.projects;
    if(!projects.length){
      el.append(note("OneDrive 共編 Word 支援本機單檔唯讀。請先建立專題並定案分工。Microsoft Graph 尚未串接。"));
      return;
    }
    const body=h("div"),message=h("div",{role:"status"});
    let pid=projects[0].id,stage=projects[0].stage,tab=modes[0],ticket=0;
    const project=picker("選擇專題",projects.map(p=>[p.id,p.name+" · "+p.course]),v=>{
      pid=Number(v);stage=projects.find(p=>p.id===pid).stage;load();
    },pid);
    const stages=h("span");
    function status(doc){
      return !doc.active?"已停止":!doc.granted?"授權已失效":doc.error?"上次讀取失敗":"上次本機讀取成功";
    }
    async function load(msg=""){
      const n=++ticket,base="/api/projects/"+pid;
      fill(body);fill(stages);fill(message,note("讀取授權紀錄中…"));
      try{
        const d=await api(base+"?stage="+encodeURIComponent(stage));
        if(n!==ticket)return;
        if(!d.tracking||d.stage!==stage)throw Error("無法確認此階段的單檔授權。");
        const docs=d.tracking.shared||[],active=docs.filter(x=>x.granted);
        const names=ids=>ids.map(id=>d.tasks.find(t=>t.id===id)?.code||"任務已移除").join("、");
        fill(stages,picker("選擇階段",d.stages.map(x=>[x,x]),v=>{stage=v;load();},stage));
        const test=doc=>{
          const result=h("div",{role:"status"});
          return h("section",{class:"edit-row"},h("strong",{text:doc.name}),
            action("測試唯讀",async()=>{
              fill(result);
              const r=await post(base+"/shared-word",{op:"test",stage:d.stage,rev:doc.rev});
              fill(result,note("本機讀取成功 · "+r.checked+" · "+r.sections+" 個章節區塊"),
                row("本機修改時間",r.modified),note(r.changed?"與上次追蹤版本不同，待下次排程分析。":"與上次追蹤版本相同。"));
            }),result);
        };
        function draw(mode){
          if(mode===modes[0])return h("div",{},
            row("OneDrive 本機同步檔","有效單檔授權 "+active.length+" 份"),
            row("進度排程",d.tracking.status),row("下次檢查",d.tracking.due?"等待執行":d.tracking.next||"未排定"),
            ...docs.map(x=>row(x.name,status(x)+" · "+x.checked)),
            !active.length&&note("請在「管理授權」指定共編 Word。"),
            note("本站無法確認學校帳號登入或雲端同步狀態。Microsoft Graph 尚未串接，資料夾掃描停用。"));
          if(mode===modes[1])return h("div",{},
            note("僅測試已授權的本機副本。結果僅顯示於本頁，不寫入進度快照、不觸發預警或強制雲端同步。"),
            ...active.map(test),!active.length&&note("尚無可測試的授權文件。"));
          if(mode===modes[2])return h("div",{},...sharedControls(base,d,d.tasks,names,load),
            note("以下技術審查不授予單檔讀取權限，也不代表雲端已連線。"),
            ...["OneDrive","Graph"].map(k=>button(k+" 技術審查與授權",()=>Modal.push(platform(k)))));
          return h("div",{},!docs.length&&note("此階段尚無共編文件紀錄。"),
            ...docs.map(x=>h("section",{class:"edit-row"},h("strong",{text:x.name}),
              row("授權狀態",!x.active?"已停止":x.granted?"已授權":"授權已失效"),
              row("首次讀取",x.first),row("上次追蹤檢查",x.checked),x.error&&note(x.error),
              row("本機修改時間",x.modified),...x.history.map(v=>row("舊版 · "+v.name,v.first+" 至 "+v.until)))));
        }
        fill(message,msg?note(msg):null);
        fill(body,sections(modes,mode=>{
          const node=draw(mode);
          node.onResumeTab=()=>{tab=mode;};
          return node;
        },tab));
      }catch(e){if(n===ticket)fill(message,note(e.message));}
    }
    el.append(actions(project,stages,button("更新狀態",()=>load())),message,body);
    return load();
  });
}

function directory(group){
  const box=h("div");
  function draw(){
    const known=platforms[group]||[];
    const names=[...known,...[...candidates.values()].filter(x=>x.groups.has(group)&&!known.some(n=>canon(n)===canon(x.name))).map(x=>x.name)];
    const add=()=>Modal.push(paneView(group===model?"新增 AI 服務":"新增服務",el=>{
      el.append(proposal("service:"+group,"服務資料",[["名稱或官方網址"],["需求（選填）","textarea"]],
        {action:"開始評估",hint:"輸入名稱或公開首頁即可，無須提供帳號或密鑰。保留後可開啟候選服務詳情。",
          validate:v=>{
            const n=v["名稱或官方網址"];
            return !n||/[@?#]|:\/\/.*:.*@/.test(n)?"請填服務名稱或不含私人參數的公開網址。":"";
          },onSave:v=>{
            const name=v["名稱或官方網址"],id=canon(name);
            const x=candidates.get(id)||{name,groups:new Set()};
            x.groups.add(group);candidates.set(id,x);draw();Modal.back();
          }}));
    }));
    fill(box,actions(button(group===model?"＋新增 AI 服務":"＋新增服務",add,"btn primary"),unavailable("自主探索")),
      group===model?note("新增服務先列為候選，不自動連接。"):note("以下是服務規劃。正式授權紀錄請查閱「平台技術審查與授權」。"),
      names.length?searchable(names,"搜尋服務",name=>line(name,name==="Microsoft 365"&&session.formal?"OneDrive 共編 Word · 本機單檔唯讀，依專題授權":candidates.has(canon(name))?"候選草稿":"連接狀態未知",()=>Modal.push(servicePane(name,group))),x=>x):
      group===model?"":waiting("模型供應商與型號資料"));
  }
  draw();return box;
}
export function externalGrants(){
  return h("div",{},waiting("現有授權與到期日"),...Object.keys(platforms).map(k=>details(k,directory(k))));
}
export function servicesTab(tab){
  if(tab===model||Object.hasOwn(platforms,tab)) return directory(tab);
  if(tab==="額度與用量") return h("div",{},proposal("usage","查詢範圍",[["專題",projectChoices()],["起日","date"],["迄日","date"]],
    {action:"更新用量",validate:v=>v.起日&&v.迄日&&v.起日>v.迄日?"日期順序有誤。":""}),
    note("目前無法核對服務額度、實際或估計用量、最後更新、重置時間及重要異常。不同單位分開顯示。"));
  if(tab==="模型策略")return proposal("strategy","推理與核驗策略",[["決策方式",["自主選擇","指定候選範圍"]],["核驗",["依風險交叉核驗","重要成果加強核驗"]],["特殊需求","textarea"]]);
  if(tab==="費用與預算")return proposal("budget","額外費用上限",[["幣別",["TWD","USD"]],["適用專題",projectChoices()],
    ...["單次","每項任務","每個專題","每月"].map(x=>[x,"number","0"])],
    {hint:"草稿預設不允許額外費用。上限不等於付費授權，新增支出必須先確認。",action:"申請付費授權",
      validate:v=>Object.values(v).slice(2).some(x=>!x||Number(x)<0)?"費用上限不可為負數或空白。":""});
  if(tab==="資源分配")return proposal("resource","動態預留與優先順序",[["工作優先",["使用者優先","期限與風險優先"]],["預留方式",["依需求動態預留","保留指定資源"]],["預留條件","textarea"]]);
  return h("div",{},waiting("硬體負荷、記憶體與本機模型"),unavailable("立即檢查本機資源"),
    proposal("local","本機執行條件",[["模型名稱"],["使用時機",["離線時","敏感資料優先","需人工選擇"]],["負載限制","textarea"]]));
}
