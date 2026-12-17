import {h} from "./ui.js";
import {note} from "./components.js";

const line=s=>h("div",{class:"preserve",text:s});
function tableEvidence(data){
  const rows=[];
  for(const t of data.tables||[]){
    rows.push(h("h4",{text:t.table+" · "+t.result}));
    for(const c of t.checks||[]){
      rows.push(line((c.ok?"符合":"未通過")+" · "+c.column+"／"+c.row+" · 第 "+c.rows.join("、")+" 列合計 "+c.expected+"，文件為 "+c.got+(c.unit||"")));
    }
    for(const why of t.uncheckable||[])rows.push(line("無法核驗 · "+why));
  }
  if(data.compared!=null)rows.push(line("可唯一對照 "+data.compared+" 格"));
  for(const c of data.matched||[])rows.push(line("相符 · "+c.row+"／"+c.column+" · "+c.a.join("、")+" ↔ "+c.b.join("、")));
  for(const c of data.conflicts||[])rows.push(line("不一致 · "+c.row+"／"+c.column+" · "+c.a.join("、")+" ↔ "+c.b.join("、")));
  for(const why of data.uncheckable||[])rows.push(line("無法核驗 · "+why));
  return rows;
}
export function evidence(data){
  if(typeof data==="string"){
    try{data=JSON.parse(data);}catch{return line(data);}
  }
  if(!data||typeof data!=="object"||!data.summary)return line(JSON.stringify(data??""));
  const table=data.tables||data.compared!=null||data.check==="跨文件表格一致性";
  if(!table)return line(JSON.stringify(data,null,2));
  return h("div",{},note(data.summary),...tableEvidence(data));
}
export function checkCard(x){
  return h("section",{class:"edit-row"},h("strong",{text:x.check+" · "+x.result}),
    x.tables||x.compared!=null?evidence(x):note(x.summary));
}
