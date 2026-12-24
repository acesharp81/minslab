"use strict";
const el = id => document.getElementById(id);
const storeKey = "metadoc.review.v1";
const recentKey = "metadoc.recents.v1";
const templates = new Map();
let selection, citation;
const statuses = {candidate:"후보",missing:"미확인",conflict:"상충",draft:"검토 중",confirmed:"확정"};
let catalog, job, token, active, selected, dirty=false, busy=false, mode="sample", showingPreview=false;
const facts = key => job.facts.filter(f=>f.key===field(key).key);
const field = key => job.fields.find(f=>f.id===key);
const source = id => job.sources.find(s=>s.id===id);
const approved = key => job.reviews[key]?.state==="confirmed";
const title = () => job.project_id+" · "+(job.template_name||"행사 개최계획")+" v"+job.version;
const custom = () => job?!!job.template_name:templates.has(el("version").value);
const pending = () => job.fields.filter(f=>!approved(f.id));
const chars = s => Array.from(s);
const slice = (s,a,b) => chars(s).slice(a,b).join("");
const iso = date => new Date(date.getTime()-date.getTimezoneOffset()*60000).toISOString().slice(0,10);
const visible = (id,show) => {el(id).hidden=!show;};

function node(tag,text,css) {
  const n=document.createElement(tag);
  if(text!==undefined) n.textContent=text;
  if(css) n.className=css;
  return n;
}
function button(text,handler,css) {
  const n=node("button",text,css);
  n.type="button"; n.onclick=handler;
  return n;
}
function notice(text,error=false) {
  el("notice").textContent=text;
  el("notice").classList.toggle("error",error);
  if(error) el("notice").scrollIntoView({block:"nearest"});
}
function step(index) {
  Array.from(el("steps").children).forEach((item,i)=>item.classList.toggle("current",index===i));
}
async function run(work) {
  if(busy) return;
  busy=true;
  Trial.busy(true);
  el("workspace").inert=el("setup").inert=true;
  el("discard").disabled=true;
  notice("");
  try {await work();}
  catch(e) {
    Trial.count("failures");
    notice(e.message||"작업을 마치지 못했습니다. 다시 시도하세요.",true);
    if(e.code==="VERSION_MISMATCH") visible("refresh",true);
  }
  finally {
    busy=false;
    Trial.busy(false);
    el("workspace").inert=el("setup").inert=false;
    el("discard").disabled=false;
  }
}
async function api(action,payload={}) {
  const body={...payload};
  if(!["create","custom","open"].includes(action)) Object.assign(body,{job_id:job.job_id,revision:job.revision});
  const response=await fetch("./api/work/"+action,{
    method:"POST",headers:{"Content-Type":"application/json","X-Meta-Token":token||""},
    body:JSON.stringify(body)
  });
  if(!response.ok) {
    const err=await response.json().catch(()=>({}));
    throw Object.assign(new Error(err.message||"처리에 실패했습니다. 입력값을 유지했으니 다시 시도하세요."),{code:err.code});
  }
  if(action==="generate") return response;
  const result=await response.json();
  if(action==="assist"&&result.ticket)return result;
  citation=result.citation;
  if(result.job) {
    if(job&&job.job_id!==result.job.job_id)Trial.begin();
    job=result.job;Trial.work(job);
  }
  if(result.token || action==="open") {
    if(result.token)token=result.token;
    const item={id:job.job_id,token,expires:job.expires,label:title()};
    try {
      localStorage.setItem(storeKey,JSON.stringify(item));
      localStorage.setItem(recentKey,JSON.stringify([item,...recents().filter(r=>r.id!==item.id)].slice(0,30)));
      history.replaceState(null,"","./?job="+item.id);
    }
    catch {notice("브라우저 저장소가 꺼져 있어 이 창에서만 작업할 수 있습니다.");}
    visible("recent",false);visible("fresh",true);
  }
  if(action==="assist")return result;
  return action==="connect"?result.grant:result.message;
}

function paper(target,info,interactive) {
  target.replaceChildren();
  for(const block of info.blocks) {
    const row=node("div",undefined,"line");
    let at=0;
    for(const m of info.bindings.filter(b=>b.block===block.block)) {
      row.append(slice(block.text,at,m.range[0]));
      if(interactive) {
        const f=job.fields.find(f=>f.label===m.field);
        const value=job.reviews[f.id]?.value ?? (f.status==="candidate" && facts(f.id)[0].quote);
        const b=button(value||(approved(f.id)?"빈칸":m.field+" 확인 필요"),()=>review(f.id),approved(f.id)?"":"draft");
        b.title=m.field+" 검토";
        row.append(b);
      } else row.append(node("span",m.expect,"slot"));
      at=m.range[1];
    }
    row.append(slice(block.text,at)); target.append(row);
  }
}
async function template() {
  const v=el("version").value;
  let info=job||templates.get(v)?.info;
  if(!info){
    const response=await fetch("./api/demo"+(v==="2"?"/v2":""));
    if(!response.ok) throw Error("서식을 열지 못했습니다.");
    info=await response.json();
  }
  if(v!==el("version").value)return;
  paper(el("document"),info,false);
  el("templateCount").textContent="변수 "+info.fields.length+"개 · 삽입 "+info.bindings.length+"곳";
  visible("customGuide",custom());visible("guideNotes",!custom());
  if(custom()){
    el("labels").textContent="추출 항목 · "+info.fields.map(f=>f.label||f).join(", ");
    if(!job){
      el("project").value=info.name;
      el("case").value="project";note();
    }
    setMode("hwpx");
  }
}
function note() {el("note").textContent=catalog.samples.find(s=>s.id===el("case").value).note;}
function setMode(value) {
  mode=value;
  for(const btn of el("modes").children) {
    const on=btn.dataset.mode===mode;
    btn.setAttribute("aria-pressed",String(on)); visible(btn.dataset.mode,on);
  }
}
function setup() {
  dirty=false; step(0);
  visible("setup",true);visible("workspace",false);visible("new",!job);
  visible("discard",!!job);visible("back",!!job?.sources.length);
  el("subtitle").textContent=job?title():"양식에 맞춰 업무자료의 메타정보를 추출하고 HWPX로 받으세요.";
  el("start").textContent=job?.sources.length?"자료 추가하고 검토하기 →":"자료 등록하고 검토하기 →";
  if(job) {
    el("version").value=job.template_name?job.template_sha256:job.version;
    el("project").value=job.project_id;
    const next=catalog.samples.find(s=>!job.sources.some(r=>r.sample===s.id) && s.id==="place" && field("place")?.status==="missing")||
      catalog.samples.find(s=>!job.sources.some(r=>r.sample===s.id));
    if(next) el("case").value=next.id;
  }
  note();setMode(custom()?"hwpx":"sample");
  el("files").value=""; el("body").value="";
  el("start").disabled=false;
  window.scrollTo(0,0);
}
function encode(file) {
  return new Promise((resolve,reject)=>{
    const r=new FileReader();
    r.onerror=()=>reject(Error("선택한 파일을 읽지 못했습니다."));
    r.onload=()=>resolve(r.result.split(",")[1]);
    r.readAsDataURL(file);
  });
}
async function register() {
  const project_id=job?.project_id || el("project").value.trim();
  const common={as_of:el("date").value,project_id};
  const sources=[];
  if(mode==="sample") sources.push({...common,sample:el("case").value});
  if(mode==="text") sources.push({...common,name:el("filename").value,text:el("body").value});
  if(mode==="hwpx") {
    if(!el("files").files.length) throw Error("업무자료 HWPX 또는 TXT를 선택하세요.");
    if(el("files").files.length+(job?.sources.length||0)>catalog.max_sources) throw Error("한 작업에 자료를 6건까지 등록할 수 있습니다.");
    for(const f of el("files").files) {
      if(f.size>1048576 || !/\.(hwpx|txt)$/i.test(f.name)) throw Error("파일당 1 MiB 이내의 HWPX 또는 TXT를 선택하세요.");
      if(/\.txt$/i.test(f.name)){
        const text=new TextDecoder("utf-8",{fatal:true}).decode(await f.arrayBuffer());
        sources.push({...common,name:f.name,text:text.replace(/\t/g," ")});
      }else sources.push({...common,name:f.name,hwpx:await encode(f)});
    }
  }
  if(sources.length+(job?.sources.length||0)>catalog.max_sources) throw Error("한 작업에 자료를 6건까지 등록할 수 있습니다.");
  notice("자료에서 문단과 근거를 찾고 있습니다.");
  if(!job){
    const item=templates.get(el("version").value);
    if(item)await api("custom",{project_id,hwpx:item.hwpx});
    else await api("create",{project_id,version:Number(el("version").value)});
  }
  visible("discard",true);
  try {
    for(const s of sources) await api("register",{source:s});
  } catch(e) {
    if(job.sources.length) {review();e.message+=" 등록에 성공한 자료는 유지했습니다.";}
    else {visible("new",false);el("subtitle").textContent=job.project_id+" · 등록할 자료를 다시 선택하세요.";}
    throw e;
  }
  notice("");review();
}
function drawSources() {
  el("sourceCount").textContent="등록 자료 "+job.sources.length+"건";
  el("add").disabled=job.sources.length>=catalog.max_sources;
  visible("add",!job.origin);
  Reuse.origin();
  el("list").replaceChildren(); el("source").replaceChildren();
  for(const s of job.sources) {
    el("source").add(new Option(s.name+" · "+s.as_of,s.id));
    const item=node("div",undefined,"file");
    const link=button(s.name,()=>run(async()=>{
      if(showingPreview) review(active);
      showSource(s.id); el("passages").scrollIntoView({block:"nearest"});
    }));
    link.append(node("small","기준일 "+s.as_of));
    const remove=button("제거",()=>run(async()=>{
      if(!window.confirm("자료를 제거하고 관련 항목을 다시 검토할까요?")) return;
      await saveDirty();
      await api("remove",{source_id:s.id});
      job.sources.length?review():setup();
    }),"remove");
    item.append(link);if(!job.origin)item.append(remove);el("list").append(item);
  }
  const missing=pending().some(f=>f.status==="missing"&&!job.reviews[f.id]&&!job.origin?.mapping[f.id]);
  visible("findContext",missing);
  if(missing){
    el("contextSource").replaceChildren(new Option("등록 자료 전체",""));
    for(const s of job.sources)el("contextSource").add(new Option(s.name,s.id));
  }
  const examples=catalog.practice_ai&&job.sources.length>0&&job.sources.every(s=>s.sample);
  visible("modelFind",missing&&examples&&!job.origin);
  visible("modelWrite",examples&&job.summary?.output===active&&!approved(active));
  visible("ai",!catalog.practice_ai&&!custom()&&catalog.models.length>0 && job.sources.every(s=>s.sample) &&
    pending().some(f=>f.status==="missing"&&!job.reviews[f.id]));
}
function showSource(id,fact) {
  selection=null;el("cite").disabled=true;
  const s=source(id);
  el("source").value=id;
  const area=el("passages");
  area.replaceChildren();
  el("location").textContent="기준일 "+s.as_of+(fact?" · "+fact.block+" · "+(fact.range[0]+1)+"–"+fact.range[1]+"번째 글자":" · "+s.blocks.length+"개 문단");
  let pick;
  for(const b of s.blocks) {
    const p=node("p");p.append(node("small",b.block));
    const span=node("span",undefined,"quote");span.dataset.block=b.block;
    if(fact?.block===b.block) {
      const [a,z]=fact.range;
      pick=node("mark",slice(b.text,a,z));
      span.append(slice(b.text,0,a),pick,slice(b.text,z));
    } else span.append(b.text);
    p.append(span);
    area.append(p);
  }
  area.scrollTop=0;
  if(pick) requestAnimationFrame(()=>{area.scrollTop+=pick.getBoundingClientRect().top-area.getBoundingClientRect().top-50;});
}
function header() {
  const rest=pending();
  el("subtitle").textContent=job.project_id===job.template_name?job.template_name+" · v"+job.version:title();
  el("count").textContent="확정 "+(job.fields.length-rest.length)+" / "+job.fields.length+"개 · 삽입 "+job.bindings.length+"곳";
  el("expiry").textContent="저장 기한 "+new Date(job.expires*1000).toLocaleString("ko-KR")+" · 같은 브라우저에서 이어집니다.";
  const issues=rest.filter(f=>f.status!=="candidate");
  el("progress").textContent=issues.length?issues.map(f=>f.label+" "+statuses[f.status]).join(" · "):
    rest.length?"후보의 근거를 확인한 뒤 확정하세요.":"검토를 마쳤습니다. 확정본을 받을 수 있습니다.";
  el("fields").replaceChildren();
  for(const f of job.fields) {
    const b=button(f.label,()=>run(async()=>{await saveDirty();review(f.id);}));
    b.dataset.field=f.id;
    const state=approved(f.id)?"confirmed":f.status==="candidate" && job.reviews[f.id]?"draft":f.status;
    b.append(node("small",statuses[state],["conflict","missing"].includes(state)?"warn":""));
    const value=job.reviews[f.id]?.value??(f.status==="candidate"?facts(f.id)[0].quote:"");
    if(value)b.append(node("span",value,"summary-value"));
    b.setAttribute("aria-pressed",String(active===f.id&&!showingPreview));
    el("fields").append(b);
  }
  el("previewButton").textContent=job.snapshot_id?"확정본 미리보기 →":"검토용 미리보기 →";
}
function update() {
  const value=el("value").value;
  const n=chars(value).length;
  const f=field(active);
  const summary=job.summary?.output===active;
  const ruleWarning=summary?Reuse.ruleIssue():"";
  const manual=!summary&&!selected;
  const empty=!f.required&&manual&&value==="";
  const reason=!summary&&((!empty&&(manual || selected.quote!==value)) || f.status==="conflict");
  visible("manual",manual&&!empty); visible("reasonLabel",reason||!!el("reason").value);
  el("length").textContent=n+" / "+f.limit+"자 · 공백 포함";
  el("length").classList.toggle("error",n>f.limit);
  const issue=/[\r\n]/.test(value)?"줄바꿈 없이 한 줄로 작성하세요.":n>f.limit?"공백 포함 "+f.limit+"자를 "+(n-f.limit)+"자 초과했습니다.":
    !empty&&!value.trim()?"필수값을 입력하세요.":!empty&&manual&&!el("evidence").value.trim()?"직접 입력한 값의 확인 근거를 적으세요.":
    reason&&!el("reason").value.trim()?"선택하거나 보완한 사유를 적으세요.":ruleWarning;
  el("issue").textContent=issue;
  el("confirm").disabled=!!issue;
  el("confirm").textContent=pending().filter(f=>f.id!==active).length?"확정 후 다음 →":"확정 후 미리보기 →";
  el("state").textContent=dirty?"수정 중":statuses[job.reviews[active]?.state||f.status];
  el("save").disabled=!dirty;
  if(dirty) {
    Trial.changed();
    el("progress").textContent="수정한 값은 다시 확정해야 합니다.";
    el("previewButton").textContent="검토용 미리보기 →";
  }
}
function choose(fact,saved) {
  selected=fact;
  dirty=!saved && !!job.reviews[active];
  el("value").value=saved?.value??fact?.quote??"";
  el("reason").value=saved?.reason||"";
  el("evidence").value=saved?.evidence||"";
  for(const b of el("candidates").querySelectorAll("button")) b.setAttribute("aria-pressed",String(b.dataset.id===(fact?.id||"")));
  showSource(fact?.source||job.sources[0].id,fact);
  update();
}
function review(key) {
  const rest=pending();
  const inputs=job.summary?.versions[job.summary.active-1].inputs;
  const prerequisite=rest.find(f=>inputs?.includes(job.origin.mapping[f.id]));
  active=key||prerequisite?.id||rest.find(f=>f.status!=="candidate")?.id||rest[0]?.id||job.fields[0].id;
  dirty=false;showingPreview=false;step(1);
  visible("workspace",true);visible("review",true);visible("discard",true);
  visible("preview",false);visible("setup",false);visible("previewButton",true);
  header(); drawSources();
  const f=field(active), choices=facts(active), saved=job.reviews[active];
  el("heading").textContent=f.label+" · "+f.bindings+"곳";
  el("state").classList.toggle("warn",!approved(active));
  el("instruction").textContent=f.instruction+(f.required?"":" 선택 항목입니다. 직접 입력에서 빈칸으로 확정할 수 있습니다.");
  const candidates=el("candidates");candidates.replaceChildren();
  Reuse.rules(f);
  const notices=job.notices?.[active]||[];
  if(notices.length){
    candidates.append(node("p","금액 변경이나 취소에 관한 문구가 있습니다. 변경 내용을 확인하고 판단 사유를 적으세요.","error"));
    for(const n of notices){
      const s=source(n.source),line=s.blocks.find(b=>b.block===n.block);
      candidates.append(button(s.name+" · "+s.as_of+" · "+line.text,()=>showSource(s.id,{...n,range:[0,chars(line.text).length]})));
    }
  }else if(f.status!=="candidate") candidates.append(node("p",f.status==="conflict"?
    "값이나 기준일이 다릅니다. 근거를 선택하고 사유를 적으세요.":"근거가 없습니다. 자료를 추가하거나 직접 보완하세요.","error"));
  for(const fact of [...choices,null]) {
    const b=button(fact?.quote||"담당자 직접 입력",()=>{
      if(dirty&&!window.confirm("작성 중인 내용을 선택한 값으로 바꿀까요?")) return;
      choose(fact,null);dirty=true;update();
      if(!fact) el("value").focus();
    });
    b.dataset.id=fact?.id||"";
    if(fact) b.append(node("small",(fact.method==="model"?"AI 후보 · ":fact.method==="context"?"문맥 후보 · ":"")+source(fact.source).name+" · "+fact.as_of+" · "+fact.block));
    candidates.append(b);
  }
  const related=job.facts.filter(x=>["event.course","event.period"].includes(x.key));
  el("related").replaceChildren();
  if(related.length) el("related").append(node("p","참고 자료입니다. 과정명과 기간은 행사명과 단일 개최일로 자동 반영하지 않습니다."));
  for(const r of related) el("related").append(button(r.quote,()=>showSource(r.source,r)));
  choose(saved?choices.find(c=>c.id===saved.fact_id):f.status==="candidate"?choices[0]:null,saved);
  if(job.summary?.output===active) Reuse.showFirst();
}
function edits() {
  return {field:active,edits:{value:el("value").value,fact_id:selected?.id||null,
      evidence:selected?"":el("evidence").value,reason:el("reason").value}};
}
async function saveDirty() {
  if(!dirty) return;
  await api("save",edits());dirty=false;
}
function preview() {
  step(2);showingPreview=true;dirty=false;
  visible("setup",false);visible("workspace",true);visible("discard",true);visible("review",false);
  visible("preview",true);visible("previewButton",false);
  header();drawSources();paper(el("output"),job,true);
  el("warnings").textContent=job.snapshot_id?"모든 항목을 확정했습니다. 같은 확정본은 AI 호출 없이 다시 받을 수 있습니다.":
    "검토용 미리보기입니다. "+pending().map(f=>f.label).join(", ")+" 항목을 확정해야 출력할 수 있습니다.";
  el("report").textContent="";
  el("download").disabled=!job.snapshot_id;
  el("metadata").disabled=!job.snapshot_id;
  el("download").textContent=job.snapshot_id?(Reuse.historical()?"과거본 HWPX 받기 ↓":"확정본 HWPX 받기 ↓"):"확정 대기";
  if(job.snapshot_id&&Reuse.historical())el("warnings").textContent="이전 작업이 바뀌었거나 삭제됐습니다. 이 사본에는 이후 변경이 반영되지 않습니다.";
  Reuse.preview();
}
async function reopen(id) {
  await api("open",{job_id:id});
  if(job.sources.length) job.snapshot_id?preview():review();
  else {setup();await template();}
}
for(const id of ["value","reason","evidence"]) el(id).oninput=()=>{dirty=true;update();};
for(const b of el("modes").children) b.onclick=()=>setMode(b.dataset.mode);
el("case").onchange=note;
el("version").onchange=()=>run(async()=>{if(!custom()){el("case").value="base";note();el("project").value="정책실험 워크숍";setMode("sample");}await template();});
el("register").onsubmit=e=>{e.preventDefault();run(register);};
el("source").onchange=()=>showSource(el("source").value);
el("back").onclick=()=>run(()=>review());
el("add").onclick=()=>run(async()=>{await saveDirty();setup();await template();});
el("save").onclick=()=>run(async()=>{await saveDirty();review(active);notice("검토값을 임시 저장했습니다.");});
el("confirm").onclick=()=>run(async()=>{
  await api("confirm",edits());
  job.snapshot_id?preview():review();
  el("fields").scrollIntoView({block:"nearest"});
});
el("previewButton").onclick=()=>run(async()=>{await saveDirty();preview();});
el("edit").onclick=()=>review();
el("refresh").onclick=()=>run(async()=>{
  if(!dirty||window.confirm("저장하지 않은 변경을 지우고 다시 열까요?")) await reopen(job.job_id);
});
el("discard").onclick=()=>run(async()=>{
  if(!window.confirm("이 작업의 자료와 검토값을 서버에서 삭제할까요?")) return;
  await api("discard");
  dirty=false;
  localStorage.removeItem(storeKey);
  localStorage.setItem(recentKey,JSON.stringify(recents().filter(r=>r.id!==job.job_id)));
  location.replace("./");
});
el("download").onclick=()=>run(async()=>{
  const historical=Reuse.historical();
  if(historical&&!confirm("이전 작업의 변경이 반영되지 않은 과거본입니다. 이 사본을 내려받을까요?"))return;
  const response=await api("generate",{snapshot_id:job.snapshot_id,template_id:job.template_id,version:job.version,...(historical?{historical}: {})});
  const report=JSON.parse(response.headers.get("x-metadoc-report"));
  if(!report?.ok) throw Error("결과를 검증할 수 없습니다.");
  const link=node("a");
  link.href=URL.createObjectURL(await response.blob());link.download=(job.template_name||"행사계획서")+(historical?"-과거본.hwpx":"-확정본.hwpx");
  link.click();setTimeout(()=>URL.revokeObjectURL(link.href),30000);
  el("report").textContent=report.binding_count+"곳 반영 · 미치환 "+report.unresolved.length+"개 · 출력 시 AI 호출 "+report.model_calls+"회";
  el("download").textContent=historical?"과거본 다시 받기 ↓":"같은 확정본 다시 받기 ↓";
  Trial.finish(job.snapshot_id);
});
el("context").onclick=()=>run(async()=>{
  const src=el("contextSource").value;
  await saveDirty();
  const msg=await api("context",{source_ids:src?[src]:job.sources.map(s=>s.id)});
  Trial.count("context_runs");review();notice(msg);
});
el("modelFind").onclick=()=>run(async()=>{
  const src=el("contextSource").value;
  await saveDirty();
  const options={source_ids:src?[src]:job.sources.map(s=>s.id)};
  const result=await Assist.ask(catalog.models,args=>api("assist",{task:"missing",options,...args}),notice);
  if(!result)return;
  review();notice(result.message,!!result.failed);
});
el("modelWrite").onclick=()=>run(async()=>{
  const issue=Reuse.ruleIssue();
  if(issue)throw Error(issue);
  const result=await Assist.ask(catalog.models,args=>api("assist",{task:"summary",options:{},...args}),notice);
  if(!result)return;
  if(result.proposal&&confirm("GPT 요약 초안을 검토값에 넣을까요?\n\n"+result.proposal)){
    el("value").value=result.proposal;dirty=true;update();
  }
  notice(result.message,!!result.failed);
});
el("suggest").onclick=()=>run(async()=>{
  if(!confirm("내장 합성 예제의 문장만 OpenAI에 보내고 공용 한도를 사용합니다. 계속할까요?"))return;
  await saveDirty();
  notice("내장 예제에서 누락된 후보를 찾고 있습니다.");
  const msg=await api("suggest",{model:el("model").value});review();notice(msg);
});
window.addEventListener("beforeunload",e=>{if(dirty){e.preventDefault();e.returnValue=true;}});
function recents(){
  try {return JSON.parse(localStorage.getItem(recentKey)||"[]").filter(r=>r.expires*1000>Date.now());}catch{return [];}
}
function addTemplate(entry){
  if(!templates.has(entry.id))el("version").add(new Option("내 양식 · "+entry.name+" v"+entry.info.version,entry.id));
  templates.set(entry.id,entry);
}
el("import").onclick=()=>el("formFile").click();
async function importForm(f){
  if(f.size>1048576 || !/\.hwpx$/i.test(f.name))throw Error("1 MiB 이내의 HWPX 양식을 선택하세요.");
  const data=await FormLibrary.request("inspect",{hwpx:await encode(f),purpose:""});
  if(!data.spans.length)throw Error("변수가 없는 문서입니다. 양식 만들기에서 원문을 열고 바뀌는 위치를 지정하세요.");
  const name=data.name||f.name.replace(/\.hwpx$/i,"").slice(0,60);
  const result=await FormLibrary.request("publish",{hwpx:data.hwpx,sha256:data.sha256,spans:data.spans,
    spec:{name,version:data.version||1,rules:data.rules},forbid:[]});
  const entry={...result,id:result.info.sha256,name};
  addTemplate(entry);return entry;
}
el("formFile").onchange=()=>run(async()=>{
  const f=el("formFile").files[0];
  if(!f)return;
  const entry=await importForm(f);
  el("version").value=entry.id;await template();
  notice("양식을 불러왔습니다. 이제 별도 업무자료를 선택하세요.");
});
function captureQuote(){
  const sel=getSelection();selection=null;el("cite").disabled=true;
  if(!sel.rangeCount||sel.isCollapsed)return;
  const r=sel.getRangeAt(0);
  const line=Array.from(el("passages").querySelectorAll(".quote")).find(n=>n.contains(r.startContainer)&&n.contains(r.endContainer));
  if(!line)return;
  const prefix=document.createRange();prefix.selectNodeContents(line);prefix.setEnd(r.startContainer,r.startOffset);
  const start=chars(prefix.toString()).length;
  selection={source:el("source").value,block:line.dataset.block,range:[start,start+chars(r.toString()).length],expect:r.toString()};
  el("cite").disabled=!selection.expect.trim();
}
el("passages").onmouseup=captureQuote;el("passages").onkeyup=captureQuote;
el("passages").ontouchend=()=>setTimeout(captureQuote,120);
el("cite").onclick=()=>run(async()=>{
  if(!selection)return;
  if(dirty&&!confirm("현재 입력 대신 선택한 원문으로 검토할까요?"))return;
  await api("cite",{field:active,selection});
  const f=facts(active).find(f=>f.id===citation);
  review(active);choose(f,null);dirty=true;update();
});
el("metadata").onclick=()=>{
  if(!job.snapshot_id)return;
  const rows=job.fields.map(f=>{
    const r=job.reviews[f.id], fact=facts(f.id).find(a=>a.id===r.fact_id);
    return {label:f.label,value:r.value,method:r.method,reason:r.reason,
      evidence:fact?{file:source(fact.source).name,as_of:fact.as_of,block:fact.block,range:fact.range,quote:fact.quote}:r.evidence};
  });
  const data={project:job.project_id,template:job.template_name||"행사 개최계획",version:job.version,fields:rows};
  Reuse.exportEvidence(data);
  const a=node("a");a.href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
  a.download="메타정보.json";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),30000);
};
window.addEventListener("DOMContentLoaded",()=>run(async()=>{
  catalog=await (await fetch("./api/work/catalog")).json();
  for(const t of catalog.templates) el("version").add(new Option(t.name,t.version));
  for(const s of catalog.samples) el("case").add(new Option(s.title,s.id));
  el("case").value="base";
  try{for(const entry of await FormLibrary.list())if(!entry.draft)addTemplate(entry);}catch{notice("양식 보관함을 읽지 못했습니다. 파일을 직접 열 수 있습니다.");}
  for(const name of catalog.models) el("model").add(new Option(name,name));
  el("date").value=iso(new Date());
  let stored;
  try {stored=JSON.parse(localStorage.getItem(storeKey));} catch {}
  const query=new URLSearchParams(location.search);
  const recent=recents();
  if(query.has("job"))stored=recent.find(r=>r.id===query.get("job"));
  if(query.has("form")||query.has("new"))stored=null;
  if(query.has("form")){
    if(templates.has(query.get("form")))el("version").value=query.get("form");
    else notice("이 브라우저에 양식이 없습니다. 저장한 파일을 양식 파일 열기로 불러오세요.",true);
  }
  if(stored && stored.expires*1000<=Date.now()) localStorage.removeItem(storeKey);
  if(stored && stored.expires*1000>Date.now()) {
    token=stored.token;
    try {await reopen(stored.id);return;}
    catch(e) {
      if(e.code!=="ACCESS_DENIED") throw e;
      localStorage.removeItem(storeKey);token=null;
      notice("이전 작업이 만료되었거나 삭제되었습니다.");
    }
  }
  for(const r of recent){
    const a=node("a",r.label);a.href="./?job="+r.id;el("resume").append(a);
  }
  visible("recent",recent.length>0);
  setup();await template();
}));
