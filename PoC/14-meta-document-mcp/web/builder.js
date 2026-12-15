"use strict";
const $=id=>document.getElementById(id);
const show=(id,on)=>{$(id).hidden=!on;};
const chars=s=>Array.from(s);
const slice=(s,i,j)=>chars(s).slice(i,j).join("");
const id=()=>"f"+crypto.randomUUID().replaceAll("-","");
let doc, editing, selected, current, mode="edit", textMode=false, pending=false, modified=false;
let undos=[], draftId, latest;
let practiceCatalog, practiceKey;
const block=path=>doc.blocks.find(b=>b.block===path);
const overlap=(a,b)=>a.block===b.block&&a.range[0]<b.range[1]&&b.range[0]<a.range[1];
const count=key=>doc.spans.filter(s=>s.id===key).length;
const marker=s=>/^\{[^{}]+\}$/.test(s.expect);
const node=(tag,text,cls)=>{const n=document.createElement(tag);n.textContent=text;if(cls)n.className=cls;return n;};
function button(label,handler){
  const n=node("button",label);n.type="button";n.onclick=handler;return n;
}
function msg(text,error=false){
  $("notice").textContent=text;
  $("notice").classList.toggle("error",error);
  if(text) $("notice").scrollIntoView({block:"nearest"});
}
async function run(fn){
  if(pending)return;
  pending=true;msg("");Trial.busy(true);
  document.querySelector("main").inert=true;
  try {await fn();}
  catch(e){Trial.count("failures");msg(e.message||"처리할 수 없습니다. 입력 내용을 확인하세요.",true);}
  finally{pending=false;document.querySelector("main").inert=false;Trial.busy(false);}
}
function setText(enabled){
  textMode=enabled;
  show("write",enabled);show("upload",!enabled);
  $("fromFile").setAttribute("aria-pressed",String(!enabled));
  $("fromText").setAttribute("aria-pressed",String(enabled));
}
async function loadFile(file){
  if(!file || file.size>1048576 || !/\.hwpx$/i.test(file.name)) throw Error("1 MiB 이내의 HWPX 파일을 선택하세요.");
  return new Promise((resolve,reject)=>{
    const r=new FileReader();
    r.onload=()=>resolve(r.result.split(",")[1]);r.onerror=()=>reject(Error("파일을 열지 못했습니다."));r.readAsDataURL(file);
  });
}
function load(data,title,draft){
  practiceKey=null;
  show("modelForm",false);
  if(doc)Trial.begin();
  doc=data;draftId=draft?.id||id();undos=[];selected=null;mode="edit";modified=false;
  doc.excluded??=[];
  current=doc.blocks.find(b=>!b.locked)?.block;
  $("finalName").value=title||doc.name||"내 양식";
  $("forbid").value=draft?.forbid||"";
  $("purpose").value=draft?.purpose||$("purpose").value;
  $("contextPurpose").value=$("purpose").value;
  $("scope").value="all";
  $("contextResult").textContent="서버 안에서 처리합니다. 외부 전송이나 공용 한도 사용이 없습니다.";
  show("intro",false);show("done",false);show("editor",true);show("restart",true);
  draw();window.scrollTo(0,0);
}
async function openInput(){
  const f=$("file").files[0];
  const payload=textMode?{text:$("body").value}:{hwpx:await loadFile(f)};
  msg("문단과 표를 읽고 바뀔 만한 문구를 찾고 있습니다.");
  const data=await FormLibrary.request("inspect",{...payload,purpose:$("purpose").value});
  msg("");load(data,$("title").value.trim()||data.name||(!textMode?f.name.replace(/\.hwpx$/i,""):""));
}
function portable(entry){
  return {hwpx:entry.hwpx,sha256:entry.info.sha256,name:entry.name,version:entry.info.version,
    blocks:entry.info.blocks,rules:entry.info.rules,suggestions:[],
    spans:entry.info.bindings.map(m=>({block:m.block,range:m.range,expect:m.expect,
      id:Object.keys(entry.info.rules).find(k=>entry.info.rules[k].label===m.field)}))};
}
function use(entry){location.href="./?form="+encodeURIComponent(entry.id);}
function download(entry){FormLibrary.download(entry.hwpx,entry.name+"-v"+entry.info.version);}
async function library(){
  const entries=await FormLibrary.list();
  $("saved").replaceChildren();
  for(const entry of entries){
    const row=node("div","","row"),actions=node("div","","actions");
    row.append(node("strong",entry.name+(entry.draft?" · 초안":" · v"+entry.info.version)),actions);
    actions.append(button(entry.draft?"이어서 편집":"새 버전 편집",()=>{
      if(!modified||confirm("저장하지 않은 변경을 닫고 다른 양식을 여시겠어요?")){
        load(entry.draft?entry.data:portable(entry),entry.name,entry.draft?entry:null);
      }
    }));
    if(!entry.draft)actions.append(button("양식 받기",()=>download(entry)),button("문서 만들기",()=>use(entry)));
    actions.append(button("삭제",()=>run(async()=>{
      if(!confirm("이 브라우저의 보관함에서 이 항목을 삭제할까요?"))return;
      await FormLibrary.remove(entry.id);
      if(latest?.id===entry.id) show("done",false);
      await library();
    })));
    $("saved").append(row);
  }
  if(!entries.length)$("saved").append(node("p","저장된 양식이 없습니다."));
}
function changed(){
  Trial.changed();
  modified=true;show("done",false);msg("");
}
function remember(){
  undos.push(structuredClone({rules:doc.rules,spans:doc.spans,suggestions:doc.suggestions,excluded:doc.excluded}));
  if(undos.length>30)undos.shift();
  changed();
}
function prune(){
  for(const key of Object.keys(doc.rules))if(!count(key))delete doc.rules[key];
  doc.suggestions=doc.suggestions.filter(p=>!doc.spans.some(s=>overlap(p,s)));
}
function setSelection(span){
  selected=span;
  $("assign").disabled=!selected;
  $("selection").textContent=span?"선택한 문구 · "+span.expect:current?"현재 문단 · "+current:"선택 가능한 문단이 없습니다.";
}
function draw(){
  Trial.form(doc);
  setSelection(null);
  $("undo").disabled=!undos.length;
  $("docTitle").textContent=$("finalName").value;
  const size=Object.keys(doc.rules).length;
  $("totals").textContent="변수 "+size+"개 · 삽입 "+doc.spans.length+"곳";
  $("help").textContent=doc.suggestions.length?"노란색은 기본 추천, 파란색은 문맥 추천입니다. "+(doc.suggestions.some(s=>s.method==="model")?"보라색은 GPT 추천입니다. ":"")+"사용할 위치만 선택하세요.":"초록색은 양식에 반영할 변수입니다.";
  $("publish").disabled=!size;
  $("applyAll").disabled=doc.spans.length+doc.suggestions.length>120;
  show("applyAll",doc.suggestions.length>0);
  for(const b of $("modes").children)b.setAttribute("aria-pressed",String(b.dataset.view===mode));
  const scroll=$("page").scrollTop;
  $("page").replaceChildren();
  for(const p of doc.blocks){
    const n=node("div","","para"+(p.block.includes("/t")?" cell":"")+(p.locked?" lock":""));
    n.dataset.path=p.block;n.title=p.locked||p.block;
    n.onpointerdown=()=>{current=p.block;setSelection(null);};
    if(p.locked)n.dataset.note=p.locked;
    const positions=(mode==="raw"?[]:mode==="preview"?doc.spans:[...doc.spans,...doc.suggestions])
      .filter(s=>s.block===p.block).sort((a,b)=>a.range[0]-b.range[0]);
    let at=0;
    for(const s of positions){
      n.append(slice(p.text,at,s.range[0]));
      const rule=s.id?doc.rules[s.id]:s.rule;
      const mark=node("span",mode==="preview"?"{"+rule.label+"}":s.expect,"token"+(s.id?"":" proposed"));
      if(s.method==="context")mark.classList.add("contextPick");
      if(s.method==="model")mark.classList.add("modelPick");
      mark.title=(s.id?"변수 · ":s.method==="model"?"GPT 추천 · ":s.method==="context"?"문맥 추천 · ":"추천 · ")+rule.label;
      mark.tabIndex=0;mark.setAttribute("role","button");mark.setAttribute("aria-label",mark.title);
      mark.onclick=()=>{if(getSelection().isCollapsed)edit(s,mark);};
      mark.onkeydown=e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();edit(s,mark);}};
      n.append(mark);at=s.range[1];
    }
    n.append(slice(p.text,at));$("page").append(n);
  }
  $("page").scrollTop=scroll;
  $("fieldsList").replaceChildren();$("suggestions").replaceChildren();
  for(const s of doc.suggestions){
    const b=button((s.method==="model"?"GPT 추천 · ":s.method==="context"?"문맥 추천 · ":"추천 · ")+s.rule.label,()=>edit(s,b));b.append(node("small",s.expect));
    if(s.method==="model")b.className="modelPick";
    if(s.method==="context")b.className="contextPick";
    $("suggestions").append(b);
  }
  for(const [key,r] of Object.entries(doc.rules)){
    const b=button(r.label+" · "+count(key)+"곳",()=>edit(doc.spans.find(s=>s.id===key),b));
    b.append(node("small",(r.required?"필수":"선택")+" · "+r.limit+"자 · "+r.instruction));
    $("fieldsList").append(b);
  }
}
function capture(){
  if(mode==="preview")return;
  const sel=getSelection();
  if(!sel.rangeCount||sel.isCollapsed)return;
  const range=sel.getRangeAt(0);
  const n=Array.from($("page").children).find(row=>row.contains(range.startContainer)&&row.contains(range.endContainer));
  if(!n || block(n.dataset.path).locked){setSelection(null);$("selection").textContent="잠기지 않은 한 문단 안에서 선택하세요.";return;}
  const prefix=document.createRange();prefix.selectNodeContents(n);prefix.setEnd(range.startContainer,range.startOffset);
  const start=chars(prefix.toString()).length;
  const value=range.toString();
  if(!value.trim())return;
  current=n.dataset.path;
  setSelection({block:current,range:[start,start+chars(value).length],expect:value});
}
function rangeText(){
  const pos=[Number($("left").value)-1,Number($("right").value)];
  const p=block(editing.block);
  const value=slice(p.text,...pos);
  $("selectedText").textContent=editing.block+" · "+value;
  return {block:p.block,range:pos,expect:value};
}
function populate(){
  const choice=$("link").value;
  const parent=doc.rules[editing.id];
  const rule=doc.rules[choice]||parent||editing.rule||{label:"",instruction:"원문에서 확인한 값을 사용하세요.",limit:100,kind:"text",aliases:[],required:true};
  const linked=choice!==editing.id&&!!doc.rules[choice];
  for(const k of ["label","instruction","limit","aliases","kind","required"])$(k).disabled=linked;
  $("label").value=choice==="new"&&parent?"":rule.label;
  $("instruction").value=rule.instruction;$("limit").value=rule.limit;$("kind").value=rule.kind;
  $("aliases").value=rule.aliases.join(", ");$("required").checked=rule.required;
}
function edit(s,anchor){
  editing=s;current=s.block;
  const n=Array.from($("page").children).find(n=>n.dataset.path===current);
  n.scrollIntoView({block:"nearest"});
  $("problem").textContent="";
  $("dialogTitle").textContent=s.id?"변수 수정":s.rule?"추천 검토":"변수 지정";
  $("left").value=s.range[0]+1;$("right").value=s.range[1];rangeText();
  show("rangeDetails",!marker(s));$("rangeDetails").open=false;
  $("link").replaceChildren();
  if(s.id)$("link").add(new Option("이 변수 전체 수정 · "+count(s.id)+"곳",s.id));
  if(!s.id||count(s.id)>1)$("link").add(new Option(s.id?"이 위치를 새 변수로 분리":"새 변수 만들기","new"));
  for(const [key,rule] of Object.entries(doc.rules))if(key!==s.id)$("link").add(new Option("기존 변수에 연결 · "+rule.label,key));
  show("fixed",!!s.id||!!s.rule);
  $("fixed").textContent=s.rule?"추천 제외":"고정 문구로";
  $("fixed").disabled=marker(s);
  $("fixed").title=marker(s)?"원본의 중괄호 항목은 다른 변수에 연결하거나 이름을 바꿀 수 있습니다.":"원래 문구를 유지합니다.";
  populate();$("dialog").showModal();
  if(innerWidth>760){
    const rect=n.getBoundingClientRect();
    const box=$("dialog");
    box.style.margin="0";box.style.left=Math.max(8,Math.min(innerWidth-box.offsetWidth-12,rect.right+16))+"px";
    box.style.top=Math.max(8,Math.min(innerHeight-box.offsetHeight-12,rect.top-60))+"px";
  }
  $("label").focus();
}
function confirmEdit(e){
  e.preventDefault();
  const s=rangeText(), p=block(s.block),[a,b]=s.range;
  const fail=message=>{$("problem").textContent=message;};
  if(!Number.isInteger(a)||!Number.isInteger(b)||a<0||b>chars(p.text).length||a>=b||!s.expect.trim()||
      p.stops.some(i=>a<i&&i<b)||/[\n\t\u3000\u00a0]/.test(s.expect))return fail("글자 위치와 제어 문자 경계를 확인하세요.");
  if(doc.spans.some(x=>x!==editing&&overlap(s,x)))return fail("다른 변수와 겹칩니다. 범위를 조정하세요.");
  if(!editing.id&&doc.spans.length>=120)return fail("한 양식에 최대 120곳까지 지정할 수 있습니다.");
  const key=$("link").value==="new"?id():$("link").value;
  const rule={label:$("label").value.trim(),instruction:$("instruction").value.trim(),kind:$("kind").value,
    required:$("required").checked,limit:Number($("limit").value),aliases:$("aliases").value.split(",").map(x=>x.trim()).filter(Boolean)};
  if(!/^[\p{L}\p{N}_][\p{L}\p{N}_ .()/-]{0,79}$/u.test(rule.label)||!rule.instruction)return fail("변수명과 상세조건을 확인하세요. 중괄호는 자동으로 붙습니다.");
  const compact=s=>s.replace(/\s+/g,"").toLowerCase();
  if(Object.entries(doc.rules).some(([k,r])=>k!==key&&compact(r.label)===compact(rule.label)))return fail("같은 이름이 있습니다. 적용 범위에서 기존 변수에 연결하세요.");
  if(rule.aliases.length>6 || rule.aliases.some(a=>a.length>50))return fail("다른 이름은 50자 이내로 6개까지 입력하세요.");
  if(!doc.rules[key]&&Object.keys(doc.rules).length>=40)return fail("변수는 최대 40개입니다. 같은 의미의 항목을 연결하세요.");
  remember();
  if(editing.id||editing.rule){
    const before=doc.rules[editing.id]||editing.rule;
    if(before.label!==rule.label)Trial.count("name_changes");
    if(["limit","instruction","kind","required","aliases"].some(k=>JSON.stringify(before[k])!==JSON.stringify(rule[k])))Trial.count("condition_changes");
  }else Trial.count("manual_additions");
  if(a!==editing.range[0]||b!==editing.range[1])Trial.count("range_changes");
  Trial.count("edits");
  doc.rules[key]=rule;
  doc.spans=doc.spans.filter(x=>x!==editing);doc.spans.push({...s,id:key});
  doc.suggestions=doc.suggestions.filter(x=>x!==editing&&!overlap(x,s));
  doc.excluded=doc.excluded.filter(x=>!overlap(x,s));
  prune();$("dialog").close();mode="edit";draw();
  if(e.submitter.id==="next"&&doc.suggestions.length)edit(doc.suggestions[0]);
}
function applyAll(){
  const distinct=new Set(doc.suggestions.map(s=>s.rule.label+"\n"+s.expect));
  if(distinct.size+Object.keys(doc.rules).length>40)return msg("변수는 최대 40개입니다. 필요한 추천을 개별 선택하세요.",true);
  remember();
  const groups=new Map();
  for(const s of doc.suggestions){
    const same=s.rule.label+"\n"+s.expect;
    let key=groups.get(same);
    if(!key){
      key=id();
      const r=structuredClone(s.rule);
      const original=r.label;
      let i=2;
      const compact=value=>value.replace(/\s+/g,"").toLowerCase();
      while(Object.values(doc.rules).some(x=>compact(x.label)===compact(r.label)))r.label=original.slice(0,76).trimEnd()+" "+i++;
      if(original!==r.label&&original.length<=50&&r.aliases.length<6)r.aliases.push(original);
      doc.rules[key]=r;groups.set(same,key);
    }
    doc.spans.push({id:key,block:s.block,range:s.range,expect:s.expect});
  }
  doc.suggestions=[];mode="edit";draw();
}
async function saveDraft(){
  await FormLibrary.put({id:draftId,name:$("finalName").value||"내 양식",draft:true,data:doc,
    purpose:$("purpose").value,forbid:$("forbid").value});
  modified=false;msg("이 브라우저에 원본과 편집 중인 위치를 초안으로 저장했습니다.");await library();
}
async function publish(){
  const name=$("finalName").value.trim();
  if(!name)throw Error("양식 이름을 입력하세요.");
  if(doc.suggestions.length&&!confirm("추천 "+doc.suggestions.length+"곳은 고정 문구로 남습니다. 그대로 저장할까요?"))return;
  msg("원본의 위치와 작성 조건을 검사하고 새 양식에서 시험 출력하고 있습니다.");
  const versions=(await FormLibrary.list()).filter(e=>!e.draft&&e.name===name).map(e=>e.info.version);
  const version=Math.max(doc.version,...versions)+1;
  const result=await FormLibrary.request("publish",{hwpx:doc.hwpx,sha256:doc.sha256,spans:doc.spans,
    spec:{name,version,rules:doc.rules},forbid:$("forbid").value.split("\n").map(x=>x.trim()).filter(Boolean)});
  latest={...result,id:result.info.sha256,name};
  await FormLibrary.put(latest);
  Trial.finish();
  modified=false;msg("");
  $("doneTitle").textContent=name+" · v"+version+" 저장 완료";
  $("doneNote").textContent="변수 "+result.info.fields.length+"개 · "+result.info.bindings.length+"곳을 다시 연결하고 시험 출력을 확인했습니다.";
  $("use").href="./?form="+latest.id;show("done",true);show("editor",false);await library();
  $("done").scrollIntoView({block:"nearest"});
}
$("fromFile").onclick=()=>setText(false);
$("fromText").onclick=()=>setText(true);
$("insert").onclick=()=>{
  const name=prompt("변수 이름을 적어 주세요. 예) 사업명");
  if(name?.trim()){$("body").setRangeText("{"+name.trim()+"}",$("body").selectionStart,$("body").selectionEnd,"end");$("body").focus();}
};
function practice(key){
  run(async()=>{
    practiceCatalog=await (await fetch("./api/work/catalog")).json();
    const sample=practiceCatalog.practice[key];
    setText(true);$("body").value=sample.lines.join("\n");
    $("title").value=sample.title;$("purpose").value=sample.purpose;
    await openInput();practiceKey=key;
    show("modelForm",practiceCatalog.practice_ai);
  });
}
$("example").onclick=()=>practice("project");
$("proseExample").onclick=()=>practice("training");
$("contextPurpose").oninput=()=>{
  $("purpose").value=$("contextPurpose").value;changed();
  show("modelForm",!!practiceKey&&practiceCatalog.practice_ai&&$("purpose").value===practiceCatalog.practice[practiceKey].purpose);
};
function analysisRange(){
  if($("scope").value==="all")return null;
  const line=block(current);
  if(!line||line.locked)throw Error("추천받을 문단을 클릭하거나 원문에서 원하는 범위를 선택하세요.");
  return selected||{block:current,range:[0,chars(line.text).length],expect:line.text};
}
function mergeSuggestions(data,selection,method="문맥"){
  if(data.sha256!==doc.sha256)throw Error("원본이 달라졌습니다. 문서를 다시 여세요.");
  const protectedSpans=[...doc.spans,...doc.excluded];
  const keep=s=>!selection||s.block===selection.block&&s.range[0]>=selection.range[0]&&s.range[1]<=selection.range[1];
  const outside=doc.suggestions.filter(s=>!keep(s));
  const picks=[];
  for(const s of data.suggestions){
    const p=block(s.block);
    if(!p||p.locked||!keep(s)||slice(p.text,...s.range)!==s.expect||
      [...protectedSpans,...outside,...picks].some(x=>overlap(x,s)))continue;
    picks.push(s);
  }
  if(picks.length){
    remember();
    doc.suggestions=doc.suggestions.filter(s=>!picks.some(x=>overlap(x,s))).concat(picks);
    mode="edit";draw();
  }
  $("contextResult").textContent=picks.length?
    method+" 추천 "+picks.length+"곳을 표시했습니다. 변수 이름과 조건을 확인하세요.":
    "새로 확인한 위치가 없습니다. 필요한 부분을 원문에서 직접 지정하세요.";
}
$("context").onclick=()=>run(async()=>{
  const selection=analysisRange();
  const params={hwpx:doc.hwpx,sha256:doc.sha256,purpose:$("purpose").value,selection,
    protected:[...doc.spans,...doc.excluded].map(({block,range,expect})=>({block,range,expect}))};
  const data=await FormLibrary.request("context",params);
  Trial.count("context_runs");mergeSuggestions(data,selection);
});
$("modelForm").onclick=()=>run(async()=>{
  if(!practiceKey)return;
  const selection=analysisRange(),sample=practiceCatalog.practice[practiceKey];
  const indexes=doc.blocks.flatMap((p,i)=>{
    if(p.locked||p.text!==sample.lines[i]||[...doc.spans,...doc.excluded].some(s=>s.block===p.block))return [];
    if(selection&&(selection.block!==p.block||selection.expect!==p.text))return [];
    return [i];
  });
  if(!indexes.length)throw Error("GPT 시험은 지정·제외한 위치가 없는 예제의 온전한 문단을 선택하세요. 일부 문구는 문맥 추천을 이용하세요.");
  const request=async params=>{
    const res=await fetch("./api/forms/assist",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({task:"template",options:{example:practiceKey,indexes},...params})});
    const data=await res.json();
    if(!res.ok)throw Error(data.message||"예제 확인에 실패했습니다.");
    return data;
  };
  const result=await Assist.ask(practiceCatalog.models,request,msg);
  if(!result)return;
  if(result.model_calls)Trial.count("model_calls");
  if(result.model_failures)Trial.count("model_failures");
  if(result.failed)throw Error(result.message);
  mergeSuggestions({...result,sha256:doc.sha256},selection,"GPT");msg(result.message);
});
$("begin").onsubmit=e=>{e.preventDefault();run(openInput);};
$("restart").onclick=()=>{if(!modified||confirm("저장하지 않은 편집을 닫을까요?")){modified=false;location.reload();}};
$("page").onmouseup=capture;$("page").onkeyup=capture;
$("page").ontouchend=()=>setTimeout(capture,120);
$("assign").onclick=()=>{if(selected)edit(selected);};
$("link").onchange=populate;
$("left").oninput=$("right").oninput=rangeText;
$("cancel").onclick=()=>$("dialog").close();
$("change").onsubmit=confirmEdit;
$("fixed").onclick=()=>{
  Trial.count("removals");
  const {block,range,expect}=editing;
  remember();doc.spans=doc.spans.filter(s=>s!==editing);doc.suggestions=doc.suggestions.filter(s=>s!==editing);
  doc.excluded.push({block,range,expect});
  prune();$("dialog").close();draw();
};
$("applyAll").onclick=applyAll;
$("undo").onclick=()=>{if(undos.length){Object.assign(doc,undos.pop());changed();draw();}};
$("finalName").oninput=()=>{changed();$("docTitle").textContent=$("finalName").value;};
$("forbid").oninput=changed;
$("save").onclick=()=>run(saveDraft);
$("publish").onclick=()=>run(publish);
$("download").onclick=()=>download(latest);
for(const btn of $("modes").children)btn.onclick=()=>{mode=btn.dataset.view;draw();};
$("again").onclick=()=>run(async()=>{
  if(!current||block(current).locked)throw Error("먼저 편집할 문단을 누르세요.");
  const data=await FormLibrary.request("inspect",{hwpx:doc.hwpx,purpose:$("purpose").value});
  if(data.sha256!==doc.sha256)throw Error("원본이 변경되었습니다.");
  const range=selected;
  const inside=s=>s.block===current&&(!range||(s.range[0]>=range.range[0]&&s.range[1]<=range.range[1]));
  const outside=doc.suggestions.filter(s=>!inside(s));
  const protectedSpans=[...doc.spans,...doc.excluded,...outside];
  const picks=data.suggestions.filter(s=>inside(s)&&!protectedSpans.some(p=>overlap(p,s)));
  remember();
  doc.suggestions=outside.concat(picks);
  prune();mode="edit";draw();msg("선택 범위의 추천만 갱신했습니다. 이미 지정한 변수는 그대로 유지됩니다.");
});
window.addEventListener("beforeunload",e=>{if(modified){e.preventDefault();e.returnValue=true;}});
run(async()=>{
  await library();
  if(new URLSearchParams(location.search).get("practice")==="training"){
    setTimeout(()=>$("proseExample").click(),0);
  }
});
