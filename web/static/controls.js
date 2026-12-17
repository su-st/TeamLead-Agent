import {h,fill,icon,Modal} from "./ui.js";
import {button,picker,tabs,paneView,enter,note} from "./components.js";
import {contextPane} from "./workspace.js";
import {state} from "./api.js";

export function panel(ic,title,...children){
  return h("section",{class:"panel block"},h("h2",{},icon(ic),title),...children);
}
export function actions(...nodes){ return h("div",{class:"actions"},...nodes); }
export function heading(ic,title,caption,...controls){
  return h("div",{class:"page-head"},icon(ic),h("div",{},h("h1",{text:title}),caption&&h("small",{text:caption})),
    h("span",{class:"spacer"}),...controls);
}
export function waiting(label){return h("div",{class:"waiting"},icon("clock"),label+"待串接");}
export function unavailable(label,reason){
  return h("button",{class:"btn",disabled:true,title:reason||"尚未提供正式 API"},label+"（待串接）");
}
export function talk(label,refs={},pid=null){
  return button("情境討論",e=>enter(e,contextPane(pid,refs,label)),"link-btn");
}
export function options(label,choices,change,current){
  return picker(label,choices.map(x=>Array.isArray(x)?x:[x,x]),change,current);
}
export function field(label,type="text",value="",placeholder=""){
  const el=type==="textarea"?h("textarea",{rows:3,placeholder}):
    Array.isArray(type)?options(label,type,()=>{}):h("input",{type,placeholder});
  el.setAttribute("aria-label",label);
  if(value!=="" && value!=null) el.value=value;
  const node=h("label",{},label,el);
  return node;
}
export function checks(label,choices,values=[]){
  return h("fieldset",{class:"choices"},h("legend",{text:label}),...choices.map(name=>
    h("label",{},h("input",{type:"checkbox",value:name,checked:values.includes(name)}),name)));
}
export function selected(group){return [...group.querySelectorAll(":checked")].map(x=>x.value);}
export function details(title,...body){return h("details",{class:"fold"},h("summary",{text:title}),...body);}
export function pairs(rows){
  return h("dl",{class:"kv"},...rows.flatMap(([k,v])=>[h("dt",{text:k}),h("dd",{},v??"未知")]));
}
// Each tab retains its DOM and scroll position across tab changes and drill-down.
export function sections(names,build,initial=names[0]){
  const body=h("div",{class:"tabbody"});
  const cache=new Map();
  let current;
  function show(name){
    const scroll=document.querySelector("#modalBody");
    if(current) cache.get(current).scroll=scroll.scrollTop;
    if(!cache.has(name)) cache.set(name,{node:build(name),scroll:0});
    const next=cache.get(name);
    fill(body,next.node);
    next.node.onResumeTab?.();
    if(current) scroll.scrollTop=next.scroll;
    current=name;
  }
  show(initial);
  return h("div",{class:"tabset"},tabs(names,initial,show),body);
}
export function record(key){
  if(!state.drafts.has(key)) state.drafts.set(key,{});
  return state.drafts.get(key);
}
// Scope all unsubmitted configuration to this tab. No settings write or permission grant.
export function proposal(key,title,fields,{hint="",validate,action="套用",onSave}={}){
  const data=record("config:"+key);
  const form=h("form",{class:"form proposal"});
  const inputs=fields.map(([label,type,value,placeholder])=>field(label,type,data[label]??value,placeholder));
  const msg=h("div",{role:"status"});
  const summary=h("div");
  const values=()=>Object.fromEntries(inputs.map((node,i)=>[fields[i][0],node.control.value.trim()]));
  function preview(){
    const v=values();
    fill(summary,pairs(Object.entries(v).filter(([,val])=>val)),note("僅供檢查，尚未生效。"));
  }
  form.oninput=()=>{fill(summary);fill(msg);};
  form.onsubmit=e=>{
    e.preventDefault();
    const v=values();
    const error=validate?.(v);
    if(error){msg.textContent=error;return;}
    Object.assign(data,v);
    msg.textContent="已保留在本分頁，重新整理後清除。尚未套用。";
    preview();
    onSave?.(v);
  };
  form.append(h("h3",{text:title}),note(hint||"手動調整或描述需求，所有變更只保留為草稿。"),...inputs,
    actions(button("預覽變更",preview),h("button",{class:"btn primary",type:"submit"},"保留草稿"),unavailable(action)),
    msg,summary);
  return form;
}
export function planButton(label,key,fields,config){
  return button(label,e=>enter(e,paneView(label,el=>el.append(proposal(key,label,fields,config)))));
}
export function projectChoices(){return [["","全域"],...state.projects.map(p=>[String(p.id),p.name])];}
export function dismiss(){if(Modal.stack.length>1) Modal.back();else Modal.close();}
