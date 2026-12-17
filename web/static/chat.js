import {upload,attachment} from "./uploads.js";
import {api,post,state,writeBlock} from "./api.js";
import {h,fill,Modal,errorBanner} from "./ui.js";
import {button,line,note,listRows,paneView,enter} from "./components.js";
import {action,confirmLink,jobStatus} from "./actions.js";
import {render} from "./app.js";
let disconnect=()=>{};
export function leaveChat(){disconnect();}
const active=m=>["處理中","串流中"].includes(m.status);
const threads=new Map();
export function locateChat(pid,conversationId,messageId){
  threads.set(pid||null,conversationId);
  Object.assign(state.assistant,{scope:String(pid||""),mode:"對話",main:false,context:null,preview:null,
    jump:{conversationId,messageId}});
  Modal.close();
  if(location.hash==="#/page/assistant")render();
  else location.hash="#/page/assistant";
}
export function history(pid){
  return paneView("對話歷史",async el=>{
    const rows=await api("/api/conversations"+(pid?"?project="+pid:""));
    function open(id,scope){
      threads.set(scope,id);
      Object.assign(state.assistant,{scope:String(scope||""),context:null,preview:null});
      render();
    }
    el.append(action("另開對話",async()=>open((await post("/api/conversations/new",{project_id:pid})).id,pid)),
      pid&&action("返回專題主對話",async()=>open((await post("/api/projects/"+pid+"/conversation")).id,pid)),
      listRows(rows,r=>line(r.title||"未命名對話",[r.project_id?state.projects.find(p=>p.id===r.project_id)?.name:"全域",r.updated_at].join(" · "),()=>open(r.id,r.project_id))));
  });
}
function continuity(pid,cid){
  return paneView("決定與待辦",async el=>{
    const next=h("div");
    el.append(note("只列出本人以「決定、決策、待辦、未決、取消、已完成、更正」加冒號開頭的行。點選可回查原文，標記不等於正式核准。"),next);
    let count=0;
    async function load(before){
      const page=await api("/api/conversations/"+cid+"/continuity"+(before?"?before="+before:""));
      if(!before){
        next.before(h("h3",{text:"較早對話摘要"}),
          page.summary?h("p",{class:"preserve",text:page.summary}):note("尚無摘要。"),
          page.upto&&page.summary?note("摘要截至訊息 #"+page.upto+"，可能有遺漏，請核對原文。"):note("原始訊息仍保留。"),
          h("h3",{text:"我的標記 · 由新到舊"}));
      }
      for(const item of page.items){
        count++;
        next.before(line(item.kind+" · #"+item.message_id,item.text,()=>locateChat(pid,cid,item.message_id)));
      }
      fill(next,page.before?action("查看更早標記",()=>load(page.before),"link-btn",false):
        note(count?"已到最早一則。":"目前沒有明示標記。"));
    }
    await load();
  });
}

function replyView(m){
  const plain=text=>h("div",{class:"preserve",text});
  if(m.role!=="agent"||active(m))return plain(m.text);
  const refs=[...(m.sources||[]).map(s=>s.ref),...(m.actions||[]).flatMap(a=>[
    a.job_id&&"工作 #"+a.job_id,a.memory_id&&"記憶 #"+a.memory_id,a.confirmation_id&&"確認 #"+a.confirmation_id
  ]),...(m.confirmations||[]).map(id=>"確認 #"+id)].filter(Boolean);
  if(!refs.length)return plain(m.text);
  const ids=[...new Set([...(m.confirmations||[]),...(m.actions||[]).map(a=>a.confirmation_id)].filter(Boolean))];
  let text=m.text.replace(/記憶編號：[0-9、]+/g,"可在「規則與記憶」查看");
  for(const [i,id] of ids.entries()){
    text=text.replace(new RegExp("確認 #"+id+"(?![0-9])","g"),"確認"+(ids.length>1?"（"+(i+1)+"）":""));
  }
  for(const a of m.actions||[]){
    if(a.job_id)text=text.replace(new RegExp("工作 #"+a.job_id+"(?![0-9])","g"),"工作");
  }
  text=text.replace(/(共同成果|成員個別成果（未推定本人作者）)版本 #\d+/g,"$1");
  return [plain(text),h("details",{class:"fold"},h("summary",{text:"來源與追溯"}),
    note([...new Set(refs)].join(" · ")),text!==m.text&&plain(m.text),
    ...(m.sources||[]).map(s=>note((s.required?"必要依據 · ":"")+s.label+" · "+s.ref)))];
}

export function conversation(d,compose,data,send,body,start,redraw){
  leaveChat();
  const pid=d?.id||null,a=state.assistant;
  if(a.main||a.context)threads.delete(pid);
  a.main=false;
  let cid=threads.get(pid),es,closed=false,opening,older=false,sending=false;
  const jump=a.jump?.conversationId===cid?a.jump:null;
  let focused=false;
  const rows=new Map(),info=h("div",{role:"status"}),list=h("div"),top=h("div");
  start.before(top,list);body.append(info);
  const offline=()=>{es?.close();fill(info,note("對話離線，等待重新連線。"));};
  const online=()=>{if(!closed) init().catch(fail);};
  window.addEventListener("offline",offline);
  window.addEventListener("online",online);
  disconnect=()=>{
    closed=true;
    es?.close();
    window.removeEventListener("offline",offline);
    window.removeEventListener("online",online);
  };
  function draw(prepend=false){
    const records=[...rows.values()].sort((x,y)=>x.id-y.id);
    const bottom=body.scrollHeight-body.scrollTop-body.clientHeight<90||!list.children.length;
    const height=body.scrollHeight;
    start.hidden=!!records.length;
    send.disabled=sending||!!writeBlock()||records.some(active);
    fill(top,cid&&button("決定與待辦",e=>enter(e,continuity(pid,cid)),"link-btn"),older&&action("更早訊息",async()=>{
      const page=await api(path+"?before="+records[0].id+"&limit=30");
      older=page.length===30;merge(page,true);
    },"link-btn",false));
    fill(list,...records.map(m=>h("article",{class:"bubble "+m.role,"data-mid":m.id},
      h("strong",{text:({user:"我",agent:"Agent",system:"系統"})[m.role]}),note(m.created_at+" · "+m.status),
      replyView(m),m.error&&note((m.text?"保留部分回覆 · ":"")+m.error),
      ...(m.attachments||[]).map(x=>button(x.file_name+" · "+x.text_status,e=>enter(e,attachment(x.upload_id)),"chip")),
      ...(m.actions||[]).map(x=>h("div",{},note([x.tool,x.status,x.note&&!m.text.includes(x.note)&&x.note].filter(Boolean).join(" · ")),
        x.job_id&&button(x.tool==="潤飾"?"查看潤飾工作":"查看"+(x.tool||"背景")+"工作",e=>enter(e,jobStatus(x.job_id)),"chip")))
    )));
    for(const m of records){
      const node=list.querySelector('[data-mid="'+m.id+'"]');
      const ids=[...new Set([...(m.confirmations||[]),...(m.actions||[]).map(x=>x.confirmation_id)].filter(Boolean))];
      ids.forEach((id,i)=>node.append(confirmLink(id,"對話",ids.length>1?"查看確認（"+(i+1)+"）":"查看確認")));
      if(active(m))node.append(action("中止回覆",async()=>merge([await post("/api/messages/"+m.id+"/stop")])));
    }
    if(jump?.messageId)list.querySelector('[data-mid="'+jump.messageId+'"]')?.classList.add("located");
    if(prepend)body.scrollTop+=body.scrollHeight-height;
    else if(bottom)body.scrollTop=body.scrollHeight;
  }
  let frame=null;
  function merge(messages,prepend){
    if(closed)return;
    for(const m of messages)if(m.conversation_id===cid&&(!rows.has(m.id)||m.rev>=rows.get(m.id).rev))rows.set(m.id,m);
    if(!prepend&&messages.length===1&&active(messages[0])&&messages[0].text){
      if(!frame)frame=requestAnimationFrame(()=>{frame=null;if(!closed)draw();});
    }else{
      if(frame)cancelAnimationFrame(frame);
      frame=null;
      draw(prepend);
    }
  }
  let path;
  async function catchUp(){
    const pending=[...rows.values()].filter(active);
    let last=Math.max(0,...rows.keys());
    let stamp=[...rows.values()].map(m=>m.updated_at).filter(Boolean).sort().at(-1);
    for(;;){
      const page=await api(path+(last?"?after="+last+"&limit=100"+(stamp?"&updated_since="+encodeURIComponent(stamp):""):"?limit=30"));
      if(closed)return;
      if(!last)older=page.length===30;
      merge(page);
      const next=page.at(-1)?.id;
      if(page.length<100)break;
      if(stamp){stamp=null;continue;}
      if(!(next>last))break;
      last=next;
    }
    for(const m of pending)merge([await api("/api/messages/"+m.id)]);
    fill(info);
  }
  const fail=e=>fill(info,errorBanner(e),button("重新取得訊息",()=>init().catch(fail)));
  async function init(create=false){
    if(opening)return opening;
    opening=(async()=>{
      if(!cid&&pid)cid=(await post("/api/projects/"+pid+"/conversation")).id;
      if(!cid&&!pid)cid=(await api("/api/conversations")).find(x=>x.project_id==null)?.id;
      if(!cid&&create)cid=(await post("/api/conversations/new",{})).id;
      if(!cid||closed){draw();return;}
      threads.set(pid,cid);
      path="/api/conversations/"+cid+"/messages";
      await catchUp();
      if(closed)return;
      if(jump&&!focused){
        if(jump.messageId){
          // Load full pages so a distant message never leaves a gap in the transcript.
          while(older&&!closed&&!rows.has(jump.messageId)){
            const before=Math.min(...rows.keys());
            const page=await api(path+"?before="+before+"&limit=100");
            older=page.length===100&&page.some(m=>m.id<before);
            merge(page,true);
          }
          if(closed)return;
          const target=list.querySelector(".located");
          if(!target)throw Error("此對話找不到指定訊息，請確認通知是否仍有效。");
          target.setAttribute("tabindex","-1");
          target.focus({preventScroll:true});target.scrollIntoView({block:"center"});
        }
        focused=true;
        if(a.jump===jump)a.jump=null;
      }
      es?.close();
      es=new EventSource("/api/events?conversation="+cid);
      let seq=0;
      es.onopen=()=>{seq=0;catchUp().catch(fail);};
      for(const type of ["status","job","pending","chat"])es.addEventListener(type,event=>{
        const n=Number(event.lastEventId);
        if(seq&&n>seq+1)catchUp().catch(fail);
        seq=n;
      });
      es.onerror=()=>fill(info,note("對話連線中斷，重連後補齊訊息。"),button("立即重連",()=>init().catch(fail)));
      es.addEventListener("chat",async ev=>{
        try {
          const x=JSON.parse(ev.data),m=rows.get(x.message_id);
          if(x.conversation_id!==cid||closed)return;
          if(m&&m.rev>=x.message_rev&&!x.done)return;
          if(!m||x.done||x.replace||m.rev+1!==x.message_rev||[...m.text+x.delta].length!==x.text_length)
            merge([await api("/api/messages/"+x.message_id)]);
          else merge([{...m,text:m.text+x.delta,status:x.status,rev:x.message_rev}]);
        }catch(e){fail(e);}
      });
    })();
    try{await opening;}finally{opening=null;}
  }
  send.onclick=async()=>{
    if(sending)return;
    const text=compose.value.trim();
    if(!text||text.length>8000)return fill(info,note("請輸入 1 至 8000 字。"));
    if((!pid&&data.files.length)||data.files.length>5||data.docs.length>1)return fill(info,note("專題對話最多五個附件與一份文件，全域對話不支援附件。"));
    const context={};
    for(const key of ["task_id","document_id","job_id"])if(a.context?.[key])context[key]=a.context[key];
    if(data.docs.length)context.document_id=data.docs[0].id;
    sending=true;draw();
    try{
      if(opening)await opening;
      if(!cid)await init(true);
      if(closed)return;
      const files=[...data.files],attachment_ids=[];
      try{for(const file of files)attachment_ids.push(await upload(file,"對話附件",pid));}
      finally{redraw();}
      if(closed||files.some(f=>!data.files.includes(f)))return;
      await post(path+"/send",{text,context,attachment_ids});
      data.files=data.files.filter(f=>!files.includes(f));redraw();
      if(compose.value.trim()===text)compose.value=data.text="";
      await catchUp();
    }catch(e){fail(e);}finally{sending=false;draw();}
  };
  compose.addEventListener("keydown",ev=>{
    if(ev.key!=="Enter"||ev.isComposing||ev.keyCode===229||ev.shiftKey||ev.ctrlKey||ev.altKey||ev.metaKey)return;
    ev.preventDefault();
    if(!ev.repeat&&!send.disabled&&!sending)send.click();
  });
  send.removeAttribute("title");
  init().catch(fail);
  const timer=setInterval(()=>{if(closed||!body.isConnected){clearInterval(timer);es?.close();}else send.disabled=sending||!!writeBlock()||[...rows.values()].some(active);},500);
}
