import {observations} from "./observations.js";
import {api,post} from "./api.js";
import {h,fill,Modal} from "./ui.js";
import {button,note,paneView,listRows} from "./components.js";
import {field,action} from "./actions.js";
import {row,fold} from "./records.js";
import {taskPane} from "./projects.js";

export const sourceTypes=["真實","控制","模擬","歷史","未知"];
function ratio(x){
  return x?.denominator>0&&Number.isFinite(x.value)?x.value+"%（"+x.numerator+"／"+x.denominator+"）":"資料不足";
}
function exclusions(items){
  return items.map(c=>h("section",{class:"edit-row"},
    row("排除項目",[c.goal,c.task,c.criterion].filter(Boolean)),
    ...(c.reasons||[]).map(r=>row(r.what+(r.id!=null?" #"+r.id:""),"來源為"+(r.source||"未知"))),
    !c.reasons?.length&&note(c.completion_source||"來源不符")));
}
export function achievement(x,goal){
  const excluded=x.excluded??x.excluded_completions??[];
  const mixed=x.status==="來源混合"||excluded.length>0||x.excluded_count>0;
  const eligible=x.status==="已計算"&&x.data_type==="真實"&&x.counts_as_real===true&&!mixed;
  const why=mixed?"來源混合，已排除來源不符的紀錄，不列入真實成效":x.status==="來源未知"?"來源尚未確認":
    x.status==="資料不足"?"沒有適用的分母":eligible?"符合後端來源條件，仍須核實執行環境":"不列入真實使用成效";
  return h("section",{class:"edit-row"},h("h3",{text:x.metric+(x===goal?"（目標層級補充）":"")}),
    row("來源與狀態",[x.data_type,x.status]),row("參考值",ratio(x)),note(why),
    x.source&&row("專題來源",[x.source.data_type,x.source.rev!=null&&"紀錄 #"+x.source.rev,x.source.reason].filter(Boolean)),
    excluded.length>0&&fold("排除原因 · "+excluded.length+" 項",...exclusions(excluded)),
    note(x.definition),row("限制",x.limits),x===goal?
      fold("階段目標對應",row("正式完成條件",x.completion_rule),row("未對應目標",x.unlinked_goals),
        ...x.goals.map(g=>h("section",{class:"edit-row"},row(g.code,g.achieved?"已達成":"未達成"),
          row("對應任務",g.tasks),row("有效完成",g.completed),row("需重新核驗",g.needs_recheck),row("來源不符",g.source_mismatch)))):
      fold("必要標準明細",...x.criteria.map(c=>row(c.task+" · "+(c.passed?"通過":"未通過"),c.criterion)),
        ...[["不適用",x.not_applicable],["無法判定",x.undetermined],["待正式完成",x.passed_but_not_formally_completed]]
          .map(([label,items])=>row(label,items.map(i=>i.task+" · "+i.criterion)))));
}
export function evaluation(pid,stage){
  return paneView("成效指標（初步）",async el=>{
    const [design,r]=await Promise.all([api("/api/evaluation/design"),api("/api/projects/"+pid+"/evaluation?stage="+encodeURIComponent(stage))]);
    if(design.definition_version!==r.design.definition_version)throw Error("指標定義已變更，請重新開啟。");
    const definition=k=>{
      const d=design.metrics[k];
      return [note(d.definition),row("分子",d.numerator),row("分母",d.denominator),row("來源",d.source),row("資料類型",d.data_types),row("限制",d.limits)];
    };
    const g=r.goal_achievement;
    el.append(note(stage+" · 必要標準與目標層級分開計算，均不取代工作量進度。"),
      note("事件依發生時的來源分類，變更專題來源不會回溯改列。第 8 版以前標為真實的事件歸入未知。隔離事件不算真實使用成效。歷史與控制資料分開核對。"),
      achievement(r.criteria_achievement,g),achievement(g,g),observations(pid,stage),
      fold("指標定義 "+design.definition_version,note(design.rules.join("。")),...definition("任務目標達成度")),
      h("h3",{text:"專題事件與控制實驗"}));
    for(const kind of sourceTypes){
      const rows=r.five[kind],det=r.detection_rate[kind];
      if(!rows)throw Error("缺少「"+kind+"」分類，請重新讀取。");
      el.append(h("section",{class:"edit-row","data-kind":kind},
        h("h3",{text:kind+"資料 · "+(kind==="真實"?"環境待核實，暫不列計":"暫不列計真實成效")}),
        !rows.some(x=>x.events)&&note("沒有資料。"),
        ...rows.map(x=>fold(x.name+" · "+ratio(x)+(x.metric==="檢查正確"?" · 漏報 "+(x.counts["漏報"]||0)+" 件":""),
          row("事件明細",x.counts),row("事件編號",x.event_ids),row("分子／分母",x.numerator+"／"+x.denominator),...definition(x.metric))),
        fold("目標達成度 · "+(kind===g.data_type?g.status:"此專題未歸入本組"),...definition("目標達成度")),
        fold("核驗偵錯率 · "+(kind==="控制"?ratio(det):"不適用"),...definition("核驗偵錯率"))));
    }
  });
}

export function pulls(d){
  return paneView("PR 與任務對應",el=>{
    const entries=new Set(),box=h("div"),out=h("div");
    function add(){
      if(entries.size>=100)return;
      const number=field("PR 編號"),title=field("PR 標題"),branch=field("分支名稱"),labels=field("標籤（頓號分隔）"),author=field("作者帳號（選填）");
      const read=()=>({number:Number(number.read()),title:title.read(),branch:branch.read(),
        labels:labels.read().split(/[、,，]/).map(s=>s.trim()).filter(Boolean),author:author.read()||null});
      const group=h("section",{class:"edit-row"},number,title,branch,labels,author,
        button("移除此筆",()=>{entries.delete(read);group.remove();fill(out);},"link-btn"));
      group.oninput=()=>fill(out);
      entries.add(read);box.append(group);fill(out);
    }
    add();
    el.append(note(d.name+" · "+d.stage+"。手動輸入，不連線 GitHub，也不會送審。標題、分支可含 T1，標籤可用 task:T1。"),
      box,button("增加 PR",add),action("檢查任務對應",async()=>{
        const values=()=>Array.from(entries,f=>f()),pulls=values();
        if(!pulls.length||pulls.some(x=>!Number.isSafeInteger(x.number)||x.number<1||x.labels.length>20))
          throw Error("請填寫正整數編號，每筆最多 20 個標籤。");
        const x=await post("/api/projects/"+d.id+"/github/pr-plan",{stage:d.stage,pulls});
        if(JSON.stringify(pulls)!==JSON.stringify(values()))return;
        fill(out,note("本機比對 · 未連線。"+x.note),
          h("h3",{text:"已對應"}),listRows(x.matched,m=>h("div",{},
            button("PR #"+m.number+" → "+m.code,()=>Modal.push(taskPane(m.task_id))),note(m.by+" · "+m.author))),
          h("h3",{text:"待釐清"}),listRows(x.unmatched,m=>row("PR #"+m.number,m.reason)));
        out.scrollIntoView({block:"nearest"});
      },"btn primary"),out);
  });
}
