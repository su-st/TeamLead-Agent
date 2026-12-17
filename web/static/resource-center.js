import {api,post,state} from "./api.js";
import {h,fill,Modal,errorBanner} from "./ui.js";
import {picker,note,button} from "./components.js";
import {details,actions} from "./controls.js";
import {action} from "./actions.js";
import {resources} from "./monitor.js";
import {servicesTab} from "./services.js";

const head=text=>h("h3",{text}),row=(name,...items)=>h("div",{class:"resource-row"},h("strong",{text:name}),...items);
function load(render){
  const box=h("div",{},note("讀取中…"));
  api("/api/resources/console").then(data=>render(box,data)).catch(e=>fill(box,errorBanner(e)));
  return box;
}
export function usage(){
  return load((box,{calls,policy})=>{
    const table=h("div");
    const select=(key,label,format=x=>x)=>picker(label,[["",label+" · 全部"],...[...new Set(calls.map(x=>String(x[key]??"未指定")))].map(x=>[x,format(x)])],draw);
    const projectName=id=>state.projects.find(p=>String(p.id)===id)?.name||id;
    const filters={provider:select("provider","服務"),role:select("role","Agent"),project_id:select("project_id","專題",projectName)};
    const date=h("input",{type:"date","aria-label":"使用日期",onchange:draw});
    function draw(){
      const rows=calls.filter(c=>(!date.value||c.started_at.startsWith(date.value))&&Object.entries(filters).every(([k,v])=>!v.value||String(c[k]??"未指定")===v.value));
      fill(table,note("最近 200 筆內符合 "+rows.length+" 筆"),...rows.map(x=>row(x.role,note([x.started_at,x.provider,x.model,x.mock?"模擬":"非模擬",x.status].join(" · ")),note("輸入／輸出 "+x.input_chars+"／"+x.output_chars+" 字"))));
    }
    const pool=h("div",{},row("專題額度","依專題核准，測試站上限 NT$0"));
    async function budgets(){
      const list=await Promise.all(state.projects.map(async p=>{
        const plan=(await api("/api/projects/"+p.id+"/model-budget")).current;
        if(!plan||plan.closed)return null;
        return row(p.name+" · #"+p.id,h("strong",{text:"剩餘 "+(plan.blocked?0:plan.calls-plan.attempts)+" 次"}),
          note("已預留 "+plan.attempts+" 次 · 待結算 "+plan.pending+" 次 · "+plan.expires+" 到期"),
          note(plan.blocked||plan.mode));
      }));
      pool.append(...list.filter(Boolean));
      if(!list.some(Boolean))pool.append(note("尚無有效的專題額度，服務端配額未知。"));
    }
    budgets().catch(e=>pool.append(errorBanner(e)));
    fill(box,head("目前可用資源"),row("Ollama","依本機負荷與授權次數"),pool,
      ...["Gemini","Claude API","OpenAI API"].map(n=>row(n,note("可用額度、重置時間與帳戶費用未知"))),
      row("本月額外支出","尚未取得 · 規劃上限 NT$"+policy.limits["每月"]),
      button("Agent 資源使用紀錄",()=>Modal.push(resources())),head("使用明細"),
      actions(...Object.values(filters),date),table);
    draw();
  });
}
export function policy(){
  return load((box,{policy:p,options})=>{
    const labels={model:"模型選擇",priority:"工作優先順序",reserve:"資源預留",review:"交叉核驗",local:"本機模型"};
    const billing={"Gemini":"https://aistudio.google.com/","Claude API":"https://platform.claude.com/","OpenAI API":"https://platform.openai.com/settings/organization/billing/overview"};
    async function save(field,key,value){
      p=await post("/api/resources/policy",{rev:p.rev,field,key,value});
    }
    const choose=(k,label)=>{
      const area=h("div");
      function draw(){
        fill(area,row(label,p.choices[k],button("✎ 編輯"+label,()=>{
          const x=picker(label,options[k].map(v=>[v,v]),()=>{},p.choices[k]);
          fill(area,row(label,x,actions(action("儲存",async()=>{await save("choices",k,x.value);draw();}),button("取消",draw))));
        },"link-btn")));
      }
      draw();return area;
    };
    function account([name,url]){
      const body=h("div");
      function draw(){
        const current=p.billing[name];
        const status=picker(name+" 計費狀態",["未知","未啟用計費","已啟用計費"].map(v=>[v,v]),()=>{},current?.status);
        fill(body,note(current?"本人聲明 · "+current.status+" · "+current.at:"尚無本人聲明"),note("餘額未知 · 未授予付費權限，測試站不開放付費"),
          actions(h("a",{href:url,target:"_blank",rel:"noopener noreferrer",text:"官方帳戶管理"}),status,
            action("更新計費狀態",async()=>{await save("billing",name,status.value);draw();})));
      }
      draw();return details(name+" · 帳務管理",body);
    }
    function limit(k){
      const input=h("input",{type:"number",min:0,max:1000000,value:p.limits[k],"aria-label":k});
      const status=h("span");
      input.oninput=()=>fill(status);
      return row(k+" NT$",input,actions(action("儲存"+k+"限制",async()=>{
        if(!input.value||!input.checkValidity())throw Error("費用上限不可為負數、小數或超過一百萬元。");
        const n=input.valueAsNumber;await save("limits",k,n);
        if(input.valueAsNumber===n)fill(status,"已儲存");
      }),status));
    }
    const monthly=h("div");
    function showMonthly(){
      fill(monthly,row("每月上限","NT$"+p.limits["每月"],button("✎ 修改每月上限",()=>{
        fill(monthly,limit("每月"),button("返回預算",showMonthly,"link-btn"));
      },"link-btn")));
    }
    showMonthly();
    const advice=h("div");
    function suggest(){
      fill(advice,action((p.suggest?"停止":"允許")+" Agent 提出付費建議",async()=>{await save("suggest","",!p.suggest);suggest();}),
        head("資源規劃 Agent 建議"),note(p.suggest?"缺少可核實的單價，暫無付費建議。可使用本機模型。":"目前不提出付費建議。"));
    }
    suggest();
    fill(box,head("規劃偏好"),note("偏好供規劃參考，不變更執行器、授權或核驗要求。"),
      ...Object.entries(labels).map(([k,v])=>choose(k,v)),head("費用與預算"),head("模型帳戶資源"),note("Ollama 不需儲值。"),
      ...Object.entries(billing).map(account),head("Agent 支出限制"),note("本月支出未知。下列為規劃金額，測試站實際上限固定 NT$0。"),
      monthly,details("進階資源限制",...["單次","任務","專題"].map(limit)),advice);
  });
}
export function hardware(){
  const box=h("div",{},note("取樣中…"));
  const gib=n=>(n/1073741824).toFixed(1)+" GiB";
  let timer,busy=false;
  async function sample(){
    if(busy)return;
    clearTimeout(timer);busy=true;
    try{
      const [m,x]=await Promise.all([api("/api/resources/machine"),api("/api/station")]);
      fill(box,head("本機負荷"),note(m.at+" · 每 10 秒更新"),
        row("CPU",m.cpu==null?"未知":m.cpu+"%"),row("記憶體",m.total?gib(m.free)+" 可用／"+gib(m.total):"未知"),
        ...(m.gpus?.length?m.gpus.map(g=>row(g.name,g.load+"% · VRAM "+g.used+" / "+g.total+" MiB")):[row("GPU","整體負荷未知")]),head("模型與顯示記憶體"),
        !x.models.length&&note("請先在模型服務同步本機清單。"),
        ...x.models.map(v=>row(v.name,note(v.loaded?"已載入":"未載入"),note(v.vram==null?"VRAM 未知":gib(v.vram)))),
        m.total&&note(m.free<m.total*.15?"可用記憶體偏低，建議暫停新增工作。":"請依實際負荷選型，檔案大小無法代表推論需求。"));
    }catch(e){fill(box,errorBanner(e));}
    busy=false;
    if(box.isConnected)timer=setTimeout(()=>{if(box.isConnected&&!box.closest("[hidden]"))sample();},10000);
  }
  sample();
  return Object.assign(h("div",{},box,details("本機執行條件",servicesTab("本機資源"))),{onResumeTab:sample});
}
