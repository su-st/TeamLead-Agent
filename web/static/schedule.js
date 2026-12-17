import {coordination} from "./capabilities.js";
import {api,state} from "./api.js";
import {h,fill,icon,Modal,daysLeft,errorBanner} from "./ui.js";
import {button,tabs,paneView,enter,note,listRows,line,searchable} from "./components.js";
import {actions,field,checks,selected,heading,panel,pairs,options,waiting,details,unavailable,talk,dismiss} from "./controls.js";
import {taskPane} from "./projects.js";
import {settingsPane} from "./settings.js";

const pad=n=>String(n).padStart(2,"0");
const key=d=>[d.getFullYear(),pad(d.getMonth()+1),pad(d.getDate())].join("-");
const date=s=>new Date(s+"T12:00:00");
function plus(s,n){const d=date(s);d.setDate(d.getDate()+n);return key(d);}
const days=["日","一","二","三","四","五","六"];
const types=["正式截止","專題工作","私人行程","可用時間","其他行程"];
const cal={day:key(new Date()),mode:"月",project:"",kind:"",source:"",drafts:[],seq:0};
function edit(item){
  return paneView(item?"調整行程草稿":"新增行程",el=>{
    const data=item||{day:cal.day};
    const prompt=field("描述行程","textarea",data.prompt,"例如週五下午與組員討論期末報告，提前半小時提醒我");
    const title=field("標題","text",data.manualTitle);
    const day=field("日期","date",data.day);
    const start=field("開始","time",data.start),end=field("結束","time",data.end);
    const kind=field("類型",[...types.slice(1),"自訂"],data.custom?"自訂":data.kind||"其他行程");
    const custom=field("自訂類型","text",data.custom);
    const sync=()=>custom.hidden=kind.control.value!=="自訂";
    kind.control.onchange=sync;sync();
    const projects=checks("關聯專題（選填）",state.projects.map(p=>p.id+" · "+p.name),data.projects);
    const courses=checks("關聯課程（選填）",[...new Set(state.projects.map(p=>p.course).filter(Boolean))],data.courses);
    const priority=field("優先順序",["未指定","高","一般","低"],data.priority);
    const reminder=field("提醒","text",data.reminder,"例如提前 30 分鐘");
    const memo=field("備註","textarea",data.memo);
    const msg=h("p",{role:"alert"});
    const manual=details("手動補充與調整",title,h("div",{class:"grid2"},start,end,kind,custom,priority,reminder),projects,courses,memo);
    manual.open=!!item;
    function save(){
      const text=prompt.control.value.trim(),name=title.control.value.trim();
      const from=start.control.value,to=end.control.value;
      const label=kind.control.value==="自訂"?custom.control.value.trim():"";
      if(!day.control.value||!(text||name)) {msg.textContent="請填日期，並描述行程或填寫標題。";return;}
      if(to&&(!from||from>=to)){msg.textContent="結束時間須晚於同日開始時間。";return;}
      if(kind.control.value==="自訂"&&(!label||types.includes(label))){msg.textContent="請填寫與原有類型不同的名稱。";return;}
      const links=selected(projects);
      Object.assign(data,{title:name||text,manualTitle:name,prompt:text,day:day.control.value,start:from,end:to,kind:label||kind.control.value,
        custom:label,priority:priority.control.value,reminder:reminder.control.value,memo:memo.control.value,
        projects:links,courses:selected(courses),ids:links.map(x=>x.split(" ")[0]),source:"本頁草稿"});
      if(!item){data.id="draft-"+(++cal.seq);cal.drafts.push(data);}
      Object.assign(cal,{day:data.day,kind:"",project:"",source:""});
      Modal.close();cal.draw();
    }
    el.append(h("div",{class:"form"},prompt,day,manual,note("文字尚未解析。未填時間會保留為時間未定，草稿不會發出提醒。"),
      msg,actions(button("保留行程草稿",save,"btn primary"),unavailable("分析並建立"),button("取消",dismiss))));
  });
}
function itemView(x){
  return paneView(x.title,el=>{
    el.append(pairs([["時間",x.day+" · "+when(x)],["類型",x.kind],["來源",x.source],
      ["關聯",[...(x.projects||[]),...(x.courses||[])].join("、")||"未指定"],["優先",x.priority||"未指定"],
      ["提醒",x.reminder||"未設定"],["備註",x.memo||"—"]]));
    if(x.source==="本頁草稿"){
      el.append(actions(button("調整草稿",()=>Modal.push(edit(x))),button("移除草稿",()=>{
        cal.drafts=cal.drafts.filter(y=>y!==x);Modal.close();cal.draw();
      })),note("移除只影響此分頁內的草稿。"));
    } else {
      el.append(x.tid?button("開啟任務",()=>Modal.push(taskPane(x.tid))):
        h("a",{class:"btn",href:"#/project/"+x.ids[0]},"開啟專題"),
        note("此日期來自專題資料。另排工作不會修改原截止日。"),button("另排工作",()=>Modal.push(edit())));
    }
    if(x.tid)el.append(talk(x.title,{event_id:x.id,task_id:x.tid,date:x.day},x.ids.length===1?x.ids[0]:null));
  });
}
function when(x){return x.start?x.start+(x.end?" – "+x.end:""):"時間未定";}
const row=x=>line(x.title,[x.day,when(x),x.kind,x.source].join(" · "),e=>enter(e,itemView(x)));
function sourcesPane(){
  return paneView("行事曆來源",el=>{
    el.append(pairs([["專題資料","專題截止與任務期限 · 唯讀"],["本頁草稿","重新整理後清除"]]),
      waiting("已授權來源、最近同步、失效與衝突紀錄"),
      note("外部來源預設唯讀。私人時段可規劃僅分享忙碌，寫入需另外授權。"),
      actions(button("管理行事曆連接",()=>Modal.push(settingsPane(1,"行事曆"))),unavailable("立即同步")));
  });
}
export async function renderSchedule(main,ticket){
  const entries=[],failed=[];
  for(let i=0;i<state.projects.length;i+=4){
    const slice=state.projects.slice(i,i+4);
    const results=await Promise.allSettled(slice.map(p=>api("/api/projects/"+p.id)));
    if(!ticket()) return;
    results.forEach((result,j)=>{
      const p=slice[j],base={done:p.completed,ids:[String(p.id)],projects:[p.name]};
      if(p.deadline) entries.push({...base,id:"p"+p.id,title:p.name,source:"專題截止",day:p.deadline,kind:"正式截止"});
      if(result.status==="rejected") {failed.push(p.name);return;}
      for(const t of result.value.tasks) if(t.due) entries.push({...base,id:"t"+t.id,tid:t.id,title:t.name,
        source:"任務期限",day:t.due,kind:"專題工作",done:p.completed||t.state==="已完成"});
    });
  }
  let remote;
  try{
    remote=await api("/api/schedule");
    if(!ticket())return;
    const outside=entries.filter(x=>x.day<remote.from||x.day>remote.to);
    const mapped=remote.items.map((x,i)=>({id:"scheduled"+i,day:x.date,tid:x.task_id,ids:[String(x.project_id)],projects:[x.course],
      source:x.source,kind:x.task_id?"專題工作":"正式截止",title:x.course+" · "+x.title,done:false}));
    entries.splice(0,entries.length,...outside,...mapped);
  }catch(e){failed.push("21 天時程 · "+e.message);}
  function draw(){
    const all=[...entries,...cal.drafts].sort((a,b)=>(a.day+(a.start||"99")).localeCompare(b.day+(b.start||"99")));
    if(!all.some(x=>x.kind===cal.kind)&&!types.includes(cal.kind)) cal.kind="";
    const filtered=all.filter(x=>(!cal.project||x.ids.includes(cal.project))&&(!cal.kind||cal.kind===x.kind)&&(!cal.source||x.source===cal.source));
    const d=date(cal.day),week=cal.mode==="週",first=week?cal.day:key(new Date(d.getFullYear(),d.getMonth(),1));
    const origin=plus(first,-date(first).getDay());
    const count=week?7:Math.ceil((date(first).getDay()+new Date(d.getFullYear(),d.getMonth()+1,0).getDate())/7)*7;
    const grid=h("div",{class:"month"+(week?" week":"")},...days.map(x=>h("strong",{text:x})));
    function pick(s){cal.day=s;draw();}
    for(let i=0;i<count;i++){
      const s=plus(origin,i),cell=date(s),items=filtered.filter(x=>x.day===s);
      const b=h("button",{class:"day"+(!week&&cell.getMonth()!==d.getMonth()?" dim":""),
        "aria-label":s+"，"+items.length+" 項","aria-pressed":String(s===cal.day),"aria-current":s===key(new Date())?"date":null,onclick:()=>pick(s)},
        h("b",{text:week?s.slice(5):cell.getDate()}),
        ...items.slice(0,2).map(x=>h("span",{class:"kind"+types.indexOf(x.kind),title:x.title,text:(x.start?x.start+" ":"")+x.title})),
        items.length>2?h("small",{text:"+"+(items.length-2)}):null);
      grid.append(b);
    }
    const move=n=>{
      if(week) return pick(plus(cal.day,n*7));
      const target=new Date(d.getFullYear(),d.getMonth()+n,1);
      target.setDate(Math.min(d.getDate(),new Date(target.getFullYear(),target.getMonth()+1,0).getDate()));
      pick(key(target));
    };
    const selector=(label,k,values)=>options(label,[["",label],...values],v=>{cal[k]=v;draw();},cal[k]);
    const today=filtered.filter(x=>x.day===cal.day);
    const upcoming=filtered.filter(x=>daysLeft(x.day)>=0&&!x.done&&x.kind!=="可用時間");
    const conflicts=[];
    for(const [i,x] of filtered.entries()) if(x.start&&x.end&&x.kind!=="可用時間"){
      for(const y of filtered.slice(i+1)) if(y.day===x.day&&y.start&&y.end&&y.kind!=="可用時間"&&y.start<x.end&&x.start<y.end) conflicts.push([x,y]);
    }
    const full=(title,items)=>paneView(title,el=>el.append(searchable(items,"搜尋行程",row,x=>x.title+" "+x.day,[["類型",x=>x.kind]])));
    fill(main,heading("calendar","我的時程","專題期限與本頁安排",
      button("行事曆來源",e=>enter(e,sourcesPane())),button("＋ 新增行程",e=>enter(e,edit()),"btn primary")),
      failed.length?h("div",{class:"banner bad",text:"任務載入失敗："+failed.join("、")}):null,
      h("div",{class:"home"},h("section",{class:"panel block calendar"},
        h("div",{class:"calendar-head"},button("‹",()=>move(-1)),h("h2",{text:week?origin+" 至 "+plus(origin,6):d.getFullYear()+" 年 "+(d.getMonth()+1)+" 月"}),
          button("›",()=>move(1)),button("今天",()=>pick(key(new Date()))),
          tabs(["月","週"],cal.mode,v=>{cal.mode=v;draw();})),
        h("div",{class:"toolbar"},selector("全部專題","project",state.projects.map(p=>[String(p.id),p.name])),
          selector("全部類型","kind",[...new Set([...types,...all.map(x=>x.kind)])]),
          selector("全部來源","source",[...new Set(["專題截止","任務期限","本頁草稿",...all.map(x=>x.source)])])),
        grid,h("div",{class:"legend"},...types.map((t,i)=>h("span",{class:"kind"+i,text:t})))),
      h("aside",{class:"side"},panel("calendar",cal.day.slice(5)+" 行程（"+today.length+"）",
        listRows(today.slice(0,4),row,"目前來源沒有這天的行程，空白不表示有空。"),
        today.length>4&&button("查看當日完整行程",e=>enter(e,full(cal.day,today)))),
        panel("clock","近期工作安排",remote&&note(remote.from+" 至 "+remote.to+" · "+remote.note),listRows(upcoming.slice(0,4),row,"目前範圍沒有近期安排。"),
          upcoming.length>4&&button("查看全部安排",e=>enter(e,full("近期工作安排",upcoming)),"link-btn")),
        panel("target","Agent 時程分析",button("跨課程協調",e=>enter(e,coordination())),waiting("個人負荷評估"),
          note("本機檢查僅比較已選來源中有起迄的時段。重疊 "+conflicts.length+" 組。"),
          ...conflicts.map(([x,y])=>line(x.title+" ↔ "+y.title,x.day,e=>enter(e,full("重疊時段",[x,y])))),
          talk(cal.day+" 時程調整",{day:cal.day})))));
  }
  cal.draw=draw;draw();
}
