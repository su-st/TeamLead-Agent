import {provider} from "./provider.js";
import {formalService} from "./formal.js";
import {api,post,session,state} from "./api.js";
import {h,fill,Modal,errorBanner} from "./ui.js";
import {button,note,picker,paneView} from "./components.js";
import {action,decision} from "./actions.js";
import {details,actions} from "./controls.js";
import {servicesTab} from "./services.js";
import {model} from "./access.js";


import {usage,policy,hardware} from "./resource-center.js";
const endpoint="/api/station";
const title=text=>h("h3",{text});
const control=(action,values={})=>post(endpoint+"/control",{action,...values});

export function service(name){
  return paneView(name,async el=>{
    el.classList.add("resource-center");
    if(session.formal){el.append(formalService(name));return;}
    const local=name==="Ollama";
    if(session.station&&!local)el.append(provider(name));
    if(session.station!==name){
      if(session.station&&!local){
        el.append(note(name==="Gemini"?"此處只驗證清單。合成推論須在專用免費站核准。":"尚未開放推論，訂閱不代表 API 額度。"));return;
      }
      if(name==="Gemini"&&!session.station)el.append(button("模型方案與資料政策",()=>Modal.push(model())));
      el.append(note(["Gemini","Ollama"].includes(name)?"本模式禁止連接。請從對應的合成測試站啟動。":"尚未接通正式服務，訂閱不代表 API 授權。"));
      if(name==="Gemini")el.append(note("僅限已核實無法計費的免費方案。在 Gemini 專站聲明方案並選定專題後才輸入一次性金鑰。"));
      return;
    }
    const result=h("div",{role:"status"}),catalog=h("div"),modelArea=h("div");
    el.append(catalog,result,modelArea);
    let x=await api(endpoint),pidChoice="",count="2",expires;
    async function draw(){
      fill(modelArea);
      if(!x.model){
        if(local&&(await api("/api/settings/model-policy")).model_external)
          modelArea.append(note("合成資料權限仍有效，未選型前無法推論。"),action("撤銷模型資料權限",async()=>{
            await post("/api/permissions/revoke",{scope:"model:external",resource:"*"});await draw();
          }));
        return;
      }
      const policy=await api("/api/settings/model-policy");
      const project=picker("測試專題",[["","選擇合成專題"],...state.projects.map(p=>[p.id,p.name+(state.projects.filter(z=>z.name===p.name).length>1?" · #"+p.id:"")])],load,pidChoice);
      const box=h("div");
      let revision=0;
      async function load(){
        const version=++revision;
        pidChoice=project.value;const pid=Number(pidChoice);
        fill(box);
        if(!pid)return;
        const path="/api/projects/"+pid+"/model-budget";
        try{
          const data=await api(path);
          if(version!==revision||Number(project.value)!==pid)return;
          const p=data.current;
          const amount=picker("呼叫次數",Array.from({length:10},(_,i)=>[i+1,(i+1)+" 次"]),v=>count=v,count);
          const advice=h("input",{type:"checkbox"});
          function request(work){
            return action(work?"申請本機專題協作":"申請單次驗證",async()=>{
              const r=await post(path+"/request",{rev:data.rev,mode:work?"免費專題":"免費單次",model:x.alias,
                ...(work&&advice.checked?{local_advice:true}:{}),calls:work?Number(amount.value):1,minutes:work?15:5,ceiling:0,limit:0});
              const view=decision(r.confirmation_id,"設定");
              view.unmount=load;
              view.onDecision=load;
              Modal.push(view);
            });
          }
          if(!p||p.closed){
            if((!local||x.single)&&state.projects.length!==1){
              box.append(note("固定代號驗證限空白站建立的唯一控制專題。既有多專題請改用協作模式。"));
              return;
            }
            box.append(note(local&&!x.single?"NT$0 · 十五分鐘內，涵蓋本專題後續工作與重試。":"NT$0 · 單次限五分鐘及一個專題。"),
              local&&!x.single?h("div",{},h("label",{},advice," 允許本機自主檢查題目、分析任務風險（不含文件，共用次數）"),actions(amount,request(true))):request(false));
            return;
          }
          box.append(note(p.mode+" · 已預留 "+p.attempts+"／"+p.calls+" · "+p.expires+" 到期"),note(p.attempts>=p.calls?"核准次數已用完。":p.blocked||"已核准，送出前仍會核對資料授權。"));
          if(p.local_advice)box.append(note("授權範圍含本機題目檢查及任務風險分析，停用額度即停止。"));
          if(!p.blocked&&p.mode==="免費單次"){
            const key=h("input",{type:"password",autocomplete:"off","aria-label":"一次性 Gemini 金鑰",placeholder:"一次性 Gemini 金鑰"});
            if(!local)box.append(note("留空則使用本次已驗證且包含此型號的金鑰。"),key);
            box.append(note("僅送出「請只回覆合成測試代號 BLUE-27，不執行任何動作。」不重送，不使用備援。"),
              action("本人授權傳送一次",async()=>{
                const body={pid,budget:p.id};
                if(!local){if(key.value)body.key=key.value;else body.use_saved=true;key.value="";}
                fill(result,note("驗證中…"));
                try{
                  const r=await control("probe",body);
                  fill(result,note((r.matched?"收到指定代號":"未收到指定代號")+" · 回覆片段 "+r.chunks+(r.matched?"":"。服務有回應，內容未精確符合 BLUE-27，未通過且不重送。")));
                }catch(err){fill(result,errorBanner(err));}
                finally{delete body.key;await load();}
              },"btn primary"));
          }
          box.append(action("停用本專題額度",async()=>{await post(path+"/revoke",{rev:data.rev});await load();}));
        }catch(err){if(version===revision)fill(box,errorBanner(err));}
      }
      const toggle=action(policy.model_external?"撤銷模型資料權限":"授權合成資料",async()=>{
        await post("/api/permissions/"+(policy.model_external?"revoke":"grant"),{scope:"model:external",resource:"*",...(!policy.model_external?{note:name+" 測試站合成資料"}:{})});
        await draw();
      });
      fill(modelArea,title("方案與資料政策"),note(local?"本機免費 · 僅本測試站所有合成專題，文件須逐件授權。撤銷連接不會清除資料權限。":"僅限無法計費的免費帳戶，服務可能使用內容改善產品。只傳固定代號。"),
        actions(!local?button("模型方案與資料政策",()=>Modal.push(model())):"",toggle));
      if(!policy.model_external)return;
      if(local&&!x.single)modelArea.append(note("已可從新增專題逐次授權分析文字。建立後在此核准專題對話額度。"));
      if(state.projects.length){modelArea.append(project,box);await load();}
      else modelArea.append(note("請先建立一個合成專題。"));
    }
    const purpose=picker("連接用途",[["single","單次驗證"],["connect","專題協作與建案"]],()=>{});
    async function show(){
      expires=Date.now()+x.seconds*1000;
      fill(catalog);fill(modelArea);
      if(!local){catalog.append(note(x.model));return draw();}
      if(!x.seconds){
        pidChoice="";
        catalog.append(note("尚未連接 · 請先停用 Ollama 雲端並重新啟動服務。"),
          actions(purpose,action("已停用雲端，連接並同步",()=>update(purpose.value),"btn primary")),
          details("讀取範圍與時限",note("僅 127.0.0.1:11434，不下載。單次模式 5 分鐘內最多讀取 8 次，協作模式 15 分鐘內最多 80 次。每次同步讀兩份清單，協作頁每分鐘同步。推論另外授權。")));
        return;
      }
      catalog.append(actions(h("strong",{text:x.single?"單次驗證":"專題協作"}),action("立即同步",()=>update("sync")),action("撤銷連接",()=>update("revoke"))),
        note("上次同步 "+(x.updated||"未成功")+" · 可再讀取 "+x.reads+" 次 · "+Math.ceil(x.seconds/60)+" 分鐘內到期"),
        ...x.models.map(m=>h("div",{class:"resource-row"},h("strong",{text:m.name}),
          note((m.size/1073741824).toFixed(2)+" GiB · "+(m.loaded?"已載入":"未載入")),
          x.model===m.name?h("strong",{text:"已選用"}):action("選用 "+m.name,()=>update("select",{name:m.name,digest:m.digest})))) );
      if(!x.models.length)catalog.append(note("目前沒有可用的本機模型。"));
      await draw();
    }
    let busy=false;
    async function update(op,v){
      if(busy)return;
      busy=true;catalog.inert=true;modelArea.inert=true;
      try{
        x=await control(op,v);
        fill(result,op==="revoke"?note("已撤銷本次連接與模型選用。"):"");
        await show();
      }catch(err){
        fill(result,errorBanner(err));fill(modelArea);
        x=await api(endpoint);await show();
      }finally{busy=false;catalog.inert=false;modelArea.inert=false;}
    }
    await show();
    if(local){
      let next=Date.now()+60000;
      const timer=setInterval(async()=>{
        if(!el.isConnected){clearInterval(timer);return;}
        if(!x.seconds||busy)return;
        if(Date.now()>=expires){
          try{x=await api(endpoint);await show();}catch(e){fill(catalog,errorBanner(e));fill(modelArea);}
        }else if(!x.single&&!el.closest("[hidden]")&&!document.hidden&&Date.now()>=next){
          next=Date.now()+60000;await update("sync");
        }
      },1000);
    }
  });
}
export function resourceTab(tab){
  if(tab==="模型服務"){
    const row=name=>{
      const status=h("span",{text:session.station===name?"讀取中":"未啟用"});
      function refresh(){
        if(session.formal){
          post("/api/formal/models",{action:"status"}).then(async p=>{
            if(name==="Ollama")status.textContent=p.local_enabled?"已授權本機推論":"尚未啟用";
            else{const c=await post("/api/station/catalog",{action:"status",service:name});status.textContent=name==="Gemini"&&p.cloud_enabled?"已授權免費推論":c.saved||c.session?"已保存或連接 · 未啟用推論":"未連接";}
          }).catch(()=>status.textContent="狀態未知");return;
        }
        if(session.station!==name)return;
        api(endpoint).then(x=>{
          status.textContent=x.model?"已選用 "+x.model:x.updated?"清單已同步":"尚未連接";
          if(x.seconds&&status.isConnected)setTimeout(()=>{if(status.isConnected)refresh();},(x.seconds+1)*1000);
        }).catch(()=>status.textContent="狀態未知");
      }
      refresh();
      const open=button("查看 ›",()=>{
        const view=service(name);
        view.unmount=refresh;
        Modal.push(view);
      });
      open.setAttribute("aria-label",name+" ›");
      return h("div",{class:"resource-row"},h("div",{},h("strong",{text:name}),note(name==="Ollama"?"本機推論":name==="Gemini"?"API 服務":"待確認可用接入方式")),actions(status,open));
    };
    return h("div",{},title("本機模型服務"),row("Ollama"),title("雲端模型服務"),
      ...["Gemini","Claude","OpenAI"].map(row),servicesTab("模型服務"));
  }
  return tab==="本機資源"?hardware():tab==="資源策略"?policy():usage();
}
