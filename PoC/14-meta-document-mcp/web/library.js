"use strict";
// Store editable drafts only on explicit save. Published files contain no original examples.
const FormLibrary = (() => {
  const database = new Promise((resolve,reject)=>{
    const req=indexedDB.open("metadoc.forms",1);
    req.onupgradeneeded=()=>req.result.createObjectStore("forms",{keyPath:"id"});
    req.onsuccess=()=>resolve(req.result);
    req.onerror=()=>reject(Error("양식 보관함을 열 수 없습니다. 브라우저 저장소를 확인하세요."));
  });
  async function access(op,arg) {
    const db=await database;
    return new Promise((resolve,reject)=>{
      const tx=db.transaction("forms",op==="getAll"?"readonly":"readwrite");
      const store=tx.objectStore("forms");
      const req=op==="getAll"?store.getAll():store[op](arg);
      tx.oncomplete=()=>resolve(req.result);
      tx.onabort=()=>reject(Error("양식을 저장하지 못했습니다. 브라우저의 저장 공간을 확인하세요."));
    });
  }
  function download(encoded,name) {
    const bytes=Uint8Array.from(atob(encoded),c=>c.charCodeAt(0));
    const link=document.createElement("a");
    link.href=URL.createObjectURL(new Blob([bytes],{type:"application/hwp+zip"}));
    link.download=name+".hwpx";link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),30000);
  }
  async function request(verb,payload) {
    const res=await fetch("./api/forms/"+verb,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
    const json=await res.json().catch(()=>({}));
    if(!res.ok || (verb==="context"?!Array.isArray(json.suggestions):!json.hwpx)) throw Error(json.message||"양식을 처리하지 못했습니다. 파일 크기와 형식을 확인하세요.");
    return json;
  }
  return {list:async()=> (await access("getAll")).sort((a,b)=>b.saved-a.saved),
    put:entry=>access("put",{...entry,saved:Date.now()}),remove:id=>access("delete",id),download,request};
})();
