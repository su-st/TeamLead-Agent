import {h,fill,Modal} from "./ui.js";
import {button,paneView,note} from "./components.js";
import {actions,field,selected,checks,record,proposal,projectChoices,details,unavailable,waiting} from "./controls.js";
import {externalGrants} from "./services.js";

function files(){
  const box=h("div"),entries=record("permissions").list??=[];
  function edit(entry){
    Modal.push(paneView(entry?"修改授權草稿":"新增授權草稿",el=>{
      const data=entry||{};
      const prompt=field("描述授權需求","textarea",data.prompt,"希望允許哪些檔案操作？");
      const resource=field("對象",["檔案","資料夾"],data.resource);
      const path=field("路徑","text",data.path,"僅記錄文字，不會讀取檔案");
      const project=field("專題",projectChoices(),data.project);
      const task=field("任務","text",data.task);
      const rights=checks("允許的操作",["讀取","新增","修改","隔離執行"],data.rights);
      const duration=field("有效範圍",["單次","指定期限"],data.duration);
      const until=field("截止","datetime-local",data.until);
      const toggle=()=>until.hidden=duration.control.value==="單次";
      duration.control.onchange=toggle;toggle();
      const warning=h("div",{role:"status"});
      const manual=details("手動編輯",resource,path,project,task,rights,duration,until);
      manual.open=!!entry;
      function save(){
        const value=path.control.value.trim(),access=selected(rights),end=until.hidden?"":until.control.value;
        if(!prompt.control.value.trim()&&(!value||!access.length)){warning.textContent="請描述需求，或指定路徑與必要操作。";return;}
        if(!until.hidden&&(!end||new Date(end)<=new Date())){warning.textContent="截止時間須在未來。";return;}
        Object.assign(data,{prompt:prompt.control.value.trim(),resource:resource.control.value,path:value,
          project:project.control.value,task:task.control.value,rights:access,duration:duration.control.value,until:end});
        if(!entry)entries.push(data);
        draw();Modal.back();
      }
      el.append(h("div",{class:"form"},prompt,unavailable("分析授權方案"),manual,
        note("執行必須隔離。路徑、重疊權限與影響範圍仍須由後端核驗，草稿不授予任何權限。"),
        warning,actions(button("保留授權草稿",save,"btn primary"),unavailable("檢查風險並申請"))));
    }));
  }
  function draw(){
    fill(box,actions(button("新增授權草稿",()=>edit(),"btn primary"),unavailable("查詢有效授權")),
      ...entries.map(x=>details(x.path||x.prompt,note([x.resource,x.rights.join("、"),x.until||x.duration].join(" · ")),
        note(x.rights.includes("隔離執行")?"需檢查隔離執行環境。":"等待範圍檢查。"),
        actions(button("修改草稿",()=>edit(x)),button("移除草稿",()=>{entries.splice(entries.indexOf(x),1);draw();})))),
      details("有效權限及影響紀錄",waiting("授權版本、關聯工作與歷程"),
        note("撤回後須重評工作，已傳出的資料無法收回。恢復前須檢查效期。"),
        actions(...["修改","暫停","恢復","撤回"].map(x=>unavailable(x)))));
  }
  draw();return box;
}
const defaults=()=>[[0,2,1,"12:00,22:00"],[3,7,1,"22:00"],[8,"",3,"22:00"]];
function tracking(){
  const data=record("tracking"),rows=h("div"),msg=h("p",{role:"status"});
  let rules=(data.rules||defaults()).map(r=>[...r]);
  function draw(){
    fill(rows,...rules.map((r,index)=>{
      const nodes=["最少剩餘天數","最多天數（空白不限）","每隔幾天","提醒時間（逗號分隔）"].map((name,i)=>{
        const node=field(name,i===3?"text":"number",r[i]);
        node.control.oninput=()=>{r[i]=node.control.value;msg.textContent="尚未檢查變更。";};
        return node;
      });
      return h("div",{class:"rule"},nodes,button("刪除",()=>{rules.splice(index,1);msg.textContent="尚未檢查變更。";draw();},"link-btn"));
    }));
  }
  function save(){
    const ordered=[...rules].sort((a,b)=>Number(a[0])-Number(b[0]));
    let next=0;
    for(const [from,to,interval,times] of ordered){
      const a=Number(from),b=to===""?Infinity:Number(to);
      if(from===""||!Number.isInteger(a)||a<0||(to!==""&&!Number.isInteger(b))||b<a||!Number.isInteger(+interval)||+interval<1){
        msg.textContent="天數須為非負整數，間隔至少一天。";return;
      }
      const list=times.split(/[,，、]/).map(x=>x.trim());
      if(list.some(x=>!/^([01]\d|2[0-3]):[0-5]\d$/.test(x))||list.length!==new Set(list).size){
        msg.textContent="請用 HH:mm 填入不重複的時間。";return;
      }
      if(a!==next){msg.textContent=a<next?"規則天數重疊。":"規則之間有缺口。";return;}
      next=b+1;
    }
    if(next!==Infinity){msg.textContent="遠期規則有缺口，最後一段請留空上限。";return;}
    data.rules=ordered.map(r=>[...r]);
    msg.textContent="天數連續且無重疊，草稿已保留。尚未排程。";
  }
  draw();
  return h("div",{},note("以截止當日為第 0 天，區間含首尾。以下為第 07 章初始草稿，尚未套用。"),
    rows,actions(button("新增規則",()=>{rules.push(["","",1,"22:00"]);msg.textContent="";draw();}),
      button("恢復初始值",()=>{rules=defaults();draw();msg.textContent="初始值尚未儲存。";}),
      button("檢查並保留規則",save,"btn primary")),msg,
    proposal("frequency","適用範圍與例行確認",[["專題",projectChoices()],["任務"],["每週確認",["週日","週一","週二","週三","週四","週五","週六"]],["每週時間","time","21:00"],
      ["最後兩天確認","time","09:00"],["重要程度",["依風險","一般","重要","緊急"]],["調整需求與原因","textarea"]],
      {hint:"草稿優先序為任務、專題、全域。有效優先序與跨規則衝突須再次核驗。已驗收可減少追蹤。"}));
}
export function policyTab(tab){
  if(tab==="檔案權限")return files();
  if(tab==="外部授權")return externalGrants();
  if(tab==="自主執行")return h("div",{},note("核心安全限制不可停用。額外費用、外部傳輸和重大變更仍須核驗。"),
    proposal("autonomy","例行工作決策",[["適用專題",projectChoices()],["工作內容","textarea"],["執行方式",["需確認","可自主","禁止擅自執行"]],["例外與替代方案","textarea"]]));
  if(tab==="提醒頻率與重要程度")return tracking();
  if(tab==="通知方式")return h("div",{},note("LINE 僅限本人。已讀、已處理與工作紀錄分開。每次檢查不一定需要發送通知。"),
    ...["例行摘要","一般工作紀錄","重要預警","緊急例外"].map(event=>details(event,proposal("notify:"+event,event,
      [["管道",["網頁","LINE（本人）","網頁及 LINE","只保留紀錄"]],["頻率",["彙整","事件發生時","每日","每週"]],["自然語言偏好","textarea"]]))));
  return proposal("quiet","背景執行與安靜時段",[["背景檢查",["依授權排程","暫停一般排程"]],["安靜開始","time"],["安靜結束","time"],
    ["重大異常",["僅依已授權例外","延後非緊急通知"]],["其他需求","textarea"]],
    {hint:"支援跨午夜。背景檢查與通知獨立，若無獨立服務，休眠或關機時無法繼續。",
      validate:v=>!!v.安靜開始!==!!v.安靜結束||(v.安靜開始&&v.安靜開始===v.安靜結束)?"請設定不同的起迄時間。":""});
}
