import {api,post,state} from "./api.js";
import {h,fill,Modal,errorBanner} from "./ui.js";
import {button,picker,paneView,line,note,searchable} from "./components.js";
import {action,field,decision} from "./actions.js";

export const projectPicker=(label,change,first="全域")=>picker(label,
  [["",first],...state.projects.map(p=>[p.id,p.name])],change);
export const fold=(title,...children)=>h("details",{class:"fold"},h("summary",{text:title}),...children);
const labels={courses:"課程",forms:"形式",job:"基礎能力",first_author:"第一作者",year:"年份",title:"標題",would_send:"預計查詢",fixture_hits:"模擬筆數",note:"說明",reason:"原因",existence:"可查存在",bibliographic:"可查書目",support:"可查論點支持"};
export const show=v=>v==null?"無":Array.isArray(v)?v.map(show).join("、")||"無":
  typeof v==="object"?Object.entries(v).map(([k,x])=>(labels[k]||k)+" · "+show(x)).join("　"):typeof v==="boolean"?(v?"是":"否"):String(v);
export const row=(name,value)=>h("div",{class:"record-field"},h("strong",{text:name}),h("span",{class:"preserve",text:show(value)}));
export function propose(label,path,payload,onDone){
  return action(label,async()=>{
    const x=await post(path,payload());
    const view=decision(x.confirmation_id);
    view.unmount=()=>{if(onDone)onDone();};
    Modal.push(view);
  });
}
// Keep the editor intact if a write conflicts. Never retry a stale revision.
export function records(title,build){
  return paneView(title,async el=>{
    let seq=0;
    const body=h("div"),msg=h("div",{role:"status"});
    async function load(message=""){
      const n=++seq;
      fill(msg,note("載入中…"));
      try{
        const children=await build(load);
        if(n!==seq)return;
        fill(body,...children);
        fill(msg,message?note(message):null);
      }catch(e){if(n===seq)fill(msg,errorBanner(e));}
    }
    el.append(button("重新讀取",()=>load(),"link-btn"),msg,body);
    await load();
  });
}
function memoryItem(x,changed){
  return records("記憶與版本",async load=>{
    const path="/api/memory/"+x.id;
    const m=await api(path),text=field("修改記憶",m.content);
    text.input.maxLength=500;
    return [row("適用範圍",m.scope+" · "+m.kind+" · "+m.status),row("來源",[m.source,m.source_ref].filter(Boolean)),text,
      action("儲存修改",async()=>{
        await post(path+"/update",{content:text.read(),rev:m.rev});changed();await load("記憶已更新");
      },"btn primary"),
      action(m.status==="有效"?"停用記憶":"恢復記憶",async()=>{
        await post(path+"/status",{active:m.status!=="有效"});changed();await load("狀態已更新");
      }),h("h3",{text:"版本歷程"}),...m.versions.map(v=>fold("第 "+v.version_no+" 版 · "+v.change,
        note([v.changed_by,v.created_at,v.status].join(" · ")),h("p",{text:v.content})))];
  });
}
export function memories(){
  return paneView("背景記憶",el=>{
    const result=h("div"),scope=projectPicker("記憶範圍",load),text=field("新記憶"),kind=field("記憶種類","脈絡",["脈絡","偏好","事實"]);
    text.input.maxLength=500;
    let seq=0;
    async function load(){
      const n=++seq;
      fill(result,note("載入中…"));
      try{
        const {items}=await api("/api/memory"+(scope.value?"?project="+scope.value:""));
        if(n===seq)fill(result,searchable(items,"搜尋背景記憶",m=>line(m.content,[m.scope,m.kind,m.status,m.source].join(" · "),
          ()=>Modal.push(memoryItem(m,load))),m=>[m.content,m.source].join(" "),[["狀態",m=>m.status],["範圍",m=>m.scope]]));
      }catch(e){if(n===seq)fill(result,errorBanner(e),button("重試",load));}
    }
    el.append(note("記憶提供對話背景，不會成為寫作規則。選取專題後會一併列出全域記憶。"),
      h("label",{},"查詢及新增範圍 ",scope),kind,text,action("新增記憶",async()=>{
        const content=text.read();
        const m=await post("/api/memory/add",{content,kind:kind.read(),project_id:Number(scope.value)||null});
        if(text.read()===content)text.input.value="";
        await load();Modal.push(memoryItem(m,load));
      },"btn primary"),result);
    load();
  });
}
export function suggest(){
  return paneView("建議寫作規則",el=>{
    const scope=projectPicker("適用專題",()=>{},"選擇專題");
    const content=field("規則內容"),form=field("成果形式","全部",["全部","書面報告","簡報","程式"]),reason=field("建議理由");
    content.input.maxLength=reason.input.maxLength=300;
    const target=h("div");
    scope.onchange=()=>fill(target,scope.value?propose("提出採用確認","/api/projects/"+scope.value+"/rules/suggest",
      ()=>({content:content.read(),form:form.read(),reason:reason.read()})):null);
    el.append(note("核准後才會採用。"),scope,content,form,reason,target);
  });
}
const history=[];
const edits=new Map();
export function density(prefs){
  const value=prefs.find(p=>p.key==="ui.density")?.value;
  document.body.classList.toggle("compact",value==="緊湊");
}
function pref(p){
  if(p.key==="notify.quiet_hours"){
    const times=["start","end"].map((k,i)=>h("input",{type:"time","aria-label":i?"結束時間":"開始時間",value:p.value?.[k]||""}));
    return [h("div",{},...times,note("兩欄清空可停用勿擾。")),()=>times.some(t=>t.value)?{start:times[0].value,end:times[1].value}:null];
  }
  if(Array.isArray(p.value)){
    const boxes=p.options.map(v=>h("input",{type:"checkbox",value:v,checked:p.value.includes(v)}));
    return [h("div",{},...boxes.map(b=>h("label",{},b,b.value)),note("LINE 僅限本人，需完成平台與通知權限設定。選取不代表送達。")),()=>boxes.filter(b=>b.checked).map(b=>b.value)];
  }
  const bool=typeof p.value==="boolean";
  const input=field(p.label,bool?(p.value?"開":"關"):p.value,bool?["開","關"]:p.options);
  return [input,()=>bool?input.read()==="開":input.read()];
}
export function preferences(){
  return records("個人偏好與異動",async load=>{
    const {preferences}=await api("/api/preferences");
    density(preferences);
    return [button("偏好完整歷史",()=>Modal.push(preferenceLog(preferences))),...preferences.map(p=>{
      const edit=edits.get(p.key);
      const [control,read]=pref(edit?.rev===p.rev?{...p,value:edit.value}:p);
      control.addEventListener("input",()=>edits.set(p.key,{value:read(),rev:p.rev}));
      return h("section",{class:"edit-row"},h("strong",{text:p.label}),note("預設 "+show(p.default)+" · "+(p.updated_at||"尚未變更")),
        control,action("儲存"+p.label,async()=>{
          const {preferences}=await post("/api/preferences/update",{key:p.key,value:read(),rev:p.rev});
          const next=preferences.find(x=>x.key===p.key);
          edits.delete(p.key);
          history.unshift(row(p.label+" · "+next.updated_at,show(p.value)+" → "+show(next.value)));
          density(preferences);await load("已儲存"+p.label);
        }));
    }),fold("本頁儲存紀錄（"+history.length+"）",note("僅列出此頁面載入後成功儲存的異動。跨工作階段請查看完整歷史。"),...history.map(x=>x.cloneNode(true)))];
  });
}

function preferenceLog(prefs){
  return paneView("偏好完整歷史",el=>{
    const result=h("div"),filter=picker("篩選偏好",[["","全部偏好"],...prefs.map(p=>[p.key,p.label])],()=>load());
    let seq=0;
    async function load(cursor="",prev=[]){
      const n=++seq;
      fill(result,note("載入中…"));
      const q=new URLSearchParams({limit:10});
      if(cursor)q.set("cursor",cursor);
      if(filter.value)q.set("key",filter.value);
      try{
        const x=await api("/api/preferences/history?"+q);
        if(n!==seq)return;
        fill(result,note("共 "+x.total+" 筆 · 第 "+(prev.length+1)+" 頁"),
          ...x.items.map(i=>fold(i.label+" · 第 "+i.version+" 版 · "+i.changed_at,
            row("範圍",i.scope),row("修改者",i.changed_by),row(i.old_was_default?"原預設":"修改前",i.old_value),row("修改後",i.new_value))),
          !x.items.length&&note("沒有異動紀錄。"),prev.length>0&&button("上一頁",()=>load(prev.at(-1),prev.slice(0,-1))),
          x.next_cursor&&button("下一頁",()=>load(x.next_cursor,[...prev,cursor])));
      }catch(e){if(n===seq)fill(result,errorBanner(e),button("重試",()=>load(cursor,prev)));}
    }
    el.append(filter,result);return load();
  });
}
