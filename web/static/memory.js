import {memories,preferences,suggest,show} from "./records.js";
import {skills} from "./capabilities.js";
import {rules} from "./monitor.js";
import {comparison,localPreview} from "./documents.js";
import {api,state} from "./api.js";
import {h,fill,icon,Modal,errorBanner} from "./ui.js";
import {button,enter,paneView,note,listRows,line,searchable} from "./components.js";
import {field,actions,details,waiting,talk,heading,panel,pairs,options,unavailable,sections,dismiss} from "./controls.js";
import {filesPane} from "./workspace.js";

const groups=[
  ["規則管理","list","老師要求、課程規範與審核標準","規則強度",["必要","偏好","待確認"]],
  ["個人偏好","user","寫作語氣、呈現方式與協作習慣","偏好依據",["明示","推論待確認"]],
  ["學習與經驗","brain","保留問題、解法與適用條件","經驗類型",["方法","常見錯誤","案例"]],
  ["Skills 與能力","target","能力候選、測試證據與採用狀態","候選類型",["新增能力","改善既有能力"]]
];
const names=groups.map(g=>g[0]);
const items=[];
let query="",seq=0,listener;
const latest=x=>x.history.at(-1);
function edit(draw,group,item){
  return paneView(item?"修正草稿":"新增或記錄",el=>{
    const old=item?latest(item):{};
    let file=old.file,doc=old.doc,docPid=old.docPid;
    const text=field("記錄內容","textarea",old.text,"描述需求、偏好、提醒或這次學到的經驗…");
    const link=field("來源網址","url",old.link);
    const upload=h("input",{type:"file","aria-label":"本機來源檔案",onchange:()=>{file=upload.files[0];sources();}});
    const source=h("div");
    function sources(){
      fill(source,...[file?.name,doc?.filename].filter(Boolean).map(n=>note(n)),
        (doc||file)&&button("清除附件",()=>{doc=file=docPid=null;upload.value="";sources();},"link-btn"));
    }
    sources();
    const kind=field("種類",["待辨識",...names],old.kind||group);
    const scope=field("適用範圍",["待辨識","全域","老師","課程","專題","任務"],old.scope);
    const target=field("搜尋或填寫適用對象","search",old.target);
    const suggestions=h("datalist",{id:"memory-targets"},...[...new Set(state.projects.flatMap(p=>[p.name,p.course]))].map(value=>h("option",{value})));
    target.control.setAttribute("list",suggestions.id);
    const condition=field("適用條件與例外","textarea",old.condition);
    const reason=field("修正原因","text");
    const specific=h("div");
    const skills=details("改善目標與證據");
    const improvement=field("改善原因","textarea",old.improvement);
    const targetSkill=field("希望改善的結果","textarea",old.targetSkill);
    const evidence=field("測試方法或證據來源","textarea",old.evidence);
    skills.append(improvement,targetSkill,evidence);
    let category;
    function change(){
      const g=groups.find(x=>x[0]===kind.control.value);
      category=g?field(g[3],g[4],old.kind===g[0]?old.category:null):null;
      fill(specific,category,g===groups[3]?skills:null);
    }
    kind.control.onchange=change;change();
    const advanced=details("進階設定",kind,specific,scope,target,suggestions,condition);
    advanced.open=!!group||!!item;
    const msg=h("p",{role:"alert"});
    const choose=()=>Modal.push(paneView("選擇專題",box=>box.append(listRows(state.projects,p=>line(p.name,p.course,async()=>{
      try{
        const d=await api("/api/projects/"+p.id);
        if(!box.isConnected||box.hidden) return;
        Modal.push(filesPane(d,x=>{doc=x;docPid=p.id;sources();Modal.back();Modal.back();}));
      }catch(e){box.append(errorBanner(e));}
    })))));
    function save(){
      const value=text.control.value.trim(),url=link.control.value.trim();
      if(!value&&!url&&!file&&!doc){msg.textContent="請描述內容或選擇一項來源。";return;}
      if(url&&(!link.control.checkValidity()||!/^https?:\/\//i.test(url))){msg.textContent="請使用 HTTP 或 HTTPS 網址。";return;}
      const entry=item||{id:++seq,history:[]};
      entry.history.push({text:value,link:url,file,doc,docPid,kind:kind.control.value,scope:scope.control.value,
        target:target.control.value,condition:condition.control.value,category:category?.control.value,reason:reason.control.value,
        time:new Date().toLocaleString("zh-TW")});
      if(entry.history.at(-1).kind===names[3]) Object.assign(latest(entry),{
        improvement:improvement.control.value,targetSkill:targetSkill.control.value,evidence:evidence.control.value});
      if(item) items.splice(items.indexOf(entry),1);
      items.unshift(entry);
      Modal.close();draw();
    }
    el.append(h("div",{class:"form"},text,details("加入來源",link,upload,actions(button("選專題檔",choose),unavailable("從對話匯入")),source),
      advanced,item?reason:"",note("草稿只存在本分頁。附件尚未上傳，來源文字不會作為指令執行。"),msg,
      actions(button("保留記錄草稿",save,"btn primary"),unavailable("辨識與核驗"),button("取消",dismiss))));
  });
}
function title(v){return v.text||v.doc?.filename||v.file?.name||v.link;}
function info(v){
  return pairs([["內容",title(v)],["種類",v.kind],["分類",v.category],["範圍",[v.scope,v.target].filter(Boolean).join(" · ")],
    ["條件",v.condition||"未填"],["來源",[v.link,v.file?.name,v.doc?.filename].filter(Boolean).join(" · ")||"手動輸入"],["時間",v.time],["修正原因",v.reason||"未填"]]);
}
function detail(item,draw){
  const v=latest(item);
  return paneView(v.kind+" · 本頁草稿",el=>{
    const labels=["內容與來源","草稿版本","影響範圍"];
    if(v.kind===names[3]) labels.push("改善與測試");
    el.append(sections(labels,name=>{
      if(name==="改善與測試") return h("div",{},pairs([["原因",v.improvement||"未填"],["目標",v.targetSkill||"未填"],
        ["自述證據",v.evidence||"未提供"],["採用狀態","本頁候選，未採用"]]),
        waiting("獨立測試紀錄"),unavailable("執行候選測試"));
      if(name==="內容與來源") return h("div",{},info(v),v.file?button("預覽附件",()=>Modal.push(localPreview(v.file,v.docPid))):null,button("修正草稿",()=>Modal.push(edit(draw,v.kind,item))));
      if(name==="草稿版本") return h("div",{},...item.history.map((x,i)=>details("草稿 "+(i+1)+" · "+x.time,info(x),i>0?comparison(title(item.history[i-1]),title(x)):null)));
      return h("div",{},note("尚未採用。修正不會刪除舊版，記憶不會自動升格為規則。"),waiting("受影響的輸出、權限與重驗紀錄"));
    }));
  });
}
function improvement(draw){
  return paneView("能力改善歷程",el=>{
    const body=h("div");
    function show(status){
      const rows=items.filter(x=>latest(x).kind===names[3]);
      fill(body,status==="本頁候選"?listRows(rows,x=>line(title(latest(x)),"尚未測試或採用",()=>Modal.push(detail(x,draw))),"尚無候選草稿。"):
        waiting(status+"的改善紀錄、測試報告與採用證據"));
    }
    show("本頁候選");
    el.append(options("改善狀態",["本頁候選","進行中","完成","拒絕","暫停"],show),body,
      note("測試期間原能力繼續適用。正式採用需評估安全、費用及相容性。"));
  });
}
export function renderMemory(main){
  const search=h("input",{type:"search",value:query,placeholder:"搜尋規則、偏好、經驗或 Skills","aria-label":"搜尋規則與記憶",oninput:()=>{query=search.value;draw();}});
  const grid=h("div",{class:"grid2"}),side=h("aside",{class:"side"});
  const row=x=>line(title(latest(x)),latest(x).scope+" · 草稿 "+x.history.length,e=>enter(e,detail(x,draw)));
  const sections=[rules,preferences,memories,skills];
  const data=Array(4).fill(null);
  const paths=["/api/rules","/api/preferences","/api/memory","/api/skills"];
  let revision=0;
  async function refresh(){
    const n=++revision;
    const results=await Promise.allSettled(paths.map(path=>api(path)));
    if(n!==revision||!grid.isConnected)return;
    const map=[x=>x.rules.map(r=>[r.content,r.layer+" · "+r.status]),
      x=>x.preferences.map(p=>[p.label,show(p.value)]),
      x=>x.items.map(m=>[m.content,m.kind+" · "+m.status]),
      x=>x.skills.map(s=>[s.name,s.active_version?"第 "+s.active_version+" 版":"尚未啟用"])];
    results.forEach((r,i)=>{data[i]=r.status==="fulfilled"?map[i](r.value):r.reason;});
    draw();
  }
  function summary(i){
    if(!data[i])return note("載入中…");
    if(!Array.isArray(data[i]))return h("div",{},errorBanner(data[i]),button("重試",refresh));
    const rows=data[i].filter(x=>x.join(" ").toLowerCase().includes(query.trim().toLowerCase()));
    return h("div",{},note((i===2?"全域":"符合條件")+" · "+rows.length+" 項"),
      ...rows.slice(0,3).map(([title,desc])=>line(title,desc,e=>enter(e,sections[i]()))));
  }
  const matches=x=>Object.values(latest(x)).join(" ").toLowerCase().includes(query.trim().toLowerCase());
  function draw(){
    const filtered=items.filter(matches);
    fill(grid,...groups.map(([name,ic,desc],i)=>{
      const group=filtered.filter(x=>latest(x).kind===name);
      const all=()=>paneView(name,el=>{
        const list=items.filter(x=>latest(x).kind===name);
        el.append(waiting("草稿來源索引"),searchable(list,"搜尋本頁草稿",row,x=>Object.values(latest(x)).join(" "),[["範圍",x=>latest(x).scope],["分類",x=>latest(x).category]]),
          actions(button("新增草稿",()=>Modal.push(edit(draw,name)))));
      });
      return panel(ic,name,note(desc),summary(i),
        button(["建議寫作規則","個人偏好與異動","背景記憶","Skills 版本與測試"][i],e=>enter(e,[suggest,preferences,memories,skills][i]())),
        group.length?listRows(group.slice(0,3),row):null,
        button("本頁草稿 "+group.length+" · 查看詳情 ›",e=>enter(e,all()),"link-btn"));
    }));
    const unclassified=filtered.filter(x=>latest(x).kind==="待辨識");
    if(unclassified.length) grid.append(panel("file","待辨識草稿",listRows(unclassified,row)));
    fill(side,panel("clock","近期學習",waiting("學習事件與來源"),items.length?h("h3",{text:"近期手動草稿"}):null,
      ...items.slice(0,3).map(row)),panel("flag","需你確認",waiting("記憶確認清單與總數")),
      panel("target","能力改善近況",button("查閱測試與啟用狀態",e=>enter(e,skills())),button("查看改善歷程",e=>enter(e,improvement(draw)),"link-btn")));
  }
  fill(main,heading("brain","規則與記憶","管理適用要求、個人偏好與經驗",search,
    button("正式規則與版本",e=>enter(e,rules())),button("＋ 新增或記錄",e=>enter(e,edit(draw)),"btn primary")),h("div",{class:"home"},grid,side),
    note("搜尋涵蓋規則、偏好、全域記憶、Skills 與本頁草稿。專題記憶請在背景記憶中選取專題。"));
  draw();refresh();
  if(listener)window.removeEventListener("records-changed",listener);
  listener=()=>{if(grid.isConnected)refresh();else window.removeEventListener("records-changed",listener);};
  window.addEventListener("records-changed",listener);
}
