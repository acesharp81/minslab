import json,time,hashlib
from pathlib import Path
from backend.service import HomeService
from backend.db import engine_for
from backend.publication_reviews import queue,save
from backend.ai_collection_store import Store
from backend.ai_agents_store import record
from backend.officer_campaign import verify_document,persist
s=HomeService(engine_for(),'/app/data');store=Store('/app/data');did='DOC_734a618c7ff3c2ec53a62f89';actor='261113 업무담당자 확인(김민) · 사용자 위임 AI 원문 확인·최종 집행'
doc=next(d for d in queue(s,include_options=False)['items'] if d['id']==did)
reason='본문 전체 확인 및 외부 검토 D083 대조. 인천·전국 민간아파트 평균 분양가격과 월간 지역 합계 통계 기사이다. 기사에 등장하는 단지는 가격 상승 사례이며 해당 단지별 전체 호수·실제 공급 공고일을 증명하지 않는다. 지역 합계를 개별 사업에 배분하지 않고 개별 사업 실적·연결 심사 대상에서 제외한다. 원문은 시장통계 참고자료로 보존한다. 이전 SCHEMA 오류는 사업 판단이 아니므로 이번 담당자 판단으로 종결.'
result=save(s,did,doc['source_revision_no'],doc['review_revision_no'],'EXCLUDED',None,[],[],actor,reason,True);assert not result.get('conflict')
docs={d['id']:d for d in queue(s,include_options=False)['items']};verified=verify_document(s,did,None,docs);assert verified['verdict']=='NO'
record(store,'officer',did,hashlib.sha256(reason.encode()).hexdigest(),'officer-direct-20261113','DONE',verdict='NO',stage='OFFICER_DIRECT_REVIEW',title=doc['title'],url=doc['evidence_url'],model=None,actor=actor,origin='USER_DELEGATED_DIRECT_REVIEW',reason=reason,source_revision_no=doc['source_revision_no'],review_revision_no=result['revision_no'],effects=[dict(kind='DOCUMENT',document_id=did,status='EXCLUDED',project_ids=[])],missing_evidence=[],action='원문 확인 후 시장통계 참고자료로 분류 · 개별 사업 연결/실적 대상 제외')
with store.db(True) as db:
 row=db.execute('SELECT payload FROM officer_campaigns ORDER BY created DESC LIMIT 1').fetchone();p=json.loads(row[0]);assert p['results'][did]['verdict']=='ERROR';p['results'][did]=verified;summary=persist(db,p)
store.event('officer-direct-20261113','DIRECT_OFFICER_DECISION',document_id=did,verdict='NO',actor=actor,business_revision_no=result['revision_no'],reason=reason)
p=Path('/app/data/raw/officer_review/20261113-execution');(p/'resolved-error.json').write_text(json.dumps({'decision':result,'verification':verified,'campaign':summary},ensure_ascii=False,indent=2));print(json.dumps({'status':result['status'],'campaign':summary},ensure_ascii=False))
