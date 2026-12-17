import {h,fill} from "./ui.js";
import {button,paneView,note,tabs} from "./components.js";
import {field,actions,waiting,unavailable,pairs,talk} from "./controls.js";

const attachments=new WeakMap();
const limit=200000;
function metadata(file){
  return pairs([["檔案",file.name],["大小",file.size+" bytes"],["本機修改時間",new Date(file.lastModified).toLocaleString("zh-TW")]]);
}
// Highlight a differing span without claiming structural or semantic equivalence.
export function comparison(before,after){
  const a=Array.from(before),b=Array.from(after);
  let prefix=0,end=0;
  while(prefix<a.length&&a[prefix]===b[prefix])prefix++;
  while(end<Math.min(a.length,b.length)-prefix && a[a.length-1-end]===b[b.length-1-end])end++;
  function column(title,value,tag){
    return h("div",{},h("strong",{text:title}),h("pre",{class:"plain"},value.slice(0,prefix).join(""),
      h(tag,{text:value.slice(prefix,value.length-end).join("")}),value.slice(value.length-end).join("")));
  }
  return h("div",{},note(before===after?"文字相同。":"標出首尾相同文字之間的變更範圍，差異不代表錯誤。"),
    h("div",{class:"grid2"},column("修改前",a,"del"),column("修改後",b,"ins")));
}
async function fingerprint(file){
  const hash=await crypto.subtle.digest("SHA-256",await file.arrayBuffer());
  return [...new Uint8Array(hash)].map(x=>x.toString(16).padStart(2,"0")).join("");
}
export function localPreview(file,pid){
  return paneView(file.name,async el=>{
    const supported=/\.(txt|md|csv|py)$/i.test(file.name);
    const data=attachments.get(file)||{versions:[]};
    attachments.set(file,data);
    const body=h("div");
    const pending=note("正在讀取本機附件…");
    el.append(pending);
    let text="";
    if(supported) text=await file.slice(0,limit).text();
    if(file.size<=limit && !data.versions.length) data.versions.push({file,hash:await fingerprint(file),text});
    pending.remove();
    const complete=supported&&file.size<=limit;
    function draw(tab){
      fill(body,note("本機附件 · 未上傳，未送審。"));
      if(tab==="預覽"){
        body.append(metadata(file),supported?h("pre",{class:"plain",text}):note("僅支援 TXT、Markdown、CSV 與 Python 文字預覽。"));
        if(file.size>limit)body.append(note("預覽上限 200 KB，不以截斷內容進行比對。"));
      }
      if(tab==="審閱"){
        if(complete){
          const revised=field("修改建議草稿","textarea",data.revised??text);
          const reason=field("修改理由","textarea",data.reason);
          const diff=h("div");
          revised.control.oninput=()=>{data.revised=revised.control.value;fill(diff);};
          reason.control.oninput=()=>data.reason=reason.control.value;
          body.append(h("div",{class:"form"},revised,reason,actions(button("比較修改前後",()=>fill(diff,comparison(text,revised.control.value))),
            button("還原草稿",()=>{revised.control.value=text;data.revised=text;fill(diff);})),diff));
        }
        body.append(note("草稿不更動原件。正式標記、漏報及驗收請從已送審工作操作。"),unavailable("Word 追蹤修訂"));
      }
      if(tab==="版本"){
        const result=h("div"),list=h("div");
        const refresh=()=>fill(list,...data.versions.map((item,i)=>h("details",{class:"fold"},
          h("summary",{text:(i?"比較檔案":"本機原件")+" · "+item.file.name}),metadata(item.file),note("SHA-256 · "+item.hash),
          i?button("與原件比對",()=>fill(result,comparison(text,item.text))):null)));
        refresh();
        body.append(note("本機比對清單依內容去重，不推斷正式版本順序或繳交狀態。"),list);
        if(complete){
          const input=h("input",{type:"file",accept:".txt,.md,.csv,.py","aria-label":"選擇文字比較檔"});
          input.onchange=async()=>{
            const next=input.files[0];
            if(!next)return;
            input.value="";
            if(next.size>limit||!/\.(txt|md|csv|py)$/i.test(next.name)){
              fill(result,note("請選擇 200 KB 以內的支援格式。"));return;
            }
            input.disabled=true;
            try{
              const hash=await fingerprint(next);
              if(data.versions.some(v=>v.hash===hash)){fill(result,note("內容相同，未重複新增。"));return;}
              const value=await next.text();
              data.versions.push({file:next,hash,text:value});refresh();
              fill(result,comparison(text,value));
            }catch{fill(result,note("讀取失敗，請重新選取。"));}
            finally{input.disabled=false;}
          };
          body.append(h("label",{},"選擇文字比較檔 ",input),result);
        }else body.append(waiting("正式版本與差異"));
      }
      body.append(talk(file.name,{local_attachment:file.name},pid));
    }
    el.append(tabs(["預覽","審閱","版本"],"預覽",draw),body);
    draw("預覽");
  });
}
