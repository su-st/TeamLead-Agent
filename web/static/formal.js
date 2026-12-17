import {post,session} from './api.js';
import {h,fill,errorBanner} from './ui.js';
import {note} from './components.js';
import {action} from './actions.js';
import {provider} from './provider.js';

export function formalService(name){
  const el=h('div');
  const path='/api/formal/models';
  const op=(action,fields={})=>post(path,{action,...fields});
  async function draw(){
    const p=await op('status');
    if(name==='Ollama'){
      const body=h('div');
      const agree=h('input',{type:'checkbox'});
      const sync=action('讀取本機模型',async()=>{
        const r=await op('list');
        const checks=r.models.map(m=>({m,box:h('input',{type:'checkbox'})}));
        for(const {m,box} of checks)box.checked=p.local.some(x=>x.name===m.name&&x.digest===m.digest);
        fill(body,...checks.map(({m,box})=>h('label',{class:'resource-row'},box,m.name+' · '+(m.size/1073741824).toFixed(2)+' GiB')),
          h('label',{},agree,' 我已停用 Ollama 雲端，允許已選本機模型在專題資料範圍內自主執行'),
          action('保存長期本機使用權限',async()=>{
            if(!agree.checked)throw Error('請先核對本機服務設定。');
            await op('local',{models:checks.filter(x=>x.box.checked).map(x=>x.m.name),daily:0,consent:true});await draw();
          },'btn primary'));
      });
      fill(el,note(p.local_enabled?'已啟用 · '+p.local.map(x=>x.name).join('、'):'尚未啟用本機推論'),
        note('僅連接 127.0.0.1:11434。勾選電腦可運行的模型，不下載、不啟用雲端。初版依已選模型大小排序。'),sync,body,
        p.local_enabled&&action('停用本機推論',async()=>{await op('local',{models:[],daily:0,consent:true});await draw();}));
    }else{
      const box=h('div');
      fill(el,provider(name),box);
      if(name!=='Gemini')return;
      const daily=h('input',{type:'number',min:1,max:1000,value:p.daily||10,'aria-label':'每日上限'});
      const model=h('input',{type:'text',placeholder:'已核實免費的型號 ID（逗號分隔）',value:p.cloud.join(','),'aria-label':'免費模型 ID'});
      const agree=h('input',{type:'checkbox'});
      fill(box,note(p.cloud_enabled?'已授權推論 · '+p.cloud.join('、'):'未授權推論'),
        h('a',{href:'https://aistudio.google.com/rate-limit',target:'_blank',rel:'noopener noreferrer',text:'官方免費型號與額度'}),
        note('只啟用本人已核實的免費生成型號。帳戶計費狀態必須維持 Free Tier，若開通付費請先停用。Google 免費服務可能使用輸入及回應改善產品。一般資料優先本機，外傳內容仍須符合既有資料授權及組員同意。'),
        h('label',{},'免費模型 ID',model),h('label',{},'每日總請求上限',daily),
        h('label',{},agree,' 本人確認該金鑰專案未啟用計費、選定型號可免費使用，授權在符合資料權限時自主推論'),
        action('啟用 Gemini 長期免費推論',async()=>{
          if(!agree.checked)throw Error('請先確認免費方案。');
          await op('cloud',{models:model.value.split(',').map(x=>x.trim()).filter(Boolean),daily:Number(daily.value),consent:true});await draw();
        },'btn primary'),p.cloud_enabled&&action('停用 Gemini 推論',async()=>{await op('cloud',{models:[],daily:0,consent:true});await draw();}));
    }
  }
  draw().catch(e=>fill(el,errorBanner(e)));
  return el;
}
