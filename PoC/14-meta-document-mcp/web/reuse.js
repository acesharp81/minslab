"use strict";
const Reuse=(()=>{
  const checked=id=>Array.from(el(id).querySelectorAll("input:checked"),box=>box.value);
  const rule=()=>job.summary.versions[job.summary.active-1];
  const historical=()=>["changed","missing"].includes(job.origin_status);
  const presetKey="metadoc.summary.v1";
  const candidates=()=>job.fields.filter(f=>f.id!==job.summary?.output && job.reviews[f.id]?.value);
  function choice(id,label,value,on){
    const row=node("label",undefined,"choice"),box=node("input"),text=node("span",label);
    box.type="checkbox";box.value=id;box.checked=on;
    text.append(node("small",value));row.append(box,text);return row;
  }
  function origin(){
    const o=job.origin;
    visible("origin",!!o);
    if(!o)return;
    const m=job.metrics;
    const state=job.origin_status==="changed"?"이전 작업이 변경된 과거본입니다. ":job.origin_status==="missing"?"이전 작업을 확인할 수 없는 과거본입니다. ":"이전 확정본의 사본입니다. ";
    el("origin").classList.toggle("error",historical());
    el("origin").textContent=state+"이후 변경은 자동 반영되지 않습니다. 연결 "+(m.mapped??m.reused)+"개 · 확정 승계 "+m.reused+"개 · 재확인 "+(m.rechecked||0)+"개 · 새 후보가 있는 항목 "+(m.suggested||0)+"개. ";
    if(recents().some(r=>r.id===o.job_id)){
      const a=node("a","이전 작업 열기 ↗");a.href="./?job="+o.job_id;
      el("origin").append(a);
    }
  }
  function mapTarget(){
    const target=templates.get(el("target").value);
    const area=el("mapping");area.replaceChildren();
    const fields=candidates();
    if(!target){
      for(const [i,f] of fields.entries())area.append(choice(f.id,f.label,job.reviews[f.id].value,i<39));
      el("targetHint").textContent="선택한 항목과 한 줄 요약으로 간부보고를 만듭니다. 최대 39개까지 선택하세요.";
    }else{
      for(const [key,r] of Object.entries(target.info.rules)){
        const label=node("label",r.label+" · "+r.limit+"자"),select=node("select");
        select.dataset.field=key;
        select.add(new Option("새로 검토",""));
        if(r.kind==="text")select.add(new Option("확정값으로 한 줄 요약","@summary"));
        for(const f of fields){
          const v=job.reviews[f.id].value;
          select.add(new Option(f.label+" · "+v,f.id));
          if(f.label===r.label)select.value=f.id;
        }
        label.append(select);area.append(label);
      }
      el("targetHint").textContent="‘새로 검토’ 항목은 등록 자료에서 후보를 찾습니다. 문자 변수 한 곳에 요약을 연결할 수 있습니다.";
    }
  }
  function targets(value){
    const target=el("target");
    target.replaceChildren(new Option("간부보고 · 한 줄 요약과 선택한 항목",""));
    for(const item of templates.values())target.add(new Option(item.name+" · v"+item.info.version,item.id));
    target.value=value||"";mapTarget();
  }
  el("target").onchange=mapTarget;
  el("importTarget").onclick=()=>el("targetFile").click();
  el("targetFile").onchange=()=>run(async()=>{
    const file=el("targetFile").files[0];
    if(file)targets((await importForm(file)).id);
    el("targetFile").value="";
  });
  el("reusePanel").ontoggle=async()=>{
    if(!el("reusePanel").open)return;
    try{
      for(const entry of await FormLibrary.list())if(!entry.draft&&!templates.has(entry.id)){
        addTemplate(entry);el("target").add(new Option(entry.name+" · v"+entry.info.version,entry.id));
      }
    }catch{notice("보관함을 열지 못했습니다. 양식 HWPX를 직접 선택하세요.");}
  };
  el("reuse").onclick=()=>run(async()=>{
    const target=templates.get(el("target").value);
    const mapping=target?Object.fromEntries(Array.from(el("mapping").querySelectorAll("select"),s=>[s.dataset.field,s.value])):checked("mapping");
    await api("reuse",{hwpx:target?.hwpx||null,mapping,snapshot_id:job.snapshot_id});
    el("reusePanel").open=false;
    if(job.snapshot_id)preview();else review();
    el("fields").scrollIntoView({block:"start"});
  });

  function rules(f){
    const enabled=job.summary?.output===f.id;
    visible("ruleBox",enabled);visible("candidates",!enabled);visible("citeBox",!enabled);
    if(!enabled)return;
    visible("summaryChanged",job.summary_outdated);
    const r=rule();
    el("ruleName").textContent="요약 규칙 v"+r.version+" · "+r.limit+"자";
    el("ruleLimit").value=r.limit;el("ruleLimit").max=f.max_limit;
    el("inputs").replaceChildren();
    for(const [id,item] of Object.entries(job.summary_inputs)){
      const line=node("div",undefined,"row"),fact=item.fact;
      line.append(choice(id,item.label,item.pending?"본문에서 먼저 확정하세요.":item.value,r.inputs.includes(id)));
      if(fact)line.append(button("근거 보기",()=>showSource(fact.source,fact)));
      else line.append(node("small",item.evidence));
      el("inputs").append(line);
    }
    el("history").replaceChildren();
    for(const v of job.summary.versions){
      el("history").add(new Option("v"+v.version+" · "+v.limit+"자 · "+v.inputs.length+"개 근거"+(v.version===r.version?" (현재)":""),v.version));
    }
    el("history").value=r.parent||r.version;
    el("restore").disabled=job.summary.versions.length===1;
    showPreset();
  }
  function showPreset(){
    let preset;
    try{preset=JSON.parse(localStorage.getItem(presetKey));}catch{}
    const saved=Array.isArray(preset?.labels)&&preset.labels.every(s=>typeof s==="string")&&Number.isInteger(preset.limit);
    visible("applyRule",saved);visible("forgetRule",saved);
    el("presetStatus").textContent=saved?"보관 중 · "+preset.limit+"자 · "+preset.labels.join(", "):
      "다른 양식에서도 쓰려면 현재 규칙을 보관하세요. 이 브라우저에 입력 항목 이름과 글자 수만 저장합니다.";
    return saved?preset:null;
  }
  el("keepRule").onclick=()=>run(async()=>{
    const r=rule();
    if(showPreset()&&!confirm("보관 중인 규칙을 현재 규칙으로 교체할까요?"))return;
    localStorage.setItem(presetKey,JSON.stringify({labels:r.inputs.map(k=>job.origin.inputs[k].label),limit:r.limit}));
    showPreset();
  });
  el("forgetRule").onclick=()=>run(async()=>{localStorage.removeItem(presetKey);showPreset();});
  el("applyRule").onclick=()=>{
    const preset=showPreset();
    if(!preset)return;
    const labels=new Map(Object.entries(job.origin.inputs).map(([key,item])=>[item.label,key]));
    const inputs=preset.labels.map(label=>labels.get(label));
    if(!inputs.length||inputs.includes(undefined)){
      el("presetStatus").textContent="현재 확정본에 같은 이름의 입력 항목이 모두 있어야 합니다.";return;
    }
    if(preset.limit>field(active).max_limit){
      el("presetStatus").textContent="이 양식에서는 "+field(active).max_limit+"자까지만 허용합니다.";return;
    }
    change("clone_rule",{inputs,limit:preset.limit});
  };
  function ruleIssue(){
    const selected=checked("inputs"),r=rule();
    const same=r.inputs.length===selected.length&&selected.every(key=>r.inputs.includes(key))&&r.limit===Number(el("ruleLimit").value);
    const pending=selected.some(k=>job.summary_inputs[k].pending);
    el("compose").disabled=!same||pending;
    el("keepRule").disabled=!same;
    el("clone").disabled=!selected.length||!el("ruleLimit").checkValidity()||!el("ruleLimit").value;
    if(!selected.length)return "근거를 하나 이상 선택하세요.";
    if(pending)return "요약에 연결한 본문 항목을 같은 값과 근거로 먼저 확정하세요.";
    return same?"":"변경한 근거와 글자 수를 새 규칙으로 복제하세요.";
  }
  function showFirst(){
    const f=rule().inputs.map(k=>job.summary_inputs[k].fact).find(Boolean);
    if(f)showSource(f.source,f);
  }
  el("inputs").onchange=()=>{el("ruleEdit").open=true;update();};
  el("ruleLimit").oninput=update;
  el("compose").onclick=()=>{
    const text=rule().inputs.map(key=>job.summary_inputs[key].value).join(" · ");
    if(text===el("value").value)return;
    if(el("value").value&&!confirm("현재 문구를 선택한 확정값으로 다시 작성할까요?"))return;
    el("value").value=text;visible("summaryChanged",false);dirty=true;update();
  };
  function change(action,params){
    run(async()=>{
      const inputs=params.inputs||job.summary.versions[params.version-1].inputs;
      if(inputs.join(",")!==rule().inputs.join(",")&&el("value").value&&!confirm("근거 구성이 바뀌어 현재 문구를 새 근거로 다시 작성합니다. 계속할까요?"))return;
      await api(action,{...params,value:el("value").value});
      review(active);el("ruleEdit").open=true;
      el("ruleBox").scrollIntoView({block:"nearest"});
    });
  }
  el("clone").onclick=()=>change("clone_rule",{limit:Number(el("ruleLimit").value),inputs:checked("inputs")});
  el("restore").onclick=()=>change("restore_rule",{version:Number(el("history").value)});

  function preview(){
    visible("afterReview",!!job.snapshot_id);
    if(!job.snapshot_id)return;
    visible("reusePanel",candidates().length>0&&!historical());
    visible("connect",!historical());
    targets();
    connection();
  }
  function connection(){
    visible("revoke",job.connected);
    el("connect").textContent=job.connected?"MCP 연결 파일 재발급 ↓":"MCP 연결 파일 받기 ↓";
    el("linkStatus").textContent=job.connected?"이 확정본에 읽기 전용 연결을 발급했습니다.":"현재 연결이 없습니다.";
  }
  el("connect").onclick=()=>run(async()=>{
    if(job.connected&&!confirm("기존 연결을 끊고 다시 발급할까요?"))return;
    const grant=await api("connect");
    const target=["www.minslab.kr","minslab.kr"].includes(location.hostname)?"minslab":"local";
    const {job_id,template_id,version,snapshot_id}=job;
    const file=new Blob([JSON.stringify({target,job_id,template_id,version,snapshot_id,grant})],{type:"application/json"});
    const a=node("a");a.href=URL.createObjectURL(file);a.download="metadoc-connection.json";
    a.click();setTimeout(()=>URL.revokeObjectURL(a.href),30000);connection();
  });
  el("revoke").onclick=()=>run(async()=>{await api("revoke");connection();});
  function exportEvidence(data){
    if(!job.origin)return;
    const used=new Set([...Object.values(job.origin.mapping),...(job.summary?rule().inputs:[])]);
    const inputs=Object.fromEntries(Object.entries(job.origin.inputs).filter(([k])=>used.has(k)));
    data.origin={...job.origin,inputs,status:job.origin_status};
    if(job.summary){
      const index=job.fields.findIndex(f=>f.id===job.summary.output);
      const current=rule().inputs.map(k=>job.summary_inputs[k]);
      const sources=current.map(item=>item.fact).filter(Boolean).map(f=>({id:f.source,file:source(f.source).name}));
      data.fields[index].evidence={...rule(),output:job.summary.output,sources,current};
    }
  }
  return {origin,historical,rules,ruleIssue,showFirst,preview,exportEvidence};
})();
