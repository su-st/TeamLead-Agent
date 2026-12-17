import {checkCard,evidence} from "./checks.js";
import {literature} from "./capabilities.js";
import {api,post} from "./api.js";
import {h,fill,Modal,errorBanner} from "./ui.js";
import {button,note,paneView,listRows,picker} from "./components.js";
import {action,field} from "./actions.js";
import {jobPane} from "./review.js";
import {words} from "./stage.js";
const endpoint=id=>"/api/versions/"+id;
const text=(v,tag="div")=>h(tag,{class:"preserve",text:v});
function jobs(ids){
  return h("div",{class:"actions"},...ids.map(j=>button("重新審核 #"+j,()=>Modal.push(jobPane(j)))));
}
export function revision(id){
  return paneView("修訂明細",async el=>{
    const x=await api("/api/revisions/"+id);
    el.append(h("h3",{text:x.method+" · #"+x.from_version_id+" → #"+x.to_version_id}),
      note(x.note),note("修改副本會重新送審，不代表已驗收。Word 請在「校閱」逐項接受或拒絕。"),
      jobs(x.job_ids),...x.items.map(r=>h("section",{class:"edit-row"},
        h("strong",{text:r.method+" · "+r.status}),note(r.reason||r.basis),text(r.original,"del"),text(r.revised,"ins"))),
      ...(x.tracked_changes||[]).map(r=>note(r.type+" · "+r.author+" · "+r.text)));
  });
}
function revise(v){
  return paneView("建立修改副本",el=>{
    const rows=h("div");
    function add(){
      const kind=field("修訂方式","取代",["取代","新增"]),original=field("原文"),revised=field("修改後"),basis=field("修改依據");
      original.input.rows=revised.input.rows=3;
      const row=h("section",{class:"edit-row"},kind,original,revised,basis,button("移除此項",()=>row.remove(),"link-btn"));
      row.value=()=>({method:kind.read(),original:original.input.value,revised:revised.input.value,basis:basis.read()});
      rows.append(row);
    }
    add();
    el.append(note("版本 #"+v.version_id+" · 原件保留。輸入可精確定位的原文，每項都需依據。PDF 不支援。"),
      rows,button("增加修訂",add),action("建立副本並重新送審",async()=>{
        const edits=Array.from(rows.children,r=>r.value());
        const x=await post(endpoint(v.version_id)+"/revise",{edits});
        fill(el,note("已套用 "+x.applied+" · 略過 "+x.skipped),button("修訂明細",()=>Modal.push(revision(x.revision_id))));
        if(el.isConnected)Modal.push(revision(x.revision_id));
      },"btn primary"));
  });
}
export function polishReview(id){
  let timer;
  return {title:"潤飾建議",mount(el){
    async function read(){
      try{
        const {job,result:r}=await api("/api/jobs/"+id);
        if(!el.isConnected)return;
        fill(el,note(job.status+" · "+(job.error||job.title)),h("details",{},h("summary",{text:"追溯資訊"}),note("工作 #"+id+(r?.version_id?" · 成果版本 #"+r.version_id:""))));
        if(["待執行","執行中"].includes(job.status)){timer=setTimeout(read,1500);return;}
        if(!r?.suggestions)return;
        const selected=new Set();
        el.append(note((r.mock?"模擬建議 · ":"")+"潤飾不計入驗收。"+(r.note||"").replace(/^版本 #\d+ · /,"")),
          listRows(r.suggestions,s=>h("section",{class:"edit-row"},h("label",{},
            h("input",{type:"checkbox",disabled:s.status!=="可採用",onchange:e=>e.target.checked?selected.add(s.seq):selected.delete(s.seq)}),
            s.status+" · "+s.方式),text(s.原文,"del"),text(s.修改後,"ins"),note(s.依據),note(s.reason||""))));
        if(r.usable)el.append(action("採用所選建議並重新送審",async()=>{
          if(!selected.size)throw Error("請先選取可採用的建議。");
          const v=await post("/api/jobs/"+id+"/polish/apply",{seqs:[...selected]});
          fill(el,button("修訂明細",()=>Modal.push(revision(v.revision_id))));
          Modal.push(revision(v.revision_id));
        }));
      }catch(e){fill(el,errorBanner(e));}
    }
    read();
  },unmount(){clearTimeout(timer);}};
}
function verify(id){
  return paneView("程式核驗",async el=>{
    const other=field("跨文件比較版本編號"),result=h("div"),history=h("div");
    async function reload(){
      const r=await api(endpoint(id)+"/verifications");
      fill(history,h("h3",{text:"核驗紀錄"}),listRows(r.verifications,v=>h("details",{class:"fold"},
        h("summary",{text:v.check_name+" · "+v.result+" · "+v.created_at}),evidence(v.evidence))));
    }
    el.append(note("僅核對列出的範圍，未涵蓋整份文件。送審包含表格加總，指定另一版本可比對同名欄列。文獻是否真實存在無法判定。核驗不改變驗收。"),
      other,action("執行核驗",async()=>{
        const checks=await post(endpoint(id)+"/checks",other.read()?{compare_with:Number(other.read())}:{});
        fill(result,...checks.checks.map(checkCard));
        await reload();
      }),result,history);
    await reload();
  });
}
export function chain(did){
  return paneView("版本鏈與差異",async el=>{
    const x=await api("/api/deliverables/"+did+"/versions");
    const rows=[...x.versions].sort((a,b)=>b.version_no-a.version_no),choices=rows.map(v=>[v.version_id,"第 "+v.version_no+" 版 #"+v.version_id]);
    if(rows.length>1){
      const a=picker("比較原版",choices,()=>{},rows.at(-1).version_id),b=picker("比較新版",choices,()=>{},rows[0].version_id);
      const result=h("div");
      let request=0;
      const mode=picker("修訂檢視",[["accepted","全部接受後"],["original","原稿（全部拒絕）"]],compare);
      a.onchange=b.onchange=compare;
      async function compare(){
        const n=++request;
        fill(result,note("比較中…"));
        try{
          const r=await api(endpoint(a.value)+"/diff/"+b.value+"?view="+mode.value);
          if(n!==request)return;
          fill(result,note(r.note),...["from","to"].map(k=>{
            const x=r.revision_state?.[k];
            return x?.has_pending?h("p",{class:"banner",text:(k==="from"?"原版":"新版")+"尚未定案 "+x.pending_count+" 筆修訂 · 插入 "+x.inserted+" · 刪除 "+x.deleted}):null;
          }),note(r.same?"內容相同":"共 "+r.changes.length+" 處差異"),
            ...r.changes.map(c=>h("section",{class:"edit-row"},note(c.type+" · "+c.before_line+" → "+c.after_line),
              text(c.before.join("\n"),"del"),text(c.after.join("\n"),"ins"))));
        }catch(e){if(n===request)fill(result,errorBanner(e));}
      }
      el.append(note("比較不改動原檔。重新送審與核驗一律讀取全部接受後的內容。"),
        h("div",{class:"actions"},a,b,mode,button("比較版本",compare)),result);
    }
    for(const v of rows){
      const memo=field("潤飾需求");
      el.append(h("section",{class:"edit-row"},h("h3",{text:"第 "+v.version_no+" 版 #"+v.version_id}),
        note([v.source,v.file_name,v.based_on_id?"源自 #"+v.based_on_id:"",v.author,v.created_at].filter(Boolean).join(" · ")),
        note(v.intact?"雜湊相符":v.integrity_note||"無法確認完整性"),note(v.sha256),
        v.revision_id&&button("修訂明細",()=>Modal.push(revision(v.revision_id))),
        button("文獻查證",()=>Modal.push(literature(v.version_id))),button("程式核驗",()=>Modal.push(verify(v.version_id))),
        !x.frozen_at&&v.intact&&button("建立修改副本",()=>Modal.push(revise(v))),
        ...v.job_ids.map(j=>button("工作 #"+j,()=>Modal.push(jobPane(j)),"chip")),
        !x.frozen_at&&h("details",{class:"fold"},h("summary",{text:"風格潤飾"}),memo,
          action("取得潤飾建議",async()=>Modal.push(polishReview((await post(endpoint(v.version_id)+"/polish",{note:memo.read()})).job_id))))));
    }
  });
}
