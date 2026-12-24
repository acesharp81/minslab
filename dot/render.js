import {marked} from './marked.js'
import {magazine,market} from './magazine.js'

export const $=id=>document.getElementById(id)
export function node(tag,text,cls){
  const el=document.createElement(tag)
  if(text!=null)el.textContent=text
  if(cls)el.className=cls
  return el
}
export function link(title,url){
  const el=node('a',title)
  el.href=url
  el.rel='noopener noreferrer'
  return el
}
export const kst=stamp=>new Date(Date.parse(stamp)+32400000).toISOString().slice(0,16).replace('T',' ').replaceAll('-','.')
export async function api(path,body){
  const response=await fetch(path,{cache:'no-store',method:body?'POST':'GET',
    headers:{'Content-Type':'application/json','X-Dot-Request':'1'},body:body?JSON.stringify(body):undefined})
  const data=await response.json()
  if(!response.ok){
    const reasons={not_found:'공개된 보고서를 찾을 수 없습니다.',admin_required:'관리자로 로그인해 주세요.',
      rate_limited:'요청이 많습니다. 잠시 후 다시 시도해 주세요.',empty_period:'목록과 질문의 기간이 겹치지 않습니다.',
      invalid_fields:'입력 내용을 확인해 주세요.',inactive_category:'비활성 분류입니다. 분류 설정을 먼저 확인해 주세요.',
      reload_report:'다른 변경사항이 있습니다. 새로고침해 주세요.',image_rights_required:'이미지 이용 권한을 먼저 확인해 주세요.',
      category_name_conflict:'등록된 분류명과 다릅니다.',category_code_conflict:'같은 이름으로 등록된 다른 코드가 있습니다.'}
    throw new Error((reasons[data.error]||data.error||'요청을 처리할 수 없습니다.')+(data.field?' · '+data.field:''))
  }
  return data
}
function markdown(body){
  const el=node('div',null,'rich')
  const html=marked.parse(body.replaceAll('<','&lt;'),{gfm:true})
  const clean=DOMPurify.sanitize(html,{
    ALLOWED_TAGS:['p','br','em','strong','del','ul','li','ol','h1','h2','h3','h4','h5','h6','code','pre','blockquote','table','thead','th','td','tbody','tr','hr','a'],
    ALLOWED_ATTR:['href'],ALLOW_DATA_ATTR:false, ALLOW_ARIA_ATTR:false,RETURN_DOM_FRAGMENT:true})
  clean.querySelectorAll('a').forEach(a=>{
    if(!/^https:\/\/[^/]/i.test(a.getAttribute('href')||''))a.removeAttribute('href')
    a.rel='noreferrer noopener'
  })
  el.append(clean)
  return el
}
export function renderReport(el,r,preview=false){
  const edition = !!r.sections?.length
  el.classList.toggle('edition',edition)
  el.classList.toggle('investment',r.category==='nvda-investment')
  el.replaceChildren(node('span',r.category_name+'  ·  '+kst(r.generated_at)+' KST  ·  보고일 '+r.report_date,'muted'),node('h2',r.title))
  if(r.summary)el.append(node('aside',r.summary))
  if(r.image){
    if(preview)el.append(link('대표 이미지 확인 · '+r.image.rights,r.image.url))
    else{
      const img=node('img')
      img.alt=r.image.alt
      img.referrerPolicy='no-referrer'
      img.src=r.image.url
      el.append(img,node('small',r.image.rights))
    }
  }
  if(r.sessions?.length)market(el,r.sessions,{node,link})
  if(edition)magazine(el,r,{node,markdown,preview})
  else el.append(markdown(r.body_markdown))
  if(r.metrics.length){
    const heading=node('h3','지표와 기준일')
    heading.id='metrics'
    el.append(heading)
    const table=node('table'),wrap=node('div',null,'scroll')
    const header=table.insertRow()
    for(const name of ['대상','지표','구분','기준일','값','출처'])header.append(node('th',name))
    for(const m of r.metrics){
      const row=table.insertRow()
      for(const s of [m.subject,m.code,({observed:'관측',reported:'보도',forecast:'전망'})[m.kind],m.as_of,m.value==null?'미확인':m.value+' '+m.unit])row.append(node('td',s))
      row.insertCell().append(link(m.source_id,r.sources.find(x=>x.id===m.source_id).url))
    }
    wrap.append(table)
    el.append(wrap)
    const series=new Map()
    for(const m of r.metrics.filter(m=>m.kind==='observed'&&m.value!==null)){
      if(r.sessions && m.subject==='NVDA' && ['regular_close','change_pct'].includes(m.code))continue
      const id=[m.subject,m.code,m.unit].join(' · ')
      if(!series.has(id))series.set(id,[])
      series.get(id).push(m)
    }
    for(const [id,items] of series){
      if(items.length<2||items.length>35||new Set(items.map(m=>m.as_of)).size!==items.length)continue
      const max=Math.max(...items.map(m=>Math.abs(Number(m.value))))
      if(!max)continue
      el.append(node('h3',id+' · 관측값의 절댓값'))
      for(const item of items.sort((a,b)=>a.as_of.localeCompare(b.as_of))){
        const bar=node('meter')
        bar.max=max
        bar.value=Math.abs(Number(item.value))
        bar.style.width='40%'
        el.append(node('div',item.as_of+'　'),bar,document.createTextNode('　'+item.value+' '+item.unit))
      }
    }
  }
  if(r.sources.length)el.append(node('hr'),node('h3','원문 출처'))
  for(const s of r.sources){
    const p=node('p')
    p.append(link(s.title,s.url),node('small',[s.published_date&&'발행 '+s.published_date,s.event_date&&'사건 '+s.event_date].filter(Boolean).join(' · '),'muted'))
    el.append(p)
  }
  if(r.tags.length)el.append(node('p',r.tags.map(t=>'#'+t).join('  '),'muted'))
  if(/투자|증시|주가|nvda/i.test(r.category+' '+r.title+' '+r.category_name))el.append(node('aside','이 자료는 정보 제공용입니다. 투자 판단과 결과에 대한 책임은 투자자에게 있습니다.'))
  if(!preview && location.hash==='#metrics')requestAnimationFrame(()=>$('metrics')?.scrollIntoView())
}
