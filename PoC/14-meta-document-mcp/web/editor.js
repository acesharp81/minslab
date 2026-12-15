"use strict";
const el = id => document.getElementById(id);
const paper = el("document");
const key = "metadoc.example.selection.v1";
const inputs = new Map();
let info, saved, pending, preview = false, busy = false, stale = false;
const slice = (s,a,b) => Array.from(s).slice(a,b).join("");
const values = () => Object.fromEntries([...inputs].map(([k,v]) => [k,v.value]));

function message(id, text, error=false) {
  el(id).textContent = text;
  el(id).classList.toggle("error",error);
}

function options() {
  el("download").disabled = busy || stale || !info;
  el("save").disabled = !pending || preview || busy;
  el("clear").disabled = !saved || busy;
  el("restore").disabled = !saved || stale || busy;
  for (const id of ["template","result","version","reset"]) el(id).disabled = busy || !info;
  for (const input of inputs.values()) input.disabled = busy;
}

function paint() {
  paper.replaceChildren();
  const data = values();
  for (const b of info.blocks) {
    const line = document.createElement("div");
    line.className = "line";
    line.dataset.block = b.block;
    let cursor = 0;
    for (const m of info.bindings.filter(s => s.block === b.block)) {
      line.append(slice(b.text, cursor, m.range[0]));
      const span = document.createElement("span");
      span.className = "slot";
      span.dataset.field = m.field;
      span.textContent = preview ? (data[m.field] || "미입력") : m.expect;
      line.append(span);
      cursor = m.range[1];
    }
    line.append(slice(b.text, cursor));
    paper.append(line);
  }
  el("template").setAttribute("aria-pressed",String(!preview));
  el("result").setAttribute("aria-pressed",String(preview));
  el("count").textContent = "변수 " + info.fields.length + "개 · 삽입 " + info.bindings.length + "곳";
}

function selectionInfo(block, start, end) {
  return {
    sha256:info.sha256, block:block.block, range:[start,end],
    expect:slice(block.text,start,end),
    before:slice(block.text,Math.max(0,start-12),start), after:slice(block.text,end,end+12)
  };
}

function valid(s) {
  const b = info.blocks.find(b=>b.block === s.block);
  if (!b || b.locked || !Array.isArray(s.range) || s.range.length !== 2) return false;
  const [a,z] = s.range;
  if (![a,z].every(Number.isInteger) || a<0 || z<=a || z>Array.from(b.text).length ||
      b.stops.some(i=>a<i && i<z)) return false;
  const match = selectionInfo(b,a,z);
  return ["sha256","expect","before","after"].every(k=>s[k]===match[k]);
}

function showSelection() {
  stale = saved && !valid(saved);
  if (stale) message("location","저장한 버전 또는 문맥이 다릅니다. 원래 버전으로 돌아가거나 위치를 지워 주세요.",true);
  else if (preview) message("location","위치를 선택하려면 서식으로 전환하세요.");
  else if (pending || saved) {
    const s = pending || saved;
    message("location",(pending ? "선택" : "저장됨")+" · "+s.block+" ["+s.range.join(", ")+") · "+s.expect);
  } else message("location","한 문단에서 글자를 드래그하면 다음에 같은 위치를 찾을 수 있습니다.");
  options();
}

function capture() {
  if (preview || !info) return;
  pending = null;
  const current = window.getSelection();
  if (current.isCollapsed || !current.rangeCount) return showSelection();
  const range = current.getRangeAt(0);
  const line = Array.from(paper.children).find(l=>l.contains(range.startContainer) && l.contains(range.endContainer));
  if (!line) {
    options();
    return message("location","한 문단 안에서만 선택하세요.",true);
  }
  // DOM Range offsets use UTF-16. Count the prefix as Unicode code points instead.
  const prefix = document.createRange();
  prefix.selectNodeContents(line);
  prefix.setEnd(range.startContainer,range.startOffset);
  const start = Array.from(prefix.toString()).length;
  const b = info.blocks.find(x=>x.block===line.dataset.block);
  const s = selectionInfo(b,start,start+Array.from(range.toString()).length);
  if (!valid(s) || s.expect !== range.toString()) {
    options();
    return message("location","선택한 위치를 확인할 수 없습니다.",true);
  }
  pending = s;
  showSelection();
}

function restore() {
  if (!saved || !valid(saved)) return showSelection();
  preview = false;
  pending = null;
  paint();
  const line = Array.from(paper.children).find(l=>l.dataset.block===saved.block);
  const walker = document.createTreeWalker(line, NodeFilter.SHOW_TEXT);
  const range = document.createRange();
  let offset=0;
  const [start,end] = saved.range;
  for (let node=walker.nextNode(); node; node=walker.nextNode()) {
    const count = Array.from(node.data).length;
    if (offset<=start && start<offset+count) range.setStart(node,slice(node.data,0,start-offset).length);
    if (offset<end && end<=offset+count) range.setEnd(node,slice(node.data,0,end-offset).length);
    offset += count;
  }
  if (range.toString() !== saved.expect) return message("location","원문을 다시 확인하세요.",true);
  const selection = window.getSelection();
  selection.removeAllRanges();
  selection.addRange(range);
  showSelection();
}

function persist(s) {
  try {
    if (s) localStorage.setItem(key, JSON.stringify(s));
    else localStorage.removeItem(key);
    saved = s;
    pending = null;
    window.getSelection().removeAllRanges();
    if (s) restore();
    else showSelection();
  } catch {
    message("location","브라우저 저장소에 접근할 수 없습니다. 저장 권한을 확인하세요.",true);
  }
}

function highlight(name) {
  for (const span of paper.querySelectorAll(".slot")) span.classList.toggle("focused",span.dataset.field===name);
}

function makeFields() {
  el("fields").replaceChildren();
  const previous = values();
  inputs.clear();
  for (const name of info.fields) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    const count = document.createElement("small");
    label.append(name,count,input);
    count.textContent = info.bindings.filter(b=>b.field===name).length+"곳";
    input.value = previous[name] ?? info.values[name];
    input.required = true;
    input.autocomplete = "off";
    input.addEventListener("focus",()=>highlight(name));
    input.addEventListener("blur",()=>highlight(null));
    input.addEventListener("input",()=>{
      message("status","");
      if (preview) paint();
      highlight(name);
    });
    inputs.set(name,input);
    el("fields").append(label);
  }
}

async function load() {
  busy = true;
  options();
  try {
    const response = await fetch("./api/demo"+(el("version").value === "2" ? "/v2" : ""));
    if (!response.ok) throw new Error();
    info = await response.json();
    preview = false;
    pending = null;
    makeFields();
    paint();
    showSelection();
    if (saved && !stale) restore();
    message("status","");
  } catch {
    info = null;
    message("document","예제를 불러오지 못했습니다. 새로고침해 주세요.",true);
  } finally {
    busy = false;
    options();
  }
}

for (const id of ["template","result"]) el(id).onclick = () => {
  preview = id==="result";
  pending = null;
  paint();
  showSelection();
};
paper.addEventListener("mouseup",capture);
paper.addEventListener("keyup",capture);
paper.addEventListener("touchend",()=>setTimeout(capture,100));
el("save").onclick = () => { if (pending && valid(pending)) persist(pending); };
el("clear").onclick = () => persist(null);
el("restore").onclick = restore;
el("version").onchange = load;
el("reset").onclick = () => {
  for (const [name,input] of inputs) input.value = info.values[name];
  paint();
  message("status","");
};
el("form").onsubmit = async e => {
  e.preventDefault();
  if (busy || stale || !info) return;
  busy = true;
  options();
  message("status","서식과 입력값을 검사하는 중입니다.");
  try {
    const response = await fetch("./api/demo/render",{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({version:info.version,sha256:info.sha256,values:values(),selection:saved})
    });
    if (!response.ok) {
      const err = await response.json();
      return message("status",err.message || "입력값을 확인하세요.",true);
    }
    const report = JSON.parse(response.headers.get("x-metadoc-report"));
    if (!report?.ok) throw new Error();
    const link = document.createElement("a");
    link.href = URL.createObjectURL(await response.blob());
    link.download = "메타문서-시험본.hwpx";
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),30000);
    preview = true;
    pending = null;
    paint();
    showSelection();
    message("status",report.binding_count+"곳 반영 · 미치환 0개 · AI 호출 0회");
  } catch {
    message("status","시험본을 받지 못했습니다. 입력값을 유지했으니 다시 시도하세요.",true);
  } finally {
    busy = false;
    options();
  }
};
try { saved = JSON.parse(localStorage.getItem(key)); } catch { saved = null; }
load();
