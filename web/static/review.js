import {polishReview} from "./versions.js";
import {comparison} from "./documents.js";
import { api, post } from "./api.js";
import { refreshQuietly } from "./app.js";
import { button } from "./components.js";
import { $, h, fill, Modal, errorBanner } from "./ui.js";
import { contextPane } from "./workspace.js";
export function submitPane(t) {
  return {
    title: "送審成果",
    mount(pane) {
      const name = h("input", { type: "text", "aria-label": "成果名稱", placeholder: "例如：期末報告.docx" });
      const author = h("select", { "aria-label": "作者" }, h("option", { value: "", text: "作者：不指定" }), ...t.members.map((m) => h("option", { value: m.id, text: m.name })));
      const own = h("input", { type: "checkbox", id: `own-${t.id}` });
      const text = h("textarea", { rows: 6, "aria-label": "成果內容", placeholder: "貼上成果內容（自然語言定稿也可以），或選擇檔案" });
      const file = h("input", { type: "file", "aria-label": "選擇檔案", accept: ".txt,.md,.docx,.pdf,.pptx,.py,.ipynb" });
      const msg = h("p", { class: "muted", role: "status" });
      const go = h("button", { "data-write":true, class: "btn primary", onclick: async () => {
        msg.textContent = "送審中…（會依序做完整性核驗、審核、引文核驗）";
        go.disabled = true;
        try {
          if(!name.value.trim() || name.value.length>120) throw new Error("請填寫 120 字內的成果名稱。");
          if(Boolean(file.files.length)===Boolean(text.value.trim())) throw new Error("請擇一提供文字或檔案。");
          if(text.value.length>200000 || file.files[0]?.size>15*1024*1024) throw new Error("內容超過 20 萬字或檔案超過 15 MB。");
          const body = { name: name.value, author_member_id: author.value || null, owner_member_id: own.checked && author.value ? author.value : null };
          if (file.files[0]) {
            const buf = await file.files[0].arrayBuffer();
            let bin = ""; new Uint8Array(buf).forEach((b) => { bin += String.fromCharCode(b); });
            body.file_b64 = btoa(bin); body.filename = file.files[0].name;
          } else body.text = text.value;
          const r = await post(`/api/tasks/${t.id}/submit`, body);
          if(Modal.stack.at(-1)?.pane!==pane) return;
          Modal.back();
          Modal.push(jobPane(r.job_id));
        } catch (e) { msg.textContent = `沒有送出：${e.message}`; go.disabled = false; }
      } }, "送審");
      pane.append(
        h("p", { class: "muted", text: `任務：${t.code || ""} ${t.name}。審核 Agent 會逐項判斷驗收標準，程式再獨立核對它引用的依據，最後由你確認。` }),
        h("div", { class: "form" }, h("label", {}, "成果名稱", name), h("label", {}, "作者", author),
          h("label", { class: "inline" }, own, "這是作者的個別成果（不勾就是共同成果）"),
          h("label", {}, "內容", text), h("label", {}, "或選擇檔案", file)),
        go, msg);
    },
  };
}

// ---------- 審核結果與確認 ----------
const MARKS = ["採納", "拒絕", "調整後採用", "誤判", "未決"];
const MARK_HELP = "採納、拒絕、調整後採用是對修改建議的處理。誤判是審核 Agent 判斷錯了（不會自動改正式驗收，請在下方更正判斷）。未決是還沒決定。";

// 顯示或隱藏：樣式表的 display 規則會蓋過 hidden 屬性，所以同時設定 display（D2 修正，不改樣式檔）
function show(el, on) { el.hidden = !on; el.style.display = on ? "" : "none"; }

function markControls(current, hasSuggestion, onSave) {
  const opts = MARKS.filter((m) => hasSuggestion || !["採納", "拒絕", "調整後採用"].includes(m));
  const sel = h("select", { "aria-label": "組長標記" }, h("option", { value: "", text: current ? `目前：${current.mark}` : "標記…" }),
    ...opts.map((m) => h("option", { value: m, text: m })));
  const note = h("input", { type: "text", "aria-label": "標記說明", placeholder: "說明（誤判必填）", hidden: true });
  const adj = h("input", { type: "text", "aria-label": "實際採用的內容", placeholder: "實際採用的內容", hidden: true });
  const msg = h("span", { class: "muted small", role: "status" });
  const save = h("button", { class: "btn small", hidden: true, onclick: async () => {
    if (!sel.value) { msg.textContent = "請先選擇標記。"; return; }
    msg.textContent = "儲存中…";
    save.disabled=true;
    try { await onSave({ mark: sel.value, note: note.value || null, adjusted_text: adj.value || null }); }
    catch (e) { msg.textContent = `沒有儲存：${e.message}`; } finally { save.disabled=false; }
  } }, "儲存標記");
  sel.addEventListener("change", () => {
    const v = sel.value;
    show(note, !!v); show(save, !!v); show(adj, v === "調整後採用");
    msg.textContent = "";  // 換了選項就清掉上一次的提示
  });
  [note, adj, save].forEach((x) => show(x, false));
  return h("div", { class: "fix mark" }, sel, note, adj, save, msg,
    current ? h("span", { class: "muted small", text: `已標記：${current.mark}${current.note ? "（" + current.note + "）" : ""}${current.adjusted_text ? "，採用：" + current.adjusted_text : ""}` }) : null);
}

export function jobPane(jid) {
  let box, timer = null, generation = 0, previous, savedNotice="", noticePending=false;
  const RES = { "已達成": "green", "未達成": "red", "無法判定": "amber", "不適用": "" };
  const pane = {
    title: "審核結果",
    async mount(el) { box = el; box.append(h("p", { class: "muted", text: "載入中…" })); await this.refresh(); },
    unmount() { if (timer) clearTimeout(timer); },
    async refresh(note) {
      if(typeof note==="string"){
        savedNotice=note;
        noticePending=true;
      }
      if (timer) { clearTimeout(timer); timer = null; }
      const ticket = ++generation;
      let d;
      try { d = await api(`/api/jobs/${jid}`); } catch (e) { if(ticket===generation){ previous=null; $(".sync-error",box)?.remove(); box.prepend(h("div",{class:"sync-error"},errorBanner(e),button("重新讀取",()=>this.refresh()))); } return; }
      if (!box.isConnected || ticket!==generation) return;
      const running = d.job.status === "待執行" || d.job.status === "執行中";
      if (running) timer = setTimeout(() => this.refresh(), 2000);  // 工作由背景 worker 執行，自動更新狀態
      // A stamp can change because another project was edited.
      const snapshot = JSON.stringify(d);
      if (!noticePending && snapshot === previous && !running) return;
      noticePending=false;
      previous = snapshot;
      const restore = captureReview(box);
      const fixes = {};
      const msg = h("p", { role: "status", class: "muted review-notice", text: savedNotice });

      const waiting = d.job.status === "等待確認";
      if(!Array.isArray(d.items)){
        fill(box,h("h3",{text:d.job.title}),h("p",{text:d.job.status}),h("p",{text:d.job.error||""}),d.result?.suggestions&&h("button",{class:"btn",onclick:()=>Modal.push(polishReview(jid))},"查看潤飾建議"),
          ...(d.steps||[]).map(s=>h("p",{text:[s.name,s.status].join(" · ")})));
        return;
      }
      const compact = !!d.guide;
      const extra = d.guide?.supplement;
      const fold = (label,...children) => compact
        ? h("details",{"data-panel":label},h("summary",{text:label}),...children) : children;
      const reviewed = d.items.some((it) => it.review_item_id);
      const items = d.items.map((it) => {
        const row = h("li", { class: "review-item", "data-key":"criterion-"+it.criterion_id },
          h("div", { class: "review-head" }, h("span", { class: "grow", text: it.content }),
            h("span", { class: "tag", text: it.strength === "待確認" ? "未分類（先當必要）" : it.strength }), it.result ? h("span", { class: `tag ${RES[it.result] || ""}`, text: it.result + (it.result === "不適用" ? "（舊資料）" : "") }) : h("span", { class: "tag", text: "沒有判斷" })),
          h("div", { class: "muted small", text: `審核 Agent：${it.review_result || "—"}${it.explanation ? "，" + it.explanation : ""}` }),
          it.quote ? h("div", { class: "quote", text: `依據：「${it.quote}」` }) : null,
          h("div", { class: "muted small", text: `引文核驗：${it.verification || "—"}${it.verification_detail ? "（" + it.verification_detail + "）" : ""}` }),
          it.suggestion ? h("div", { class: "small", text: `改善建議（附加內容，不是驗收結果）：${it.suggestion}` }) : null);
        if (it.review_item_id) row.append(markControls(it.mark, !!it.suggestion, async (v) => {
          await post(`/api/review-items/${it.review_item_id}/mark`, v); $(".mark",row).dataset.saved=""; await this.refresh("已儲存標記。");
        }));
        if (waiting && it.result_id && it.result !== "已達成") {
          const sel = h("select", { "aria-label": "更正判斷" }, h("option", { value: "", text: "維持原判斷" }),
            ...["已達成", "未達成", "無法判定"].filter((x) => x !== it.result).map((x) => h("option", { value: x, text: `更正為${x}` })));
          const reason = h("input", { type: "text", "aria-label": "更正理由", placeholder: "更正理由（必填）" });
          const basis = h("input", { type: "text", "aria-label": "你的檢查依據", placeholder: "你的檢查依據，例如「第 3 頁有結論」" });
          const sync = () => { if (sel.value) fixes[it.result_id] = { result_id: it.result_id, result: sel.value, reason: reason.value, basis_note: basis.value }; else delete fixes[it.result_id]; };
          [sel, reason, basis].forEach((x) => x.addEventListener("input", sync));
          sel.addEventListener("change", sync);
          row.append(h("div", { class: "fix" }, sel, reason, basis));
        }
        if(compact){
          const more = fold("查看依據、標記與更正", ...Array.from(row.children).slice(1),
            h("p",{class:"muted small",text:MARK_HELP}));
          const loc=it.location;
          if(it.slides && !extra && it.result!=="已達成")
            row.append(h("p",{text:"這項標準涉及簡報。若需驗收簡報，請補交實際檔案。"}));
          if(it.verification==="不通過" || it.verification==="無法核驗"){
            const issue=extra && it.slides ? "已收到簡報，仍缺可核實的簡報引文。請展開查看依據。" : loc?.exact ? "已重新定位原句，原核驗紀錄保留。請核對是否足以支持這項標準。"
              : it.verification_detail?.includes("數字") ? "引文中的數字無法在同一處核實，不能據此認定報告數字有誤。"
              : "缺少可核實的連續原句，請補充原文位置。";
            row.append(h("div",{text:issue}));
            if(loc) row.append(h("div",{class:"quote",text:(loc.exact?"原文":"參考片段，未核實")+" · 第 "+loc.seq+" 段　"+loc.excerpt}));
          }else if(it.result!=="已達成" && !it.slides && it.explanation)
            row.append(h("div",{text:it.explanation.slice(0,135)}));
          row.append(more);
        }
        return row;
      });
      const style = (d.style || []).map((x) => h("li", { class: "review-item", "data-key":"style-"+x.id },
        h("div", { class: "small", text: `規則：${x.rule}` }), h("div", { class: "quote", text: `原文：「${x.original}」` }),
        h("div", { class: "small", text: `建議：${x.suggestion}` }),
        h("details",{},h("summary",{text:"比較修改前後"}),comparison(x.original,x.suggestion)),
        markControls(x.mark, true, async (v) => { await post(`/api/style-suggestions/${x.id}/mark`, v); $(`[data-key="style-${x.id}"] .mark`,box)?.setAttribute("data-saved",""); await this.refresh("已儲存標記。"); })));
      const sections = (d.sections || []).map((x) => {
        const sel = h("select", { "aria-label": `第 ${x.seq} 段對應的任務` }, h("option", { value: "", text: "未對應" }),
          ...d.linked_tasks.map((t) => h("option", { value: t.id, text: t.label })));
        sel.value = x.task_id || "";
        if(compact){
          Object.assign(sel.style,{minWidth:"0",width:"100%",padding:"4px 8px"});
          sel.title=sel.selectedOptions[0]?.textContent||"";
        }
        sel.addEventListener("change", async () => {
          try { await post(`/api/sections/${x.id}/remap`, { task_id: sel.value || null }); await this.refresh("已修改對應。受影響的任務需要重新送審才會用新的對應審核。"); }
          catch (e) { sel.value=x.task_id || ""; msg.textContent = `沒有修改：${e.message}`; }
        });
        if(compact) return h("li",{style:"display:grid;grid-template-columns:minmax(0,1fr) minmax(0,39%);gap:8px;padding:5px 0"},
          h("div",{style:"min-width:0"},h("div",{title:x.title,style:"overflow:hidden;white-space:nowrap;text-overflow:ellipsis",
            text:x.seq+". "+(x.title||"未命名段落")}),
            h("div",{class:"muted small",text:x.chars+" 字 · "+(x.mapped_by||"未對應")})),sel);
        return h("li", {}, h("span", { class: "grow", text: `${x.seq}. ${x.title}（${x.chars} 字）` }), sel, h("span", { class: "muted small", text: `　對應者：${x.mapped_by}` }));
      });
      // 漏報
      const mDesc = h("input", { type: "text", "aria-label": "漏掉的問題", placeholder: "審核沒有發現的問題" });
      const mCrit = h("select", { "aria-label": "相關的驗收標準" }, h("option", { value: "", text: "相關的驗收標準（可不選）" }),
        ...d.items.map((it) => h("option", { value: it.criterion_id, text: it.content.slice(0, 30) })));
      const mFix = h("select", { "aria-label": "同時更正判斷" }, h("option", { value: "", text: "不更正判斷" }),
        h("option", { value: "未達成", text: "同時更正為未達成" }), h("option", { value: "無法判定", text: "同時更正為無法判定" }));
      const mEv = h("input", { type: "text", "aria-label": "漏報的依據", placeholder: "依據，例如「第 2 頁只有兩篇」" });
      const missedForm = h("div", { class: "fix missed" }, mDesc, mCrit, mFix, mEv,
        h("button", { class: "btn small", onclick: async () => {
          try {
            await post(`/api/jobs/${jid}/missed`, { description: mDesc.value, criterion_id: mCrit.value || null, correct_to: mFix.value || null, evidence: mEv.value || null });
            missedForm.dataset.saved=""; await this.refresh("已記錄漏報。" + (mFix.value ? "已更正判斷，已確認的正式完成會需要重新核驗。" : ""));
          } catch (e) { msg.textContent = `沒有記錄：${e.message}`; }
        } }, "記錄漏報"));
      // 退回
      const rCat = h("select", { "aria-label": "退回原因" }, ...["缺漏", "偏題", "其他"].map((c) => h("option", { value: c, text: `原因：${c}` })));
      const rDue = h("input", { type: "date", "aria-label": "約定回覆期限" });
      const rNote = h("input", { type: "text", "aria-label": "退回說明", placeholder: "說明（原因是其他時必填）" });
      const returnForm = h("div", { class: "fix return-form" }, rCat, rDue, rNote,
        h("button", { class: "btn small", onclick: () => act(false, { category: rCat.value, reply_due: rDue.value || null, note: rNote.value || null }) }, "確定退回"));
      show(returnForm, false);
      const act = async (complete, ret) => {
        msg.textContent = "處理中…";
        try {
          const corrections=Object.values(fixes);
          if(new Set(corrections.map(x=>x.result_id)).size!==corrections.length)throw Error("同一項判斷只能更正一次。");
          await post(`/api/jobs/${jid}/confirm`, { complete, corrections, ...(ret ? { return: ret } : {}) });
          await this.refresh(complete ? "已確認，正式進度依結果更新。" : "已退回，審核結果保留。");
          await refreshQuietly();
        } catch (e) { msg.textContent = `沒有完成：${e.message}`; }
      };
      fill(box,
        h("p", {}, h("strong", { text: `${d.task.code || ""} ${d.task.name}` }), `　${d.job.title}　`, h("span", { class: "tag", text: d.job.status }),
          d.mock ? h("span", { class: "tag amber", text: "模擬審核（未呼叫模型）" }) : null),
        running ? h("div", { class: "banner", text: d.job.status === "待執行" ? "已排入工作佇列，背景 worker 會依序執行。可以關閉這個視窗，完成後會出現在待處理。" : "執行中…" }) : null,
        compact && d.job.status==="已取消" && /^由補件審核工作 #\d+ 接續$/.test(d.job.error||"") ?
          h("p",{class:"banner",text:d.job.error+"。此處保留原審核紀錄，請查看接續工作。"}):null,
        compact && d.guide.pair ? h("p",{class:"muted small",text:"Word 主檔與 PDF 對照件 · 同名數據比對"+d.guide.pair+(extra?"。":"。未另附簡報。")}):null,
        extra && h("p",{class:"banner",text:"已納入補交的簡報 PDF。報告與簡報數據比對"+(d.guide.comparison||"尚無結果")+"。"}),
        compact && d.guide.pair==="不通過" ? h("div",{class:"banner",text:"兩份文件的同名數據有差異，請查看核驗步驟並核對版本。"}):null,
        fold("核驗步驟與詳細紀錄",h("ol", { class: "steps" }, ...d.steps.map((s) => h("li", {}, h("span", { class: `tag ${s.status === "完成" ? "green" : s.status === "失敗" ? "red" : ""}`, text: s.status }), ` ${s.name}`,
          s.detail ? h("span", { class: "muted small", text: `：${s.detail}` }) : null)))),
        d.job.error && d.job.status === "失敗" ? h("div", { class: "banner bad", text: `失敗原因：${d.job.error}（失敗不會當成通過）` }) : null,
        sections.length ? fold("段落與任務對應",!compact && h("h4", { class: "subhead", text: "段落與對應的任務" }), h("ul", { class: "rows" }, ...sections)) : null,
        h("h4", { class: "subhead", text: "逐項驗收判斷" }), !compact && h("p", { class: "muted small", text: MARK_HELP }), h("ul", { class: "task-list" }, ...items),
        style.length ? fold("風格建議（"+style.length+"）",h("h4", { class: "subhead", text: "風格建議（依寫作規則，不影響驗收）" }), h("ul", { class: "task-list" }, ...style)) : null,
        reviewed ? fold("補記漏報與更正",h("h4", { class: "subhead", text: "審核漏掉的問題" }),
          (d.missed || []).length ? h("ul", { class: "rows" }, ...d.missed.map((m) => h("li", {}, h("span", { class: "grow", text: m.description }),
            m.corrected_to ? h("span", { class: "tag red", text: `已更正為${m.corrected_to}` }) : null))) : null, missedForm) : null,
        (d.returns || []).length ? [h("h4", { class: "subhead", text: "退回紀錄" }), h("ul", { class: "rows" }, ...d.returns.map((r) => h("li", {},
          h("span", { class: "grow", text: `${r.category}${r.note ? "：" + r.note : ""}` }), h("span", { class: "muted small", text: r.reply_due ? `回覆期限 ${r.reply_due}` : "沒有約定期限" }),
          h("span", { class: `tag ${r.closed_at ? "green" : "amber"}`, text: r.closed_at ? "已結案" : "未結案" }))))] : null,
        h("details",{},h("summary",{text:"追溯資訊"}),h("p",{},"工作 #"+jid+(d.confirmation_id?" · 確認 #"+d.confirmation_id:"")+(extra?" · 前次工作 #"+extra.parent+" · 補件訊息 #"+extra.mid:""))),
        d.outcome ? h("div", { class: "banner", text: `結果：${d.outcome}` }) : null,
        waiting && d.blockers.length ? h("div", { class: "banner", text: "這份成果還不能確認：" + d.blockers.join("") + (compact?"關閉視窗即可保留待確認。若有新依據，請展開更正。":"可以在上面更正判斷（要寫理由與依據），或退回修改。") }) : null,
        waiting && (!compact || !d.blockers.length) ? h("p", { class: "muted small", text: "按「確認審核結果」：任務的所有成果都通過時會標記正式完成，否則只確認這份成果，任務維持未完成。" }) : null,
        waiting && !d.blockers.length && d.task_blockers.length ? h("div", { class: "banner", text: "這份成果可以確認，但任務還不能正式完成：" + d.task_blockers.join("") + "確認後任務維持未完成。" }) : null,
        waiting ? h("div", { class: "actions" },
          h("button", { class: "btn primary", onclick: () => act(true) }, "確認審核結果"),
          h("button", { class: "btn", onclick: () => show(returnForm, returnForm.hidden) }, "退回修改…")) : null,
        waiting ? returnForm : null,
        d.job.status === "失敗" && d.job.attempts < d.job.max_attempts ? h("button", { class: "btn", onclick: async () => { try { await post(`/api/jobs/${jid}/retry`, {}); await this.refresh("已放回佇列。"); } catch (e) { msg.textContent = e.message; } } }, "重試") : null,
        d.job.status === "失敗" && d.job.attempts >= d.job.max_attempts ? h("p", { class: "muted small", text: "重試次數已用完，請修正問題後重新送審。" }) : null,
        ["待執行", "執行中", "等待確認"].includes(d.job.status) && !d.cancel_requested ? h("button", { class: "btn", onclick: async () => { try { await post(`/api/jobs/${jid}/cancel`, {}); await this.refresh("已取消或已要求停止。"); } catch (e) { msg.textContent = e.message; } } }, "取消這件工作") : null,
        d.cancel_requested && running ? h("p", { class: "muted small", text: "已要求取消，worker 會在目前步驟結束後停下。" }) : null,
        msg,
        h("p", { class: "muted small", text: "審核 Agent 的判斷只是依據。正式完成需要完成的審核、獨立核驗與你的確認。" }));
      restore(box);
      box.onchange=null;
      if(compact){
        const submit=box.querySelector(".actions .primary");
        const sync=()=>{
          if(!submit)return;
          submit.hidden=Boolean(d.blockers.length && !Object.keys(fixes).length);
        };
        box.onchange=sync;
        sync();
      }
      box.querySelectorAll("button,li.rows select,select[aria-label$='對應的任務']").forEach(el=>el.dataset.write="");
      box.append(button("討論這次審核",()=>Modal.push(contextPane(null,{job_id:jid,task_id:d.task.id},d.job.title)),"link-btn"));

    },
  };
  return pane;
}

// ---------- 舊版審核紀錄（唯讀） ----------
export function legacyPane(pid) {
  return {
    title: "舊版審核紀錄（唯讀）",
    async mount(pane) {
      let d;
      try { d = await api(`/api/projects/${pid}/legacy-reviews`); } catch (e) { pane.append(errorBanner(e)); return; }
      pane.append(h("div", { class: "banner", text: d.note }),
        d.items.length ? h("ul", { class: "rows" }, ...d.items.map((x) => h("li", {},
          h("button", { class: "link-btn grow", onclick: () => Modal.push(legacyDetailPane(x.id)) }, `${x.filename}（第 ${x.version_no} 版，${x.stage}）`),
          h("span", { class: "muted small", text: Object.entries(x.tally).map(([k, v]) => `${k} ${v}`).join("、") || x.status }))))
          : h("p", { class: "empty", text: "這個專題沒有舊版審核紀錄。" }));
    },
  };
}

function legacyDetailPane(sid) {
  return {
    title: "舊版審核內容（唯讀）",
    async mount(pane) {
      let d;
      try { d = await api(`/api/legacy-reviews/${sid}`); } catch (e) { pane.append(errorBanner(e)); return; }
      pane.append(h("div", { class: "banner", text: d.note }),
        h("p", { class: "muted", text: `${d.filename} 第 ${d.version_no} 版・${d.created_at}・狀態：${d.status}` }),
        ...d.tasks.map((t) => h("section", {}, h("h4", { class: "subhead", text: `${t.code}　${t.summary || ""}` }),
          ...t.style.map(x=>h("details",{},h("summary",{text:"風格建議 · "+x.rule}),
            h("p",{text:x.original}),h("p",{text:x.suggestion}),x.mark && h("small",{text:x.mark}))),
          h("ul", { class: "task-list" }, ...t.items.map((it) => h("li", { class: "review-item" },
            h("div", { class: "review-head" }, h("span", { class: "grow", text: it.criterion }), h("span", { class: "tag", text: it.result==="不適用"?"不適用（舊資料）":it.result })),
            it.quote ? h("div", { class: "quote", text: `依據：「${it.quote}」` }) : null,
            it.suggestion ? h("div", { class: "small", text: `建議：${it.suggestion}` }) : null,
            it.mark ? h("div", { class: "muted small", text: `當時的標記：${it.mark}` }) : null))))));
    },
  };
}

// ---------- 成效指標（初步，不是獨立的評估主頁） ----------
export function metricsView(m) {
  return h("div", {},
    ...Object.entries(m.by_type).map(([dt, rows]) => {
      const has = rows.some((r) => r.events);
      return h("div", {}, h("h4", { class: "subhead", text: `${dt}資料` }),
        has ? h("ul", { class: "rows" }, ...rows.map((r) => h("li", {},
          h("details",{class:"grow"},h("summary",{text:r.name}),h("p",{class:"small",text:r.definition}),
            h("small",{text:Object.entries(r.counts).map(([key,value])=>key+" "+value).join(" · ") || "資料不足"})),
          r.metric==="檢查正確" ? h("span",{class:"tag",text:"漏報 "+(r.counts["漏報"]||0)+" 件"}):null,
          h("span", { text: r.value === null ? "資料不足" : `${r.value}%` }),
          h("span", { class: "muted small", text: `　${r.numerator}／${r.denominator}` }))))
          : h("p", { class: "muted small", text: "沒有資料。" }));
    }),
    h("p", { class: "muted small", text: `${m.note}定義版本 ${m.definition_version}。` }));
}

function captureReview(box) {
  const drafts=new Map();
  const opened=new Set([...box.querySelectorAll("details[data-panel][open]")].map(x=>
    (x.closest("[data-key]")?.dataset.key||"")+x.dataset.panel));
  const focused=document.activeElement;
  const active=focused?.closest(".fix");
  const caret=focused?.selectionStart;
  function key(group) {
    return (group.closest("[data-key]")?.dataset.key || "job")+":"+group.className;
  }
  for(const group of box.querySelectorAll(".fix:not([data-saved])")) {
    if(group.hidden) continue;
    const fields=[...group.querySelectorAll("select,input")];
    if(fields.some(el=>el.value) || group.classList.contains("return-form"))
      drafts.set(key(group),fields.map(el=>el.value));
  }
  return target=>{
    for(const panel of target.querySelectorAll("details[data-panel]"))
      panel.open=opened.has((panel.closest("[data-key]")?.dataset.key||"")+panel.dataset.panel);
    for(const group of target.querySelectorAll(".fix")) {
      const values=drafts.get(key(group));
      if(!values) continue;
      show(group,true);
      group.querySelectorAll("select,input").forEach((el,i)=>{
        el.value=values[i];
        el.dispatchEvent(new Event(el.tagName==="SELECT"?"change":"input"));
        if(active && key(active)===key(group) && focused.getAttribute("aria-label")===el.getAttribute("aria-label") && !target.hidden){
          el.focus({preventScroll:true});
          if(caret!=null) el.setSelectionRange(caret,caret);
        }
      });
    }
  };
}
