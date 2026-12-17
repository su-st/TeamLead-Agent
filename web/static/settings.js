import {resourceTab} from "./station.js";
import {preferences} from "./records.js";
import {platforms as registry} from "./capabilities.js";
import {resources,maintenance} from "./monitor.js";
import {model,permissions} from "./access.js";
import {h,fill,icon,Modal} from "./ui.js";
import {button,enter,paneView,note,line} from "./components.js";
import {heading,panel,waiting,sections,talk} from "./controls.js";
import {servicesTab,platforms} from "./services.js";
import {policyTab} from "./policies.js";
import {maintenanceTab} from "./maintenance.js";

const groups=[
  ["模型與資源管理","brain","管理 AI 服務、額度、預算與本機資源",["模型服務","資源用量","資源策略","本機資源"]],
  ["外部平台與工具","link","連接服務、同步來源與管理工具",Object.keys(platforms)],
  ["權限與自主執行","shield","限制可用範圍，決定何時需要確認",["檔案權限","自主執行","外部授權"]],
  ["通知與執行偏好","bell","調整通知方式、追蹤規則與安靜時段",["通知方式","提醒頻率與重要程度","背景執行及安靜時段"]],
  ["資料與系統維護","database","管理備份、資料保留與健康監控",["備份、還原及資料移轉","隱私及資料保留","健康監控與異常復原"]]
];
export function settingsPane(index,initial){
  const [title,,,names]=groups[index];
  return paneView(title,el=>{
    if(!index)el.classList.add("resource-center");
    const build=name=>index===0?resourceTab(name):index===1?servicesTab(name):index===4?maintenanceTab(name):policyTab(name);
    el.append(...(index===0?[]:index===1?[button("平台技術審查與授權",()=>Modal.push(registry()))]:index===3?[button("個人偏好與異動",()=>Modal.push(preferences()))]:index===2?[button("管理授權",()=>Modal.push(permissions()))]:[]),sections(names,build,initial));
  });
}
export function renderSettings(main){
  const grid=h("div",{class:"grid2"});
  const search=h("input",{type:"search","aria-label":"搜尋設定",placeholder:"搜尋設定、工具或權限…",oninput:draw});
  function draw(){
    const q=search.value.trim().toLowerCase();
    const cards=groups.map(([title,ic,desc,names],i)=>{
      const tab=names.find(x=>[x,...(platforms[x]||[])].join(" ").toLowerCase().includes(q));
      if(!tab && ![title,desc].join(" ").toLowerCase().includes(q))return null;
      return h("button",{class:"tile panel"+(!i?" wide":""),onclick:e=>enter(e,settingsPane(i,tab))},
        icon(ic),h("span",{},h("strong",{text:title}),h("small",{text:desc}),
          h("em",{text:q&&tab?"查看與管理 · "+tab:"查看與管理 ›"})));
    }).filter(Boolean);
    fill(grid,...cards,!cards.length?note("沒有相符設定。"):null);
  }
  fill(main,heading("gear","Agent 設定與資源使用","管理服務、權限、資源與系統維護",search),
    h("div",{class:"home"},grid,h("aside",{class:"side"},
      panel("target","資源使用概況",button("模型資源紀錄",e=>enter(e,resources())),note("本月額外費用與付費授權未知。"),
        button("查看完整資源使用 ›",e=>enter(e,settingsPane(0,"資源用量")),"link-btn")),
      panel("flag","需你確認",waiting("設定確認清單與總數")),
      panel("database","系統維護近況",h("div",{"data-health":true}),button("維護與處理紀錄",e=>enter(e,maintenance())),
        line("查看健康與維護","查詢目前服務狀態",e=>enter(e,settingsPane(4,"健康監控與異常復原")))))));
  draw();
}
