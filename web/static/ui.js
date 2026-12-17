// 組長小助理 新版網頁前端。不使用任何外部程式庫。
// 資料一律用 textContent 放進畫面（不用 innerHTML），文件名稱或紀錄裡的文字不會被當成程式執行。
"use strict";

export const $ = (sel, root = document) => root.querySelector(sel);

export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k === "style") el.style.cssText = v;  // 用 CSSOM 設定，安全政策不允許 style 屬性
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

// 清空後放入新內容，略過 null（原生 replaceChildren 會把 null 印成文字）
export function fill(el, ...kids) {
  el.replaceChildren(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false));
}

const ICON = {
  chat:"M4 4h16v13H9l-5 4zM8 9h8M8 13h5",
  send:"M3 10 21 3l-7 18-3-8zM11 13 21 3",
  shield:"M12 3 4 6v6q0 6 8 10 8-4 8-10V6zM8 12l3 3 5-6",
  link:"M10 8l3-3a5 5 0 0 1 7 7l-3 3M14 16l-3 3a5 5 0 0 1-7-7l3-3M8 16l8-8",
  brain:"M12 6C11 0 4 3 5 8Q0 12 5 16C4 22 12 23 12 18V6C13 0 20 3 19 8Q24 12 19 16C20 22 12 23 12 18M5 8q4 0 4 3m10 5q-4 0-4-3",
  database:"M4 6a8 3 0 1 0 16 0 8 3 0 1 0-16 0v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0",
  bell:"M5 17h14l-1-3V9a6 6 0 0 0-12 0v5zM10 20q2 3 4 0",
  gear:"M12 3v3m0 12v3M3 12h3m12 0h3M5 5l3 3m8 8 3 3M5 19l3-3m8-8 3-3M12 6a6 6 0 1 0 0 12 6 6 0 1 0 0-12M12 10a2 2 0 1 0 0 4 2 2 0 1 0 0-4",
  folder: "M3 6h7l2 2h9v11H3z",
  people: "M9 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM3 19c0-3 3-5 6-5s6 2 6 5M16 5a3 3 0 0 1 0 6M18 14c2 .5 3 2.5 3 5",
  user: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 20c0-4 4-6 8-6s8 2 8 6",
  calendar: "M4 5h16v15H4zM8 3v4M16 3v4M4 10h16",
  cap: "M3 9l9-4 9 4-9 4zM7 11v4c0 1.5 2.5 3 5 3s5-1.5 5-3v-4",
  flag: "M5 21V4M5 4h11l-2 4 2 4H5",
  list: "M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01",
  file: "M6 3h8l4 4v14H6zM14 3v4h4",
  target: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM12 12h.01",
  clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3 2",
  info: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 11v5M12 8h.01",
  chev: "M9 6l6 6-6 6",
  search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM20 20l-4-4",
};
export function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
  p.setAttribute("d", ICON[name]);
  svg.append(p);
  return svg;
}
export function daysLeft(dateStr) {
  if (!dateStr) return null;
  const d = new Date(dateStr + "T23:59:59");
  if (isNaN(d)) return null;
  const today = new Date();
  return Math.round((Date.UTC(d.getFullYear(),d.getMonth(),d.getDate()) -
    Date.UTC(today.getFullYear(),today.getMonth(),today.getDate())) / 86400000);
}
export function dueText(dateStr, completed) {
  if (!dateStr) return "截止：未設定";
  const n = daysLeft(dateStr);
  if (completed) return `截止：${dateStr}（已完成繳交）`;
  if (n === null) return `截止：${dateStr}`;
  return n >= 0 ? `截止：${dateStr}（剩 ${n} 天）` : `截止：${dateStr}（已過 ${-n} 天）`;
}
export function stateTag(state) {
  const cls = { "已完成": "green", "待確認": "amber", "需要重新核驗": "red", "進行中": "blue", "修改中": "blue" }[state] || "";
  return h("span", { class: `tag ${cls}`, text: state });
}
export function progressView(p) {
  // 09-3：未知進度不能填 0%
  if (!p || p.status !== "已評估" || p.value === null || p.value === undefined) {
    return h("div", { class: "progress-row" }, h("span", { class: "unknown", text: "正式進度：尚未評估" }));
  }
  return h("div", { class: "progress-row" },
    h("div", { class: "bar", role: "progressbar", "aria-valuenow": p.value, "aria-valuemin": 0, "aria-valuemax": 100 },
      h("span", { style: `width:${Math.max(0, Math.min(100, p.value))}%` })),
    h("span", { class: "value", text: `${p.value}%` }));
}
// ---------- Modal：同一個 Modal 內切換（推入／返回），保留每一層的輸入、篩選與捲動位置 ----------
export const Modal = {
  stack: [],          // [{pane: 元素, view: 物件, scroll: 數字}]
  opener: null,
  pageScroll: 0,
  open(opener, view) {
    if (this.stack.length) this.close(false);  // 不疊加 Modal
    this.opener = opener;
    this.openerKey = opener && opener.dataset ? opener.dataset.opener : null;
    this.pageScroll = window.scrollY;
    $("#modalLayer").hidden = false;
    document.body.classList.add("modal-open");
    this.push(view);
    $("#modalClose").focus();
  },
  push(view) {
    const body = $("#modalBody");
    const top = this.stack[this.stack.length - 1];
    if (top) { top.focus=document.activeElement; top.scroll = body.scrollTop; top.pane.hidden = true; }
    const pane = h("div", { class: "pane" });
    body.append(pane);
    this.stack.push({ pane, view, scroll: 0 });
    view.mount(pane);
    body.scrollTop = 0;
    this.sync();
    if(top) $("#modalBack").focus({preventScroll:true});
  },
  back() {
    if (this.stack.length < 2) return;
    const gone = this.stack.pop();
    gone.view.unmount?.(); gone.pane.remove();
    const top = this.stack[this.stack.length - 1];
    top.pane.hidden = false;
    $("#modalBody").scrollTop = top.scroll;   // 回到上一層原本的捲動位置
    this.sync();
    if(top.focus?.isConnected) top.focus.focus({preventScroll:true});
  },
  sync() {
    const top = this.stack[this.stack.length - 1];
    $("#modalTitle").textContent = top ? top.view.title : "";
    if(this.stack[0]?.view.title==="模型與資源管理" && this.stack.length>1){
      const nav=h("span",{class:"resource-path"});
      this.stack.forEach(({view},i)=>{
        if(i)nav.append(" › ");
        nav.append(i===this.stack.length-1?view.title:h("button",{type:"button",text:view.title,
          onclick:()=>{while(this.stack.length>i+1)this.back();}}));
      });
      $("#modalTitle").replaceChildren(nav);
    }
    $("#modalBack").hidden = this.stack.length < 2;
  },
  close(restore = true) {
    if (!this.stack.length) return;
    this.stack.forEach((s) => { s.view.unmount?.(); s.pane.remove(); });
    this.stack = [];
    $("#modalLayer").hidden = true;
    document.body.classList.remove("modal-open");
    if (restore) {
      window.scrollTo(0, this.pageScroll);    // 關閉後回到原本的位置
      // 背景資料更新時，開啟的按鈕可能已經重畫成新的元素，改用同一個標記找回來
      const target = this.opener && document.contains(this.opener) ? this.opener
        : this.openerKey ? document.querySelector(`[data-opener="${this.openerKey}"]`) : null;
      if (target) target.focus({ preventScroll: true });
    }
  },
  async refresh() {
    const body = $("#modalBody");
    const active = this.stack.at(-1);
    if (!active) return;
    const keep = body.scrollTop;
    for (const s of [...this.stack]) {
      if (s.pane.isConnected && s.view.refresh) await s.view.refresh();
    }
    // SSE 讀取期間可能已返回另一層，不能套用舊面板的捲動位置。
    if (active === this.stack.at(-1) && !body.scrollTop) body.scrollTop = keep;
  },
};
$("#modalClose").addEventListener("click", () => Modal.close());
$("#modalBack").addEventListener("click", () => Modal.back());
$("#modalLayer").addEventListener("click", (e) => { if (e.target.id === "modalLayer") Modal.close(); });
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !Modal.stack.length && $("#sidebar").classList.contains("open")) { closeDrawer(); $("#menuBtn").focus(); return; }
  if (e.key === "Escape" && Modal.stack.length) { e.preventDefault(); Modal.stack.length > 1 ? Modal.back() : Modal.close(); }
  if (e.key === "Tab" && Modal.stack.length) {  // 焦點留在 Modal 裡
    const items = [...$("#modal").querySelectorAll("button:not([disabled]):not([hidden]), input, textarea, select, summary, a[href]")].filter((x) => x.offsetParent);
    if (!items.length) return;
    const first = items[0], last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  }
});
function openDrawer() { $("#sidebar").classList.add("open"); $("#scrim").hidden = false; $("#menuBtn").setAttribute("aria-expanded", "true"); }
export function closeDrawer() { $("#sidebar").classList.remove("open"); $("#scrim").hidden = true; $("#menuBtn").setAttribute("aria-expanded", "false"); }
$("#menuBtn").addEventListener("click", () => ($("#sidebar").classList.contains("open") ? closeDrawer() : openDrawer()));
$("#scrim").addEventListener("click", closeDrawer);
export function errorBanner(e) {
  const title = e.body?.code==="stale_write"?"資料已有新版":e.body?.code==="confirmation_expired"?"確認已過期":e.body?.code==="already_decided"?"已決定":e.status === 409 ? "資料庫需要升級" : e.status === 503 ? "維護中" : "操作失敗";
  return h("div", { class: `banner ${e.status === 409 || e.status === 503 ? "" : "bad"}` }, h("strong", { text: title + "：" }), e.message || "", ...(e.body?.next_steps||[]).map(text=>h("p",{text})));
}
