// All inline Markdown passes through the same allowlist as the archive's legacy reader.
export function magazine(el, report, {node, markdown, preview}) {
  const parts = report.sections
  const stories = parts.flatMap(part => part.stories)
  const cover = parts.find(p => /커버\s*스토리|cover story/i.test(p.title) && p.stories.length)?.stories[0] || stories[0]
  const controls = node('div', null, 'issue-controls')
  const grid = node('div', null, 'issue-grid')
  const folds = []
  const expand = node('button', '전체 펼치기')
  const close = node('button', '전체 접기')
  expand.type = close.type = 'button'
  controls.append(node('strong', '기사 ' + stories.length + '건'), expand, close)
  function sync() {
    expand.disabled = folds.every(d => d.open)
    close.disabled = folds.every(d => !d.open)
  }
  function toggle(open) {
    for (const d of folds) d.open = open
    sync()
  }
  expand.onclick = () => toggle(true)
  close.onclick = () => toggle(false)

  const heading = (tag, title) => {
    const h = node(tag)
    const content = markdown(title)
    h.append(...(content.querySelector('p') || content).childNodes)
    return h
  }
  let index = 0
  for (const part of parts) {
    if (part.intro.trim() || !part.stories.length) {
      const intro = node('div', null, 'issue-intro')
      if (!part.stories.length && part.title) intro.append(heading('h3', part.title))
      intro.append(markdown(part.intro))
      if (!index && !part.title) el.append(intro)
      else grid.append(intro)
    }
    for (const story of part.stories) {
      const main = story === cover
      const item = node('section', null, 'story' + (main ? ' cover-story' : ''))
      item.id = story.anchor
      const topic = node('div', null, 'story-topic')
      topic.append(node('b', String(++index).padStart(2,'0')))
      if (part.title) topic.append(heading('span', part.title))
      const top = node('div', null, 'story-top')
      top.append(topic, heading('h3', story.title))
      const overview = markdown(story.lead)
      overview.classList.add('story-lead')
      for (const block of [...overview.children]) {
        const label = block.firstElementChild
        if (!label || label.tagName !== 'STRONG' || block.tagName !== 'P') continue
        const key = label.textContent.replace(/[\s:：]/g,'')
        if (key === '핵심지표') {
          block.classList.add('story-figure')
          label.textContent = '핵심 지표'
          top.append(block)
        } else if (key === '핵심요약' || key === '의미') {
          block.classList.add('story-fact')
          label.textContent = key === '의미' ? '의미' : '핵심 요약'
        } else if (block.textContent.trim() === label.textContent.trim() && !top.querySelector('.story-date')) {
          block.classList.add('story-date')
          top.insertBefore(block, top.querySelector('.story-figure'))
        }
      }
      item.append(top, overview)
      if (story.detail.trim()) {
        const fold = node('details', null, 'story-detail')
        const summary = node('summary')
        summary.append(node('span','자세히 보기'),node('span','접기'))
        fold.append(summary, markdown(story.detail))
        fold.addEventListener('toggle',sync)
        item.append(fold)
        folds.push(fold)
      }
      if (main) grid.prepend(item)
      else grid.append(item)
    }
  }
  grid.querySelectorAll('.story-topic > b').forEach((number,i) => {
    number.textContent = String(i+1).padStart(2,'0')
  })
  el.append(controls,grid)
  sync()
  if (!preview) {
    function reveal() {
      grid.querySelector('.linked-story')?.classList.remove('linked-story')
      const target = document.getElementById(location.hash.slice(1))
      if (!target?.classList.contains('story') || !grid.contains(target)) return
      target.classList.add('linked-story')
      const fold = target.querySelector('details')
      if (fold) fold.open = true
      requestAnimationFrame(() => {
        target.scrollIntoView({block:'start'})
        target.querySelector('summary')?.focus({preventScroll:true})
      })
    }
    window.addEventListener('hashchange',reveal)
    reveal()
  }
}

const price = value => value == null ? '미확인' : '$' + value
const change = value => value == null ? '미확인' : (Number(value)>0 ? '+' : '') + value + '%'
const short = day => day.slice(5).replace('-','/')

export function market(el, sessions, {node,link}) {
  const last = sessions.at(-1)
  if (!last) return
  const box = node('section',null,'nvda-market')
  const quote = node('div',null,'nvda-quote')
  quote.append(node('strong','NVDA'), node('small',last.day + ' · 미국 정규장'))
  const values = node('div',null,'nvda-prices')
  const close = node('div'), pct = node('div')
  close.append(node('span','종가 · USD'),node('b',last.close_conflict?'자료 상충':price(last.close)))
  pct.append(node('span','전일 등락률'),node('b',last.change_conflict?'자료 상충':change(last.change)))
  pct.className = Number(last.change)>0 ? 'up' : Number(last.change)<0 ? 'down' : ''
  values.append(close,pct)
  quote.append(values)
  const plot = node('div',null,'nvda-plot')
  const known = sessions.filter(s=>s.close!=null)
  const head = node('div',null,'plot-head')
  head.append(node('strong','최근 30거래일 종가'),node('span','관측 ' + known.length + '일 / ' + sessions.length + '일'))
  plot.append(head)
  const info = node('small',null,'plot-info')
  function describe(s) {
    info.textContent = short(s.day) + '  ·  ' + (s.close_conflict?'종가 상충':price(s.close))
    if(s.change!=null)info.append('  ·  '+change(s.change))
  }
  if (known.length) {
    const svg = (name,attrs,text) => {
      const element = document.createElementNS('http://www.w3.org/2000/svg',name)
      for(const [key,val] of Object.entries(attrs))element.setAttribute(key,val)
      if(text!=null)element.textContent=text
      return element
    }
    const chart = svg('svg',{viewBox:'0 0 600 138',role:'group','aria-label':'미국 거래일별 NVDA 종가 (USD)'})
    const prices = known.map(s=>Number(s.close))
    const low = Math.min(...prices), high = Math.max(...prices)
    const x = i=> 68 + 517*i/Math.max(1,sessions.length-1)
    const y = value=> high===low?60:104-88*(Number(value)-low)/(high-low)
    for(const n of new Set([high,(low+high)/2,low])){
      chart.append(svg('line',{x1:66,x2:585,y1:y(n),y2:y(n),class:'gridline'}),
        svg('text',{x:58,y:y(n)+5,'text-anchor':'end'},n.toFixed(2)))
    }
    const dots = []
    sessions.forEach((s,i) => {
      if(i===0||i===sessions.length-1||i%6===0 && i<sessions.length-3)
        chart.append(svg('text',{x:x(i),y:133,'text-anchor':i===sessions.length-1?'end':'middle'},short(s.day)))
      if (s.close==null) return
      const prev = sessions[i-1]
      if (prev?.close!=null) chart.append(svg('line',{x1:x(i-1),y1:y(prev.close),x2:x(i),y2:y(s.close),class:'trace'}))
      const title = s.day + '  ' + price(s.close)
      const dot = svg('circle',{cx:x(i),cy:y(s.close),r:5,tabindex:0,'aria-label':title})
      dot.append(svg('title',{},title))
      for(const ev of ['focus','pointerenter','click'])dot.addEventListener(ev,()=>describe(s))
      dots.push(dot)
    })
    chart.append(...dots)
    plot.append(chart)
    describe(known.at(-1))
  }
  const note = node('div',null,'plot-note')
  note.append(info,node('small','누락·상충·추정 종가는 빈칸으로 표시합니다.'))
  plot.append(note)
  const data = node('details',null,'nvda-data')
  data.append(node('summary','거래일별 수치와 근거 보고서'))
  const table=node('table'), wrap=node('div',null,'scroll')
  for(const title of ['미국 거래일','종가 (USD)','등락률','근거 보고서']) {
    const header=table.rows[0]||table.insertRow()
    header.append(node('th',title))
  }
  for (const s of [...sessions].reverse()) {
    const row=table.insertRow()
    for (const value of [s.day,s.close_conflict?'상충':price(s.close),s.change_conflict?'상충':change(s.change)])
      row.append(node('td',value))
    const cell=row.insertCell()
    for(const key of ['close','change']) {
      if(s[key]!=null) cell.append(link((key==='close'?'종가 ':'등락률 ')+s[key+'_source'],'/dot/reports/'+s[key+'_report']+'#metrics'),'  ')
    }
  }
  wrap.append(table)
  data.append(wrap)
  box.append(quote,plot,data)
  el.append(box)
}
