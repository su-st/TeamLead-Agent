import {api,post} from "./api.js";
import {h,fill} from "./ui.js";
import {field,action} from "./actions.js";
import {fold,row} from "./records.js";
import {note,button} from "./components.js";

// Same workload, fixed observation window and scoring rubric within each pair.
const definitions=[
 ["使用者時間減少率","人工基準分鐘","輔助後人工分鐘","納入提示、補資料、核對、修正與確認，機器等待另計。以相同工作兩次計時，記錄順序效應","time"],
 ["人工介入次數","完成的工作數","人工修正或接管次數","依補充、修正、確認、操作分筆計數。每筆註明必要性及原因，安全確認不可略過","count"],
 ["重複工作率","可辨識的操作總次數","非必要重作次數","依工作紀錄去重，排除獨立核驗、必要重試與正式改版"],
 ["工作接續成功率","中斷後重啟案例數","免重述且狀態正確數","依中斷前工作、版本、權限及副作用比對，重複提交即失敗"],
 ["記憶檢索正確性","已標註查詢數","符合預期集合次數","固定記憶快照與標準答案，包含不應命中的查詢"],
 ["規則適用正確性","已標註情境數","正確套用或排除次數","用同課、跨課、例外及過期的人工答案比對"],
 ["Skills 使用正確性","獨立選用與執行案例數","正確選用且執行或正確略過數","依範圍與版本清單逐案核對，選用不代表品質"],
 ["能力改善成效","使用前得分","使用後得分","同一案例與模型參數，參考答案固定，盲評各 0 至 100 分。單案差異不代表普遍改進","pair"],
 ["問題復發率","曾修正且重新測試的案例數","同原因再次失敗數","同一問題每輪算一次，未重測不列分母"],
 ["資源使用效率","投入千 token","通過人工驗收件數","依用量與驗收紀錄計算件／投入單位。模型、工作與品質相當才比較，費用需註明幣別，不可混用單位","resource"]
];
export function observations(pid,stage){
  const names=definitions.map(d=>d[0]),metric=field("評估項目",names[0],names);
  const source=field("樣本來源","未知",["未知","控制","模擬","歷史","真實待核實"]);
  const key=field("案例代號"),proof=field("事件編號與比較基準"),inputs=h("div"),results=h("div");
  const records=[], measures=new WeakMap(), history=h("div");
  const path="/api/projects/"+pid+"/observations";
  let head=null;
  async function fingerprint(input){
    const bytes=new TextEncoder().encode(JSON.stringify(input));
    const hash=await crypto.subtle.digest("SHA-256",bytes);
    return Array.from(new Uint8Array(hash),v=>v.toString(16).padStart(2,"0")).join("");
  }
  async function refresh(){
    const r=await api(path+"?stage="+encodeURIComponent(stage));
    head=r;
    fill(history,h("h4",{text:"本階段已存 "+r.records.length+" 筆 · 版本 "+r.rev}),
      note("全專題累計事件，包含不同來源。重試不等於重工，確認不等於人工接管，呼叫數不代表費用。"),
      ...Object.entries(r.signals).map(([k,v])=>row(k,[String(v.count),v.last_id?"最近 #"+v.last_id:"無事件"])),
      ...r.records.slice().reverse().map(v=>fold(v.name+" · "+v.case.slice(0,10)+" · "+v.result,
        note([v.recorded,"自述 "+v.source,"專題分類 "+v.project_class,"來源版 "+(v.source_rev??"未知"),
          "環境 "+v.environment,v.flag].filter(Boolean).join(" · ")),
        row("基準／觀測",[String(v.x),String(v.y),v.unit].filter(Boolean)),
        note("證據指紋 "+v.proof),...Object.entries(v.signals).map(([k,x])=>row("記錄時"+k,String(x.count))))));
  }
  async function persist(){
    if(!head)throw Error("請先讀取已存紀錄，核對來源與版本。");
    if(!records.length)throw Error("請先加入一筆紀錄。");
    const rev=head.rev,source_rev=head.source_rev;
    const batch=await Promise.all(records.map(async r=>({
      ...measures.get(r),case:await fingerprint(r.case),proof:await fingerprint(r),source:r.source})));
    await post(path,{stage,rev,source_rev,records:batch});
    head=null;
    fill(history,note("已寫入，請重新讀取核對。"));
    await refresh();
  }
  let read;
  function change(){
    const [name,left,right,rule,mode]=definitions[metric.input.selectedIndex];
    const a=field(left),b=field(right);
    const extras={
      "人工介入次數":["介入類別及原因"],
      "記憶檢索正確性":["必要資訊漏取與錯誤來源"],
      "Skills 使用正確性":["漏用、誤用及執行證據"],
      "能力改善成效":["模型與 Skill 版本","參考答案與評分規準","使用前後輸出證據","時間、用量與費用對照","安全與維護差異"],
      "問題復發率":["原問題與新增問題區分"],
      "資源使用效率":["品質相當的驗收依據","同單位基準值"]
    };
    const extra=(extras[name]||[]).map(x=>field(x));
    if(mode==="count")extra.push(field("必要性","必要",["必要","不必要"]));
    const units=["千 token","模型呼叫","秒","費用（同幣別）"];
    if(mode==="resource"){
      const unit=field("投入單位",units[0],units);
      extra.push(unit,field("資源值來源","實際",["實際","估計"]));
      unit.input.onchange=()=>{a.firstChild.textContent="投入"+unit.read();a.input.setAttribute("aria-label","投入"+unit.read());a.input.value="";};
    }
    fill(inputs,note(rule),a,b,...extra);
    read=()=>{
      if(![key,proof,a,b,...extra].every(x=>x.read()))throw Error("請補齊案例、基準、數值與證據。");
      const x=Number(a.read()),y=Number(b.read()),pair=mode==="pair",fraction=!mode;
      if(![x,y].every(n=>Number.isFinite(n)&&n>=0)||(!pair&&!x)||pair&&Math.max(x,y)>100||
         fraction&&y>x||(!pair&&mode!=="time"&&(!Number.isSafeInteger(y)||mode!=="resource"&&!Number.isSafeInteger(x))))
        throw Error("請檢查分母、件數與評分範圍。");
      const value=pair?y-x:mode==="time"?100*(x-y)/x:fraction?100*y/x:y/x;
      if(!Number.isFinite(value))throw Error("數值超出範圍。");
      const inputUnit=mode==="resource"?extra[2].read():"";
      if(inputUnit==="模型呼叫"&&!Number.isSafeInteger(x))throw Error("呼叫次數須為整數。");
      const unit=pair?" 分差":mode==="count"?" 次／件":mode==="resource"?" 件／"+inputUnit:"%";
      const record={name,case:key.read(),source:source.read(),proof:proof.read(),rule,[a.input.getAttribute("aria-label")]:x,[right]:y,
        ...Object.fromEntries(extra.map(f=>[f.input.getAttribute("aria-label"),f.read()])),
        result:value.toFixed(2)+unit,recorded:new Date().toISOString()};
      measures.set(record,{metric:metric.input.selectedIndex,x,y,unit:inputUnit,flag:record["必要性"]||record["資源值來源"]||""});
      return record;
    };
  }
  metric.input.onchange=change;change();
  function render(){
    fill(results,...records.map((r,i)=>h("section",{class:"edit-row"},row(r.name+" · "+r.case,[r.source,r["必要性"],r["資源值來源"],r.result,r.proof].filter(Boolean)),
      button("移除此筆",()=>{records.splice(i,1);render();},"link-btn"))));
  }
  return fold("延伸指標 · 人工紀錄",note("本次草稿僅留在視窗。可另存數值、分類、案例及證據指紋，移除草稿不會刪除已存資料。請下載保留核對原件，不填個資或金鑰。每批最多 50 筆，每階段 500 筆。均不列入正式成效。"),
    metric,source,key,proof,inputs,action("計算並加入",()=>{
      const r=read();
      if(records.some(i=>i.name===r.name&&i.case===r.case&&i.source===r.source))throw Error("案例已存在，請先移除原紀錄。");
      records.push(r);render();key.input.value="";proof.input.value="";change();
    },"btn primary",false),results,action("下載本次紀錄",()=>{
      if(!records.length)throw Error("尚無紀錄。");
      const url=URL.createObjectURL(new Blob([JSON.stringify({schema:1,pid,stage,official:false,records},null,2)],{type:"application/json"}));
      h("a",{href:url,download:"observations.json"}).click();
      setTimeout(()=>URL.revokeObjectURL(url),5000);
    },"btn",false),action("讀取已存紀錄",refresh,"btn",false),action("保存本次數值",persist),history);
}
