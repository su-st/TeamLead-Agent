import {api,post,session} from "./api.js";
import {fill,h} from "./ui.js";
import {action,field} from "./actions.js";
import {paneView,note,listRows,picker} from "./components.js";

export function model(){
  return paneView("模型方案與資料政策",async el=>{
    const path="/api/settings/model-policy";
    function draw(p){
      const tier=field("服務方案",p.profile?.tier||"",["","免費","付費"]),memo=field("聲明備註");
      fill(el,h("h3",{text:p.mock?"模擬模式 · 未呼叫模型":"模型服務"}),
        note(p.profile?[p.profile.provider,p.profile.tier,p.profile.declared_at].join(" · "):"尚未聲明"),
        note("金鑰"+(p.key_configured?"已設定":"未設定")),note(p.disclosure?.text||""),
        note("外傳授權 "+(p.model_external?"有":"無")+" · 費用授權 "+(p.cost_model?"有":"無")),
        ...(session.station==="Ollama"?[note("請在模型服務中選用已安裝的本機模型。")]:
          [tier,memo,action("聲明方案",async()=>draw(await post(path+"/declare",{tier:tier.read(),note:memo.read()})))]));
    }
    draw(await api(path));
  });
}
export function permissions(){
  return paneView("管理授權",async el=>{
    const path="/api/permissions";
    function draw(p){
      const resource=field("授權資源"),memo=field("授權說明");
      const scope=picker("授權範圍",[["","請選擇範圍"],...p.scopes.map(x=>[x.scope,x.label])],()=>{});
      fill(el,scope,resource,note("請明確指定資源。* 代表全部，跨專題需填 project:3>project:5 等指定方向。"),memo,
        action("授予權限",async()=>{
          if(!resource.read()||!scope.value)throw Error("請指定範圍與資源。");
          draw(await post(path+"/grant",{scope:scope.value,resource:resource.read(),note:memo.read()}));
        }),h("h3",{text:"授權紀錄"}),listRows(p.grants,g=>h("div",{},note([g.scope,g.resource,g.granted_at,g.note,g.active?"有效":"失效"].join(" · ")),
          g.active&&action("撤銷授權",async()=>draw(await post(path+"/revoke",{scope:g.scope,resource:g.resource}))))));
    }
    draw(await api(path));
  });
}
export function consents(pid){
  return paneView("組員同意",async el=>{
    async function draw(){
      const p=await api("/api/projects/"+pid+"/consents");
      fill(el,note("現行方案 · "+(p.tier||"未聲明")),listRows(p.members,m=>{
        const method=field("紀錄方式"),choice=field("組員決定","",["",...m.allowed_decisions]);
        return h("section",{class:"edit-row"},h("strong",{text:m.name}),note(m.state==="同意"?"停止現行授權請選撤回。":m.state),
          note([m.decision,m.method,m.recorded_at,m.valid_for_current_tier?"目前有效":"尚無有效同意"].join(" · ")),method,choice,
          action("記錄決定",async()=>{
            try {
              await post("/api/members/"+m.member_id+"/external-consent",{decision:choice.read(),method:method.read()});
            } catch(e) {
              if(choice.read()==="拒絕"&&e.status===500)throw Error("拒絕紀錄未儲存。請勿視為授權已變更，請聯絡維護人員。");
              throw e;
            }
            await draw();
          }));
      }));
    }
    await draw();
  });
}
