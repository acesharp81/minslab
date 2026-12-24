import {$,node,link,kst,api,renderReport} from './render.js'
const base='/api/v1/dot', detail=location.pathname.match(/^\/dot\/reports\/(r_[0-9a-f]+)/)
const params=new URLSearchParams(location.search)
try{
  const id=localStorage.getItem('minslab.deviceId')||localStorage.getItem('minzday.clientId')||crypto.randomUUID()
  localStorage.setItem('minslab.deviceId',id)
  fetch('/api/analytics/visit',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({visitor_id:id,path:location.pathname,page_title:document.title}),keepalive:true}).catch(()=>{})
}catch{}
const path=()=>'/dot'+(params.size?'?'+params:'')
const today=()=>new Date(Date.now()+32400000).toISOString().slice(0,10)
let cats=[],seq=0,total=0
const narrow=matchMedia('(max-width:720px)')
function arrange(){
  const pager=document.querySelector('.pager')
  if(narrow.matches)pager.prepend($('size'))
  else document.querySelector('.results').append($('size'))
  pager.hidden=!narrow.matches&&$('pages').hidden
}
narrow.addEventListener('change',arrange)
arrange()
const set=(key,val)=>val?params.set(key,val):params.delete(key)
function error(msg){
  $('notice').hidden=false
  $('notice').firstElementChild.textContent=msg
}
function update(changes){
  const filters={page:null,...changes}
  for(const [key,val] of Object.entries(filters))set(key,val)
  history.pushState(null,'',path())
  load()
}
function mode(){
  const insight=location.hash==='#analysis'&&!detail
  $('list').hidden=!!detail||insight
  $('insight').hidden=!insight
  $('detail').hidden=!detail
  $('listTab').setAttribute('aria-pressed',!insight)
  $('insightTab').setAttribute('aria-pressed',insight)
}
$('listTab').onclick=$('back').onclick=()=>{location.href=path()}
$('insightTab').onclick=()=>{location.href=path()+'#analysis'}
window.addEventListener('hashchange',mode)
window.addEventListener('popstate',()=>{if(!detail)load()})
window.addEventListener('pageshow',ev=>{if(ev.persisted)location.reload()})
$('notice').lastElementChild.onclick=()=>$('notice').hidden=true
function row(r){
  const li=node('li'),a=link('','/dot/reports/'+r.id+location.search)
  a.className='entry'
  const label=node('span',r.category_name,'label')
  label.title=r.category_name
  label.style.setProperty('--dot',['#7661df','#278367','#b45132','#3571ab'][(r.category.charCodeAt(0)+r.category.length)%4])
  const time=node('time',kst(r.generated_at))
  time.dateTime=r.generated_at
  time.title='생성일시 · 한국 시간'
  a.append(node('span',r.title,'title'),label,time)
  li.append(a)
  return li
}
function pager(data){
  const pages=Math.ceil(total/data.size),p=data.page
  $('pages').replaceChildren()
  $('pages').hidden=$('jump').hidden=pages<=1
  document.querySelector('.pager').hidden=pages<=1&&(!narrow.matches||!total)
  $('pageNumber').max=pages
  $('pageNumber').value=p
  $('pageTotal').textContent='/ '+pages
  $('range').textContent=((p-1)*data.size+1)+' – '+Math.min(total,p*data.size)+' / '+total
  const start=Math.max(1,Math.min(p-2,pages-4))
  function button(label,target){
    const el=node('button',label)
    el.disabled=target<1||target>pages
    if(target===p)el.setAttribute('aria-current','page')
    el.onclick=()=>{update({page:target});window.scrollTo(0,0)}
    $('pages').append(el)
  }
  button('이전',p-1)
  for(let i=start;i<=Math.min(start+4,pages);i++)button(i,i)
  button('다음',p+1)
}
function toggleSearch(open){
  $('search').classList.toggle('open',open)
  $('mobileSearch').setAttribute('aria-expanded',open)
  $('mobileSearch').setAttribute('aria-label',open?'검색창 닫기':'검색창 열기')
}
async function load(){
  mode()
  const current=++seq
  $('notice').hidden=$('answer').hidden=true
  $('query').value=params.get('q')||''
  toggleSearch(!!$('query').value)
  $('size').value=params.get('size')||'20'
  $('sort').value=params.get('sort')||'desc'
  $('order').textContent='생성일시 (KST) '+($('sort').value==='asc'?'↑':'↓')
  $('reset').hidden=!params.size
  $('rows').replaceChildren()
  $('empty').hidden=document.querySelector('.pager').hidden=true
  try{
    const data=await api(base+'/reports?'+params)
    if(current!==seq)return
    cats=data.categories
    total=data.total
    const cat=cats.find(c=>c.code===params.get('category'))?.name||(params.has('category')?'미등록 분류':'전체 카테고리')
    const start=params.get('start'),end=params.get('end')
    const period=start||end?(start||'처음')+' ~ '+(end||'오늘'):'전체 기간'
    $('category').firstElementChild.textContent=cat
    $('category').setAttribute('aria-pressed',params.has('category'))
    $('period').firstElementChild.textContent=period
    $('period').setAttribute('aria-pressed',!!(start||end))
    $('period').toggleAttribute('data-range',!!(start||end))
    $('scope').textContent=[cat,period,params.get('q'),'필터 내 '+total.toLocaleString()+'건'].filter(Boolean).join(' · ')
    $('count').textContent=$('mobileCount').textContent=total.toLocaleString()+'건'
    $('rows').append(...data.items.map(row))
    $('empty').hidden=!!total
    $('empty').querySelector('p').textContent=cats.length?'조건에 맞는 보고서가 없습니다.':'아직 공개된 보고서가 없습니다. 첫 보고서가 공개되면 이곳에서 읽을 수 있습니다.'
    $('showAll').hidden=!params.size
    pager(data)
  }catch(e){error(e.message);$('scope').textContent=e.message}
}
function choices(){
  const q=$('findCat').value.trim().toLowerCase()
  $('options').replaceChildren()
  for(const c of [{code:'',name:'전체 카테고리',count:cats.reduce((a,c)=>a+c.count,0)},...cats]){
    if(!c.name.toLowerCase().includes(q))continue
    const opt=node('button',c.name,'cat')
    opt.append(node('span',c.count+'건'))
    opt.setAttribute('aria-pressed',c.code===(params.get('category')||''))
    opt.onclick=()=>{$('chooser').close();update({category:c.code})}
    $('options').append(opt)
  }
  if(!$('options').childElementCount)$('options').textContent='일치하는 분류가 없습니다.'
}
$('category').onclick=()=>{$('findCat').value='';choices();$('chooser').showModal()}
$('findCat').oninput=choices
document.querySelectorAll('.close').forEach(el=>el.onclick=()=>el.closest('dialog').close())
$('period').onclick=()=>{
  $('start').value=params.get('start')||''
  $('end').value=params.get('end')||today()
  $('dates').showModal()
}
document.querySelectorAll('[data-days]').forEach(el=>el.onclick=()=>{
  const n=+el.dataset.days,d=new Date(today())
  d.setUTCDate(d.getUTCDate()-n+1)
  $('dates').close()
  update({start:n?d.toISOString().slice(0,10):null,end:n?today():null})
})
$('custom').onsubmit=e=>{
  e.preventDefault()
  if($('start').value>$('end').value){$('end').setCustomValidity('종료일을 확인해 주세요.');$('end').reportValidity();return}
  $('dates').close()
  update({start:$('start').value,end:$('end').value})
}
$('custom').oninput=()=>$('end').setCustomValidity('')
$('mobileSearch').onclick=()=>{toggleSearch(!$('search').classList.contains('open'));if($('search').classList.contains('open'))$('query').focus()}
$('search').onsubmit=e=>{e.preventDefault();update({q:$('query').value.trim()})}
$('query').maxLength=120
$('jump').onsubmit=e=>{e.preventDefault();update({page:$('pageNumber').value});window.scrollTo(0,0)}
$('showAll').onclick=$('reset').onclick=()=>{location.href='/dot'}
for(const key of ['sort','size'])$(key).onchange=()=>update({[key]:$(key).value})
$('order').onclick=()=>update({sort:$('sort').value==='asc'?'desc':'asc'})
document.querySelectorAll('.questions button').forEach(el=>el.onclick=()=>{$('question').value=el.textContent;$('question').focus()})
async function models(){
  try{
    const {models}=await api(base+'/models')
    for(const m of models){
      if(m.disabled)continue
      if(m.role==='light_luna')$('profile').add(new Option('경량 자동 · Luna / Terra','light_auto',false,false))
      const opt=new Option(m.label,m.role)
      $('profile').add(opt)
    }
  }catch{$('route').textContent='모델 연결 대기 · 통계 조회 가능'}
}
$('ask').onsubmit=async e=>{
  e.preventDefault()
  const answer=$('answer'),btn=$('ask').querySelector('button'),request=seq
  const body={question:$('question').value,role:$('profile').value,evidence:+$('evidence').value}
  for(const k of ['category','start','end','q'])if(params.has(k))body[k]=params.get(k)
  answer.hidden=false
  answer.textContent='공개 보고서를 조회하고 있습니다…'
  btn.disabled=true
  try{
    const r=await api(base+'/insights',body)
    if(seq!==request)return
    answer.replaceChildren(node('h3','공개 보고서 '+r.total.toLocaleString()+'건'),node('p','보고서 날짜 기준 · '+(r.start||'처음')+' ~ '+(r.end||'전체')))
    for(const g of r.groups)answer.append(node('div',g.name+'　'+g.n.toLocaleString()+'건','bucket'))
    if(r.nvda)answer.append(node('p','미국 기준일 '+r.nvda.days+'일 중 하락 조건 충족 '+r.nvda.matches+'일 · 상충 '+r.nvda.conflicts+'일'))
    for(const note of r.notes)answer.append(node('p',note,'muted'))
    if(!r.total)answer.append(node('p','분석할 공개 자료가 없습니다. 목록에서 기간이나 분류를 변경해 보세요.'))
    if(r.answer){
      const text=node('p',r.answer)
      text.id='analysisText'
      answer.append(node('h3','AI 해석 · '+r.model),text)
    }
    if(r.evidence.length)answer.append(node('h3','근거로 제공된 발췌 '+r.evidence.length+'건'))
    r.evidence.forEach((v,i)=>{
      const target='/dot/reports/'+v.id+(v.anchor?'#'+v.anchor:'')
      answer.append(link('['+(i+1)+'] '+v.day+' · '+(v.article||v.title),target),node('small',v.excerpt.slice(0,130)+'…','muted'))
    })
    if(r.nvda||/투자|주가|종목|엔비디아/.test(body.question))answer.append(node('p','이 자료는 정보 제공용이며 투자 권유가 아닙니다.'))
  }catch(err){answer.textContent=err.message}
  finally{btn.disabled=false}
}
if(detail){
  mode()
  const el=document.querySelector('article')
  try{
    const r=await api(base+'/reports/'+detail[1])
    renderReport(el,r)
    document.title=r.title+' · ChatGPT Dot'
  }catch(e){el.textContent=e.message}
}else{
  load()
  models()
}
