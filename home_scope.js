// Shared desktop sidebar and mobile dialog. Only category codes go to the chat API.
const archiveScope = (() => {
  const el = id => document.getElementById(id);
  const group = el('scopeGroup'), list = el('scopeOptions'), all = el('scopeAll');
  const note = el('scopeNote'), open = el('scopeOpen'), panel = el('referenceArea');
  const dialog = el('scopeDialog'), count = el('scopeCount');
  const suggestions = [...document.querySelectorAll('#emptyChat .suggestion')];
  const defaults = suggestions.map(b => b.textContent);
  const prompts = [
    '최신 보고서의 핵심 내용을 요약해줘',
    '최근 7일 주요 이슈를 비교해줘',
    '최근 30일 카테고리별 보고서 건수를 알려줘',
    '최근 보고서의 주요 변화를 날짜별로 정리해줘'
  ];
  let categories = [], selected = new Set(), loaded = false, refreshing = false;
  let contextKey = '', contextStart = 0;
  const codes = () => [...selected].sort();
  const choices = () => [...list.querySelectorAll('input')];

  function update() {
    const size = selected.size;
    const reports = categories.reduce((n, c) => n + (selected.has(c.code) ? c.count : 0), 0);
    count.textContent = size ? reports.toLocaleString() + '건' : '선택 안 함';
    open.textContent = size ? '내부자료 · ' + size : '내부자료';
    open.classList.toggle('active', size > 0);
    suggestions.forEach((b, i) => { b.textContent = size ? prompts[i] : defaults[i]; });
    all.checked = size > 0 && size === categories.length;
    all.indeterminate = size > 0 && !all.checked;
    all.disabled = !categories.length;
    choices().forEach(box => { box.checked = selected.has(box.value); });
    note.textContent = size ? '선택한 공개 보고서에서 근거를 찾습니다.' : '선택하지 않으면 일반 채팅으로 답합니다.';
    if (loaded && !categories.length) note.textContent = '공개된 보고서가 없습니다.';
    if (!loaded) note.textContent = '카테고리를 불러오는 중입니다.';
    if (categories.some(c => !c.count)) note.textContent = '공개가 종료된 항목을 해제해 주세요.';
  }

  function draw() {
    list.replaceChildren();
    for (const c of categories) {
      const row = document.createElement('label'), box = document.createElement('input');
      box.type = 'checkbox';
      box.value = c.code;
      const name = document.createElement('span'), n = document.createElement('small');
      name.textContent = c.name;
      n.textContent = c.count.toLocaleString() + '건';
      row.append(box, name, n);
      list.append(row);
    }
    update();
  }

  async function refresh() {
    if (generating || refreshing || document.hidden || document.body.classList.contains('archive-mode')) return;
    refreshing = true;
    try {
      const r = await fetch('/api/v1/dot/categories', {cache:'no-store'});
      const data = await r.json();
      if (!r.ok || !Array.isArray(data.categories)) throw Error();
      if (generating) return;
      const next = data.categories;
      // A removed selection must not silently switch the next question to ordinary chat.
      for (const code of selected) {
        if (!next.some(c => c.code === code)) {
          next.push({code, name:'공개 종료 · 선택 해제 필요', count:0});
        }
      }
      if (!loaded || JSON.stringify(next) !== JSON.stringify(categories)) {
        categories = next;
        loaded = true;
        draw();
      } else update();
      el('scopeRetry').hidden = true;
    } catch {
      note.textContent = '카테고리 목록을 불러오지 못했습니다.';
      el('scopeRetry').hidden = false;
    } finally { refreshing = false; }
  }

  list.onchange = e => {
    if (e.target.checked) selected.add(e.target.value);
    else selected.delete(e.target.value);
    categories = categories.filter(c => c.count || selected.has(c.code));
    if (categories.length !== choices().length) draw();
    else update();
  };
  all.onchange = () => {
    categories = categories.filter(c => c.count);
    selected = new Set(all.checked ? categories.map(c => c.code) : []);
    draw();
  };
  el('scopeRetry').onclick = refresh;
  open.onclick = () => {
    dialog.append(panel);
    dialog.showModal();
    dialog.scrollTop = 0;
    refresh();
  };
  el('scopeClose').onclick = () => dialog.close();
  dialog.addEventListener('close', () => el('sourcePanel').append(panel));
  matchMedia('(max-width:960px)').addEventListener('change', () => dialog.close());
  window.addEventListener('focus', refresh);
  document.addEventListener('visibilitychange', refresh);
  setInterval(refresh, 300000);
  refresh();

  return {
    codes,
    refresh,
    begin() {
      group.disabled = true;
      // Preserve the transcript on screen, but don't send replies from another scope.
      const key = codes().join(',');
      if (key !== contextKey) {
        contextKey = key;
        contextStart = conversation.length;
      }
      el('scopeResult').hidden = true;
      sourceCount.textContent = '0';
      sourceList.textContent = selected.size ? '선택한 보고서를 확인하고 있습니다…' : '답변 생성 중…';
      return contextStart;
    },
    finish() { group.disabled = false; if (!loaded) refresh(); },
    reset() {
      selected.clear();
      contextKey = '';
      contextStart = 0;
      update();
      el('scopeResult').hidden = true;
      renderSources('');
    },
    show(item, event) {
      if (!event?.archive) return;
      const {scope, total, start, end} = event.archive;
      const reports = event.sources.filter(s => s.type === 'RAG');
      const period = start && end ? (start === end ? start : start + ' ~ ' + end) : '전체 기간';
      const info = period + ' · 범위 내 ' + total.toLocaleString() + '건 · 발췌 ' + reports.length + '건';
      el('scopeResult').hidden = false;
      el('scopeResult').textContent = scope.join(', ') + ' · ' + info;
      const section = document.createElement('div');
      section.className = 'report-links';
      const head = document.createElement('strong');
      head.textContent = '내부자료 · ' + info;
      section.append(head);
      reports.forEach((s, i) => {
        const link = document.createElement('a');
        link.href = s.url;
        link.textContent = '[' + (i + 1) + '] ' + s.title;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        section.append(link);
      });
      item.children[1].append(section);
      if (!reports.length && !event.sources.length) sourceList.textContent = '질문과 일치하는 보고서 발췌가 없습니다.';
    }
  };
})();
