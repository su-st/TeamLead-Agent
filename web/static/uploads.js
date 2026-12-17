import {api,post} from "./api.js";
import {h,fill,Modal,errorBanner} from "./ui.js";
import {action,field} from "./actions.js";
import {note,paneView,button} from "./components.js";

const sent=new WeakMap();
export async function upload(file,purpose,project_id){
  if(!file||!/[.](docx|pptx|pdf|ipynb|txt|md|csv)$/i.test(file.name)||file.size>15*1024*1024)
    throw Error("請選擇 15 MB 以內的 docx、pptx、pdf、ipynb、txt、md 或 csv。");
  let u=sent.get(file);
  if(!u){
    const file_b64=await new Promise((resolve,reject)=>{
      const reader=new FileReader();
      reader.onload=()=>resolve(reader.result.split(",")[1]);
      reader.onerror=()=>reject(Error("無法讀取檔案"));
      reader.readAsDataURL(file);
    });
    u=await post("/api/uploads",{filename:file.name,file_b64,purpose,project_id});
    sent.set(file,u);
  }
  if(u.text_status!=="已擷取")throw Error(u.file_name+" · "+(u.text_note||u.text_status)+"，請移除附件再繼續。");
  return u.upload_id;
}
export function attachment(id){
  return paneView("附件資訊",async el=>{
    const path="/api/uploads/"+id;
    function draw(u){
      fill(el,h("h3",{text:u.file_name}),note([u.purpose,u.size+" bytes",u.text_status,u.text_note].join(" · ")),
        note(u.sha256),h("p",{class:"preserve",text:u.preview}),u.document_id&&note("已轉課程文件 #"+u.document_id+"，移除附件不影響該文件。"),
        !u.removed_at&&h("details",{class:"fold"},h("summary",{text:"移除附件"}),note("將刪除附件及擷取文字，保留紀錄。"),
          action("確定移除附件",async()=>draw(await post(path+"/remove")))));
    }
    draw(await api(path));
  });
}
export function uploaded(file,onRemove){
  const u=sent.get(file);
  if(!u)return null;
  return action("移除已上傳附件",async()=>{await post("/api/uploads/"+u.upload_id+"/remove");sent.delete(file);onRemove();});
}
export function courseUpload(d){
  return paneView("加入課程文件",el=>{
    const file=h("input",{type:"file","aria-label":"課程文件",accept:".docx,.pptx,.pdf,.ipynb,.txt,.md,.csv"});
    const kind=field("文件類型","作業要求",["作業要求","評分標準","範本","老師回饋","討論資料","其他"]);
    const result=h("div");
    file.onchange=()=>fill(result);
    el.append(note(d.name+" · "+d.stage+"。組員成果請從任務送審。"),file,kind,action("上傳並檢查",async()=>{
      const f=file.files[0];
      try{
        const upload_id=await upload(f,"課程文件",d.id);
        const u=sent.get(f);
        fill(result,note(u.file_name+" · "+u.text_status),h("p",{class:"preserve",text:u.preview}),
          action("加入此階段",async()=>{
            const r=await post("/api/projects/"+d.id+"/documents",{stage:d.stage,upload_id,doc_type:kind.read()});
            fill(el,note("已加入課程文件 #"+r.document_id),coursePreview(r.document_id));
          },"btn primary"));
      }finally{if(sent.has(f))result.append(uploaded(f,()=>fill(result)));}
    }),result);
  });
}
export function coursePreview(id){
  const box=h("section",{},note("正在讀取授權預覽…"));
  api("/api/documents/"+id).then(d=>fill(box,
    note([d.stage,d.source,d.uploaded_at,d.text_chars+" 字"].filter(Boolean).join(" · ")),
    note(d.authorization.note),note("課程資料 "+(d.authorization.course_material?"是":"否")+" · 模型傳送 "+(d.authorization.send_to_model?"已授權":"未授權")),
    h("div",{class:"preserve",text:d.preview||"沒有可預覽文字"}),d.truncated&&note("預覽僅含前 3000 字。"),note(d.sha256))).catch(e=>fill(box,errorBanner(e)));
  return box;
}
