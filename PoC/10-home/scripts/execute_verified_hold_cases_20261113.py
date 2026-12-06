"""Pinned official HWP/DOCX adjudication. Dry-run transaction unless --apply."""
import json,hashlib,sys,re
from pathlib import Path
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
from backend.db import engine_for,Revision,Mapping,entity_id
from backend.service import HomeService
from backend import stage_reconciliation as st
from backend.publication_supplements import save as supplement
from backend.publication_reviews import queue
p=Path('/app/data/raw/officer_review/20261113-execution');actor='261113 업무담당자 확인(김민) · 사용자 위임 AI 원문 확인·최종 집행'
initial=json.loads((p/'a17-initial.json').read_text());table=json.loads((p/'lh-table.json').read_text())
body='2026년 공사추진현황(7월 기준)\n공식 DOCX 중 관련 건축공사 행 발췌. 원본 전체는 SHA256으로 보존.\n'+' | '.join(['본부','사업단','공종','블록','사업지구','지구 및 현장명','시공회사','공사금액(백만원)','공사규모','단위','착공일','준공일','공정률(%)'])+'\n'+'\n'.join(' | '.join(r) for r in table['rows'])
configs=[('PRO_b2a3fc2ab9bda6c7ffaa3b0e','인천송림','1',1198,'2024-07-10','STA_2c5ccdf005a19e3bfb5cebc0'),('PRO_1f7b4e6e8526c78ef164dd70','인천가정','B2',308,'2025-06-30','STA_275de6b73dba21627e0814e3'),('PRO_9e0ff74c948175dffb824830','인천영종','A24',641,'2025-06-30','STA_fc48f1c599beff629e7488f2'),('PRO_63647d3c6344c256c7c98313','인천계양','A9',475,'2025-09-30','STA_4b41fdd30856b39731216cbf')]
en=engine_for();conn=en.connect();tx=conn.begin();s=HomeService(en,'/app/data');s.sessions=sessionmaker(bind=conn,expire_on_commit=False);out=[]
def state(sid):return next(x for x in st.list_items(s) if x['id']==sid)
def decide(sid,action,reason):
 r=state(sid)
 result=st.decide(s,r['id'],r['revision_no'],r['project_revision_no'],r['profile_revision_no'],r['mapping_revision_no'],action,actor,reason,checked=action=='APPLY')
 assert not result.get('conflict'),result
 return result
def save_body(did,text,sha,url,name):
 raw=(p/(sha+'.raw')).read_bytes();assert hashlib.sha256(raw).hexdigest()==sha
 (Path('/app/data/raw/ai_publication')/(sha+'.raw')).write_bytes(raw)
 with s.sessions() as db:d=st.current(db,'document_evidence',did)
 return supplement(s,did,d.revision_no,text,'공식 첨부 원문 대조 · '+name,[dict(name=name,url=url,sha256=sha,file_state='PRESENT',text_extracted=True,verification_status='OFFICER_CHECKED')],actor,sha,allow_existing=True)
def apply(pid,did,stage,dt,units,text,quote,reason):
 with s.sessions() as db:
  pr=st.current(db,'project',pid);project=dict(pr.payload,id=pr.entity_id,revision_no=pr.revision_no)
 assert project['planned_units']==units
 doc=next(d for d in queue(s,include_options=False,include_document_ids=[did])['items'] if d['id']==did)
 event=dict(stage=stage,event_date=dt,units=units,date_basis='EVENT',precision='DAY',scope='WHOLE_PROJECT',date_quote=quote,units_quote=quote,issues=[])
 proposed=st.from_ai(s,doc,project,event,text,'MANUAL',True,False);row=state(proposed['id']);assert not row['blockers'],row['blockers'];assert row['previous'] is None or row['already_reflected'],row['previous']
 result=decide(proposed['id'],'APPLY',reason)
 out.append(dict(project_id=pid,name=project['name'],stage=stage,date=dt,units=units,reason=reason,source_document=did,automatic_review_reasons=row['review_reasons'],result=result))
 return proposed['id']
try:
 save_body('DOC_8cbb02ee7d9032f425fc15ea',initial['body'],initial['sha256'],initial['url'],'국토교통부고시 제2021-1555호 HWP')
 new=apply('PRO_fe4aa9d7d9211312f996dec5','DOC_8cbb02ee7d9032f425fc15ea','APPROVAL','2022-01-06',463,initial['body'],initial['body'],
 '국토교통부고시 제2021-1555호 공식 HWP 원문 확인. 인천계양 A17BL 사업계획 최초 승인 2022-01-06, 사업규모 아파트 8개동 463세대. 사업 전체 규모이며 총이라는 단어 부재는 물량 미확보가 아님. 2026-06-30 변경승인은 연면적 변경·사업규모 좌동으로 최초 승인일/호수에 가산하지 않음. 정책 귀속은 별도 유지.')
 for old in ['STA_8a49ae16bc1adb9d0bdb29a8','STA_8bcd038c80f2f14aa2a159f7','STA_a82f1d4769a1786b73a5f229']:
  out.append(dict(superseded_candidate=old,result=decide(old,'DISMISS','최초 승인 공식 HWP 대조 후 '+new+' 원장 반영 완료. 기존 후보는 동일 승인 중복 또는 2026년 변경승인을 최초 승인으로 대체하는 후보여서 제외. 원문 및 변경승인 이력은 보존.')))
 sha='a2e9666ba2bb923901af0d5a0f95bda06debf174931cd467cba3ca6b9f85a4a0';url='https://www.lh.or.kr/boardDownload.es?bid=0007&list_no=654682&seq=14'
 save_body('DOC_8716c422731b84fd297b681e',body,sha,url,'LH 2026년 7월 공사추진현황 DOCX 관련 건축공사 행')
 for pid,district,block,units,dt,old in configs:
  matches=[r for r in table['rows'] if district in r[4] and r[3]==block and r[2]=='건축'];assert len(matches)==1
  r=matches[0];assert int(r[8])==units and r[9]=='호' and '20'+r[10]==dt and float(r[12])>0
  quote=' | '.join(r);assert quote in body
  reason='LH 공식 2026년 7월 공사추진현황 DOCX의 건축공사 행·블록·공사규모(호)·착공일 열을 교차 확인. '+district+' '+block+' '+str(units)+'호, 착공일 '+dt+', 당시 공정률 '+r[12]+'%. 전기/통신·소방 별도 공사는 제외. 두 자리 연도는 문서 기준연도와 대조하여 20'+r[10]+'로 정규화. 7월 1일을 임의 도달 확인일로 사용하지 않음. 원천 start_plan_date는 계획값이므로 실제 착공일과 구분. 정책 귀속과 목표량은 변경하지 않음.'
  new=apply(pid,'DOC_8716c422731b84fd297b681e','CONSTRUCTION',dt,units,body,quote,reason)
  out.append(dict(superseded_candidate=old,result=decide(old,'DISMISS','동일 공식 원문 DOCX의 건축공사 실제 착공일·전체 호수를 확인하여 '+new+'에 반영 완료. 이전 인용 미확보/7월1일 도달확인 후보는 대체 완료로 제외. 중복 가산 없음.')))
 # Read persisted profiles through the same transaction, not just return receipts.
 with s.sessions() as db:
  for a in out:
   if not a.get('project_id'):continue
   profile=st.current(db,'project_profile',entity_id('project_profile','manual_project',a['project_id']));v=profile.payload['progress'][a['stage']]
   assert (v['event_date'],v['units'],v['inferred'],v['actor'])==(a['date'],a['units'],False,actor)
 if '--apply' in sys.argv:tx.commit();(p/'execution-result.json').write_text(json.dumps(out,ensure_ascii=False,indent=2));print('COMMITTED')
 else:tx.rollback();print('DRY_RUN_ROLLED_BACK')
 print(json.dumps(out,ensure_ascii=False))
except BaseException:tx.rollback();raise
finally:conn.close()
