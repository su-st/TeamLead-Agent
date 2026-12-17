import {api,post} from "./api.js";
import {h,fill} from "./ui.js";
import {field,action,confirmLink} from "./actions.js";
import {fold,row,propose} from "./records.js";
import {note,picker} from "./components.js";

// Ordered line diff. Keep repeated clauses and avoid guessing semantic equivalence.
function diff(a,b){
  const x=a.split("\n"),y=b.split("\n");
  if(x.length>500||y.length>500)throw Error("請依章節分次比對，每次最多 500 行。");
  const n=x.length,m=y.length,r=Array.from({length:n+1},()=>new Uint16Array(m+1));
  for(let i=n-1;i>=0;i--)for(let j=m-1;j>=0;j--)
    r[i][j]=x[i]===y[j]?r[i+1][j+1]+1:Math.max(r[i+1][j],r[i][j+1]);
  const lines=[];
  let i=0,j=0;
  while(i<n||j<m){
    if(i<n&&j<m&&x[i]===y[j]){i++;j++;}
    else if(j===m||i<n&&r[i+1][j]>=r[i][j+1])lines.push(["原第 "+(i+1)+" 行移除",x[i++]]);
    else lines.push(["新第 "+(j+1)+" 行加入",y[j++]]);
  }
  return lines;
}
export function impact(d){
  const source=field("原版與新版的正式出處"),a=field("原要求"),b=field("新要求"),box=h("section");
  const path="/api/projects/"+d.id+"/requirement-changes";
  const history=h("div");
  let seq=0,readId=0;
  async function reload(before=null){
    const id=++readId;
    const x=await api(path+(before?"?before="+before:""));
    if(id!==readId)return;
    const entries=x.items.map(i=>fold("#"+i.id+" · "+i.status+" · 文件 "+i.old.id+" → "+i.new.id,
      ...[i.old,i.new].map(f=>row(f.stage+" #"+f.id,f.fingerprint)),
      ...Object.entries(i.judgments).map(([k,v])=>row(i.versions[k][0]+" "+k+" v"+i.versions[k][1],v)),
      note([i.at,i.reason].filter(Boolean).join(" · ")),confirmLink(i.id)));
    fill(history,entries.length?note("僅已執行項目為正式登記。歷史不代表現行要求。"):note("尚無影響判斷。"),
      ...entries,x.before&&action("更早判斷",()=>reload(x.before),"link-btn",false));
  }
  function showAnalysis(x,params,id){
    const selected={};
    const fields=x.nodes.map(n=>{
      const label=n.stage+" "+n.key+" · "+n.label;
      const control=picker("影響判斷 "+n.key,[["","尚未判讀"],...["需調整","不影響","待釐清"].map(k=>[k,k])],value=>{
        if(value)selected[n.key]=value;else delete selected[n.key];
      });
      return h("section",{class:"edit-row"},row(label+" v"+n.version,n.reasons.join("、")||"無直接線索，不能排除影響"),
        ...n.links.map(([origin,why])=>note(why+" · "+origin)),
        ...n.criteria.map(c=>row("驗收標準",c)),...n.outputs.map(o=>row("成果",o.name+" · "+(o.version||0)+" 版")),
        h("label",{class:"edit-field"},"人工影響判斷",control));
    });
    box.append(h("h3",{text:"要求版本與跨階段關聯"}),note("本機只偵測數量、期限、義務及形式等線索，未判定完整語義。請核對兩版出處與適用階段。"),
      ...[x.old,x.new].map(f=>row(f.stage+" #"+f.id,f.fingerprint)),
      ...x.changes.map(c=>row("舊行 "+(c.old_lines?.join("–")||"無")+" → 新行 "+(c.new_lines?.join("–")||"無"),[...c.signals,...c.interpretation].join("、"))),
      ...fields,fields.length?propose("提出影響判斷確認",path+"/propose",()=>{
        if(id!==seq)throw Error("請重新分析。");
        if(!Object.keys(selected).length)throw Error("請先選擇至少一項人工判斷。");
        return {...params,token:x.token,judgments:selected};
      },()=>reload().catch(()=>fill(history,note("歷程更新失敗，請重新查詢。")))):note("目前沒有可關聯項目。"));
  }
  const reset=()=>{seq++;fill(box);};
  for(const f of [source,a,b])f.input.oninput=reset;
  for(const f of [a,b])f.input.rows=4;
  const eligible=doc=>!doc.problem&&doc.types.length&&
    doc.types.every(type=>["作業要求","評分標準","範本","老師回饋"].includes(type));
  const docs=d.documents.filter(eligible).map(doc=>({...doc,stage:d.stage}));
  const choices=[["","請選擇"],...docs.map(doc=>[doc.id,"#"+doc.id+" "+doc.filename+" · "+doc.uploaded_at])];
  const old=picker("原版文件",choices,reset),next=picker("新版文件",choices,reset);
  const manual=h("div",{},source,a,b);
  const selected=h("div",{hidden:true},note("預設本階段，另可加入另一階段。請自行核對兩版的正式出處與先後順序。"),
    action("加入另一階段的課程文件",async()=>{
      const stage=d.stage==="期中"?"期末":"期中";
      const other=await api("/api/projects/"+d.id+"?stage="+encodeURIComponent(stage));
      if(other.id!==d.id||other.stage!==stage)throw Error("另一階段資料尚不可用。");
      const matches=other.documents.filter(eligible);
      if(!matches.length)throw Error("另一階段沒有可用的課程文件。");
      for(const doc of matches){
        if(docs.some(x=>x.id===doc.id))continue;
        docs.push({...doc,stage});
        for(const select of [old,next])select.append(h("option",{value:doc.id,text:stage+" #"+doc.id+" "+doc.filename}));
      }
    },"link-btn",false),
    h("label",{class:"edit-field"},"原版文件",old),h("label",{class:"edit-field"},"新版文件",next));
  const mode=picker("要求來源",[["manual","手動輸入"],["documents","課程文件"]],value=>{
    manual.hidden=value!=="manual";
    selected.hidden=!manual.hidden;
    reset();
  });
  async function readDoc(value){
    const key=Number(value);
    if(!docs.some(doc=>doc.id===key))throw Error("請指定此階段的文件。");
    const doc=await api("/api/documents/"+key);
    if(doc.document_id!==key||doc.project_id!==d.id||doc.stage!==docs.find(x=>x.id===key).stage||!doc.authorization?.course_material)
      throw Error("文件來源或適用範圍已變更，請重新開啟。");
    if(doc.truncated||!doc.preview?.trim()||[...doc.preview].length!==doc.text_chars)
      throw Error("文件 #"+key+" 沒有完整預覽。請改用手動輸入，逐節核對原文。");
    return doc;
  }
  return fold("比對正式要求與影響",note("一行一條。手動文字僅在本頁分析。課程文件可提出影響判斷，確認後保留歷程，不改動正式驗收。"),
    h("label",{class:"edit-field"},"要求來源",mode),manual,selected,action("分析差異",async()=>{
      const id=++seq;
      fill(box);
      let [origin,left,right]=[source,a,b].map(f=>f.read());
      if(mode.value==="documents"){
        if(!old.value||!next.value||old.value===next.value)return fill(box,note("請選擇兩份不同的文件。"));
        let pair;
        try{pair=await Promise.all([old.value,next.value].map(readDoc));}
        catch(error){if(id===seq)fill(box,note(error.message));return;}
        if(id!==seq)return;
        origin=pair.map(doc=>"#"+doc.document_id+" "+doc.file_name+" · "+doc.uploaded_at+
          (doc.sha256?" · "+doc.sha256.slice(0,12):" · 未提供雜湊")).join(" → ");
        [left,right]=pair.map(doc=>doc.preview.replace(/\r\n?/g,"\n"));
      }
      if(![origin,left,right].every(Boolean))throw Error("請提供出處及兩版要求。");
      const changes=diff(left,right);
      if(!changes.length)return fill(box,note(origin),note("擷取文字相同，請另查格式與圖表。"));
      const direct=text=>Boolean(text?.trim()&&changes.some(([,line])=>line.includes(text.trim())));
      let latest;
      try{latest=await api("/api/projects/"+d.id+"?stage="+encodeURIComponent(d.stage));}
      catch(error){if(id===seq)fill(box,note(error.message));return;}
      if(id!==seq)return;
      if(latest.id!==d.id||latest.stage!==d.stage)throw Error("專題階段已變更，請重新開啟。");
      const goals=new Set(latest.goals.filter(g=>direct(g.item)||direct(g.criteria)).map(g=>g.code));
      fill(box,note(origin),...changes.map(([k,v])=>row(k,v||"空行")),
        note("依完整名稱及目標關聯列出候選。未命中仍須人工核對。僅涵蓋本階段已載入清單。"),
        ...latest.goals.map(g=>row(g.code+" · "+g.item,goals.has(g.code)?"條文明列":"待判讀")));
      let failed=0;
      for(const task of latest.tasks){
        if(id!==seq)return;
        try{
          const t=await api("/api/tasks/"+task.id);
          if(id!==seq)return;
          if(t.project_id!==d.id||t.id!==task.id||t.code!==task.code||t.name!==task.name)throw Error("任務範圍已變更");
          const refs=t.goals.filter(g=>g.confirmed&&goals.has(g.code)&&latest.goals.some(x=>x.code===g.code&&x.item===g.item)).map(g=>g.code);
          const criteria=t.criteria.filter(c=>direct(c.content));
          const reason=direct(task.name)?"條文明列":criteria.length?"驗收標準命中":refs.length?"關聯目標 "+refs.join("、"):"待判讀";
          box.append(row(task.name,reason),...criteria.map(c=>row("涉及驗收標準",c.content)),...t.outputs.map(o=>row("成果 "+o.name+" · "+o.versions+" 版",direct(o.name)?"條文明列":reason)));
        }catch{
          failed++;
          if(id===seq)box.append(note(task.name+" 的關聯與成果讀取失敗，請重新分析。"));
        }
      }
      if(id===seq)box.append(note("已讀取 "+(latest.tasks.length-failed)+"／"+latest.tasks.length+" 筆任務，仍須人工確認。"));
      if(id===seq&&mode.value==="documents"){
        const params={old:Number(old.value),new:Number(next.value)};
        const data=await post(path+"/preview",params);
        if(id===seq)showAnalysis(data,params,id);
      }
    },"btn",false),box,action("查詢影響判斷歷程",()=>reload(),"link-btn",false),history);
}
