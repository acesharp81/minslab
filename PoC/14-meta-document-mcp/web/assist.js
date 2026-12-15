"use strict";
// A fresh dialog and a single-use server ticket for each synthetic example.
const Assist=(()=>{
  async function ask(models, request, progress){
    const panel=document.createElement("dialog");
    panel.className="approval";
    panel.setAttribute("aria-labelledby","approvalHeading");
    panel.innerHTML='<h2 id="approvalHeading">내장 예제 · OpenAI API 전송 확인</h2>'+
      '<p>관리자 시험 전용입니다. 선택한 모델의 공용 한도를 사용합니다. 등록한 파일과 직접 입력한 내용은 보낼 수 없습니다.</p>'+
      '<label>검토 모델<select aria-label="전송 모델"></select></label>'+
      '<p>이번에 전송할 예제 데이터</p><pre tabindex="0"></pre>'+
      '<label class="agree"><input type="checkbox">시험용 합성 예제임을 확인했으며 위 데이터를 이번 한 번 OpenAI로 보내는 데 동의합니다.</label>'+
      '<div class="actions"><button type="button">취소</button><button type="button" class="primary" disabled>동의하고 한 번 전송</button></div>';
    const select=panel.querySelector("select"), preview=panel.querySelector("pre"), consent=panel.querySelector("input");
    const [cancel,send]=panel.querySelectorAll("button");
    select.replaceChildren(new Option("모델 선택",""),...models.map(m=>new Option(m,m)));
    document.body.append(panel);
    let ticket=null;
    const reply=await new Promise((resolve,reject)=>{
      panel.oncancel=e=>{e.preventDefault();resolve(null);};
      cancel.onclick=()=>resolve(null);
      send.onclick=()=>{if(ticket&&consent.checked)resolve({model:select.value,approval:{ticket,test_only:true,consent:true}});};
      consent.onchange=()=>{send.disabled=!(ticket&&consent.checked);};
      select.onchange=async()=>{
        ticket=null;consent.checked=false;send.disabled=consent.disabled=true;
        preview.textContent="";
        if(!select.value)return;
        select.disabled=true;
        try{
          const data=await request({model:select.value,approval:null});
          if(data.model!==select.value||!data.ticket||!data.preview)throw Error("전송 범위를 다시 확인하세요.");
          preview.textContent=data.preview;
          ticket=data.ticket;consent.disabled=false;
        }catch(e){reject(e);}
        finally{select.disabled=false;}
      };
      consent.disabled=true;panel.showModal();
    }).finally(()=>{panel.close();panel.remove();});
    if(!reply)return null;
    progress("내장 합성 예제를 검토하고 있습니다. 결과는 확정 전에 확인하세요.");
    return request(reply);
  }
  return {ask};
})();
