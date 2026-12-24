"use strict";
// One in-memory observation per task on this page. No content or job references.
const Trial=(()=>{
  const author=document.currentScript.dataset.role==="author";
  const panel=document.createElement("details");
  panel.id="trial";
  panel.innerHTML='<summary>이번 화면의 작업 기록</summary>'+
    '<p role="status"></p><p>현재 화면의 활동 추정치입니다. 숨긴 탭과 입력이 60초 넘게 없는 시간은 빼고 요청 대기는 따로 셉니다. 새로고침하거나 작업을 바꾸면 초기화됩니다.</p>'+
    '<div class="actions"><label>독립 수행 <select><option value="">미확인</option><option value="yes">지원 없이 완료</option><option value="no">도움 또는 재입력</option></select></label>'+
    '<label>품질 대조 <select><option value="">미확인</option><option value="yes">통과</option><option value="no">미통과</option></select></label></div>'+
    '<div class="actions"><button type="button">익명 기록 받기 · JSON</button></div>';
  document.querySelector("main").append(panel);
  const selects=panel.querySelectorAll("select");
  let stamp,last,visible,waiting,active,wait,row,output,initial;
  function begin(){
    active=wait=0;stamp=last=performance.now();visible=!document.hidden;waiting=false;output=null;initial=null;
    row={attempt_id:crypto.randomUUID(),role:author?"author":"writer",method:"rules",completed:false,
      failures:0,model_calls:0,model_failures:0,cost_usd:null,fields:0,bindings:0,edits:0};
    selects.forEach(s=>s.value="");
    update();
  }
  function tick(){
    const now=performance.now();
    if(visible){
      if(waiting)wait+=now-stamp;
      else active+=Math.max(0,Math.min(now,last+60000)-stamp);
    }
    stamp=now;visible=!document.hidden;
  }
  function update(){
    tick();
    const text=(author?"양식 제작":"문서 작성")+" · "+(row.completed?"완료":"미완료")+" · 활동 "+Math.round(active/1000)+"초 · 대기 "+Math.round(wait/1000)+"초";
    panel.querySelector("p").textContent=text+" · 변수 "+row.fields+"개 · 삽입 "+row.bindings+"곳 · 처리 실패 "+row.failures+"회 · 문맥 추천 "+(row.context_runs||0)+"회 · 외부 AI 호출 "+row.model_calls+"회";
  }
  function busy(state){
    tick();waiting=state;last=stamp;
    if(!state)update();
  }
  function count(key){row[key]=(row[key]||0)+1;if(key==="context_runs"||key==="model_calls")row.method="rules_ai";}
  function form(data){
    row.fields=Object.keys(data.rules).length;row.bindings=data.spans.length;
    row.suggestions_remaining=data.suggestions.length;
  }
  function work(data){
    if(!initial)initial={...data.metrics};
    row.fields=data.fields.length;row.bindings=data.bindings.length;
    row.reviewed=Object.values(data.reviews).filter(v=>v.state==="confirmed").length;
    row.candidates=data.facts.length;
    row.reused=data.metrics.reused||0;
    row.mapped=data.metrics.mapped||0;
    row.rechecked=data.metrics.rechecked||0;
    row.suggested=data.metrics.suggested||0;
    row.rule_versions=data.summary?.versions.length||0;
    row.edits=data.metrics.edits-initial.edits;
    row.model_calls=data.metrics.model_calls-initial.model_calls;
    row.model_failures=data.metrics.model_failures-initial.model_failures;
    row.method=row.model_calls||row.context_runs?"rules_ai":"rules";
    row.completed=!!data.snapshot_id&&data.snapshot_id===output;
  }
  function finish(id){output=id;row.completed=true;update();}
  function changed(){row.completed=false;}
  function answer(select){return select.value?select.value==="yes":null;}
  panel.querySelector("button").onclick=()=>{
    update();
    const record={...row,active_seconds:Math.round(active/100)/10,wait_seconds:Math.round(wait/100)/10,
      independent:row.completed?answer(selects[0]):false,quality_pass:answer(selects[1])};
    const a=document.createElement("a");
    a.href=URL.createObjectURL(new Blob([JSON.stringify(record,null,2)],{type:"application/json"}));
    a.download="metadoc-trial-"+row.attempt_id+".json";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),30000);
  };
  begin();
  for(const event of ["keydown","pointerdown","scroll","input"])document.addEventListener(event,()=>{tick();last=stamp;},{passive:true,capture:true});
  document.addEventListener("visibilitychange",tick);
  panel.ontoggle=update;
  return {begin,busy,count,form,work,finish,changed};
})();
