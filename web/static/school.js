import {post,session} from "./api.js";
import {h,fill,Modal,errorBanner} from "./ui.js";
import {note,button} from "./components.js";
import {action} from "./actions.js";
import {propose,fold} from "./records.js";

const path="/api/intake/moodle/session",base="/api/integrations/Moodle";
let owner;
export function lookup(payload){
  return post("/api/intake/moodle",{...payload,owner});
}
export async function resumeSchool(){
  const r=await post(path,{action:"resume",...(owner?{owner}:{})});
  if(r.owner)owner=r.owner;
  return r;
}
function clear(){
  owner=null;
  window.dispatchEvent(new Event("school-closed"));
}
export function school(p,s,refresh,receive){
  const {saved,active,failed,seconds}=s.school;
  const valid=s.limited.ready;
  const status=active?"已登入 · 剩餘 "+seconds+" 秒":failed?"登入未完成，已停止自動登入":valid?"可由本人登入":s.limited.reason;
  const input=(label,type)=>h("input",{type,"aria-label":label,autocomplete:"off"});
  const user=input("學校帳號","text"),pass=input("學校密碼","password");
  const save=input("安全保存","checkbox"),auto=input("自動登入","checkbox"),agree=input("確認本人唯讀","checkbox");
  const msg=h("div",{role:"status"});
  const toggle=h("label",{hidden:true},auto,session.formal?" 校方允許自動登入，允許 Agent 按需重新登入":" 校方允許自動登入，啟用 7 天內按需重新登入");
  save.onchange=()=>{toggle.hidden=!save.checked;if(!save.checked)auto.checked=false;};
  async function disconnect(forget){
    await post(path,{action:forget?"forget":"disconnect"});clear();await refresh();
  }
  async function login(useSaved){
    if(!agree.checked && !(session.formal&&useSaved))throw Error("請先核對本人及唯讀範圍。");
    const data={action:useSaved?"saved":"login",policy:true};
    if(!useSaved){
      if(!user.value.trim()||!pass.value)throw Error("請填寫學校獨立帳號與密碼。");
      Object.assign(data,{username:user.value.trim(),password:pass.value,save:save.checked,auto:auto.checked});
    }
    user.value=pass.value="";
    fill(msg,note("核對登入與本人儀表板中…"));
    try{
      const r=await post(path,data);
      owner=r.owner;
      if(receive){Modal.back();receive(r);}
      else await refresh("已取得 "+r.courses.length+" 門候選課程，請從新增專題選取。");
    }catch(e){clear();fill(msg,errorBanner(e));}
    finally{delete data.username;delete data.password;}
  }
  const form=h("section",{class:"school-auth"},h("strong",{text:"Moodle 3.5 · "+status}),
    note(s.limited.scope+(session.formal?"。連線有效期間最多 120 次請求。新增專題可另一次授權讀取相關老師附件，不繳交、不讀討論回覆。":"。10 分鐘內最多 60 次校方請求，不下載、不繳交、不讀討論回覆。")),
    h("small",{text:"公開展示版未設定校方站點"}),
    note(session.formal?"校方頁面與本機登入不共用 Cookie。遇到額外驗證時停止。選定的課程與作業可保留原始名稱及要求。":"校方頁面與本機登入不共用 Cookie。遇到額外驗證時停止。課程原文只暫存，專題只保留代稱。"));
  if(session.formal&&!active){
    form.append(h("label",{},agree," 本人同意依校方規範唯讀本人可查看的課程，帳密僅經本機傳送至校方"),
      ...(saved?[action("使用已保存的帳密登入",()=>login(true))]:[]),
      h("div",{class:"intake-fields"},h("label",{},"學校帳號",user),h("label",{},"學校密碼",pass)),
      h("label",{},save," 使用 Windows 帳戶加密保存"),toggle,action("登入並讀取課程",()=>login(false),"btn primary"),msg);
  }else if(!session.formal&&p.mode!=="已授權"){
    if(p.credential_state!=="已設定")form.append(action("我有校方帳號，開始設定",async()=>{
      await post(base+"/credential",{configured:true,hint:null});await refresh();
    }));
    else form.append(propose("核對唯讀範圍",base+"/authorize",()=>({scopes:[s.limited.scope]}),refresh));
  }else if(!session.formal&&!s.authorization.real_connection_allowed){
    form.append(propose("申請實際連線授權",base+"/real/request",()=>({}),refresh));
  }else if(!session.formal&&valid&&!active){
    form.append(h("label",{},agree," 本人同意依校方規範唯讀本人可查看的課程，帳密僅經本機傳送至校方"),
      ...(saved?[action("使用已保存的帳密登入",()=>login(true))]:[]),
      h("div",{class:"intake-fields"},h("label",{},"學校帳號",user),h("label",{},"學校密碼",pass)),
      h("label",{},save," 使用 Windows 帳戶加密保存"+(saved?"（不勾選會移除原憑證）":"")),toggle,
      action(saved?"更新並登入":"登入並讀取課程",()=>login(false),"btn primary"),msg);
  }
  if(active)form.append(action("結束平台讀取",()=>disconnect(false)));
  if(saved)form.append(action("移除已保存帳密並停止自動登入",()=>disconnect(true)));
  if(session.formal&&p.mode==="已授權"&&!saved)form.append(action("解除連接並撤銷授權",()=>disconnect(true)));
  if(!session.formal&&p.mode==="已授權")form.append(fold("授權管理",
    s.authorization.real_connection_allowed&&action("撤回連線並清除憑證",async()=>{await post(base+"/real/revoke",{});clear();await refresh();}),
    action("撤銷平台授權",async()=>{await post(base+"/revoke",{});clear();await refresh();})));
  return form;
}
