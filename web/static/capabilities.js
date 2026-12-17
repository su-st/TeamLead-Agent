import {school} from "./school.js";
import {permitted} from "./connections.js";
import {connectionInfo,requireLiveMode,statusPath} from "./connections.js";
import {api,post,session} from "./api.js";
import {h,fill,Modal} from "./ui.js";
import {button,note,line,searchable,listRows} from "./components.js";
import {action,field} from "./actions.js";
import {records,propose,fold,row} from "./records.js";

export function skills(){
  return records("Skills 版本與測試",async load=>{
    const {skills}=await api("/api/skills");
    return [note("候選版本先在隔離環境測試。模擬結果不代表真實模型表現。"),
      searchable(skills,"搜尋能力",s=>line(s.name,(s.active_version?"使用第 "+s.active_version+" 版":"尚未啟用")+" · "+s.description,
        ()=>Modal.push(skill(s.slug,load))),s=>[s.name,s.slug,s.description].join(" "))];
  });
}
function skill(slug,refreshList){
  const path="/api/skills/"+encodeURIComponent(slug);
  const draft=field("候選版本內容");
  const code=field("專用代號"),name=field("專用版本名稱"),courses=field("適用課程"),forms=field("作業形式");
  function scopeList(f){
    const values=f.read().split(/[、,，\n]/).map(x=>x.trim()).filter(Boolean);
    if(values.length>20)throw Error("最多填寫 20 項");
    return values;
  }
  draft.input.maxLength=20000;draft.input.rows=6;
  return records("能力版本詳情",async load=>{
    const s=await api(path);
    return [h("h3",{text:s.name}),note(s.description),row("適用範圍",s.scope),row("目前啟用版本",s.active_version),
      draft,action("提出候選版本",async()=>{
        const r=await post(path+"/propose",{content:draft.read()});
        if(!r.unchanged)draft.input.value="";
        refreshList();await load((r.unchanged?"內容已存在，對應":"已新增")+"第 "+r.version_no+" 版");
      }),fold("建立專用版本",note("使用上方候選內容，至少指定一門課程或一種作業形式。多項請用頓號分隔。測試並核准後才依範圍選用。"),
        code,note("3 至 40 個小寫英文字母、數字或連字號"),name,courses,forms,
        action("建立專用候選",async()=>{
          const r=await post(path+"/variants",{slug:code.read(),name:name.read(),scope:{courses:scopeList(courses),forms:scopeList(forms)},content:draft.read()});
          refreshList();Modal.push(skill(r.slug,refreshList));
        })),...s.versions.reverse().map(v=>{
        const id=v.version_no,base=path+"/versions/"+id,t=v.test_result,approved=v.status==="已核准";
        return fold("第 "+id+" 版 · "+v.status+(s.active_version===id?" · 使用中":""),
          note([v.source,v.created_at,v.approved_by].filter(Boolean).join(" · ")),
          h("p",{class:"preserve",text:v.content}),button("複製至候選編輯區",()=>{draft.input.value=v.content;draft.input.focus();}),
          row("改善證據",v.evidence),t?.static?h("section",{},note("隔離模擬 · "+v.tested_at),
            row("靜態安全檢查",[t.static.passed?"通過":"未通過",...t.static.problems]),
            row("功能測試",[!t.functional.ran?"未執行":t.functional.problems.length?"未通過":"通過",...t.functional.problems]),
            row("提示雜湊",t.functional.prompt_sha),row("品質評估",[t.quality.status,t.quality.reason]),
            note("通過僅表示靜態及模擬功能檢查符合要求，不代表能力有效。"),
            row("與現行版本差異",t.diff_from_active)):note(t?.builtin?"內建版本，沒有三層測試紀錄":"尚無三層結果，品質未評估"),
          !approved&&v.status!=="已退役"&&action("執行隔離測試",async()=>{
            const r=await post(base+"/test",{});refreshList();await load("第 "+id+" 版"+r.status);
          }),
          s.active_version!==id&&(approved||v.status==="測試通過")&&propose(approved?"確認回滾":"確認啟用",base+"/activate",()=>({}),()=>{load();refreshList();}));
      })];
  });
}

const review={purpose:"用途",endpoint:"服務端點",data_sent:"將送出的資料",data_read:"讀取資料",account:"帳號需求",
  cost:"費用",permission:"必要權限",risks:"風險",local_exposure:"本機對外暴露"};
const disclaimer="設定、授權與模擬不代表已通過連線或查證。平台詳情列出最近一次檢查。";
export function platforms(){
  return records("平台技術審查與授權",async load=>{
    const x=await api("/api/integrations");
    return [note(disclaimer),...x.platforms.map(p=>line(p.platform,p.mode+" · "+p.credential_state,
      ()=>Modal.push(platform(p.platform,load))))];
  });
}
export function platform(name,parent=()=>{},receive){
  const path="/api/integrations/"+encodeURIComponent(name);
  let sample;
  return records(name+(session.formal&&name==="Moodle"?" 帳號與連接":" 技術審查"),async load=>{
    const [p,s]=await Promise.all([api(path),api(statusPath(name))]),configured=p.credential_state==="已設定",authorized=p.mode==="已授權";
    const scope=field("授權範圍（每行一項）",s.limited?.scope||p.scopes.join("\n"));
    if(s.limited)scope.input.readOnly=true;
    const doi=field("公開 DOI"),response=h("div");
    const lookup=name==="Crossref"&&s.limited?.ready&&fold("單筆公開書目",
      note("只傳送本人填入的公開 DOI，消耗一次授權。請勿貼上全文或私人連結。"),doi,
      action("本人同意送出本筆 DOI",async()=>{
        fill(response);
        const r=await post("/api/station/public-doi",{doi:doi.read()});
        fill(response,row("文獻存在",r.existence),row("書目正確",r.bibliography),row("支持論點",r.support),row("查得書目",r.item.title));
      }),response);
    const hint=field("設定位置說明（選填）",p.credential_hint);
    hint.input.maxLength=80;
    const refresh=(msg="")=>{parent();return load(msg);};
    if(s.school)return [school(p,s,refresh,receive),fold("技術審查",...Object.entries(review).map(([k,label])=>row(label,p.review[k])))];
    return [note(disclaimer),connectionInfo(name,s,refresh),lookup,row("授權紀錄",p.mode),row("憑證聲明",p.credential_state),row("已記錄範圍",p.scopes),
      ...Object.entries(review).map(([k,label])=>row(label,p.review[k])),
      action("執行本機模擬",async()=>{sample=await post(path+"/simulate",{});await refresh();}),
      sample?row("模擬資料 · 未連線",sample.result):null,
      note("僅填設定位置，請勿輸入密碼、金鑰或權杖。"),hint,
      !authorized&&action(configured?"取消設定聲明":"聲明已設定",async()=>{
        await post(path+"/credential",{configured:!configured,hint:configured?null:hint.read()||null});await refresh();
      }),configured&&!authorized?scope:null,
      configured&&!authorized&&propose("提出授權確認",path+"/authorize",()=>({scopes:scope.read().split("\n").map(x=>x.trim()).filter(Boolean)}),refresh),
      authorized&&fold("撤銷平台授權",note("保留使用紀錄。"),action("確定撤銷",async()=>{await post(path+"/revoke",{});await refresh();})),
      fold("最近使用紀錄（最多 20 筆）",listRows(p.events,e=>row(e.kind+(e.simulated?" · 模擬":""),[e.created_at,e.created_by,e.detail])))];
  });
}

export function literature(id){
  const path="/api/versions/"+id+"/literature";
  return records("文獻查證",async load=>{
    const [x,s]=await Promise.all([api(path),api(statusPath("Crossref"))]);
    const real=permitted(s);
    return [note("Crossref 只查書目欄位，無法從書目判定內容支持。模擬結果不可視為已查證。"),
      row("預計查詢來源（未送出）",Object.keys(x.prepare.sources)),row("不送出",x.prepare.not_sent),row("來源",x.prepare.sources),
      ...x.prepare.entries.map(e=>fold("書目 "+e.seq+" · "+e.entry,row("查詢欄位",e.query))),
      action("模擬文獻查證",async()=>{await post(path+"/simulate",{});await load("已記錄模擬，未對外查詢");}),
      real?action("送出書目至 Crossref 查證",async()=>{await requireLiveMode();const r=await post(path+"/verify",{});await load(r.reason||r.status);}):
      action("檢查查證授權",async()=>{const c=await api(statusPath("Crossref"));await load(permitted(c)?"授權已更新":[c.currently_authorized?"已授權，目前無法查證":"外部查證尚未授權，未送出",c.blocked_reason].filter(Boolean).join("。"));},"btn",false),
      row("摘要",x.checks.length?"已記錄 "+x.checks.length+" 筆，逐筆核對來源":"尚未查證"),listRows(x.checks.slice().reverse(),c=>h("section",{class:"edit-row"},
        h("strong",{text:c.entry_text}),note((c.simulated?"模擬 · ":"")+c.source+" · "+c.checked_at),
        row("文獻存在",c.existence),row("書目正確",c.bibliographic),row("內容支持論點",c.support),row("依據",c.evidence)),"尚無查證紀錄。")];
  });
}
export function coordination(){
  return records("跨課程協調",async load=>{
    const x=await api("/api/crosscourse");
    return [note(x.today+" · "+x.note),note("調整只提前組員截止日，老師的截止日不變。"),
      listRows(x.clashes,c=>h("section",{class:"edit-row"},h("p",{text:c.text}),
        c.add_days?propose("提出提前 "+c.add_days+" 天的確認","/api/crosscourse/apply",()=>({clash_id:c.id}),load):note("僅供參考，沒有可套用的調整。")),"目前沒有跨課程撞期。")];
  });
}
