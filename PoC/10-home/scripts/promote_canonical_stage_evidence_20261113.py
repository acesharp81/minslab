import json,sys,copy
from pathlib import Path
from sqlalchemy.orm import sessionmaker
from sqlalchemy import select
from backend.db import engine_for,Revision,Mapping,entity_id
from backend.service import HomeService
from backend import stage_reconciliation as st
from backend.publication_supplements import load
from backend.publication_reviews import queue
from backend.evidence_bridge import match_key
p=Path('/app/data/raw/officer_review/20261113-execution');actor='261113 업무담당자 확인(김민) · 사용자 위임 AI 대표 사업 원장 대조'
items=[('PRO_9ac25f1509bc7f37adddafd1','PRO_1f7b4e6e8526c78ef164dd70',308,'2025-06-30','B2'),('PRO_3f8c1fea26831aa04fcfdcb7','PRO_9e0ff74c948175dffb824830',641,'2025-06-30','A24'),('PRO_421fe0f0243dd68b11f2712c','PRO_63647d3c6344c256c7c98313',317,'2025-09-30','A9')]
en=engine_for();cn=en.connect();tx=cn.begin();s=HomeService(en,'/app/data');s.sessions=sessionmaker(bind=cn,expire_on_commit=False);result=[]
try:
 did='DOC_8716c422731b84fd297b681e';sp=load(s,[did])[did];body=sp['body_text'];doc=next(d for d in queue(s,include_options=False,include_document_ids=[did])['items'] if d['id']==did)
 for pid,sourceid,units,dt,block in items:
  with s.sessions() as db:
   pr=st.current(db,'project',pid);src=st.current(db,'project',sourceid);m=db.scalar(select(Mapping).where(Mapping.project_id==pid));profile=st.current(db,'project_profile',entity_id('project_profile','manual_project',pid));old=copy.deepcopy(profile.payload.get('progress',{}).get('CONSTRUCTION')) if profile else None
   assert m.status=='CONFIRMED' and m.policy_id=='POL_2025_0907';assert match_key(pr.payload)==match_key(src.payload)
   assert pr.payload['planned_units']==units;assert old is None or old.get('inferred'),old
   project=dict(pr.payload,id=pid,revision_no=pr.revision_no)
   proof=st.current(db,'document_evidence','DOC_ea0933409dbba622a1a6b767') if block=='A9' else None
   if proof:
    assert proof.payload['verification_status']=='SOURCE_CONTENT_CHECKED' and proof.payload['planned_units']==475 and proof.payload['offered_units']==317 and proof.payload['block']=='A9'
    scope_ref=st.reference(proof)
  row=next(line for line in body.splitlines() if (' | '+block+' | ') in line and ' | 건축 | ' in line and ('인천계양' if block=='A9' else '인천영종' if block=='A24' else '인천가정') in line)
  assert (' | '+str(src.payload['planned_units'])+' | 호 | ') in row
  reason='기존 정책 CONFIRMED 대표 사업과 RELEASED 공정 원천을 시도·지구·블록·물량 및 2026-10-19 승인 연결 이력으로 재대조. RELEASED는 중복 집계 방지이며 정책 미귀속 사업이라는 뜻이 아님. 공식 LH 7월 DOCX 건축공사 행의 착공일 '+dt+' 확인. 기존 추정 착공값을 실제 확인 근거로 승격; 정책·프로그램·목표·누계 가산 없음.'
  if block=='A9':reason+=' 전체 건축 475호 중 현재 정책 대표 사업은 공공분양 317호. LH 원문 공고 0000061083의 공급정보(325+105+45=475, 금회217+70+30=317)와 확인된 동일 블록 포함관계를 대조하여 공공분양 범위 317호만 적용. 158호는 이번 집계범위 확장 대상 아님.'
  proposal=st.from_ai(s,doc,project,dict(stage='CONSTRUCTION',event_date=dt,units=units,date_basis='EVENT',precision='DAY',scope='WHOLE_PROJECT',date_quote=row,units_quote=row,issues=[]),body,'MANUAL',True,False)
  if block=='A9':
   with s.sessions() as db:payload=copy.deepcopy(st.current(db,'stage_proposal',proposal['id']).payload)
   for k in ['fingerprint','created_at','status']:payload.pop(k,None)
   payload['related_refs'].append(scope_ref);payload['scope_reason']=reason;proposal=st.propose(s,payload)
  fresh=next(r for r in st.list_items(s) if r['id']==proposal['id']);assert not fresh['blockers'],fresh['blockers']
  saved=st.decide(s,fresh['id'],fresh['revision_no'],fresh['project_revision_no'],fresh['profile_revision_no'],fresh['mapping_revision_no'],'APPLY',actor,reason,checked=True)
  assert not saved.get('conflict');result.append(dict(project_id=pid,name=project['name'],source_id=sourceid,units=units,date=dt,before=old,result=saved,reason=reason))
 if '--apply' in sys.argv:tx.commit();(p/'canonical-execution.json').write_text(json.dumps(result,ensure_ascii=False,indent=2));print('COMMITTED')
 else:tx.rollback();print('DRY_RUN_ROLLED_BACK')
 print(json.dumps([dict(name=r['name'],units=r['units'],result=r['result']) for r in result],ensure_ascii=False))
except BaseException:tx.rollback();raise
finally:cn.close()
