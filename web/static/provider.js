import {post,session} from "./api.js";
import {action} from "./actions.js";
import {note} from "./components.js";
import {h,fill,errorBanner} from "./ui.js";
import {actions,details} from "./controls.js";

export function provider(service){
  const el=h("div"),path="/api/station/catalog";
  const request=(action,fields={})=>post(path,{action,service,...fields});
  const domains={Gemini:"generativelanguage.googleapis.com",OpenAI:"api.openai.com",Claude:"api.anthropic.com"};
  const portals={Gemini:"https://aistudio.google.com/apikey",OpenAI:"https://platform.openai.com/api-keys",Claude:"https://platform.claude.com/settings/keys"};
  function draw(x){
    const key=h("input",{type:"password",autocomplete:"off","aria-label":"API 金鑰",placeholder:"API 金鑰"});
    const save=h("input",{type:"checkbox"}),msg=h("div",{role:"status"});
    async function run(op){
      const args=op==="verify"?{key:key.value.trim(),save:save.checked}:{};
      key.value="";
      fill(msg,note("處理中…"));
      try{draw(await request(op,args));}
      catch(e){fill(msg,errorBanner(e));}
      finally{delete args.key;}
    }
    const rows=h("div");
    const search=h("input",{type:"search",placeholder:"搜尋型號","aria-label":"搜尋型號",oninput:filter});
    function filter(){
      fill(rows,...x.models.filter(m=>m.name.toLowerCase().includes(search.value.toLowerCase())).map(m=>
        h("div",{class:"resource-row"},h("strong",{text:m.name}),m.generate&&"支援內容生成",m.context&&"輸入上限 "+m.context+" tokens")));
    }
    filter();
    fill(el,h("h3",{text:"API 金鑰與可用模型"}),
      note((x.saved?"已加密保存":x.session?"只在本次執行保留":"未保存")+" · "+(x.verified?"清單驗證時間 "+x.verified:"本次尚未驗證")),
      note("只向 "+domains[service]+" 讀取型號。無推論、不傳專題。餘額與免費資格未知，未授予付費權限。"),
      h("a",{href:portals[service],target:"_blank",rel:"noopener noreferrer",text:"前往官方金鑰管理 ↗"}),
      actions(key,h("label",{},save," 用 Windows 帳戶加密保存")),
      x.saved&&note("更新成功時，未勾選保存會移除原有金鑰。"),
      actions(action(x.saved||x.session?"驗證並更新金鑰":"驗證金鑰並讀取型號",()=>run("verify")),
        (x.saved||x.session)&&action("重新驗證並同步",()=>run("refresh")),
        session.formal&&service==="Gemini"&&!x.saved&&action("沿用 8646 已加密保存的金鑰",()=>run("import")),
        (x.saved||x.session)&&action("解除連接並移除金鑰",()=>run("forget"))),msg,
      x.verified&&details("型號清單 · "+x.models.length+(x.partial?"（部分）":""),search,rows));
  }
  request("status").then(draw).catch(e=>fill(el,errorBanner(e)));
  return el;
}