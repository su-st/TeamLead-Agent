import {api,post,state} from './api.js';
import {h,fill,Modal,errorBanner} from './ui.js';
import {button,note} from './components.js';
import {action} from './actions.js';
import {upload} from './uploads.js';
import {platform} from './capabilities.js';

// Formal creation only. The existing manual editor remains available as a fallback.
export function personalCreation(form,data,legacy){
  const result=h('div',{'aria-live':'polite',class:'personal-intake-result'});
  const automatic=h('div',{class:'intake-work'}),shell=h('div');
  const status=h('div',{role:'status'}),courseSlot=h('div');
  let options={},seq=0,working=false,mode='auto',manual=null;
  let rulesOnly=false;
  const courseInput=h("input",{type:"text",placeholder:"課程名稱","aria-label":"課程名稱"});
  const current=()=>({text:data.text,files:[...data.files]});
  const same=s=>s.text===data.text&&s.files.length===data.files.length&&s.files.every((f,i)=>f===data.files[i]);
  const invalidate=()=>{seq++;options={};fill(result);};
  form.addEventListener('input',()=>{if(mode==='auto')invalidate();});
  form.addEventListener('change',()=>{if(mode==='auto')invalidate();});
  form.addEventListener('click',e=>{if(mode==='auto'&&e.target.closest('.attachment'))invalidate();});
  const setMode=()=>{
    if(working)return;
    seq++;fill(result);
    if(mode==='auto'){
      mode='manual';if(!manual)manual=legacy(form,data,true,()=>[...chosen],options.manual_course||courseInput.value.trim());
      else {manual.prepend(form);manual.dispatchEvent(new Event("change"));}
      automatic.hidden=true;manual.hidden=false;shell.append(manual);
      toggle.textContent='返回 Agent 分析';
    }else{
      const name=manual.querySelector('[aria-label="課程名稱"]')?.value.trim();
      if(name)courseInput.value=name;
      mode='auto';manual.hidden=true;automatic.hidden=false;automatic.prepend(form);
      toggle.textContent='進階手動設定';options=name?{manual_course:name}:{};
    }
  };
  const toggle=button('進階手動設定',setMode,'link-btn');
  async function connect(){
    Modal.push(platform('Moodle',()=>refreshStatus(),()=>refreshStatus()));
  }
  const online=h("input",{type:"checkbox","aria-label":"讀取已登入的 Moodle 課程"});
  online.onchange=()=>{rulesOnly=false;invalidate();};
  const chosen=(data.savedIntake??=new Set()),savedRows=h("div");
  const saved=h("details",{class:"fold"},h("summary",{text:"選用已保存的建案附件"}),savedRows);
  saved.ontoggle=async()=>{
    if(!saved.open||saved.dataset.loaded)return;
    fill(savedRows,note("正在查詢本機附件…"));
    try{
      const {files}=await post("/api/intake/personal",{saved:true});
      fill(savedRows,note(files.length?"僅列出尚未歸入專題的可用附件。已建案的文件仍保留在原專題。":"目前沒有可選用的本機建案附件。"),
        ...files.map(f=>{
          const box=h("input",{type:"checkbox"});
          box.checked=chosen.has(f.id);
          box.onchange=()=>{if(box.checked)chosen.add(f.id);else chosen.delete(f.id);invalidate();};
          return h("label",{class:"resource-row"},box,f.name+" · "+f.source+" · "+f.date);
        }));
      saved.dataset.loaded="1";
    }catch(e){fill(savedRows,errorBanner(e));}
  };
  async function refreshStatus(){
    try{
      const s=await api('/api/integrations/Moodle/status');
      if(!s.school?.active)online.checked=false;
      fill(status,s.school?.active?h("label",{},online," 同時讀取已登入的 Moodle 課程"):
        note(s.school?.saved?"已保存 Moodle 登入資料，本次不會自動登入。":"Moodle 未登入，可直接使用本機附件。"),
        !s.school?.active&&button("連接 Moodle",connect,"link-btn"));
    }catch(e){online.checked=false;fill(status,note("無法確認 Moodle 狀態，仍可使用本機附件。"),button("連接 Moodle",connect,"link-btn"));}
  }
  const retry=patch=>{options={...options,...patch};return run();};
  const selectCourse=rows=>{
    const q=h('input',{type:'search',placeholder:'搜尋課程或學期','aria-label':'搜尋課程'}),select=h('select',{'aria-label':'關聯課程'});
    function update(){const term=q.value.trim().toLowerCase();fill(select,h('option',{value:'',text:'選擇課程'}),...rows.filter(c=>[c.course,c.term_label,c.teacher].join(' ').toLowerCase().includes(term)).map(c=>h('option',{value:c.id,text:[c.course,c.term_label,c.teacher].filter(Boolean).join(' · ')})));}
    q.oninput=update;update();
    return h('div',{class:'form'},q,select,action('使用這門課程',()=>{
      if(!select.value)throw Error('請先選擇課程。');
      return retry({course_id:Number(select.value),manual_course:null,standalone:false,project_id:null,assignment_ids:null});
    }));
  };
  const manualCourse=()=>{
    const name=courseInput;
    return h('details',{class:'fold',open:true},h('summary',{text:'手動補充課程'}),name,
      action('使用此課名',()=>{if(!name.value.trim())throw Error('請填課名。');return retry({manual_course:name.value.trim(),course_id:null,standalone:false,project_id:null,assignment_ids:null});}),
      action('這不是課程專題',()=>retry({standalone:true,manual_course:null,course_id:null,project_id:null,assignment_ids:null})));
  };
  const chooseAssignments=r=>{
    const checks=r.assignments.map(a=>({a,box:h('input',{type:'checkbox'})}));
    return h('div',{class:'form'},...checks.map(({a,box})=>h('label',{class:'resource-row'},box,a.name)),
      action('分析選定作業',()=>retry({course_id:r.course.id,assignment_ids:checks.filter(x=>x.box.checked).map(x=>x.a.assignment)})));
  };
  const previewView=(r,snapshot,version)=>{
    const p=r.preview,l=p.layout,b=l.brief,f=p.fields;
    const analysis=r.document_analysis,news=analysis?.news_info;
    const stageNodes=l.stages.map(st=>{
      const req=st.requirements||[],docs=st.source_docs||[];
      const main=[];
      for(const match of [/原型|實作|系統開發/,/使用者|試用|測試/,/展示影片|操作影片|錄影/]){
        const item=req.find(q=>match.test(q.text)&&!main.some(x=>x.text===q.text));
        if(item)main.push(item);
      }
      for(const item of req)if(main.length<3&&!main.some(x=>x.text===item.text))main.push(item);
      const body=[
        main.length>0&&h('div',{},h('strong',{text:'主要成果要求'})),
        ...main.map(q=>h('div',{text:'・'+(q.text.length>88?q.text.slice(0,88)+'…':q.text)})),
        note('正式繳交項目 · '+(st.outputs?.join('、')||'待確認')),
        ...st.areas.map(a=>h('details',{class:'fold'},h('summary',{text:a.name+' · '+(a.official?.replace('T',' ')||a.deadline_text||'截止待確認')}),
          a.description&&h('p',{class:'preserve',text:a.description}),a.deadline_text&&note('平台原文：'+a.deadline_text),
          a.files?.length>0&&note('附件：'+a.files.join('、')))),
        req.length>0&&h('details',{class:'fold'},h('summary',{text:'完整規格與依據（'+req.length+' 項）'}),
          ...req.map(q=>h('div',{},h('p',{text:q.text}),note('來源：'+q.source)))),
        docs.length>0&&h('details',{class:'fold'},h('summary',{text:'來源文件（'+docs.length+' 份）'}),
          ...docs.map(x=>note(x.name+' · '+x.source)))];
      return st.completed?h('details',{class:'fold'},h('summary',{text:st.name+' · 已完成（本人聲明，保留歷史）'}),...body):
        h('section',{class:'edit-row'},h('strong',{text:st.name+(l.current_stage===st.name?' · 進行中':' · 尚未開始')}),...body);
    });
    const details=h('details',{class:'fold'},h('summary',{text:'分析依據與尚未確認資訊'}),
      b.requirement&&note('要求摘錄：'+b.requirement),r.advice&&note('模型建議：'+r.advice),
      ...Object.entries(p.sources||{}).map(([k,v])=>note(({course:'課程',teacher:'教師',topic:'題目',kind:'類型',deadlines:'截止日',term_label:'學期'}[k]||k)+'：'+v)),
      note('補充人數、階段狀態或專題名稱不會重新讀取 Moodle。'));
    const kind=p.ready?null:h('div',{class:'actions'},note(p.question||'請補充必要資料'),
      ...['個人','小組'].map(k=>action(k,()=>{
        if(working||creating||!same(snapshot)||version!==seq)throw Error('需求已更改，請重新分析。');
        options.kind=k;
        // The analysis already exists; choosing the type does not require another model call.
        r.payload.overrides.kind=k;p.fields.kind=k;p.missing_required=p.missing_required.filter(x=>x!=='kind');p.ready=p.missing_required.length===0;
        previewView(r,snapshot,version);
      })));
    const correction=h('textarea',{rows:2,placeholder:'補充或修正，例如：實作屬於期末，期中已完成。','aria-label':'補充與修正'});
    const correct=action('套用補充',async()=>{
      if(!correction.value.trim())throw Error('請輸入要補充的資訊。');
      if(working||creating||version!==seq||!same(snapshot))throw Error('建議正在更新或內容已變動。');
      working=true;
      try{
        const updated=await post('/api/intake/personal',{previous:r.payload,correction:correction.value.trim()});
        if(version!==seq||mode!=='auto'||!same(snapshot))return;
        data.text=updated.payload.text;
        form.querySelector('textarea').value=data.text;
        previewView({...r,...updated,corrected:true},current(),++seq);
      }finally{working=false;}
    });
    let creating=false,confirmation=null;
    const confirm=action(l.extend?'確認延續專題':'確認建立專題',async()=>{
      if(working||creating||!same(snapshot)||version!==seq)throw Error('需求已更改，請重新分析。');
      if(correction.value.trim())throw Error('尚有補充未套用，請先套用或清空。');
      creating=true;
      try{
        if(!confirmation){const c=await post('/api/projects/preview',r.payload);confirmation=c.preview_id;if(!confirmation)throw Error('建立方案尚未就緒。');}
        const c=await api('/api/confirmations/'+confirmation);
        const res=await post('/api/projects/create',{preview_id:confirmation,rev:c.rev});
        if(!res.project_id)throw Error('尚未取得建立結果，請查看專題清單。');
        state.drafts.delete('create');
        // The existing project conversation is the default destination after creation.
        Object.assign(state.assistant,{scope:String(res.project_id),mode:'對話',main:true,context:null,preview:null});
        Modal.close();if(location.hash==='#/page/assistant')window.dispatchEvent(new HashChangeEvent('hashchange'));else location.hash='#/page/assistant';
      }finally{creating=false;}
    },'btn primary');
    fill(result,h('h3',{text:l.extend?'延續既有專題建議':'專題建立建議'}),h('strong',{text:l.title}),
      note([f.course,f.term_label,f.teacher,f.kind,b.team_size&&'預計 '+b.team_size+' 人',f.topic||'題目尚未確定'].filter(Boolean).join(' · ')),
      r.corrected&&note('已局部更新，沿用原附件及分析結果。'),
      ...stageNodes,
      analysis?.rules_only&&analysis.files>0&&note('附件 '+analysis.files+' 份 · 依原文及規則整理'),
      analysis&&!analysis.rules_only&&analysis.files>0&&note('附件 '+analysis.files+' 份 · 模型完成 '+analysis.successful_chunks+'/'+analysis.total_chunks+' 段（沿用 '+analysis.cached+' 段）'+(analysis.incomplete?' · 分析未完成':'')),
      analysis?.pending?.length>0&&h('details',{class:'fold'},h('summary',{text:'未完成的分段'}),...analysis.pending.map(x=>note(x))),
      news&&news.state!=='未選平台課程'&&note('公告 · '+news.state+' · 已讀 '+news.scanned+' 則，符合 '+analysis.news+' 則，篩除 '+news.filtered+' 則'),
      r.models?.length>0&&note('本機分析 · '+r.models.join('、')),
      ...r.warnings.map(x=>note(x)),details,kind,
      correction,h('div',{class:'actions'},correct,p.ready&&confirm));
    requestAnimationFrame(()=>{if(version===seq&&result.isConnected)result.scrollIntoView({block:'start'});});
  };
  async function run(){
    if(working)return;
    working=true;toggle.disabled=true;const version=++seq,snapshot=current();
    fill(result,note(online.checked?'正在讀取課程、既有專題與附件，並分析建立建議…':'正在使用本機資料與所選附件分析，不連線 Moodle…'));
    try{
      const ids=[...chosen];
      for(const file of snapshot.files)ids.push(await upload(file,'專題預覽'));
      const opts=Object.fromEntries(Object.entries(options).filter(([,v])=>v!==null&&v!==undefined));
      if(!online.checked)for(const k of ['course_id','assignment_ids','download_consent'])delete opts[k];
      const r=await post('/api/intake/personal',{text:snapshot.text,attachment_ids:[...new Set(ids)],offline:!online.checked,rules_only:rulesOnly,...opts});
      if(version!==seq||!same(snapshot)||mode!=='auto')return;
      if(r.course?.id)options.course_id=r.course.id;
      if(r.preview)previewView(r,snapshot,version);
      else fill(result,h('h3',{text:r.question||'需要補充資訊'}),...r.warnings.map(note),
        r.attachment_consent&&h('div',{class:'actions'},note('允許後可在已授權課程範圍內持續下載老師相關文件，僅本機分析，不上傳至雲端或繳交作業。'),
          action('允許相關附件讀取',()=>retry({download_consent:true,course_id:r.course.id})),action('這次只讀文字',()=>retry({download_consent:false,course_id:r.course.id}))),
        r.courses?.length>0&&selectCourse(r.courses),r.assignments&&chooseAssignments(r),
        r.projects&&h('div',{class:'form'},...r.projects.map(p=>action('延續 '+p.name,()=>retry({project_id:p.id}))),
          action('建立獨立專題',()=>{data.text+='\n本次另建獨立專題，題目不同。';form.querySelector('textarea').value=data.text;return retry({project_id:null});})),
        r.existing&&button('進入既有專題',()=>{Modal.close();location.hash='#/project/'+r.existing;}),
        !r.attachment_consent&&!r.assignments&&!r.projects&&!r.existing&&manualCourse());
      if(online.checked)void refreshStatus();
    }catch(e){if(version===seq&&mode==='auto')fill(result,errorBanner(e),
      note('已保留本次需求及附件，可補充課名或改用免模型預覽。'),manualCourse());}
    finally{working=false;toggle.disabled=false;form.redraw();}
  }
  function start(local){
    if(working)return;
    rulesOnly=local;
    if(local){
      online.checked=false;
      delete options.course_id;delete options.assignment_ids;delete options.download_consent;
    }
    if(courseInput.isConnected)options.manual_course=courseInput.value.trim()||null;
    return run();
  }
  const analyze=action('分析需求',()=>start(false),'btn primary');
  const fallback=action('免模型預覽',()=>start(true));
  courseSlot.append(status,saved);
  automatic.append(form,courseSlot,note('可直接描述課程、延續的研究及老師要求。Agent 會先整理建立建議，不會直接建立專題。'),h('div',{class:'actions'},analyze,fallback),result);
  shell.append(automatic,toggle);refreshStatus();return shell;
}
