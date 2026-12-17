import {specialists} from "./specialists.js";
import {action} from "./actions.js";
import {api,state,writeBlock} from "./api.js";
import {verifyStatus} from "./app.js";
import {h,fill,Modal} from "./ui.js";
import {button,paneView,note,line} from "./components.js";
import {actions,proposal,talk,field,waiting,details,unavailable,projectChoices,pairs,sections} from "./controls.js";
import {agentPane} from "./assistant.js";

const health=["各 Agent","排程及佇列","資料庫及檔案","模型與外部連接","獨立監控服務"];
function checkPanel(index){
  const body=h("div");
  function draw(){
    const s=state.live;
    fill(body,h("div",{"data-health":true}),
      writeBlock()?null:h("div",{"data-live-details":true},pairs([["來源","本機 /api/status"],["結構版本",s.schema+"（最新 "+s.latest+"）"],["維護",s.maintenance||"未在維護中"]])),
      note("目前僅能重新查詢服務及資料庫版本。檔案完整性、工作健康及監控歷史待串接。"));
  }
  draw();
  return h("div",{},body,actions(button("重新查詢服務狀態",async()=>{await verifyStatus();draw();}),unavailable(index==null?"立即全面檢查":"立即檢查此項目")));
}
function healthView(){
  const project=h("select",{"aria-label":"診斷專題"},h("option",{value:"",text:"請選擇專題"}),
    ...state.projects.map(p=>h("option",{value:p.id,text:p.name})));
  return h("div",{},checkPanel(),
    details("專業協作診斷",project,action("開啟協作診斷",async()=>{
      if(!project.value)throw Error("請先選擇專題。");
      Modal.push(specialists(await api("/api/projects/"+project.value),true));
    },"btn",false)),
    ...health.map((name,i)=>line(name,i===2?"可查詢結構版本":"健康狀態未知",()=>Modal.push(paneView(name,el=>{
      el.append(checkPanel(i));
      if(i===0)api("/api/agents/status").then(x=>el.prepend(...x.roles.map(r=>line(r.role.replace("Agent"," Agent"),r.health+" · "+r.activity+" · 查詢 "+r.last_checked,()=>Modal.push(agentPane(r.role)))))).catch(e=>el.prepend(note(e.message)));

    })))),
    details("異常與復原",field("篩選狀態",["全部","待介入","復原中","已復原"]),waiting("異常與復原事件")),
    details("監控策略",proposal("monitor","非核心監控偏好",[["檢查項目",health],["檢查條件","textarea"],["異常通知",["重大異常","彙整一般事件"]]],
      {hint:"核心監控不可停用。獨立監控需電腦與服務持續運行。"})),
    details("診斷日誌",field("搜尋日誌","search"),field("類型",health),waiting("授權的診斷日誌")));
}
function backup(){
  return h("div",{},actions(unavailable("立即備份")),
    sections(["備份紀錄與還原","資料移轉","備份策略"],tab=>{
      if(tab==="備份策略")return proposal("backup","一般備份策略",[["觸發條件",["每日有變更及重大操作前","重大操作前及自訂時間"]],["保留天數","number","14"],
        ["每日備份最低份數","number","3"],["特殊保留條件","textarea"]],{hint:"初始規劃值，重要備份另處理。保留條件衝突需審查。",
          validate:v=>[v.保留天數,v.每日備份最低份數].some(x=>!Number.isInteger(+x)||+x<1)?"請使用正整數。":""});
      if(tab==="資料移轉")return proposal("transfer","移轉計畫",[["範圍",projectChoices()],["方向",["匯出移轉包","檢查移入資料"]],["相容性需求","textarea"]],
        {hint:"排除秘密與憑證，移轉前後須驗證資料關聯並重新授權。",action:"執行移轉"});
      return h("div",{},field("備份種類",["全部","每日","重大操作前","手動","還原前快照"]),field("驗證狀態",["全部","完整性異常","待還原驗證","已通過還原驗證"]),
        waiting("備份時間、容量、清單、相容性與還原測試紀錄"),
        details("檢視還原條件",note("完整性與還原測試分開驗證。異常備份禁止直接還原。"),
          proposal("restore","還原範圍草稿",[["方式",["完整還原","可安全部分還原"]],["範圍與保留需求","textarea"]],
            {hint:"須先取得差異、受影響工作及可能損失，再確認、建立快照、暫停相關工作並於還原後核驗。",action:"預覽還原差異"})));
    }));
}
export function maintenanceTab(name){
  if(name.startsWith("健康")) return healthView();
  if(name.startsWith("備份")) return backup();
  return h("div",{},proposal("privacy","資料保留方案",[["適用專題",projectChoices()],["資料來源",["個人資料","專題文件","成員成果","討論紀錄"]],
    ["保留至","date"],["到期處理",["重新評估","去識別","刪除"]],["需保留的內容","textarea"]],
    {action:"預覽影響",hint:"先追蹤原始資料、索引、快取、備份與依賴。不可逆操作須獨立確認。"}),
    details("外部傳輸與去識別紀錄",field("類型",["全部","外部傳輸","去識別","刪除"]),waiting("來源與實際處理紀錄")));
}
