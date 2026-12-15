"use strict";
const get=id=>document.getElementById(id);
const questions=[
  ["form","양식을 저장하고 다시 열었을 때 변수 5곳이 유지됨"],
  ["citation","새 공고의 값과 인용 위치 5곳이 정확함"],
  ["output","기대 결과와 첫 HWPX가 일치하고 예전 값이 남지 않음"],
  ["reuse","자료를 다시 등록하지 않고 간부보고를 받음"],
  ["open","한글에서 복구 경고 없이 열림"],
  ["layout","한글에서 짧은 값과 긴 값의 줄바꿈·표·쪽 배치가 적절함"],
  ["edit","한글에서 편집하고 다시 저장한 파일이 정상적으로 열림"]
];
for(const [key,title] of questions){
  const label=document.createElement("label"),select=document.createElement("select");
  select.id=key;
  for(const [value,text] of [["","미확인"],["pass","통과"],["fail","문제 있음"]])select.add(new Option(text,value));
  label.append(title,select);get("checks").append(label);
}
function number(id){
  const el=get(id);
  return el.validity.valid&&Number.isFinite(el.valueAsNumber)?el.valueAsNumber:null;
}
function values(){
  const checks=Object.fromEntries(questions.map(([id])=>[id,get(id).value||null]));
  const counts=Object.values(checks);
  get("progress").textContent="확인 "+counts.filter(Boolean).length+" / "+counts.length+" · 문제 "+counts.filter(x=>x==="fail").length+"건";
  const minutes=Object.fromEntries(Array.from(document.querySelectorAll("input[type=number]"),el=>[el.id,number(el.id)]));
  const comparable=get("comparable").checked;
  const total=key=>{
    const times=["Author","Writer","Other"].map(k=>minutes[key+k]);
    return times.includes(null)?null:times.reduce((a,b)=>a+b);
  };
  const oldTime=total("old"),newTime=total("new");
  const saved=comparable&&oldTime!==null&&newTime!==null?oldTime-newTime:null;
  const rate=saved!==null&&oldTime>0?saved/oldTime:null;
  const policy=saved>0&&minutes.policy!==null?Math.min(saved,minutes.policy):null;
  get("difference").textContent=saved===null?"시간 6개와 품질·건수를 확인한 후 비교합니다.":
    "순절감 "+Number(saved.toFixed(2))+"분"+(rate===null?"":" · 절감률 "+(100*rate).toFixed(1)+"%")+
    (policy===null?"":" · 확인한 정책 전환율 "+(100*policy/saved).toFixed(1)+"%");
  return {checks,hancom:get("hancom").value||null,notes:get("notes").value,minutes,comparable,
    saved_minutes:saved,saving_rate:rate,policy_minutes:policy};
}
document.addEventListener("input",values);
get("export").onclick=()=>{
  const a=document.createElement("a");
  a.download="metadoc-check.json";
  a.href=URL.createObjectURL(new Blob([JSON.stringify(values(),null,2)],{type:"application/json"}));
  a.click();setTimeout(()=>URL.revokeObjectURL(a.href),30000);
};
values();
