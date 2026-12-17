import { h, fill, icon, Modal, errorBanner } from "./ui.js";
// Shared controls. Only the shell owns a dialog, children push into its stack.
export function button(label, onclick, cls = "btn") {
  return h("button", {type:"button", class:cls, onclick}, label);
}
export function picker(label, choices, change, selected) {
  const el = h("select", {"aria-label":label, onchange:()=>change(el.value)},
    ...choices.map(([value,text])=>h("option",{value,text})));
  if (selected != null) el.value = selected;
  return el;
}
export function tabs(names, active, change) {
  const wrap = h("div",{class:"switcher",role:"group","aria-label":names.join("、")});
  for (const name of names) {
    const b = button(name, ()=>{
      for (const x of wrap.children) x.setAttribute("aria-pressed", String(x === b));
      change(name);
    }, "chip");
    b.setAttribute("aria-pressed",String(name === active));
    wrap.append(b);
  }
  return wrap;
}
export function paneView(title, build) {
  return {title, async mount(el) {
    try { await build(el); } catch(e) { el.append(errorBanner(e)); }
  }};
}
export function enter(e,view) {
  if (Modal.stack.length) Modal.push(view);
  else Modal.open(e.currentTarget,view);
}
export function note(text) { return h("p",{class:"muted small",text}); }
export function empty(text) { return h("p",{class:"empty",text}); }
export function listRows(items, make, nothing = "目前沒有項目。") {
  return items.length ? h("ul",{class:"updates"},...items.map(item=>h("li",{},make(item)))) : empty(nothing);
}
export function line(title, description, onclick) {
  return h("button",{class:"entry",onclick},h("span",{},h("strong",{text:title}),
    description && h("small",{text:description})),icon("chev"));
}
export function searchable(items, label, renderRow, fields, groups = []) {
  const result = h("div");
  const input = h("input",{type:"search","aria-label":label,placeholder:label,oninput:draw});
  const filters = groups.map(([name,readValue])=>picker(name, [["",name+"：全部"],
    ...[...new Set(items.flatMap(readValue).filter(Boolean))].map(v=>[v,v])],draw));
  function draw(){
    const term=input.value.trim().toLowerCase();
    const rows=items.filter(item=>fields(item).toLowerCase().includes(term) &&
      filters.every((el,i)=>!el.value || [groups[i][1](item)].flat().includes(el.value)));
    fill(result,listRows(rows,renderRow,"沒有符合條件的項目。"));
  }
  draw();
  return h("div",{},h("div",{class:"toolbar"},h("label",{class:"search"},icon("search"),input),filters),result);
}
export function noticePane(title, text) { return paneView(title, el=>el.append(note(text))); }
