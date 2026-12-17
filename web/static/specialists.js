import {api,post} from "./api.js";
import {h,fill} from "./ui.js";
import {button,enter,note,paneView,picker} from "./components.js";
import {action,confirmLink,field,jobStatus} from "./actions.js";

function opinions(url,row) {
  const panel=h("section"), votes=row.result?.votes||row.partial;
  if(!votes)return panel;
  panel.append(h("h4",{text:row.result?.summary||"未完成，僅供核對"}));
  votes.forEach((v,i)=>panel.append(h("section",{},
    h("strong",{text:(i?"乙":"甲")+" · "+v.model+" · "+v.verdict}),
    note("呼叫 #"+v.call+" · "+(v.verified?"原文吻合":"證據不完整，原判斷 "+v.reported)),
    h("p",{text:v.reason}),h("blockquote",{text:v.quote}))));
  if(row.decision?.length){
    const d=row.decision[0];
    panel.append(note(d.status),confirmLink(d.id,"審核"));
  }else if(row.result){
    const choice=field("仲裁意見","保留",["保留","採甲","採乙"]),reason=field("仲裁依據");
    const form=h("div",{},choice,reason,action("提出仲裁確認",async()=>{
      const r=await post(url+"/arbitrate",{jid:row.id,choice:choice.read(),reason:reason.read()});
      fill(form,confirmLink(r.confirmation_id,"審核"));
    }));
    panel.append(note("只記錄你的意見，不變更正式驗收。"),form);
  }
  return panel;
}

function discussionPanel(url,x) {
  const data=x.discussion;
  const panel=h("section",{},note("逐段核對原文。採用只記在本機，不把討論改列為課程文件。"));
  const fields=data.options.map(item=>{
    const input=h("input",{type:"checkbox",disabled:!item.position,checked:data.selected.includes(item.index)});
    const pos=item.position;
    panel.append(h("section",{class:"edit-row"},h("label",{},input,item.content),
      h("blockquote",{text:item.quote}),note(pos?"字元 "+(pos.start+1)+"–"+pos.end:"未唯一定位，不可採用")));
    return input;
  });
  const target=picker("影響起點",[["","未指定"],...data.targets],()=>{},data.anchor);
  const result=h("div");
  if(data.previous)panel.append(note("上一筆確認"),confirmLink(data.previous,"任務頁"));
  if(fields.length||data.previous)panel.append(note("影響起點 · 依跨階段連結、目標及前置關係列出待檢查項目。取消全部勾選可提議撤回。"),
    target,action("確認討論段落",async()=>{
      const indices=fields.flatMap((el,i)=>el.checked?[i]:[]);
      const change=await post(url+"/pick",{jid:x.id,token:data.token,indices,anchor:indices.length?target.value||null:null});
      fill(result,confirmLink(change.confirmation_id,"任務頁"));
    }),result);
  else panel.append(note("沒有可供核對的引文。"));
  return panel;
}

function evidencePanel(url,x){
  if(x.discussion)return discussionPanel(url,x);
  const r=x.result;
  if(!r)return null;
  if(r.issues)return h("section",{},note("僅核對本階段原文，未改動目標。逐字定位不代表語義成立。"),
    h("strong",{text:"提醒 "+r.issues.length+" 項 · 待定位 "+r.unresolved+" 項"}),
    ...r.issues.map(i=>h("section",{class:"edit-row"},h("h4",{text:i.kind+(i.located?" · 已定位":" · 需核對")}),
      ...Object.entries(i.fields).map(([k,v])=>h("p",{text:k+" · "+v})),
      ...i.evidence.map(v=>h("div",{},note(v.label),h("blockquote",{text:v.quote||"未提供引文"}),
        ...v.hits.map(m=>note(m.name+" #"+m.document_id+" · 字元 "+(m.start+1)+"–"+m.end)))))));
  if(r.candidates)return h("section",{},note("待確認 "+r.candidates.length+" 條 · 未採用 "+r.excluded+" 條"),
    ...r.candidates.map((v,index)=>{
      const saved=x.proposals?.[index],box=h("section",{class:"edit-row"},
        h("strong",{text:v.content}),h("blockquote",{text:v.quote}),note(v.ref+" · 字元 "+(v.offset+1)));
      if(saved)box.append(note(saved.status),confirmLink(saved.id,"任務頁"));
      else if(!x.outdated)box.append(action("提出專題規則",async()=>{
        const c=await post(url+"/learn",{jid:x.id,index});
        box.append(confirmLink(c.confirmation_id,"任務頁"));
        box.querySelector(".operation").hidden=true;
      }));
      return box;
    }));
  return h("div",{},...Object.entries(r).map(([k,v])=>h("section",{class:"edit-row"},
    h("strong",{text:k}),h("div",{class:"specialist-output",text:describe(v)}))));
}

function describe(v){
  if(Array.isArray(v))return v.length?v.map(describe).join(v.some(Array.isArray)?" → ":"、"):"無";
  if(v&&typeof v==="object")return Object.entries(v).map(([k,x])=>k+" · "+describe(x)).join("\n")||"無";
  return String(v??"");
}

function report(url,x){
  const heading=x.kind+" #"+x.id+" · "+x.status+(x.mock?" · 模擬":"");
  const meta=[x.stage,x.role,x.target&&"來源 #"+x.target,x.parent_job_id&&"上層工作 #"+x.parent_job_id];
  return h("details",{class:"fold"},h("summary",{text:heading}),note(meta.filter(Boolean).join(" · ")),
    button("工作狀態與取消",e=>enter(e,jobStatus(x.id))),
    x.outdated&&h("p",{role:"alert",text:"輸入已變更，這是歷史結果。請重新交辦。"}),
    x.kind==="版本交叉審查"?opinions(url,x):evidencePanel(url,x));
}

export function specialists(d,diagnostic=false){
  const url="/api/projects/"+d.id+"/specialists";
  return paneView("專業協作",async box=>{
    const groups=h("div");
    const data=await api(url), feed=h("div"),target=h("div"),status=h("div",{role:"status"});
    const choices={"版本交叉審查":data.versions};
    Object.assign(choices,{"題目檢查":null,"討論擷取":data.documents,
      "程式範本":data.tasks,"範例歸納":data.versions,"資源風險分析":null,"目標證據審查":null,"回饋歸納":null,"修訂歸納":data.revisions});
    let source;
    function select(){
      const items=choices[kind.value];
      source=items?.length?picker("協作來源",items.map(([id,n])=>[id,"#"+id+" · "+n]),()=>{}):null;
      fill(target,source||(items?note(kind.value==="修訂歸納"?"須有明確連結原稿的最新文字修改版。":"尚無相符來源。版本須為最新文字版，最多 24,000 字。"):note("使用本階段資料。")));
      submit.hidden=!!items&&!source;
    }
    const kind=picker("專業能力",Object.keys(choices).map(x=>[x,x]),select);
    function draw({items:rows,groups:handoffs}){
      fill(groups,...handoffs.map(x=>h("section",{},h("h4",{text:(data.mock?"模擬":"")+"委派彙整 · 回覆 #"+x.reply}),
        ...x.lines.map(note),...(x.pending||[]).map(id=>confirmLink(id,"任務頁")),(x.cancellable.length>0||x.pending?.length>0)&&action("停止此回覆的未完成工作",async()=>{
          const stopped=await post(url+"/cancel",{reply:x.reply});
          fill(status,note("已提出停止 "+stopped.requested.length+" 件，已完成部分仍保留。"));
          await refresh();
        }))));
      fill(feed,...(rows.length?rows.map(row=>report(url,row)):[note("尚無協作工作。")]));
    }
    async function refresh(){draw(await api(url));}
    const submit=action("交辦工作",async()=>{
      const job=await post(url,{stage:data.stage,kind:kind.value,target:source?Number(source.value):null});
      if(job.confirmation_id)fill(status,note("請核對外傳範圍與模型，核准才會排程。"),confirmLink(job.confirmation_id,"任務頁"));
      else fill(status,note("工作 #"+job.job_id+" 已登記，請更新結果。"));
      await refresh();
    },"btn primary");
    box.append(h("h3",{text:data.stage+" · "+(data.mock?"隔離演練":"受控委派")}),
      note(data.mock?"範本不會執行，歸納只提出候選，建議不會改動行程。":"僅在另獲授權後交辦。版本交叉審查直接排程雙審。控制專題已允許本機自主建議時，題目檢查與資源風險分析共用原額度。其餘委派仍須逐項授權。題目檢查只讀題目與說明。"),
      ...(diagnostic?[kind,target,submit,status]:[]),h("h3",{text:"最近 30 件工作"}),action("更新協作結果",refresh,"btn",false),groups,feed);
    select();
    draw(data);
  });
}
