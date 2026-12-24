import {$,node,link,api,renderReport,kst} from './render.js'
const root='/api/admin/dot',panel=$('panel'),message=document.querySelector('.message')
let current='reports',page=1,query='',sequence=0
function tell(text,bad=false){
  message.textContent=text
  message.hidden=!text
  message.classList.toggle('error',bad)
}
function run(fn){
  return async ev=>{
    ev?.preventDefault()
    const button=ev?.currentTarget
    if(button?.tagName==='BUTTON')button.disabled=true
    tell('')
    try{await fn()}catch(e){tell(e.message,true)}
    finally{if(button)button.disabled=false}
  }
}
function button(text,fn,cls='light'){
  const el=node('button',text,cls)
  el.type='button'
  el.onclick=run(fn)
  return el
}
function field(name,value,type='text'){
  const label=node('label',name+' '),input=node('input')
  input.type=type
  if(type==='checkbox')input.checked=value
  else input.value=value
  input.setAttribute('aria-label',name)
  label.append(input)
  return [label,input]
}
function wrap(...children){
  const el=node('div',null,'wrap')
  el.append(...children)
  return el
}
function table(head,rows){
  const el=node('table'),box=node('div',null,'scroll')
  const header=el.insertRow()
  for(const title of head)header.append(node('th',title))
  for(const row of rows){
    const tr=el.insertRow()
    for(const item of row)tr.insertCell().textContent=item??'–'
  }
  box.append(el)
  return box
}
function state(r){
  if(r.hidden)return '비공개'
  if(!r.published)return '초안'
  return r.published===(r.latest||r.version)?'공개 중':'새 초안 · v'+r.published+' 공개 중'
}
async function review(id,version){
  const seq=++sequence
  const row=await api(root+'/reports/'+id+(version?'?version='+version:''))
  if(sequence!==seq)return
  const r=row.data
  panel.replaceChildren(button('← 보고서 목록',()=>show('reports'),'link'),node('h3',state(row)+' · '+row.report_key))
  const select=node('select')
  select.setAttribute('aria-label','수정 이력')
  for(const h of row.history)select.add(new Option('v'+h.version+' · '+(h.revision?'Dots #'+h.revision:'관리자 수정')+' · '+kst(h.created.replace(' ','T')+'Z'),h.version))
  select.value=version||row.latest
  select.onchange=run(()=>review(id,+select.value))
  const preview=node('article')
  renderReport(preview,{...r,sections:row.sections},true)
  const controls=wrap(select)
  if(row.published)controls.append(link('공개본 보기','/dot/reports/'+id))
  panel.append(controls)
  if(!version||version===row.latest){
    const [rights,check]=field('이미지 재사용 근거 확인',false,'checkbox')
    if(r.image)controls.append(rights)
    async function act(action,change){
      if(action==='publish'&&!confirm('현재 저장된 v'+row.latest+' 버전을 공개할까요?'))return
      if(action==='hide'&&!confirm('기존 공개본을 비공개로 전환할까요?'))return
      await api(root+'/reports/'+id,{action,expected:row.lock_version,change,rights_checked:check.checked})
      await review(id)
      tell('반영했습니다.')
    }
    if(row.published!==row.latest)controls.append(button('저장본 공개',()=>act('publish'),'primary'))
    if(row.published)controls.append(button('비공개',()=>act('hide')))
    const details=node('details'),edit=node('textarea')
    edit.value=JSON.stringify(r,null,2)
    edit.rows=18
    edit.setAttribute('aria-label','보고서 편집')
    details.append(node('summary','초안 편집'),node('p','JSON의 제목, 본문, 지표 등을 수정하면 새 버전으로 저장합니다. 보고서 키와 송신 버전은 유지하세요.'),edit,
      button('새 초안 저장',()=>act('edit',JSON.parse(edit.value)),'primary'))
    edit.oninput=()=>{controls.querySelectorAll('button').forEach(el=>el.disabled=true)}
    panel.append(details)
  }
  panel.append(node('hr'),preview)
  scrollTo(0,0)
}
function reports(data){
  const form=node('form',null,'wrap'),[label,input]=field('키워드',query,'search')
  const search=()=>{query=input.value;page=1;return show('reports')}
  form.append(label,button('검색',search))
  form.onsubmit=run(search)
  panel.append(node('h2','보고서 '+data.total+'건'),form)
  for(const r of data.items){
    const b=button(r.title,()=>review(r.id),'report')
    b.append(node('small',state(r)+' · v'+r.version+' · '+r.category+' · '+kst(r.generated_at)))
    panel.append(b)
  }
  const next=wrap(node('span',page+' / '+Math.max(1,Math.ceil(data.total/data.size))))
  if(page>1)next.prepend(button('이전',()=>{page--;return show('reports')}))
  if(data.total>page*data.size)next.append(button('다음',()=>{page++;return show('reports')}))
  panel.append(next)
}
function categories(data){
  panel.append(node('h2','카테고리 관리'),node('p','처음 받은 코드와 이름은 자동 등록됩니다. 비활성화하면 기존 글도 검색과 분석에서 제외됩니다. 이름 변경 후 Dots에는 코드만 보내거나 새 이름을 사용하세요.'))
  for(const c of [...data.categories,{code:'',name:'',position:100,active:true}]){
    const [a,code]=field('코드',c.code),[b,name]=field('표시명',c.name),[d,order]=field('순서',c.position,'number'),[e,active]=field('활성',!!c.active,'checkbox')
    code.disabled=!!c.code
    panel.append(wrap(a,b,d,e,button(c.code?'저장':'분류 추가',async()=>{
      if(c.code&&!!c.active!==active.checked&&!confirm('이 분류의 모든 공개본에 변경을 적용할까요?'))return
      await api(root+'/categories',{code:code.value,name:name.value,position:+order.value,active:active.checked})
      await show('categories')
      tell('분류를 저장했습니다.')
    })))
  }
}
function events(data){
  const el=node('div')
  panel.append(node('h2','Dots 연동'),node('pre','POST https://www.minslab.kr/api/v1/dot/reports'),
    link('Dots에 전달할 호출 방법과 요청·응답 예시','/dot/integration'),
    node('p','Drive로 보내는 경우 Dot에 수신 토큰을 전달하지 마세요.'),
    data.token_from_env?node('p','수신 토큰은 서버 환경변수로 관리 중입니다.'):button('수신 토큰 새로 발급',async()=>{
      if(!confirm('기존 Dots 토큰이 즉시 무효화됩니다. 계속할까요?'))return
      const {token}=await api(root+'/rotate-token',{rotate:true})
      el.replaceChildren(node('p','지금만 표시됩니다. 대화창이나 문서에 넣지 마세요.'),node('pre',token),button('닫기',()=>el.replaceChildren()))
      setTimeout(()=>el.replaceChildren(),90000)
    }),el,node('h3','최근 수신 및 관리 기록 · 한국 시간'),
    table(['시각','결과','버전','보고서 또는 코드','요청 ID'],data.events.map(e=>[kst(e.at.replace(' ','T')+'Z'),e.result,e.version,e.report_id,e.request])))
}
const driveMessages={
  waiting:'Google 계정 연결 대기',ready:'연결 확인 완료 · 다음 수집 대기',ok:'폴더 확인 완료',scanning:'수집 중',
  awaiting_share:'폴더 공유 대기',
  folder_not_configured:'서버에 폴더 ID를 설정해 주세요.',invalid_project:'Google Cloud 프로젝트 ID 또는 전용 서비스 계정 주소를 확인해 주세요.',
  private_key_unavailable:'서버 전용키의 파일 권한을 확인해 주세요.',authentication_failed:'서비스 계정과 공개키 등록을 확인하세요. 방금 등록했다면 잠시 후 다시 시도하세요.',
  check_folder_access:'Drive API 활성화와 전용 폴더의 뷰어 공유를 확인하세요.',reader_only:'서비스 계정의 권한을 뷰어로 낮춰 주세요.',
  broad_sharing:'폴더의 일반 액세스를 제한됨으로 변경하세요.',drive_unavailable:'Google Drive 응답 지연 또는 접속 오류',
  invalid_report:'본문 JSON과 필수 필드, 출처 ID를 확인하세요.',draft_required:'status를 draft로 지정하세요.',
  filename_invalid:'파일명 규칙을 확인하세요.',filename_mismatch:'파일명과 본문의 날짜·분류·버전이 다릅니다.',
  waiting_for_original:'같은 키의 원본을 기다리고 있습니다.',file_changed:'파일이 변경되어 다시 확인합니다.',
  download_failed:'파일 다운로드에 실패했습니다.',body_too_large:'800,000바이트를 초과했습니다.',
  revision_conflict:'같은 보고서 버전에 다른 내용이 있습니다.',stale_revision:'현재보다 낮은 버전입니다.',
  ingress_not_configured:'홈페이지 수신 인증 설정을 확인하세요.',api_unavailable:'홈페이지 응답 대기 중',
  done:'완료',queued:'대기',error:'확인 필요',retry:'재시도 대기',skipped:'건너뜀',created:'신규 등록',corrected:'정정 등록',duplicate:'동일 보고서'
}
function driveCopyRow(label,value,action,primary=false){
  const row=node('div',null,'drive-copy-row')
  const text=node('div',null,'drive-copy-text')
  const content=node('code',value)
  content.tabIndex=0
  function select(){
    const range=document.createRange()
    range.selectNodeContents(content)
    const selection=window.getSelection()
    selection.removeAllRanges()
    selection.addRange(range)
  }
  content.onclick=select
  content.onfocus=select
  text.append(node('strong',label),content)
  const copy=button(action,async()=>{
    try{
      await navigator.clipboard.writeText(value)
      tell(label+' 복사 완료')
    }catch{
      content.focus()
      select()
      tell('자동 복사가 제한되어 내용을 선택했습니다. Ctrl+C 또는 스마트폰의 복사 메뉴를 이용하세요.')
    }
  },primary?'primary':'light')
  row.append(text,copy)
  return row
}
function driveFolder(data,external){
  const box=node('section',null,'drive-folder')
  box.setAttribute('aria-label','Drive 전용 폴더')
  const info=node('div',null,'drive-folder-info')
  info.append(node('h3','MinsLab Dot Outbox'),driveCopyRow('폴더 링크',data.folder_url,'폴더 링크 복사',true))
  if(data.account)info.append(driveCopyRow('뷰어로 추가할 계정',data.account,'이메일 복사'))
  const open=external('Drive에서 폴더 열기 ↗',data.folder_url)
  info.append(wrap(open,node('small','폴더 ID　'+data.folder,'muted')))
  if(data.status==='awaiting_share')info.append(node('p','스마트폰에서 폴더의 공유 메뉴를 열고 위 이메일을 뷰어로 추가하세요. 일반 액세스는 제한됨으로 유지하세요. 공유 후 5분 이내에 자동으로 확인합니다.'))
  const figure=node('figure'),image=node('img')
  image.alt='MinsLab Dot Outbox 폴더로 연결되는 QR 코드'
  image.src=root+'/drive/qr.svg'
  image.onerror=()=>{figure.hidden=true}
  figure.append(image,node('figcaption','스마트폰 카메라로 폴더 열기'))
  box.append(info,figure)
  return box
}
function drive(data){
  const stamp=t=>t?kst(new Date(t*1000).toISOString()):'–'
  const counts=data.counts
  const label=key=>driveMessages[key]||key||'–'
  panel.append(node('h2','Google Drive 수집'),wrap(
    node('b',label(data.status)),button('새로고침',()=>show('drive'))),
    node('p',data.auto_publish?'실제 보고서는 자동 공개됩니다. 비공개 처리한 글은 그대로 유지되며 대표 이미지가 있는 글은 권리 확인 후 공개할 수 있습니다.':'새 보고서는 초안으로 등록됩니다. 검토 후 공개해 주세요.'),
    node('p','5분 간격 · 마지막 시도 '+stamp(data.started)+' · 마지막 정상 조회 '+stamp(data.last_success)+' KST','muted'),
    node('p','완료 '+(counts.done||0)+'건　대기 '+(counts.queued||0)+'건　재시도 '+(counts.retry||0)+'건　확인 필요 '+(counts.error||0)+'건'))
  if(data.started&&Date.now()/1000-data.started>660)panel.append(node('aside','최근 11분간 수집기 실행 기록이 없습니다. 서버 타이머를 확인하세요.'))
  const external=(name,url)=>{const a=link(name,url);a.target='_blank';return a}
  if(data.folder_url)panel.append(driveFolder(data,external))
  if(data.setup){
    const info=node('details'),setup=data.setup,script=node('textarea')
    info.open=!data.project
    script.rows=7
    script.readOnly=true
    script.value=setup.script
    script.setAttribute('aria-label','Google Cloud Shell 연결 명령')
    const [fieldBox,project]=field('프로젝트 ID 또는 서비스 계정 주소',data.project||'')
    project.style.width='min(420px,100%)'
    info.append(node('summary',data.project?'연결 설정 다시 확인':'최초 1회 연결하기'),
      node('p','1. Google Cloud에서 사용할 프로젝트를 선택한 뒤 Cloud Shell을 여세요. 프로젝트가 없으면 먼저 생성하세요.'),
      wrap(external('프로젝트 만들기','https://console.cloud.google.com/projectcreate'),external('Google Cloud Shell 열기','https://shell.cloud.google.com/')),
      node('p','2. 아래 명령을 검토한 후 Cloud Shell에서 한 번 실행하세요. 선택한 프로젝트에서 Drive 및 IAM API를 사용 설정하고, 별도 역할이 없는 전용 서비스 계정에 이 서버의 공개 인증서를 등록합니다. 개인키는 서버에 남습니다.'),
      script,wrap(button('연결 명령 복사',async()=>{await navigator.clipboard.writeText(script.value);tell('명령을 복사했습니다. Google Cloud Shell에서 실행하세요.')}),node('small','인증서 만료 '+kst(setup.expires_at)+' KST','muted')),
      node('p','3. 위 전용 폴더의 공유 메뉴에서 출력된 이메일을 뷰어로 추가하세요. 일반 액세스는 제한됨으로 유지하세요. 다른 폴더는 이 계정에 공유하지 마세요.'),
      node('p','4. 아래에 서비스 계정 이메일이나 프로젝트 ID만 입력하세요. 비밀값과 인증 파일은 입력하지 마세요.'),
      wrap(fieldBox,button('연결 확인 및 저장',async()=>{
        const value=project.value.trim()
        const id=value.startsWith(setup.name+'@')?value.split('@')[1].replace(/\.iam\.gserviceaccount\.com$/,''):value
        if(!/^[a-z][a-z0-9-]{4,28}[a-z0-9]$/.test(id))throw new Error(label('invalid_project'))
        let result
        try{result=await api(root+'/drive',{project:id})}catch(e){throw new Error(label(e.message))}
        await show('drive')
        tell(result.confirmed?'읽기 전용 권한을 확인했습니다. 5분 이내에 수집을 시작합니다.':'프로젝트를 등록했습니다. 전용 폴더에 서비스 계정을 뷰어로 추가하세요.')
      },'primary')))
    panel.append(info)
  }
  panel.append(node('hr'),node('h3','수집 파일과 처리 결과'),node('p','오류와 재시도 대기 건을 먼저 표시합니다. 파일 원본은 Drive에 그대로 남습니다.','muted'))
  if(!data.jobs.length)panel.append(node('p','수집 기록이 없습니다. 연결 후 첫 조회를 기다려 주세요.'))
  for(const item of data.jobs){
    const detail=node('details'),summary=node('summary',item.name+'　·　'+label(item.status)+'　·　'+label(item.result)+(item.drive_version==='connector-check'?'　·　수동 연결 시험':''))
    detail.append(summary,node('p','마지막 처리 '+stamp(item.updated)+' KST　·　시도 '+item.attempts+'회'+(item.retry_at?'　·　재시도 '+stamp(item.retry_at)+' KST':'')),
      node('pre',['파일 ID　'+item.file_id,'SHA-256　'+(item.sha256||'–'),'보고서 키　'+(item.report_key||'–')+'　송신 버전 '+(item.revision||'–'),'게시글 ID　'+(item.report_id||'–'),'요청 ID　'+(item.request_id||'–')].join('\n')))
    if(item.report_id&&!item.report_key?.toLowerCase().startsWith('test-'))detail.append(button('보고서 확인',()=>review(item.report_id)))
    if(['error','retry'].includes(item.status))detail.append(button('다음 수집 때 재시도',async()=>{
      await api(root+'/drive',{retry:item.id});await show('drive');tell('다음 수집 대상에 추가했습니다.')
    }))
    panel.append(detail)
  }
}

function models(data){
  const names={daily_mini:'일일 mini',daily_main:'일일 일반',light_luna:'월 경량 Luna',light_terra:'월 경량 Terra',standard_astra:'월 일반 Astra'}
  const values={mini:'일일 mini',main:'일일 일반',credit:'월 크레딧'}
  const fmt=x=>x==null?'–':Number(x).toLocaleString('ko-KR',{maximumFractionDigits:6})
  panel.append(node('h2','공용 한도 · 설정 v'+data.version),
    table(['예산','사용','예약','미확정','잔여','한도','갱신 · KST'],Object.entries(data.budgets).map(([k,b])=>
      [values[k]+' · '+b.unit,...[b.used,b.reserved,b.unknown,b.remaining,b.limit].map(fmt),b.expires_at&&kst(b.expires_at)])),
    node('p','PoC7 등과 공유하는 내부 원장 기준입니다. 홈 채팅과 Dot은 다음 요청부터 변경된 설정을 사용합니다. 월 모델은 관리자 전용입니다.'),
    node('h3','최근 24시간 · 홈 채팅과 Dot'),
    table(['서비스','모델','상태','건수','토큰','단가 환산 USD'],data.calls.map(x=>[x.project,x.model,x.outcome,x.count,fmt(x.tokens),fmt(x.cost)])),
    node('h3','역할별 모델과 표준 단가 · 백만 토큰당 USD'))
  const history=node('select'),box=node('div')
  history.setAttribute('aria-label','이전 설정 불러오기')
  data.history.forEach((v,i)=>history.add(new Option('v'+v.version+' · '+v.reason,i)))
  const [a,reason]=field('변경 사유',''),[b,verified]=field('모델 접근·Responses 호환성·무료 적용 범위와 표준 단가 확인',false,'checkbox')
  const fields={}
  function draw(){
    verified.checked=false
    box.replaceChildren()
    for(const [key,title] of Object.entries(names)){
      const item=data.history[+history.value].roles[key],section=node('fieldset',null,'wrap')
      section.append(node('legend',title))
      fields[key]={}
      for(const [k,label] of Object.entries({model:'모델 ID',label:'표시명',input:'입력',output:'출력',cached:'캐시 읽기'})){
        const [el,input]=field(label,item[k],typeof item[k]==='number'?'number':'text')
        input.step='any'
        input.oninput=()=>verified.checked=false
        fields[key][k]=input
        section.append(el)
      }
      box.append(section)
    }
  }
  history.onchange=draw
  draw()
  panel.append(wrap(node('span','불러올 설정'),history),box,wrap(a,b),button('새 버전으로 적용',async()=>{
    if(!verified.checked||reason.value.trim().length<3)throw new Error('검증을 마치고 사유를 세 글자 이상 입력해 주세요.')
    const roles={}
    for(const [k,inputs] of Object.entries(fields))roles[k]=Object.fromEntries(Object.entries(inputs).map(([name,input])=>[name,input.type==='number'?Number(input.value):input.value]))
    if(!confirm('홈 채팅과 Dot의 새 요청에 적용할까요?'))return
    await api(root+'/models',{version:data.version,roles,reason:reason.value,verified:verified.checked})
    await show('models')
    tell('설정을 게시했습니다.')
  },'primary'))
}
async function show(tab){
  const seq=++sequence
  current=tab
  panel.textContent='불러오는 중…'
  document.querySelectorAll('[data-tab]').forEach(el=>el.setAttribute('aria-pressed',el.dataset.tab===tab))
  const endpoint=['models','categories','drive'].includes(tab)?tab:'reports?'+new URLSearchParams({page:tab==='events'?1:page,q:tab==='events'?'':query})
  const data=await api(root+'/'+endpoint)
  if(seq!==sequence)return
  panel.replaceChildren()
  if(tab==='reports')page=data.page
  ;({reports,categories,models,events,drive})[tab](data)
}
document.querySelectorAll('[data-tab]').forEach(el=>el.onclick=run(()=>show(el.dataset.tab)))
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload()})
run(()=>show(location.hash==='#drive'?'drive':current))()
