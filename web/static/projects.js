import {sourcePane,trackingPane} from "./connections.js";
import {evaluation} from "./evaluation.js";
import {planning,packages} from "./planning.js";
import { api, state } from "./api.js";
import { button, enter } from "./components.js";
import { drawFeeds, groupUpdates } from "./events.js";
import { submitPane, jobPane, legacyPane } from "./review.js";
import { $, h, fill, icon, dueText, stateTag, progressView, Modal, errorBanner } from "./ui.js";
import { draft, requirements, newProjectPane, discuss, planPane, requirementsPane, logsPane, managePane, exportPane, documentPane, filesPane, taskNav } from "./workspace.js";
// ---------- 我的專題 ----------
export function renderProjects(main) {
  const f = state.filters;
  const search = h("input", { type: "search", placeholder: "搜尋專題、課程、階段或類型…", "aria-label": "搜尋專題", value: f.q,
    oninput: (e) => { f.q = e.target.value; renderProjectCards(); } });
  const sort = h("select", { "aria-label": "排序", onchange: (e) => { f.sort = e.target.value; renderProjectCards(); } },
    h("option", { value: "recent", text: "排序：最近使用" }), h("option", { value: "deadline", text: "排序：截止日" }),
    h("option", { value: "name", text: "排序：名稱" }));
  sort.value = f.sort;
  const term = h("select",{"aria-label":"學期",onchange:()=>{f.term=term.value;renderProjectCards();}},
    h("option",{value:"",text:"全部學期"}),...[...new Set(state.projects.map(p=>p.term_label).filter(Boolean))].map(text=>h("option",{text})));
  term.value=f.term||"";
  fill(main,
    h("div", { class: "home" },
      h("section", {},
        h("div", { class: "page-head" },
          icon("folder"), h("h1", { text: "我的專題" }), h("span", { class: "sub", text: "管理所有專題、接續工作與最新進度" }),
          h("span", { class: "spacer" }),
          h("button", { class: "btn primary", onclick:e=>enter(e,newProjectPane()) }, "＋ 新增專題")),
        h("div", { class: "toolbar" }, h("label", { class: "search" }, icon("search"), search), term, sort),
        h("div", { class: "chips", id: "statusChips", role: "group", "aria-label": "依狀態篩選" }),
        h("div", { class: "cards", id: "cards" })),
      h("aside", { class: "side" },
        h("section", { class: "panel" }, h("h2", {}, icon("calendar"), "待處理"), h("ul", { class: "updates", id: "pending" })),
        h("section", { class: "panel" }, h("h2", {}, icon("clock"), "最近更新"), h("ul", { class: "updates", id: "updates" }))),
    ));
  renderProjectCards();
  drawFeeds();
}

const rank=id=>state.visited.includes(id)?state.visited.indexOf(id):Infinity;
function filteredProjects() {
  const f = state.filters;
  const q = f.q.trim().toLowerCase();
  let list = state.projects.filter((p) => !q || `${p.name} ${p.course} ${p.stage} ${p.kind}`.toLowerCase().includes(q));
  if(f.term)list=list.filter(x=>x.term_label===f.term);
  const counts = { 全部: list.length, 進行中: list.filter((p) => !p.completed).length, 已完成: list.filter((p) => p.completed).length };
  if (f.status === "進行中") list = list.filter((p) => !p.completed);
  if (f.status === "已完成") list = list.filter((p) => p.completed);
  const by = {
    recent: (a, b) => Number(b.pinned)-Number(a.pinned) || (b.last_accessed||"").localeCompare(a.last_accessed||"") || rank(a.id)-rank(b.id) || (b.last_activity || "").localeCompare(a.last_activity || ""),
    deadline: (a, b) => (a.deadline || "9999").localeCompare(b.deadline || "9999"),
    name: (a, b) => a.name.localeCompare(b.name, "zh-Hant"),
  }[f.sort];
  return { list: list.sort(by), counts };
}

export function renderProjectCards() {
  const cards = $("#cards");
  const chips = $("#statusChips");
  if (!cards) return;
  const { list, counts } = filteredProjects();
  fill(chips, ...["全部", "進行中", "已完成"].map((s) =>
    h("button", { class: "chip", "aria-pressed": String(state.filters.status === s),
      onclick: () => { state.filters.status = s; renderProjectCards(); } }, `${s} (${counts[s]})`)));
  if (!list.length) {
    fill(cards, h("p", { class: "empty", text: state.projects.length ? "沒有符合條件的專題。" : "還沒有任何專題。" }));
    return;
  }
  fill(cards, ...list.map((p) =>
    h("button", { class: "card panel", onclick: () => { location.hash = `#/project/${p.id}`; }, "aria-label": `開啟專題 ${p.name}` },
      h("span", { class: "card-icon" }, icon(p.kind === "小組" ? "people" : "user")),
      h("span", {},
        h("h3", { text: p.name }),
        h("div", { class: "meta", text: `課程：${p.course}・${p.stage}` }),
        progressView(p.progress),
        h("div", { class: "tags" }, h("span", { class: `tag ${p.completed ? "" : "green"}`, text: p.completed ? "已完成" : "進行中" }),
          h("span", { class: "tag", text: p.kind === "小組" ? "小組專題" : "個人專題" })),
        h("div", { class: "due" }, icon("calendar"), dueText(p.deadline, p.completed))),
      h("span", { class: "chev" }, icon("chev")))));
}

export function renderRecent() {
  const ul = $("#recentList");

  const list = [...state.projects].sort((a, b) => Number(state.pins.has(b.id))-Number(state.pins.has(a.id)) || Number(b.pinned)-Number(a.pinned) || (b.last_accessed||"").localeCompare(a.last_accessed||"") || rank(a.id)-rank(b.id) || (b.last_activity || "").localeCompare(a.last_activity || "")).slice(0, 5);
  fill(ul, ...(list.length ? list.map((p) => h("li", {}, h("a", { href: "#/page/assistant", onclick:e=>{e.preventDefault();discuss(p.id);}, text: (state.pins.has(p.id)?"★ ":"")+p.name, title: p.name })))
    : [h("li", { class: "muted", text: "還沒有專題" })]));
}

export function renderDetailBody() {
  const d = state.detail;
  const box = $("#detail");
  if (!box || !d) return;
  const stageSel = h("select", { "aria-label": "階段", onchange: (e) => { location.hash = `#/project/${d.id}/${encodeURIComponent(e.target.value)}`; } },
    ...d.stages.map((s) => h("option", { value: s, text: `${s}階段` })));
  stageSel.value = d.stage;
  const source=button("評估來源 · 載入中",e=>enter(e,sourcePane(d)),"link-btn");
  api("/api/projects/"+d.id+"/data-source").then(x=>{
    source.textContent="評估來源 · "+x.current.data_type;
  }).catch(()=>{source.textContent="評估來源 · 讀取失敗，點選重試";});
  const members = d.kind === "小組"
    ? h("div", { class: "members-row" }, icon("people"),
        h("span", { text: d.members.length ? `${d.members.length} 人：` : "成員：尚未設定" }),
        ...d.members.slice(0, 4).map((m) => h("span", { class: "tag", text: `${m.name}（${m.role}）` })),
        d.members.length > 4 ? h("span", { class: "muted", text: `另 ${d.members.length - 4} 人` }) : null,
        d.members.length ? h("button", { class: "link-btn", "data-opener": "members", onclick: (e) => Modal.open(e.currentTarget, membersPane()) }, "查看名單") : null)
    : h("div", { class: "members-row" }, icon("user"), h("span", { text: "個人專題" }));
  const p = d.progress;
  const progressBig = p.status === "已評估" && p.value !== null
    ? [h("span", { class: "big", text: `${p.value}%` }), h("div", { class: "bar", style: "flex:1 1 240px;max-width:520px" }, h("span", { style: `width:${p.value}%` }))]
    : [h("span", { class: "unknown", text: "尚未評估" })];
  const tasks = d.tasks;
  const recent=groupUpdates(d.logs);
  const tr=d.tracking;
  const stamp=t=>t.replace("T"," ");
  fill(box,
    h("div", { class: "crumbs" },
      h("a", { class: "btn", href: "#/projects" }, "← 返回我的專題"), stageSel,
      h("span", { class: `tag ${d.completed ? "" : "green"}`, text: d.completed ? "已完成" : "進行中" }),
      h("span", { class: "spacer", style: "flex:1" }),
      h("button", { class: "btn", onclick:e=>enter(e,exportPane(d)) }, "匯出"),
      h("button", { class: "btn", onclick:e=>enter(e,managePane(d)), "aria-label": "更多" }, "⋯")),
    h("section", { class: "panel detail-head" },
      h("h1", { text: d.name }),
      h("div", { class: "facts" },
        h("span", {}, icon("cap"), d.course), h("span", {}, icon("flag"), `${d.stage}階段`),
        h("span", {}, icon("calendar"), dueText(d.deadline, d.completed)),source),
      d.intake?.title&&h("div",{class:"intake-summary"},
        h("p",{text:"研究題目 · "+(d.topic||"探索中")}),
        d.intake.brief&&h("p",{text:[d.intake.brief.team_size&&"預計 "+d.intake.brief.team_size+" 人",d.intake.brief.requirement,d.intake.brief.outputs?.join("、")].filter(Boolean).join(" · ")}),
        ...(d.intake.courses||[]).slice(1).map(c=>h("p",{text:"關聯課程 · "+c.course})),
        ...(d.intake.areas?.[d.stage]||[]).map(a=>h("p",{text:a.name+" · 正式 "+(a.official||"待確認")+" · 內部 "+(a.internal||"待確認")}))),
      members),
    h("section", { class: "panel progress-panel" },
      h("button", { class: "label link-btn", style: "color:inherit", "data-opener": "progress", onclick: (e) => Modal.open(e.currentTarget, progressPane()),
        "aria-label": "查看正式完成進度與計算依據" }, "正式完成進度", icon("info")),
      ...progressBig,
      h("span", { style: "flex:1" }),
      d.intake?.courses?.some(c=>c.origin?.startsWith("Moodle"))&&button("討論繳交規劃（代稱）",()=>{
        const x=draft("chat:"+d.id);
        const count=d.intake.areas?.[d.stage]?.length||0;
        x.text=[x.text,"請為這個合成課程專題規劃 "+count+" 個繳交區的工作順序。請先列出需要我補充的資訊，不推測校方要求或日期。"].filter(Boolean).join("\n");
        discuss(d.id);
      }),
      h("button", { class: "btn primary", onclick:()=>discuss(d.id) }, "接續討論")),
    tr && h("section",{class:"panel"},
      h("strong",{text:"進度排程 · "+tr.status}),
      tr.frequency && h("span",{text:"　"+tr.frequency}),
      h("div",{class:"muted",text:"上次檢查 "+(tr.last?stamp(tr.last):"尚無紀錄")+
        "　下次檢查 "+(tr.due?"已到期，等待檢查":tr.next?stamp(tr.next):"未排定")+"　僅站內通知"}),
      button("交件來源與進度追蹤",e=>enter(e,trackingPane(d)),"link-btn"),
      tr.warnings.length ? h("details",{},h("summary",{text:"近期預警紀錄（最多 10 筆）"}),
        ...tr.warnings.map(w=>h("div",{text:[stamp(w.created_at),w.task_code,w.cond].join(" · ")})))
        : h("span",{class:"muted",text:"此階段尚無預警紀錄"})),
    h("div", { class: "quad" },
      section("list", "任務與分工", (e) => Modal.open(e.currentTarget, tasksPane()),
        tasks.length ? tasks.slice(0, 4).map((t) => h("li", {}, button(`${t.code || ""} ${t.name}`,e=>enter(e,taskPane(t.id)),"link-btn grow"), stateTag(t.state)))
          : [h("li", { class: "empty", text: "還沒有任務。" })],
        tasks.length ? "查看完整任務與分工" : null),
      section("folder", "專題檔案與成果", e=>enter(e,filesPane(d)),
        d.documents.length ? d.documents.slice(0, 5).map((doc) => h("li", {},
          button(doc.filename,e=>enter(e,documentPane(d,doc)),"link-btn grow"),
          doc.problem ? h("span", { class: "tag red", title: doc.problem, text: "檔案無法使用" }) : h("span", { class: "tag", text: doc.types[0] || "文件" })))
          : [h("li", { class: "empty", text: "還沒有檔案。" })], "舊版審核紀錄（唯讀）"),
      section("file", "專題要求", e=>enter(e,requirementsPane(d)),
        requirements.map((name,i)=>h("li",{},icon(["cap","target","flag","list"][i]),
          button(name,e=>enter(e,requirementsPane(d,i)),"link-btn grow"),icon("chev"))),null),
      section("clock", "專題近況", e=>enter(e,logsPane(d)),
        recent.length ? recent.slice(0, 5).map((l) => h("li", {}, button(l.display,e=>enter(e,logsPane(d)),"link-btn grow"), h("span", { class: "muted", text: l.ts.slice(5, 16) })))
          : [h("li", { class: "empty", text: "近期沒有重要工作事件。" })], "查看完整近況")));
}

function section(ic, title, onMore, items, moreText) {
  return h("section", { class: "panel section" },
    h("div", { class: "section-head" }, icon(ic), h("h2", { text: title }),
      onMore ? h("button", { class: "icon-btn", "aria-label": `開啟${title}`, "data-opener": `${title}-icon`, onclick: onMore }, icon("chev")) : null),
    h("ul", { class: "rows" }, ...items),
    ic==="folder"?button("查看所有檔案 ›",onMore,"link-btn"):null,
    moreText && onMore ? h("button", { class: "link-btn", "data-opener": `${title}-more`, onclick: ic==="folder"?e=>enter(e,legacyPane(state.detail.id)):onMore }, `${moreText} ›`) : null);
}
// 進度 Modal：總進度與任務完成狀態 → 同一個 Modal 內切到計算依據
function progressPane() {
  let box;
  const view = {
    title: "正式完成進度",
    mount(pane) { box = pane; this.draw(); },
    async refresh() { this.draw(); },
    draw() {
      const p = state.detail.progress;
      const points = (items)=>Number(items.reduce((sum,it)=>sum+it.weight,0).toFixed(4));
      const known = p.status === "已評估" && p.value !== null;
      fill(box,
        h("p", {}, known ? h("strong", { style: "font-size:28px;color:var(--gold-2)", text: `${p.value}%` }) : h("span", { class: "unknown", text: "尚未評估" }),
          known ? `　已正式完成 ${p.done} / ${p.total} 個任務` : ""),
        known && p.items ? h("p",{text:`已驗收工作量 ${points(p.items.filter(it=>it.done))} ／ ${points(p.items)} 點`}) : null,
        known ? null : h("p", { class: "muted", text: "還沒有已確認的進度基準。Agent 依實際工作提出各任務的權重、經過核驗後由你確認一次，之後才會計算正式進度。舊的輕中重只當參考，不直接拿來算。" }),
        p.outdated && p.outdated.length ? h("div", { class: "banner" }, "進度基準需要更新：" + p.outdated.join("、")) : null,
        p.recheck && p.recheck.length ? h("div", { class: "banner" }, "以下任務的正式完成需要重新核驗，暫時不計入進度：" + p.recheck.join("、")) : null,
        h("h3", { class: "subhead", text: "任務完成狀態" }),
        h("ul", { class: "rows" }, ...state.detail.tasks.map((t) => h("li", {}, button(`${t.code || ""} ${t.name}`,e=>enter(e,taskPane(t.id)),"link-btn grow"), stateTag(t.state)))),
        h("button", { class: "btn", style: "margin-top:12px", onclick: () => Modal.push(basisPane()) }, "查看計算依據 ›"),
        h("button", { class: "btn", style: "margin-top:12px;margin-left:8px", onclick: () => Modal.push(metricsPane(state.detail.id)) }, "成效指標（初步）›"));
    },
  };
  return view;
}
function metricsPane(pid){return evaluation(pid,state.detail.stage);}
function basisPane() {
  let box;
  return {
    title: "計算依據",
    mount(pane) { box = pane; this.draw(); },
    async refresh() { this.draw(); },
    draw() {
      const p = state.detail.progress;
      fill(box,
        h("p", { class: "formula", text: "正式進度 = 100% × Σ(權重 × 是否正式完成) ÷ Σ權重" }),
        h("p", { class: "muted", text: "「是否正式完成」只看組長確認的正式完成紀錄（硬性驗收標準在確切的成果版本上全部達成），待確認的成果不算。百分比不能手動輸入。" }),
        p.status !== "已評估" ? h("p", { text: "目前沒有已確認的進度基準，所以沒有權重可以顯示。" })
          : h("div", {},
              h("p", { text: `使用第 ${p.baseline_version} 版進度基準。` }),
              h("table", { class: "weights" },
                h("thead", {}, h("tr", {}, h("th", { text: "任務" }), h("th", { text: "權重" }), h("th", { text: "正式完成" }))),
                h("tbody", {}, ...p.items.map((it) => h("tr", {}, h("td", { text: `${it.code || ""} ${it.name}` }), h("td", { text: it.weight }),
                  h("td", { text: it.done ? "是" : it.recheck ? "否（需要重新核驗）" : "否" })))))));
    },
  };
}

// 任務與分工 Modal：篩選＋清單 → 同一個 Modal 內進任務詳情，返回時篩選、搜尋文字、捲動位置都還在
function tasksPane() {
  const f = { q: "", who: "", status: "全部" };
  let listEl, chipsEl;
  const d = () => state.detail;
  const view = {
    title: "任務與分工",
    mount(pane) {
      const group = d().kind === "小組";
      const who = group ? h("select", { "aria-label": "負責人篩選", onchange: (e) => { f.who = e.target.value; this.drawList(); } },
        h("option", { value: "", text: "負責人：全部" }), ...d().members.map((m) => h("option", { value: m.name, text: m.name }))) : null;
      chipsEl = h("div", { class: "chips", role: "group", "aria-label": "依狀態篩選" });
      listEl = h("ul", { class: "task-list" });
      pane.append(
        group ? h("div", { class: "members-row", style: "margin:0 0 10px" }, icon("people"),
          h("span", { text: d().members.length ? d().members.map((m) => `${m.name}（${m.role}）`).join("、") : "成員尚未設定" })) : null,
        h("div", { class: "toolbar" },
          h("label", { class: "search" }, icon("search"), h("input", { type: "search", placeholder: "搜尋任務名稱或編號", "aria-label": "搜尋任務",
            oninput: (e) => { f.q = e.target.value; this.drawList(); } })), who,
          h("button", { class: "btn", onclick:()=>Modal.push(exportPane(d(),"任務包")) }, "匯出任務包")),
        button("查看任務包",()=>Modal.push(packages(d()))),button("調整分工草稿",()=>Modal.push(planPane(d(),"分工")),"link-btn"), chipsEl, listEl);
      this.drawList();
    },
    async refresh() { this.drawList(); },
    drawList() {
      const q = f.q.trim().toLowerCase();
      const base = d().tasks.filter((t) => (!q || `${t.code} ${t.name}`.toLowerCase().includes(q)) && (!f.who || t.assignees.includes(f.who)));
      const match = { 全部: () => true, 未完成: (t) => t.state !== "已完成", 待確認: (t) => t.state === "待確認" || t.state === "需要重新核驗",
        已完成: (t) => t.state === "已完成" };
      fill(chipsEl, ...Object.keys(match).map((s) => h("button", { class: "chip", "aria-pressed": String(f.status === s),
        onclick: () => { f.status = s; this.drawList(); } }, `${s} (${base.filter(match[s]).length})`)));
      const list = base.filter(match[f.status]);
      fill(listEl, ...(list.length ? list.map((t) => h("li", {},
        h("button", { class: "task-card", onclick: () => Modal.push(taskPane(t.id)), "data-task": t.id },
          h("span", { class: "t-name", text: `${t.code || ""} ${t.name}` }),
          h("span", { class: "t-meta", text: `負責：${t.assignees.join("、") || "未指定"}・截止：${t.due || "未設定"}` }),
          stateTag(t.state)))) : [h("li", { class: "empty", text: "沒有符合條件的任務。" })]));
    },
  };
  return view;
}

export function taskPane(tid) {
  const filt={receipt:"全部"};
  let box,generation=0,snapshot;
  return {
    title: "任務詳情",
    async mount(pane) { box = pane; box.append(h("p", { class: "muted", text: "載入中…" })); await this.refresh(); },
    async refresh() {
      const ticket=++generation;
      let t,ex;
      try {
        [t,ex]=await Promise.all([api(`/api/tasks/${tid}`),api(`/api/tasks/${tid}/execution`).catch(error=>({error}))]);
      } catch(e) {
        if(ticket===generation){snapshot=null;fill(box,errorBanner(e));}
        return;
      }
      if(ticket!==generation||!box.isConnected)return;
      const next=ex.error?null:JSON.stringify([t,ex]);
      if(next&&next===snapshot)return;
      snapshot=next;
      // Render task and people together. A shorter intermediate view clamps scrollTop.
      const scroll=box.parentElement,keep=scroll.scrollTop;
      fill(box,
        h("h3", { style: "margin-top:0", text: `${t.code || ""} ${t.name}` }),
        taskNav(t,box),
        h("dl", { class: "kv" },
          h("dt", { text: "狀態" }), h("dd", {}, stateTag(t.state), t.state !== t.status ? h("span", { class: "muted", text: `　實際狀態：${t.status}` }) : null),
          h("dt", { text: "負責人" }), h("dd", { text: t.assignees.join("、") || "未指定" }),
          h("dt", { text: "截止" }), h("dd", { text: t.due || "未設定" }),
          h("dt", { text: "對應目標" }), h("dd", {}, t.goals.length ? t.goals.map((g) => h("div", { text: `${g.code} ${g.item}${g.confirmed ? "" : "（由舊資料轉換，待確認）"}` })) : "沒有"),
          h("dt", { text: "前置任務" }), h("dd", { text: t.depends_on.join("、") || "沒有" }),
          h("dt", { text: "預期成果" }), h("dd", { text: t.deliverable || "未填寫" })),
        t.description ? h("p", { text: t.description }) : null,
        h("h4", { class: "subhead", text: "驗收標準" }),
        t.criteria.length ? h("ul", { class: "rows" }, ...t.criteria.map((c) => h("li", {}, h("span", { class: "grow", text: c.content, title: c.content }),
          h("span", { class: `tag ${c.strength === "硬性" ? "red" : c.strength === "偏好" ? "blue" : "amber"}`, text: c.strength === "待確認" ? "未分類" : c.strength }))))
          : h("p", { class: "empty", text: "還沒有驗收標準。" }),
        h("h4", { class: "subhead", text: "相關成果與正式完成" }),
        t.completion ? h("div", {},
            h("p", { text: `${t.completion.stale_at ? "曾經" : "已"}正式完成：${t.completion.versions.map((v) => `${v.name} 第 ${v.version_no} 版`).join("、")}，`
              + `${t.completion.confirmed_by}於 ${t.completion.confirmed_at} 確認。` }),
            t.completion.stale_at ? h("div", { class: "banner" }, `需要重新核驗：${t.completion.stale_reason}（${t.completion.stale_at}）。重新驗收並確認前不計入正式進度。`) : null)
          : h("p", { class: "muted", text: "還沒有正式完成紀錄。" }),
        t.outputs.length ? h("ul", { class: "rows" }, ...t.outputs.map((o) => h("li", {}, h("span", { class: "grow", text: o.name }), h("span", { class: "muted", text: `${o.versions} 個版本` })))) : null,
        h("h4", { class: "subhead", text: "成果送審" }),
        t.reviews.length ? h("ul", { class: "rows" }, ...t.reviews.map((j) => h("li", {},
          h("button", { class: "link-btn grow", style: "text-align:left", onclick: () => Modal.push(jobPane(j.id)) }, j.title),
          h("span", { class: `tag ${j.status === "等待確認" ? "amber" : j.status === "完成" ? "green" : j.status === "失敗" ? "red" : ""}`, text: j.status }))))
          : h("p", { class: "muted", text: "還沒有送審紀錄。" }),
        h("button", { class: "btn primary", onclick: () => Modal.push(submitPane(t)) }, "送審成果"),
        h("h4", { class: "subhead", text: "分工與執行情況" }),
        h("div", { id: `exec-${t.id}` }, ex.error ? errorBanner(ex.error) : executionView(t, ex, filt)));
      if(!box.hidden)scroll.scrollTop=keep;
    },
  };
}

function membersPane(){return planning(state.detail,"成員");}
// ---------- 分工與執行情況（共同成果、個別成果用同一組元件，依資料自動決定呈現方式） ----------
const RECEIPT_CLS = { "已收到": "green", "尚未收到": "", "無法確認": "amber" };
function receiptTag(d) { return h("span", { class: `tag ${RECEIPT_CLS[d.receipt] || ""}`, title: d.receipt_text, text: d.receipt }); }

function executionView(t, ex, filt) {

  const list = h("div", { class: "people" });
  const people = () => ex.people.filter((p) => filt.receipt === "全部" || p.deliverables.some((d) => d.receipt === filt.receipt));
  const chips = ex.has_individual ? h("div", { class: "chips", role: "group", "aria-label": "依成果接收狀態篩選" }) : null;
  function draw() {
    if (chips) fill(chips, ...["全部", "已收到", "尚未收到", "無法確認"].map((k) => h("button", { class: "chip", "aria-pressed": String(filt.receipt === k),
      onclick: () => { filt.receipt = k; draw(); } }, k)));
    const rows = people();
    fill(list, ...(rows.length ? rows.map((p) => h("div", { class: "person" },
      h("div", { class: "person-head" }, h("strong", { text: `${p.name}（${p.role}）` }), h("span", { class: "muted", text: p.updated_at ? `最近更新 ${p.updated_at.slice(5, 16)}` : "沒有更新紀錄" }),
        h("button", { class: "link-btn", "data-person": p.member_id, onclick: () => Modal.push(personPane(t, p)) }, "查看紀錄 ›")),
      h("dl", { class: "kv" },
        h("dt", { text: "負責內容" }), h("dd", { text: p.responsibility }),
        h("dt", { text: "實際狀態" }), h("dd", { text: p.status }),
        h("dt", { text: "目前進展" }), h("dd", { text: p.progress }),
        p.deliverables.length ? [h("dt", { text: "個別成果" }), h("dd", {}, ...p.deliverables.map((d) => h("div", {}, `${d.name}　`, receiptTag(d), h("span", { class: "muted small", text: `　${d.receipt_text}` }))))] : null,
        h("dt", { text: "Agent 協助" }), h("dd", { text: p.agent_help ? `${p.agent_help} 次` : "沒有" }),
        h("dt", { text: "資訊來源" }), h("dd", { text: p.sources.length ? p.sources.join("、") : "沒有可用的來源" }))))
      : [h("p", { class: "empty", text: ex.people.length ? "沒有符合條件的負責人。" : "這個任務還沒有對應到名單裡的負責人。" })]));
  }
  draw();
  return h("div", {},
    ex.has_shared ? h("div", { class: "shared" }, h("div", { class: "muted small", text: "共同成果（不要求每位組員各交一份）" }),
      ...ex.shared.map((d) => h("div", { class: "shared-item" }, h("span", { class: "grow", text: d.name }), receiptTag(d), h("span", { class: "muted small", text: d.receipt_text })))) : null,
    !ex.has_shared && !ex.has_individual ? h("p", { class: "muted", text: "這個任務還沒有登記成果。" }) : null,
    ex.unassigned_names.length ? h("p", { class: "muted small", text: `任務表上還有不在名單裡的名字：${ex.unassigned_names.join("、")}（沒有建立負責關係）` }) : null,
    chips, list,
    h("p", { class: "muted small", text: "不估算個人完成百分比或貢獻比例。沒收到成果不代表沒有開始，資訊不足時顯示尚無法判定。" }));
}

function personPane(t, p) {
  let box;
  return {
    title: `${p.name}的執行情況`,
    async mount(pane) { box = pane; box.append(h("p", { class: "muted", text: "載入中…" })); await this.refresh(); },
    async refresh() {
      let d;
      try { d = await api(`/api/tasks/${t.id}/people/${p.member_id}`); } catch (e) { fill(box, errorBanner(e)); return; }
      const EV = { "已核驗": "green", "原始紀錄": "blue", "轉述": "amber", "推測": "red" };
      fill(box,
        h("p", { class: "muted", text: `任務：${t.code || ""} ${t.name}` }),
        h("h4", { class: "subhead", text: "工作紀錄" }),
        d.records.length ? h("ul", { class: "records" }, ...d.records.map((r) => h("li", {},
          h("div", { text: r.summary }),
          h("div", { class: "muted small" }, `${r.source}・${r.time}`, r.source_ref ? `・${r.source_ref}` : "", "　",
            h("span", { class: `tag ${EV[r.evidence] || ""}`, text: r.evidence })))))
          : h("p", { class: "empty", text: "沒有工作紀錄（不代表沒有進行）。" }),
        h("h4", { class: "subhead", text: "相關成果" }),
        d.deliverables.length ? h("ul", { class: "rows" }, ...d.deliverables.map((o) => h("li", {},
          h("span", { class: "grow", text: `${o.name}${o.shared ? "（共同）" : ""}` }),
          h("span", { class: "muted", text: o.versions.length ? `${o.versions.length} 個版本，最新 ${o.versions[0].at.slice(5, 16)}` : "還沒有版本" }))))
          : h("p", { class: "empty", text: "沒有相關成果。" }),
        h("p", { class: "muted small", text: "轉述與推測不會當成已驗證的事實。只讀取你已授權的來源。" }));
    },
  };
}

// ---------- 成果送審 ----------
