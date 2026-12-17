import {api,post,state} from "./api.js";
import {h,fill,Modal,errorBanner} from "./ui.js";
import {button,note,picker} from "./components.js";
import {field,action,decision} from "./actions.js";
import {row,fold} from "./records.js";

function units(f){
  if(!/^\d+$/.test(f.read()))throw Error("請輸入非負整數，金額使用模擬美元微單位。");
  return Number(f.read());
}

export function budgetPanel(){
  const panel=h("section"), details=h("div");
  let seq=0;
  const options=[["","選擇專題"],...state.projects.map(p=>[p.id,"#"+p.id+" "+p.name])];
  const project=picker("額度專題",options,load);
  panel.append(h("h3",{text:"專題呼叫與預留"}),note("這是本機設定的上限。供應商即時餘額與實際帳單未知。沒有可信費用上限時會拒絕付費。"),
    h("label",{class:"edit-field"},"額度專題",project),button("重新核對額度",load),details);
  async function load(){
    const id=++seq,pid=project.value;
    if(!pid)return fill(details);
    fill(details,note("讀取額度中…"));
    const path="/api/projects/"+pid+"/model-budget";
    try{
      const x=await api(path);
      if(id!==seq)return;
      const p=x.current;
      const send=async(op,body)=>{
        if(id!==seq)throw Error("專題已切換。");
        return post(path+"/"+op,{rev:x.rev,...body});
      };
      fill(details,note(x.isolated?"隔離演練 · 不發送請求到模型，金額僅為測試數字。":"免費帳戶仍須本人核實禁止計費，另需服務方案與外傳授權。"));
      if(p){
        details.append(row("使用模式",p.mode+" · "+p.model),row("額度編號",p.id),row("到期",p.expires),
          row("已用呼叫",p.attempts+"／"+p.calls),row("預留與結算合計",p.used+"／"+p.limit+" 微單位"),
          row("審核模型",p.review_model?p.review_model+" · "+p.review_attempts+"／"+p.review_calls+" 次"+(p.review_revoked?" · 已撤銷":""):"未另授權"),row("待核對",p.pending+" 筆"),note(p.blocked||"本機額度尚可預留，送出前會重新檢查。"),
          fold("本案紀錄",...p.receipts.map(r=>row(r.at+" · "+(r.model||p.model),r.actual==null?"保留預留 "+r.reserved+"，尚未確認費用":"結算 "+r.actual))));
        if(!p.closed){
          if(x.isolated&&p.mode==="隔離演練"&&!p.blocked){
            const cost=field("模擬結算微單位","0");
            const models=[p.model];
            if(p.review_model&&!p.review_revoked)models.push(p.review_model);
            const chosen=field("演練模型",p.model,models);
            let request_id;
            function demo(label,interrupt){
              return action(label,async()=>{
                const actual=interrupt?null:units(cost);
                if(actual!=null&&actual>p.ceiling)throw Error("結算金額超過單次上限。");
                request_id??=crypto.randomUUID().replaceAll("-","");
                await send("simulate",{request_id,actual,model:chosen.read()});
                if(id===seq)await load();
              });
            }
            details.append(note("單次預留 "+p.ceiling+"。模擬中斷會保留這筆上限。"),chosen,cost,
              h("div",{class:"actions"},demo("演練預留與結算",false),demo("演練中斷",true)));
          }
          if(p.review_model&&!p.review_revoked){
            details.append(action("只撤銷審核模型",async()=>{
              await send("revoke",{review_only:true});
              if(id===seq)await load();
            }));
          }
          details.append(action("停用此額度",async()=>{
            await send("revoke",{});
            if(id===seq)await load();
          }));
        }
      }else details.append(note("尚未核准任何額度。"));
      if(!p||p.closed){
        const mode=field("呼叫模式",x.isolated?"隔離演練":"免費單次",x.isolated?["隔離演練"]:["免費單次","免費專題"]);
        const model=field("允許的模型代號",x.isolated?"synthetic":""),calls=field("呼叫上限","1"),minutes=field("有效分鐘","10");
        const limit=field("模擬總上限","0"),ceiling=field("模擬單次預留","0");
        const review=field("審核模型代號（選填）"),cap=field("審核模型次數上限");
        const extra=h("div",{},note("審核模型與主模型共用呼叫和費用上限。若只授權主模型，請將兩欄留白。"),review,cap);
        const sync=()=>{extra.hidden=mode.read()==="免費單次";calls.input.disabled=mode.read()==="免費單次";if(calls.input.disabled)calls.input.value="1";};
        mode.input.onchange=sync;sync();
        details.append(note("上限按本次確認期間計算。逾時仍占用次數。額度不授予資料讀取權。"),
          mode,model,calls,minutes,extra,x.isolated&&limit,x.isolated&&ceiling,
          !x.isolated&&note("免費單次僅可由獨立驗證工具送出固定合成文字。免費專題亦涵蓋背景操作與重試，勿用於單次驗證。"),
          action("提出額度確認",async()=>{
            const limits={};
            if(!extra.hidden&&(review.read()||cap.read())){
              if(!review.read()||!cap.read())throw Error("請同時指定審核模型與次數。");
              limits.review_model=review.read();
              limits.review_calls=units(cap);
            }
            const r=await send("request",{...limits,model:model.read(),mode:mode.read(),calls:units(calls),minutes:units(minutes),
              limit:units(limit),ceiling:units(ceiling)});
            if(id!==seq)return;
            const view=decision(r.confirmation_id,"設定");
            view.unmount=()=>{if(id===seq&&panel.isConnected)load();};
            Modal.push(view);
          },"btn primary"));
      }
      if(x.history.length)details.append(fold("最近十案",...x.history.map(v=>row(v.opened+" · "+v.model,
        v.attempts+"／"+v.calls+" 次 · 待核對 "+v.pending+" 筆 · "+(v.blocked||"已核准")))));
    }catch(e){if(id===seq)fill(details,errorBanner(e));}
  }
  return panel;
}
