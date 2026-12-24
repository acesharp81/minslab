"""Standalone administrator page served by the main ASGI application."""

ADMIN_HTML = r"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta name="robots" content="noindex,nofollow">
  <title>MinsLab 관리자</title>
  <style>
    :root{color-scheme:light;--ink:#171916;--muted:#697067;--line:#d6d4ca;--paper:#fffdf6;--bg:#f3f1e9;--accent:#7054ef;--lime:#dfff56;--danger:#c84736}
    *{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font-family:Inter,"Segoe UI",sans-serif}button,input{font:inherit}
    .topbar{height:68px;padding:0 max(18px,calc((100% - 1180px)/2));display:flex;align-items:center;justify-content:space-between;border-bottom:1px solid var(--line);background:rgba(243,241,233,.94);position:sticky;top:0;z-index:5}.brand{display:flex;align-items:center;gap:10px;font-weight:900}.brand i{width:32px;height:32px;display:grid;place-items:center;border-radius:10px 10px 50% 50%;background:var(--ink);color:var(--lime);font-style:normal}.topbar a{color:var(--muted);font-size:12px;text-decoration:none}
    .login-shell{min-height:calc(100vh - 68px);display:grid;place-items:center;padding:24px}.login-card{width:min(100%,420px);padding:32px;border:1px solid var(--ink);border-radius:20px;background:var(--paper);box-shadow:8px 8px 0 var(--lime)}.kicker{color:var(--accent);font:700 11px ui-monospace,monospace;letter-spacing:.1em}.login-card h1{margin:12px 0 8px;font-size:32px}.login-card p{margin:0 0 22px;color:var(--muted);line-height:1.65;font-size:14px}.field{display:grid;gap:7px;color:#555b52;font-size:12px;font-weight:800}.field input{width:100%;padding:13px;border:1px solid var(--line);border-radius:11px;background:#fff}.primary{min-height:44px;padding:0 16px;border:0;border-radius:11px;background:var(--ink);color:var(--lime);font-weight:850;cursor:pointer}.login-card .primary{width:100%;margin-top:12px}.message{min-height:20px;margin-top:12px;color:var(--danger);font-size:12px}
    .admin{max-width:1180px;margin:auto;padding:34px 18px 70px}.admin-head{display:flex;justify-content:space-between;gap:20px;align-items:end;margin-bottom:24px}.admin-head h1{margin:8px 0 0;font-size:clamp(30px,4vw,48px);letter-spacing:-.04em}.secondary{padding:9px 13px;border:1px solid var(--line);border-radius:10px;background:var(--paper);cursor:pointer}.tabs{display:flex;gap:6px;padding:4px;width:max-content;border:1px solid var(--line);border-radius:99px;margin-bottom:22px}.tab{padding:9px 15px;border:0;border-radius:99px;background:transparent;color:var(--muted);font-size:12px;font-weight:800;text-decoration:none;cursor:pointer}.tab.active{background:var(--ink);color:#fff}.tab:disabled{opacity:.45}
    .stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:9px;margin-bottom:18px}.stat{padding:14px 15px;border:1px solid var(--line);border-radius:13px;background:var(--paper);min-width:0}.stat span{display:block;color:var(--muted);font-size:10px;font-weight:800}.stat b{display:block;margin-top:6px;font-size:23px}.stat.runtime{grid-column:span 2}.stat.runtime b{font:800 14px ui-monospace,monospace;white-space:nowrap}.panel{border:1px solid var(--line);border-radius:18px;background:var(--paper);overflow:hidden}.panel-head{padding:17px 18px;display:flex;justify-content:space-between;gap:14px;align-items:center;border-bottom:1px solid var(--line)}.panel-head h2{margin:0;font-size:17px}.filters{display:flex;gap:8px;flex-wrap:wrap}.filters input{min-height:38px;padding:0 10px;border:1px solid var(--line);border-radius:9px;background:#fff;font-size:12px}.filters .primary{min-height:38px}
    .resource-panel{margin-bottom:18px;padding:17px 18px 14px;border:1px solid var(--line);border-radius:18px;background:var(--paper)}.resource-title{display:flex;align-items:baseline;justify-content:space-between;gap:12px;margin-bottom:13px}.resource-title h2{margin:0;font-size:17px}.resource-title span{color:var(--muted);font:11px ui-monospace,monospace}.resource-grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}.resource-card{min-width:0;padding:14px;border:1px solid #e3e0d6;border-radius:13px;background:#faf9f4}.metric-head{display:flex;align-items:end;justify-content:space-between;gap:12px}.metric-head span{display:block;color:var(--muted);font-size:10px;font-weight:900;letter-spacing:.08em}.metric-head b{display:block;margin-top:4px;font-size:25px}.metric-head small{color:var(--muted);font-size:10px;text-align:right}.metric-chart{display:block;width:100%;height:150px;margin-top:10px;overflow:visible}.metric-axis{display:flex;justify-content:space-between;color:#8a9088;font:9px ui-monospace,monospace}.metric-empty{fill:#8a9088;font:12px sans-serif}
    .resource-health{display:grid;grid-template-columns:minmax(240px,1.4fr) repeat(3,minmax(105px,.7fr));gap:8px;align-items:stretch;margin-bottom:10px;padding:10px;border:1px solid #d9d7cd;border-radius:13px;background:#faf9f4}.health-verdict{display:flex;align-items:center;gap:10px;padding:2px 5px}.health-verdict i{width:11px;height:11px;border-radius:50%;background:#8a9088;box-shadow:0 0 0 5px rgba(138,144,136,.12)}.health-verdict strong{display:block;font-size:14px}.health-verdict span{display:block;margin-top:3px;color:var(--muted);font-size:10px;line-height:1.35}.resource-health.normal .health-verdict i{background:#3f9b63;box-shadow:0 0 0 5px rgba(63,155,99,.12)}.resource-health.warning .health-verdict i{background:#d39322;box-shadow:0 0 0 5px rgba(211,147,34,.13)}.resource-health.critical{border-color:#d98d82;background:#fff7f4}.resource-health.critical .health-verdict i{background:var(--danger);box-shadow:0 0 0 5px rgba(200,71,54,.12)}.health-signal{padding:8px 9px;border:1px solid #e3e0d6;border-radius:10px;background:#fff}.health-signal span{display:block;color:var(--muted);font-size:9px;font-weight:850}.health-signal b{display:block;margin-top:5px;font:800 13px ui-monospace,monospace}.metric-detail{min-height:14px;margin-top:5px;color:var(--muted);font-size:9px;line-height:1.4}
    .path-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:9px;padding:14px 18px;border-bottom:1px solid var(--line)}.path-card{padding:11px;border:1px solid #e3e0d6;border-radius:11px;background:#faf9f4;min-width:0}.path-card b{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px}.path-card span{display:block;margin-top:5px;color:var(--muted);font-size:11px}.table-wrap{overflow:auto}table{width:100%;border-collapse:collapse;min-width:840px}th,td{padding:12px 14px;border-bottom:1px solid #e8e5dc;text-align:left;font-size:12px;vertical-align:top}th{color:var(--muted);font-size:10px;letter-spacing:.04em;background:#faf9f4}.path-cell{max-width:280px;word-break:break-all}.agent-cell{max-width:280px;color:var(--muted);word-break:break-word}.empty{text-align:center!important;color:var(--muted);padding:36px!important}.pager{display:flex;align-items:center;justify-content:center;gap:12px;padding:14px}.pager span{font-size:12px;color:var(--muted)}[hidden]{display:none!important}
    @media(max-width:900px){.resource-health{grid-template-columns:1fr 1fr}.health-verdict{grid-column:1/-1}}@media(max-width:800px){.stats{grid-template-columns:1fr 1fr}.resource-grid{grid-template-columns:1fr}.admin-head{align-items:start}.panel-head{align-items:stretch;flex-direction:column}.filters{display:grid;grid-template-columns:1fr 1fr}.filters input:first-child{grid-column:1/-1}.filters .primary{grid-column:1/-1}.path-grid{grid-template-columns:1fr}.topbar{padding-inline:14px}.admin{padding-inline:14px}}@media(max-width:440px){.stats{grid-template-columns:1fr}.stat.runtime{grid-column:auto}.resource-title{display:block}.resource-title span{display:block;margin-top:5px}.resource-health{grid-template-columns:1fr 1fr}.admin-head{display:grid}.admin-head .secondary{width:max-content}.tabs{width:100%}.tab{flex:1}}
    .upload-panel{margin-bottom:18px}.upload-form{display:grid;grid-template-columns:minmax(220px,1fr) minmax(260px,1.3fr) auto auto;gap:12px;align-items:end;padding:18px}.upload-form .field input{min-height:44px;padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:#fff}.upload-form input[type=file]{padding:8px}.upload-help{padding:0 18px 16px;color:var(--muted);font-size:11px;line-height:1.6}.upload-message{min-height:20px;padding:0 18px 14px;color:var(--accent);font-size:12px;font-weight:800}.presentation-list{display:grid;gap:8px;padding:0 18px 18px}.presentation-row{display:flex;align-items:center;justify-content:space-between;gap:14px;padding:12px 13px;border:1px solid #e3e0d6;border-radius:11px;background:#faf9f4}.presentation-row strong{display:block;font-size:13px}.presentation-row small{display:block;margin-top:4px;color:var(--muted)}.presentation-actions{display:flex;align-items:center;gap:7px}.presentation-row a{color:var(--accent);font-size:12px;font-weight:800;text-decoration:none;white-space:nowrap}.presentation-row button{padding:7px 10px;font-size:12px}@media(max-width:900px){.upload-form{grid-template-columns:1fr}.upload-form .primary,.upload-form .secondary{width:100%}}
    .daily-access{margin-bottom:18px;padding:17px 18px;display:flex;align-items:center;gap:16px;flex-wrap:wrap}
    .daily-access h2{margin:0 0 5px;font-size:17px}.daily-access small{color:var(--muted);font-size:12px}
    .daily-access>div:first-child{flex:1 1 250px}.daily-role{display:flex;align-items:center;gap:10px;flex-wrap:wrap;font-size:13px}
    .daily-role code{font:600 15px ui-monospace,monospace;user-select:all}.daily-role button{font-size:13px}
    .daily-access [role=status]:not(:empty){width:100%;color:var(--accent);font-size:13px}
    .daily-access [role=status]:empty{display:none}
    @media(max-width:720px){.daily-role{width:100%}.daily-role strong{margin-right:auto}.daily-role code:not([hidden]){order:1;width:100%}.tabs{max-width:100%;flex-wrap:wrap;border-radius:18px}.tab{white-space:nowrap}}
  </style>
</head>
<body>
  <header class="topbar"><div class="brand"><i>M</i>MinsLab Admin</div><a href="/">홈페이지로 돌아가기 ↗</a></header>
  <main class="login-shell" id="loginView">
    __LOGIN_FORM__
  </main>
  <main class="admin" id="adminView" hidden>
    <div class="admin-head"><div><span class="kicker">MINSLAB / CONTROL PANEL</span><h1>운영 대시보드</h1></div><button class="secondary" id="logoutButton" type="button">로그아웃</button></div>
    <nav class="tabs" aria-label="관리자 메뉴"><a class="tab" href="#presentationPanel">설명자료 관리</a><a class="tab" href="/admin/dot">Dot · 모델 관리</a><button class="tab active" type="button">방문 통계</button><a class="tab" href="/poc/master-press/?admin=1">마스터언론</a></nav>
    __GOOGLE_SETUP__
    <section class="panel daily-access" aria-labelledby="dailyTitle">
      <div><h2 id="dailyTitle">췤미! 오늘의 비밀번호</h2><small>매일 자정(한국 시간)에 변경 · 30초 후 자동 숨김</small></div>
      <div class="daily-role" data-role="reviewer"><strong>검토자</strong><code hidden></code><button class="secondary" type="button" aria-label="검토자 비밀번호 보기">보기</button><button class="secondary" type="button" aria-label="검토자 비밀번호 복사" hidden>복사</button></div>
      <div class="daily-role" data-role="admin"><strong>관리자</strong><code hidden></code><button class="secondary" type="button" aria-label="관리자 비밀번호 보기">보기</button><button class="secondary" type="button" aria-label="관리자 비밀번호 복사" hidden>복사</button></div>
      <span id="dailyStatus" role="status"></span>
    </section>
    <section class="panel upload-panel" id="presentationPanel"><div class="panel-head"><div><h2>설명자료 항목 추가·수정</h2><small>왼쪽 목록에 표시할 제목과 HTML 또는 동영상 파일을 관리합니다.</small></div><a class="tab" href="/presentations" target="_blank" rel="noopener">설명자료 화면 ↗</a></div><form class="upload-form" id="presentationForm"><label class="field">왼쪽 트리 타이틀<input id="presentationTitle" maxlength="120" placeholder="예: AI 정책 추진계획" required></label><label class="field">설명자료 파일<input id="presentationFile" type="file" accept=".html,.htm,text/html,.mp4,.m4v,.mov,.webm,video/mp4,video/quicktime,video/webm" required></label><button class="secondary" id="presentationCancel" type="button" hidden>수정 취소</button><button class="primary" id="presentationSubmit" type="submit">항목 등록</button></form><div class="upload-help">HTML 또는 동영상(MP4, M4V, MOV, WebM 중 하나, 최대 200MB)을 등록하세요. 브라우저 재생에는 MP4(H.264)를 권장합니다. 수정 시 파일을 비워 두면 제목만 바뀝니다.</div><div class="upload-message" id="presentationMessage" role="status"></div><div class="presentation-list" id="presentationList"></div></section>
    <section class="stats"><article class="stat"><span>전체 조회</span><b id="totalViews">0</b></article><article class="stat"><span>오늘 조회</span><b id="todayViews">0</b></article><article class="stat"><span>오늘 방문자</span><b id="todayVisitors">0</b></article><article class="stat"><span>Local LLM 호출</span><b id="localLlmCalls">0</b></article><article class="stat runtime"><span>가동 시간</span><b id="runtime">-</b></article></section>
    <section class="resource-panel"><div class="resource-title"><h2>서버 운영 모니터 · 최근 2일</h2><span id="metricRange">수집 내역 확인 중</span></div><div class="resource-health unknown" id="memoryHealth"><div class="health-verdict"><i></i><div><strong id="memoryHealthLabel">운영 상태 수집 중</strong><span id="memoryHealthSummary">외부 응답과 핵심 서버 지표를 확인하고 있습니다.</span></div></div><div class="health-signal"><span>외부 HTTPS</span><b id="externalProbe">-</b></div><div class="health-signal"><span>HTTP 5XX</span><b id="httpErrorRate">-</b></div><div class="health-signal"><span>HTTP P95</span><b id="httpP95">-</b></div><div class="health-signal"><span>디스크 가용</span><b id="diskAvailable">-</b></div><div class="health-signal"><span>INODE 사용</span><b id="inodeUsage">-</b></div><div class="health-signal"><span>I/O PSI</span><b id="ioPressure">-</b></div><div class="health-signal"><span>서비스 재시작</span><b id="restartCount">-</b></div></div><div class="resource-grid"><article class="resource-card"><div class="metric-head"><div><span>CPU USAGE</span><b id="cpuCurrent">-</b></div><small id="cpuSummary">평균 - · 최대 -</small></div><svg class="metric-chart" id="cpuChart" viewBox="0 0 720 150" preserveAspectRatio="none" role="img" aria-label="최근 2일 CPU 사용률"></svg><div class="metric-axis"><span>2일 전</span><span>현재</span></div></article><article class="resource-card"><div class="metric-head"><div><span>HOST MEMORY</span><b id="memoryCurrent">-</b></div><small id="memorySummary">평균 - · 최대 -</small></div><div class="metric-detail" id="hostMemoryDetail">다른 PoC와 데스크톱 프로세스를 포함한 물리 서버 전체</div><svg class="metric-chart" id="memoryChart" viewBox="0 0 720 150" preserveAspectRatio="none" role="img" aria-label="최근 2일 물리 서버 메모리 사용률"></svg><div class="metric-axis"><span>2일 전</span><span>현재</span></div></article><article class="resource-card"><div class="metric-head"><div><span>WEB SERVICE</span><b id="serviceMemoryCurrent">-</b></div><small id="serviceMemorySummary">평균 - · 최대 -</small></div><div class="metric-detail" id="serviceMemoryGrowth">홈페이지 Uvicorn cgroup 메모리</div><svg class="metric-chart" id="serviceMemoryChart" viewBox="0 0 720 150" preserveAspectRatio="none" role="img" aria-label="최근 2일 웹 서비스 메모리 사용량"></svg><div class="metric-axis"><span>2일 전</span><span>현재</span></div></article><article class="resource-card"><div class="metric-head"><div><span>HTTP LATENCY</span><b id="httpLatencyCurrent">-</b></div><small id="httpLatencySummary">최근 15분</small></div><div class="metric-detail" id="httpLatencyDetail">공개 요청의 1분 구간 p95</div><svg class="metric-chart" id="httpLatencyChart" viewBox="0 0 720 150" preserveAspectRatio="none" role="img" aria-label="최근 2일 HTTP p95 지연"></svg><div class="metric-axis"><span>2일 전</span><span>현재</span></div></article><article class="resource-card"><div class="metric-head"><div><span>DISK USAGE</span><b id="diskUsageCurrent">-</b></div><small id="diskUsageSummary">가용 -</small></div><div class="metric-detail">루트 파일시스템 · inode 포함</div><svg class="metric-chart" id="diskUsageChart" viewBox="0 0 720 150" preserveAspectRatio="none" role="img" aria-label="최근 2일 디스크 사용률"></svg><div class="metric-axis"><span>2일 전</span><span>현재</span></div></article></div></section>
    <section class="panel"><div class="panel-head"><h2>방문 기록</h2><form class="filters" id="filterForm"><input id="dateFilter" type="date" aria-label="날짜"><input id="ipFilter" placeholder="IP 검색" maxlength="80"><input id="pathFilter" placeholder="방문 페이지 검색" maxlength="200"><button class="primary" type="submit">조회</button></form></div><div class="path-grid" id="pathStats"></div><div class="table-wrap"><table><thead><tr><th>방문 시각</th><th>IP</th><th>방문 페이지</th><th>유입 경로</th><th>브라우저</th></tr></thead><tbody id="visitRows"></tbody></table></div><div class="pager"><button class="secondary" id="prevPage" type="button">이전</button><span id="pageLabel">1 / 1</span><button class="secondary" id="nextPage" type="button">다음</button></div></section>
  </main>
  <script>
    const $=id=>document.getElementById(id),loginView=$('loginView'),adminView=$('adminView'),loginForm=$('loginForm'),loginMessage=$('loginMessage'),passwordInput=$('password'),loginButton=$('loginButton'),logoutButton=$('logoutButton'),filterForm=$('filterForm'),dateFilter=$('dateFilter'),ipFilter=$('ipFilter'),pathFilter=$('pathFilter'),totalViews=$('totalViews'),todayViews=$('todayViews'),todayVisitors=$('todayVisitors'),localLlmCalls=$('localLlmCalls'),runtime=$('runtime'),metricRange=$('metricRange'),memoryHealth=$('memoryHealth'),memoryHealthLabel=$('memoryHealthLabel'),memoryHealthSummary=$('memoryHealthSummary'),externalProbe=$('externalProbe'),httpErrorRate=$('httpErrorRate'),httpP95=$('httpP95'),diskAvailable=$('diskAvailable'),inodeUsage=$('inodeUsage'),ioPressure=$('ioPressure'),restartCount=$('restartCount'),cpuCurrent=$('cpuCurrent'),cpuSummary=$('cpuSummary'),cpuChart=$('cpuChart'),memoryCurrent=$('memoryCurrent'),memorySummary=$('memorySummary'),hostMemoryDetail=$('hostMemoryDetail'),memoryChart=$('memoryChart'),serviceMemoryCurrent=$('serviceMemoryCurrent'),serviceMemorySummary=$('serviceMemorySummary'),serviceMemoryGrowth=$('serviceMemoryGrowth'),serviceMemoryChart=$('serviceMemoryChart'),httpLatencyCurrent=$('httpLatencyCurrent'),httpLatencySummary=$('httpLatencySummary'),httpLatencyDetail=$('httpLatencyDetail'),httpLatencyChart=$('httpLatencyChart'),diskUsageCurrent=$('diskUsageCurrent'),diskUsageSummary=$('diskUsageSummary'),diskUsageChart=$('diskUsageChart'),pathStats=$('pathStats'),visitRows=$('visitRows'),pageLabel=$('pageLabel'),prevPage=$('prevPage'),nextPage=$('nextPage');let page=1,pages=1;
    const presentationPanel=$('presentationPanel'),presentationForm=$('presentationForm'),presentationTitle=$('presentationTitle'),presentationFile=$('presentationFile'),presentationSubmit=$('presentationSubmit'),presentationCancel=$('presentationCancel'),presentationMessage=$('presentationMessage'),presentationList=$('presentationList');let presentationsLoading=false,editingPresentationId='';
    function resetPresentationEdit(){editingPresentationId='';presentationForm.reset();presentationFile.required=true;presentationSubmit.textContent='항목 등록';presentationCancel.hidden=true}
    function beginPresentationEdit(item){editingPresentationId=item.id;presentationTitle.value=item.title;presentationFile.value='';presentationFile.required=false;presentationSubmit.textContent='수정 저장';presentationCancel.hidden=false;presentationMessage.textContent='제목을 수정하거나, 새 HTML 또는 동영상으로 자료를 교체할 수 있습니다.';presentationTitle.focus();presentationPanel.scrollIntoView({behavior:'smooth',block:'start'})}
    function renderPresentations(items){presentationList.replaceChildren();for(const item of items||[]){const row=document.createElement('div');row.className='presentation-row';const copy=document.createElement('div'),title=document.createElement('strong'),meta=document.createElement('small'),actions=document.createElement('div'),edit=document.createElement('button'),link=document.createElement('a');actions.className='presentation-actions';title.textContent=item.title;meta.textContent=`${item.date||'-'} · ${item.kind==='video'?'동영상':'HTML'} · ${item.size_bytes>=1048576?(item.size_bytes/1048576).toFixed(1)+'MB':Math.max(1,Math.ceil(item.size_bytes/1024)).toLocaleString('ko-KR')+'KB'}`;edit.type='button';edit.className='secondary';edit.textContent='수정';edit.onclick=()=>beginPresentationEdit(item);link.href=`/presentations?project=${encodeURIComponent(item.id)}`;link.target='_blank';link.rel='noopener';link.textContent='보기 ↗';copy.append(title,meta);actions.append(edit,link);row.append(copy,actions);presentationList.append(row)}if(!presentationList.childElementCount){const empty=document.createElement('div');empty.className='presentation-row';empty.textContent='아직 등록된 설명자료가 없습니다.';presentationList.append(empty)}}
    async function loadPresentations(){if(presentationsLoading||adminView.hidden)return;presentationsLoading=true;try{const data=await request('/api/admin/presentations');renderPresentations(data.items)}catch(error){if(error.status!==401)presentationMessage.textContent=error.message}finally{presentationsLoading=false}}
    presentationCancel.addEventListener('click',()=>{resetPresentationEdit();presentationMessage.textContent='수정을 취소했습니다.'});
    async function uploadPresentationVideo(file,title,id){
      const partSize=16*1024*1024,uploadId=crypto.randomUUID().replaceAll('-','');
      let data;
      for(let start=0;start<file.size;start+=partSize){
        const end=Math.min(start+partSize,file.size);
        presentationMessage.textContent=`동영상 업로드 중 · ${Math.floor(start*100/file.size)}%`;
        data=await request('/api/admin/presentations',{
          method:id?'PUT':'POST',body:file.slice(start,end),
          headers:{'Content-Type':'application/octet-stream','X-Upload-Id':uploadId,
            'Content-Range':`bytes ${start}-${end-1}/${file.size}`,
            'X-Presentation-Title':encodeURIComponent(title),'X-Presentation-Id':id,
            'X-Filename':encodeURIComponent(file.name)}
        });
      }
      return data;
    }
    presentationForm.addEventListener('submit',async event=>{
      event.preventDefault();
      const id=editingPresentationId,file=presentationFile.files?.[0],title=presentationTitle.value.trim();
      const video=file&&/\.(mp4|m4v|mov|webm)$/i.test(file.name);
      if(!title){presentationMessage.textContent='제목을 입력하세요.';return}
      if(!id&&!file){presentationMessage.textContent='등록할 파일을 선택하세요.';return}
      if(file&&!video&&!/\.html?$/i.test(file.name)){presentationMessage.textContent='HTML, MP4, M4V, MOV, WebM 파일을 선택하세요.';return}
      if(video&&!file.size){presentationMessage.textContent='동영상 파일이 비어 있습니다.';return}
      if(video&&file.size>200*1024*1024){presentationMessage.textContent='동영상은 최대 200MB까지 등록할 수 있습니다.';return}
      presentationForm.inert=presentationList.inert=true;
      presentationSubmit.disabled=true;
      presentationMessage.textContent=id?'설명자료를 수정하는 중...':'설명자료를 등록하는 중...';
      try{
        let data;
        if(video){
          data=await uploadPresentationVideo(file,title,id);
        }else{
          const payload={title};
          if(id)payload.id=id;
          if(file){payload.filename=file.name;payload.html=await file.text()}
          data=await request('/api/admin/presentations',{method:id?'PUT':'POST',body:JSON.stringify(payload)});
        }
        const changed=id?data.updated:data.created;
        resetPresentationEdit();
        presentationMessage.textContent=`“${changed.title}” 항목을 ${id?'수정':'등록'}했습니다.`;
        renderPresentations(data.items);
      }catch(error){presentationMessage.textContent=error.message}
      finally{presentationForm.inert=presentationList.inert=false;presentationSubmit.disabled=false}
    });
    const number=value=>Number(value||0).toLocaleString('ko-KR');
    function uptimeText(seconds){seconds=Math.max(0,Number(seconds||0));const days=Math.floor(seconds/86400),hours=Math.floor(seconds%86400/3600),minutes=Math.floor(seconds%3600/60);return days?`${days}d ${hours}h`:hours?`${hours}h ${minutes}m`:minutes?`${minutes}m`:`${Math.floor(seconds)}s`}
    async function request(url,options={}){const response=await fetch(url,{cache:'no-store',...options,headers:{'Content-Type':'application/json',...(options.headers||{})}});let data={};try{data=await response.json()}catch{}if(!response.ok){const error=new Error(data.error||'요청을 처리하지 못했습니다.');error.status=response.status;throw error}return data}
    let hideDaily=()=>{};
    for(const row of document.querySelectorAll('.daily-role')){
      const [toggle,copy]=row.querySelectorAll('button'),value=row.querySelector('code');
      const role=row.dataset.role,label=row.querySelector('strong').textContent,status=$('dailyStatus');
      toggle.onclick=async()=>{
        const wasVisible=!value.hidden;
        hideDaily();
        if(wasVisible)return;
        const controller=new AbortController(),started=performance.now();
        let timer;
        function reset(){
          controller.abort();
          clearTimeout(timer);
          value.textContent='';value.hidden=copy.hidden=true;
          toggle.disabled=false;toggle.textContent='보기';toggle.setAttribute('aria-label',label+' 비밀번호 보기');
          status.textContent='';hideDaily=()=>{};
        }
        hideDaily=reset;
        toggle.disabled=true;toggle.textContent='확인 중';
        try{
          const data=await request('/poc/image-inspection/api/admin/daily-passwords/'+role,{method:'POST',signal:controller.signal});
          if(controller.signal.aborted)return;
          const remaining=(data.expires_at-data.server_time)*1000-(performance.now()-started);
          if(data.role!==role||!data.password||!(remaining>0))throw Error();
          value.textContent=data.password;value.hidden=copy.hidden=false;
          toggle.disabled=false;toggle.textContent='숨기기';toggle.setAttribute('aria-label',label+' 비밀번호 숨기기');
          timer=setTimeout(reset,Math.min(30000,remaining));
        }catch(error){
          if(controller.signal.aborted)return;
          reset();
          if(error.status===401||error.status===403)showLogin('홈페이지 관리자로 다시 로그인해 주세요.');
          else status.textContent='비밀번호를 가져오지 못했습니다. 다시 시도해 주세요.';
        }
      };
      copy.onclick=async()=>{
        if(value.hidden)return;
        try{await navigator.clipboard.writeText(value.textContent);if(!value.hidden)status.textContent=label+' 비밀번호를 복사했습니다.'}
        catch{if(!value.hidden)status.textContent='표시된 비밀번호를 직접 복사해 주세요.'}
      };
    }
    document.addEventListener('visibilitychange',()=>{if(document.hidden)hideDaily()});
    window.addEventListener('pagehide',()=>hideDaily());
    logoutButton.addEventListener('click',()=>hideDaily());
    function showLogin(message=''){hideDaily();if(!loginForm){location.replace('/admin');return}loginView.hidden=false;adminView.hidden=true;loginMessage.textContent=message;document.getElementById('password').focus()}
    function showAdmin(){if(!adminView.hidden)return;loginView.hidden=true;adminView.hidden=false;loadPresentations()}
    function appendCell(row,text,className=''){const cell=document.createElement('td');cell.textContent=text||'-';if(className)cell.className=className;row.append(cell)}
    function percent(value){if(value===null||value===undefined||value==='')return'-';const numeric=Number(value);return Number.isFinite(numeric)?`${numeric.toFixed(1)}%`:'-'}
    function formatBytes(value){if(value===null||value===undefined||value==='')return'-';const bytes=Number(value);if(!Number.isFinite(bytes)||bytes<0)return'-';const gib=bytes/(1024**3),mib=bytes/(1024**2);return gib>=1?`${gib.toFixed(1)}GiB`:`${mib.toFixed(0)}MiB`}
    function metricNumber(value,suffix=''){const numeric=Number(value);return value===null||value===undefined||!Number.isFinite(numeric)?'-':`${numeric.toFixed(1)}${suffix}`}
    function renderMetricChart(svg,metrics,key,color,fixedMaximum=100){const points=(metrics.points||[]).map(item=>{const raw=item[key],time=Date.parse(item.sampled_at);if(raw===null||raw===undefined||raw===''||!Number.isFinite(time)||!Number.isFinite(Number(raw)))return null;return{time,value:Math.max(0,Number(raw))}}).filter(Boolean),start=Date.parse(metrics.range_started_at),end=Date.parse(metrics.range_ended_at),duration=Math.max(1,end-start),maximum=fixedMaximum||Math.max(1,...points.map(item=>item.value))*1.15,coords=points.map(item=>`${Math.max(0,Math.min(720,((item.time-start)/duration)*720)).toFixed(2)},${(145-Math.min(1,item.value/maximum)*135).toFixed(2)}`),grid=[10,43.75,77.5,111.25,145].map(y=>`<line x1="0" y1="${y}" x2="720" y2="${y}" stroke="#dedbd1" stroke-width="1"/>`).join('');if(!coords.length){svg.innerHTML=`${grid}<text class="metric-empty" x="360" y="80" text-anchor="middle">새 지표 수집을 시작했습니다.</text>`;return}const area=`0,145 ${coords.join(' ')} 720,145`;svg.innerHTML=`${grid}<polyline points="${area}" fill="${color}" opacity=".10" stroke="none"/><polyline points="${coords.join(' ')}" fill="none" stroke="${color}" stroke-width="2.5" vector-effect="non-scaling-stroke"/>${coords.length===1?`<circle cx="${coords[0].split(',')[0]}" cy="${coords[0].split(',')[1]}" r="4" fill="${color}"/>`:''}`}
    function renderSystemMetrics(metrics,interval){const cpu=metrics.cpu||{},memory=metrics.memory||{},service=metrics.service_memory||{},http=metrics.http||{},availability=metrics.availability||{},latest=metrics.latest||{},health=metrics.health||{},points=metrics.points||[];cpuCurrent.textContent=percent(cpu.current);cpuSummary.textContent=`평균 ${percent(cpu.average)} · 최대 ${percent(cpu.maximum)}`;memoryCurrent.textContent=percent(memory.current);memorySummary.textContent=`평균 ${percent(memory.average)} · 최대 ${percent(memory.maximum)}`;const total=latest.memory_total_bytes==null?NaN:Number(latest.memory_total_bytes),available=latest.memory_available_bytes==null?NaN:Number(latest.memory_available_bytes),used=total-available;hostMemoryDetail.textContent=Number.isFinite(total)&&Number.isFinite(available)?`사용 ${formatBytes(used)} / ${formatBytes(total)} · 가용 ${formatBytes(available)} · Swap ${percent(latest.swap_percent)} · PSI ${metricNumber(latest.memory_pressure_avg10)} · OOM ${number(latest.oom_delta)}회`:'다른 PoC와 데스크톱 프로세스를 포함한 물리 서버 전체';serviceMemoryCurrent.textContent=metricNumber(service.current,'MB');serviceMemorySummary.textContent=`평균 ${metricNumber(service.average,'MB')} · 최대 ${metricNumber(service.maximum,'MB')}`;serviceMemoryGrowth.textContent=service.growth_6h_mb===null||service.growth_6h_mb===undefined?'홈페이지 Uvicorn cgroup 메모리 · 기준 수집 중':`최근 6시간 ${Number(service.growth_6h_mb)>=0?'+':''}${metricNumber(service.growth_6h_mb,'MB')} · 홈페이지 프로세스만`;memoryHealth.className=`resource-health ${health.level||'unknown'}`;memoryHealthLabel.textContent=`서버 운영 상태 · ${health.label||'수집 중'}`;memoryHealthSummary.textContent=(health.reasons||[]).length?health.reasons.join(' · '):(health.summary||'핵심 운영 지표를 확인하고 있습니다.');externalProbe.textContent=availability.current_ok===null||availability.current_ok===undefined?'수집 중':availability.current_ok?`정상 ${metricNumber(availability.latest_latency_ms,'ms')}`:'실패';httpErrorRate.textContent=percent(http.error_rate_15m);httpP95.textContent=metricNumber(http.p95_window_max_ms,'ms');diskAvailable.textContent=formatBytes(latest.disk_available_bytes);inodeUsage.textContent=percent(latest.inode_used_percent);ioPressure.textContent=metricNumber(latest.io_pressure_avg10);restartCount.textContent=availability.restart_count===null||availability.restart_count===undefined?'-':`${number(availability.restart_count)}회`;httpLatencyCurrent.textContent=metricNumber(http.p95_window_max_ms,'ms');httpLatencySummary.textContent=`5xx ${percent(http.error_rate_15m)} · 요청 ${number(http.requests_15m)}`;httpLatencyDetail.textContent=`최근 15분 · 오류 ${number(http.errors_15m)}건 · 공개 요청의 1분 구간 p95`;diskUsageCurrent.textContent=percent(latest.disk_used_percent);diskUsageSummary.textContent=`가용 ${formatBytes(latest.disk_available_bytes)} · inode ${percent(latest.inode_used_percent)}`;renderMetricChart(cpuChart,metrics,'cpu_percent','#7054ef',100);renderMetricChart(memoryChart,metrics,'memory_percent','#4b9d68',100);renderMetricChart(serviceMemoryChart,metrics,'service_memory_mb','#d2783c',null);renderMetricChart(httpLatencyChart,metrics,'http_p95_ms','#376eb4',null);renderMetricChart(diskUsageChart,metrics,'disk_used_percent','#8c6b42',100);const start=new Date(metrics.range_started_at),end=new Date(metrics.range_ended_at),minutes=Math.max(1,Math.round(Number(interval||60)/60));metricRange.textContent=Number.isFinite(start.getTime())?`${start.toLocaleString('ko-KR',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'})} — ${end.toLocaleString('ko-KR',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'})} · ${minutes}분 간격 · ${number(points.length)}개`:'수집 내역 없음'}
    function render(data){const summary=data.summary||{};totalViews.textContent=number(summary.total_views);todayViews.textContent=number(summary.today_views);todayVisitors.textContent=number(summary.today_visitors);localLlmCalls.textContent=number(summary.local_llm_calls);const webTime=uptimeText(data.web_uptime_seconds??data.uptime_seconds),serverTime=data.host_uptime_seconds==null?'-':uptimeText(data.host_uptime_seconds);runtime.textContent=`WEB ${webTime} · SERVER ${serverTime}`;renderSystemMetrics(data.system_metrics||{},data.system_metrics_interval_seconds);dateFilter.value=data.visits?.date||dateFilter.value;pathStats.replaceChildren();for(const item of data.visits?.paths||[]){const card=document.createElement('div');card.className='path-card';const path=document.createElement('b'),meta=document.createElement('span');path.textContent=item.path;path.title=item.path;meta.textContent=`조회 ${number(item.views)} · 방문자 ${number(item.visitors)}`;card.append(path,meta);pathStats.append(card)}if(!pathStats.childElementCount){const empty=document.createElement('div');empty.className='path-card';empty.textContent='선택한 날짜의 방문 기록이 없습니다.';pathStats.append(empty)}visitRows.replaceChildren();for(const item of data.visits?.items||[]){const row=document.createElement('tr');appendCell(row,new Date(item.visited_at).toLocaleString('ko-KR'));appendCell(row,item.ip_address);appendCell(row,item.path,'path-cell');appendCell(row,item.referrer,'path-cell');appendCell(row,item.user_agent,'agent-cell');visitRows.append(row)}if(!visitRows.childElementCount){const row=document.createElement('tr'),cell=document.createElement('td');cell.colSpan=5;cell.className='empty';cell.textContent='방문 기록이 없습니다.';row.append(cell);visitRows.append(row)}const pagination=data.visits?.pagination||{};page=Number(pagination.page||1);pages=Number(pagination.pages||1);pageLabel.textContent=`${page} / ${pages} · ${number(pagination.total)}건`;prevPage.disabled=page<=1;nextPage.disabled=page>=pages}
    async function loadAnalytics(targetPage=1){try{const params=new URLSearchParams({page:String(targetPage),page_size:'50'});if(dateFilter.value)params.set('date',dateFilter.value);if(ipFilter.value.trim())params.set('ip',ipFilter.value.trim());if(pathFilter.value.trim())params.set('path',pathFilter.value.trim());const data=await request(`/api/admin/analytics?${params}`);showAdmin();render(data)}catch(error){if(error.status===401)showLogin('로그인이 필요합니다.');else alert(error.message)}}
    __LOGIN_SUBMIT__
    logoutButton.addEventListener('click',async()=>{try{await request('/api/admin/logout',{method:'POST',body:'{}'})}finally{showLogin('로그아웃되었습니다.')}});filterForm.addEventListener('submit',event=>{event.preventDefault();loadAnalytics(1)});prevPage.addEventListener('click',()=>loadAnalytics(page-1));nextPage.addEventListener('click',()=>loadAnalytics(page+1));
    request('/api/admin/session').then(()=>{showAdmin();return loadAnalytics(1)}).catch(error=>{
      if(error.status===401||loginForm)showLogin();
      else loginView.textContent='세션을 확인하지 못했습니다. 새로고침해 주세요.';
    });
  </script>
</body>
</html>"""


# Keep external identity scripts out of the dashboard that displays credentials.
GOOGLE_LOGIN_HTML = r"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>MinsLab 관리자 로그인</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f3f1e9;color:#171916;font:15px/1.6 system-ui,sans-serif}
header{height:68px;display:flex;align-items:center;justify-content:space-between;padding:0 5%;border-bottom:1px solid #d6d4ca}
main{display:grid;min-height:calc(100svh - 68px);place-items:center;padding:20px}
article{max-width:436px;width:100%;padding:clamp(18px,5vw,32px);border:1px solid;border-radius:20px;background:#fffdf6;box-shadow:7px 7px #dfff56}
h1{margin:6px 0 12px;line-height:1.3;font-size:28px}small,a{color:#6042d8;font-weight:700}a{font-size:13px}
form{margin:18px 0}label,input,button{display:block;width:100%;font:inherit;font-weight:600}
input,button{padding:11px 14px;border-radius:10px;border:1px solid #d6d4ca;margin-top:8px}
input{font:13px monospace}button{background:#171916;color:#dfff56;cursor:pointer}
p,ol{font-size:14px;color:#555b52}ol{padding-left:20px}code{overflow-wrap:anywhere}
#message{color:#a03223}#google{min-height:44px;margin-top:16px}#google:empty{display:none}
[hidden]{display:none!important}
</style></head>
<body><header><b>MinsLab Admin</b><a href="/">홈으로 돌아가기 ↗</a></header>
<main><article><small>MINSLAB / ADMIN</small>
<h1>관리자 로그인</h1>
<div id="setup" hidden>
<p>등록한 Gmail 계정으로 인증하면 기존 관리자 암호와 이전 로그인 세션이 즉시 만료됩니다.</p>
<ol><li><a href="https://console.cloud.google.com/auth/clients" target="_blank" rel="noopener noreferrer">Google Cloud 클라이언트 ↗</a>에서 웹 애플리케이션을 만드세요.</li>
<li>승인된 자바스크립트 원본에 <code>https://www.minslab.kr</code>을 등록하세요.</li>
<li>아래에 공개 클라이언트 ID만 입력하세요. 보안 비밀번호는 필요 없습니다.</li></ol>
<form id="setupForm"><label>웹 클라이언트 ID<input id="client" autocomplete="off" required maxlength="230" placeholder="…apps.googleusercontent.com"></label>
<button>Google 계정 연결 시작</button></form></div>
<p id="description">등록된 Google 계정으로 로그인하세요.</p>
<div id="google"></div><p id="message" role="status"></p>
<a id="retry" href="" hidden>다시 시도</a> <a id="back" href="/admin" hidden>관리자 페이지로 돌아가기</a>
</article></main>
<script>
const setup=__SETUP__,byId=id=>document.getElementById(id);
byId('setup').hidden=byId('back').hidden=!setup;
byId('description').hidden=setup;
async function api(action,body){
  const response=await fetch('/api/admin/google/'+action,{method:'POST',headers:{'Content-Type':'application/json'},cache:'no-store',body:JSON.stringify(body)});
  const data=await response.json();
  if(!response.ok)throw Error(data.error||'인증에 실패했습니다.');
  return data;
}
function fail(error){
  byId('message').textContent=error.message||'Google 로그인에 연결하지 못했습니다.';
  byId('google').replaceChildren();byId('retry').hidden=false;
}
function destination(){
  const params=new URLSearchParams(location.search);
  const next=params.get('next')||params.get('return_to');
  try{
    const url=new URL(next||document.referrer||'/admin',location.origin);
    if(url.origin===location.origin&&!url.username&&!url.password&&
        (url.pathname==='/admin/dot'||url.pathname==='/poc'||url.pathname.startsWith('/poc/'))){
      if(!url.hash&&location.hash)url.hash=location.hash;
      return url.href;
    }
  }catch{}
  return '/admin'+location.hash;
}
const target=destination();
function resume(){
  if(new URL(target,location.origin).href===location.href)location.reload();
  else location.replace(target);
}
async function hasSession(){
  const response=await fetch('/api/admin/session',{credentials:'same-origin',cache:'no-store'});
  if(response.status===401)return false;
  if(!response.ok)throw Error('관리자 세션을 확인하지 못했습니다.');
  return (await response.json()).authenticated===true;
}
async function complete(result){
  try{
    byId('message').textContent='Google 계정을 확인하고 있습니다.';
    await api('complete',{credential:result.credential});
    if(!await hasSession())throw Error('로그인 쿠키가 저장되지 않았습니다. 이 사이트의 쿠키를 허용하고 다시 시도하세요.');
    resume();
  }catch(error){fail(error)}
}
async function start(){
  const form=byId('setupForm');
  form.hidden=true;
  byId('message').textContent='Google 로그인 준비 중…';
  try{
    const options=await api('start',{client_id:byId('client').value.trim()});
    await new Promise((resolve,reject)=>{
      const script=document.createElement('script');
      script.src='https://accounts.google.com/gsi/client';
      script.onload=resolve;script.onerror=()=>reject(Error('Google 로그인 버튼을 불러올 수 없습니다.'));
      document.head.append(script);
    });
    google.accounts.id.initialize({...options,callback:complete,auto_select:false,ux_mode:'popup'});
    google.accounts.id.renderButton(byId('google'),{type:'standard',theme:'outline',size:'large',locale:'ko'});
    byId('message').textContent='';
    setTimeout(()=>fail(Error('로그인 요청이 만료되었습니다. 다시 시도하세요.')),600000);
  }catch(error){fail(error)}
}
if(setup)byId('setupForm').onsubmit=e=>{e.preventDefault();start()};
else hasSession().then(active=>active?resume():start()).catch(fail);
</script></body></html>"""


SETUP_LOGIN_FORM = r"""<form class="login-card" id="loginForm"><span class="kicker">ADMINISTRATOR</span><h1>관리자 로그인</h1><p>방문 통계와 향후 홈페이지 설정을 관리하는 전용 화면입니다.</p><label class="field">관리자 암호<input id="password" type="password" autocomplete="current-password" required autofocus></label><button class="primary" id="loginButton" type="submit">로그인</button><div class="message" id="loginMessage" role="alert"></div></form>"""
SETUP_LOGIN_SCRIPT = r"""loginForm.addEventListener('submit',async event=>{event.preventDefault();loginMessage.textContent='확인 중...';loginButton.disabled=true;try{await request('/api/admin/login',{method:'POST',body:JSON.stringify({password:passwordInput.value})});passwordInput.value='';location.replace('/admin')}catch(error){showLogin(error.message)}finally{loginButton.disabled=false}});"""
SETUP_NOTICE = r"""<section id="googleSetup" class="panel daily-access">
      <div><h2>Google 관리자 로그인 연결</h2><small>본인 계정을 확인하면 기존 암호 로그인이 종료됩니다.</small></div>
      <a href="/admin/google" class="secondary">Google 계정 연결 ↗</a>
    </section>"""


def dashboard_html(setup):
    return (ADMIN_HTML
            .replace('__LOGIN_FORM__', SETUP_LOGIN_FORM if setup else '세션 확인 중…')
            .replace('__LOGIN_SUBMIT__', SETUP_LOGIN_SCRIPT if setup else '')
            .replace('__GOOGLE_SETUP__', SETUP_NOTICE if setup else ''))
