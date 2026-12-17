import {lookup,resumeSchool} from "./school.js";
import {api,post,state} from "./api.js";
import {h,fill,errorBanner} from "./ui.js";
import {Modal} from "./ui.js";
import {platform} from "./capabilities.js";
import {action} from "./actions.js";
import {button,note} from "./components.js";

export function short(label,value="",choices){
  const input=choices?h("select",{},...choices.map(([value,text])=>h("option",{value,text}))):h("input",{type:"text"});
  input.value=value;input.setAttribute("aria-label",label);
  return Object.assign(h("label",{class:"edit-field"},label,input),{input,read:()=>input.value.trim()});
}
export function intake(inputs,changed){
  const stages=[],local=[],remote=[],extras=[];
  let selected=null, epoch=0;
  const list=h("div"),courses=h("div"),activities=h("div"),info=h("div",{role:"status"});
  const title=short("專題名稱"), search=short("搜尋課程");
  const choose=h("select",{"aria-label":"課程清單"});
  const existing=h("select",{"aria-label":"建立方式"});
  function suggest(){
    const matches=state.projects.filter(p=>p.course===inputs.course.read()&&p.non_course===(inputs.non_course.read()==="是"));
    fill(existing,h("option",{value:"",text:"建立獨立專題"}),...matches.map(p=>h("option",{value:p.id,text:"延續 #"+p.id+" "+p.name+" · "+p.term_label})));
  }
  inputs.course.input.addEventListener("input",()=>{selected=null;epoch++;fill(activities);suggest();});
  inputs.non_course.input.addEventListener("change",()=>{
    const off=inputs.non_course.read()==="是";
    if(off){selected=null;epoch++;inputs.course.input.value="非課程專題";fill(activities);}
    else if(inputs.course.read()==="非課程專題")inputs.course.input.value="";
    courseFields.hidden=off;inputs.course.input.disabled=off;suggest();
  });
  function options(){
    search.hidden=choose.hidden=!local.length&&!remote.length;
    const q=search.read().toLowerCase();
    fill(choose,h("option",{value:"",text:"手動新增或選取課程"}),...[...local,...remote].flatMap((r,i)=>{
      const name=[r.origin,r.term_label,r.course,r.teacher].filter(Boolean).join(" · ");
      return name.toLowerCase().includes(q)?[h("option",{value:String(i),text:name})]:[];
    }));
  }
  function addStage(value=""){
    const name=short("階段名稱",value),areas=[],body=h("div"),node=h("section",{class:"edit-row"});
    const stage={name,areas,node,addArea};
    function addArea(data={}){
      const label=short("繳交區名稱",data.name||""),official=short("正式截止",data.official||""),internal=short("內部截止",data.internal||"");
      for(const f of [official,internal])f.input.placeholder="YYYY-MM-DD 或 YYYY-MM-DDTHH:mm";
      if(data.assignment){label.input.readOnly=true;official.input.readOnly=true;}
      const item={read:()=>({name:label.read(),official:official.read(),internal:internal.read(),assignment:data.assignment})};
      const row=h("div",{class:"intake-fields"},label,official,internal,button("移除繳交區",()=>{
        areas.splice(areas.indexOf(item),1);row.remove();changed();
      }));
      areas.push(item);body.append(row);changed();
    }
    node.append(name,body,h("div",{class:"actions"},button("新增繳交區",()=>addArea()),button("移除階段",()=>{
      stages.splice(stages.indexOf(stage),1);node.remove();changed();
    })));
    stages.push(stage);list.append(node);changed();return stage;
  }
  function use(c){
    inputs.non_course.input.value="";inputs.course.input.disabled=false;
    for(const k of ["course","teacher","term_label"])inputs[k].input.value=c[k]||"";
    suggest();changed();
  }
  choose.onchange=async()=>{
    const ticket=++epoch;
    selected=null;fill(activities);changed();
    if(!choose.value){use({});return;}
    const row=[...local,...remote][Number(choose.value)];
    if(!row.id){use(row);return;}
    try{
      fill(activities,note("正在讀取選定課程的教師與作業名稱…"));
      const r=await lookup({course:row.id});
      if(ticket!==epoch)return;
      selected=row.id;use(r.course.alias?{course:r.course.alias}:r.course);
      const notices=h("div");
      fill(activities,note([r.course.course,r.course.teacher,r.course.term_label].filter(Boolean).join(" · ")),
        r.news&&action("讀取本課公告",async()=>{
          const {posts}=await lookup({course:row.id,news:true});
          if(epoch!==ticket)return;
          fill(notices,...posts.map(x=>h("details",{},h("summary",{text:x.title}),note(x.date),note(x.text),note(x.files.join("、")))),!posts.length&&note("未解析到公告首文。"));
        }),notices,note(r.areas.length?"選取要讀取的作業，未選項目不加入。":"未解析到可選作業，請人工核對。"),
        ...r.areas.map(a=>{
          const detail=h("div");
          return h("div",{},action("唯讀查看 · "+a.name,async()=>{
            const x=await lookup({course:row.id,assignment:a.assignment});
            if(ticket!==epoch)return;
            const item=x.areas.find(v=>v.assignment===a.assignment);
            const dest=h("select",{"aria-label":"加入哪個階段"});
            function update(){fill(dest,h("option",{value:"",text:"新增階段"}),...stages.map((s,i)=>h("option",{value:i,text:s.name.read()||"未命名階段"})));}
            update();dest.onfocus=update;
            fill(detail,note(item.files?.join("、")||""),note(item.description||"沒有可辨識的要求"),note((item.deadline_text||"請人工核對截止")+" · 附件 "+item.attachments+" 件，未下載"),
              note(/小考|練習|隨堂/.test(item.name)?"可能為一般作業，不需新增專題。":"請判斷是否延續既有研究。"),
              dest,button("加入選定階段",()=>{
                const chosen=dest.value===""?addStage(item.name.match(/期中|期末/)?.[0]||"探索"):stages[Number(dest.value)];
                if(chosen)chosen.addArea(item.alias?{name:item.alias,assignment:item.assignment}:item);
              }));
          }),detail);
        }));
    }catch(err){if(ticket===epoch)fill(activities,errorBanner(err));}
  };
  search.input.oninput=options;
  api("/api/intake/courses").then(r=>{local.push(...r.courses);options();}).catch(e=>fill(info,errorBanner(e)));
  suggest();options();
  const end=action("結束平台讀取",async()=>{
    await post("/api/intake/moodle/close",{});epoch++;selected=null;remote.length=0;options();fill(activities);changed();
    end.hidden=true;start.hidden=false;
    fill(info,note("已清除本機連線工作階段。"));
  });
  end.hidden=true;
  function display(r){
    remote.splice(0,remote.length,...r.courses);search.input.value="";options();
    fill(info,note(r.source+" · "+remote.length+" 門，請從清單選取。"));end.hidden=false;start.hidden=true;
  }
  const start=action("從學習平台選取",async()=>{
    const s=await api("/api/integrations/Moodle/status");
    if(!s.limited){display(await post("/api/intake/moodle",{}));return;}
    if(s.limited.ready&&(s.school.active||s.school.saved)){
      try{display(await resumeSchool());return;}
      catch(e){fill(info,errorBanner(e));}
    }
    Modal.push(platform("Moodle",()=>{},display));
  });
  function purge(){
    epoch++;selected=null;remote.length=0;options();fill(activities);fill(info);end.hidden=true;start.hidden=false;
  }
  const lifecycle=new AbortController();
  window.addEventListener("school-closed",purge,{signal:lifecycle.signal});
  const monitor=setInterval(async()=>{
    if(!panel.isConnected){clearInterval(monitor);lifecycle.abort();return;}
    if(!remote.length)return;
    try{
      const s=await api("/api/integrations/Moodle/status");
      if(!s.school||s.school.active)return;
    }catch{}
    purge();fill(info,note("登入已到期或無法確認連線，請重新連接。"));
  },10000);
  const courseFields=h("div",{},h("div",{class:"intake-fields"},search,choose,start,end),info,activities,
    h("div",{class:"intake-fields"},inputs.course,inputs.term_label,inputs.teacher),courses,
    button("加入跨課程",()=>{
      const f=short("其他課程名稱");
      const row=h("div",{class:"intake-fields"},f,button("移除課程",()=>{extras.splice(extras.indexOf(f),1);row.remove();changed();}));
      extras.push(f);courses.append(row);changed();
    },"link-btn"));
  const size=short("預計人數"),outputs=short("繳交成果（頓號分隔）"),req=short("老師要求");
  let brief=false;
  for(const f of [size,outputs,req])f.input.oninput=()=>brief=true;
  const panel=h("div",{hidden:true},h("div",{class:"intake-fields"},inputs.non_course,existing,inputs.kind),
    courseFields,h("div",{class:"intake-fields"},title,inputs.topic,size),h("div",{class:"intake-fields"},req,outputs),
    list,button("新增階段",()=>addStage()));
  function apply(p){
    for(const k of ["course","teacher","term_label","kind","topic"])inputs[k].input.value=p.fields[k]||"";
    const {brief:b,stages:rows}=p.layout;
    title.input.value=p.layout.title;size.input.value=b.team_size||"";outputs.input.value=b.outputs.join("、");req.input.value=b.requirement;brief=true;
    if(p.fields.non_course){inputs.non_course.input.value="是";courseFields.hidden=true;}
    if(!stages.length)for(const r of rows){const st=addStage(r.name);r.areas.forEach(st.addArea);}
    const prev=existing.value;suggest();existing.value=prev;
    panel.hidden=false;changed();panel.scrollIntoView({block:"nearest"});
  }
  return {panel,apply,read:()=>({title:title.read(),extend:Number(existing.value)||null,moodle:selected,
    ...(brief?{brief:{team_size:size.read()?Number(size.read()):null,outputs:outputs.read().split(/[、,，]/).filter(Boolean),requirement:req.read()}}:{}),
    courses:courseFields.hidden?[]:extras.map(x=>({course:x.read()})),stages:stages.map(x=>({name:x.name.read(),areas:x.areas.map(a=>a.read())})).filter(x=>x.name||x.areas.length)})};
}
