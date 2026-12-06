"""Review the user-supplied 409-target report against pinned source/decision history.
Run with an archived folder; dry-run is default. --apply uses the normal review
and supplement APIs in one transaction, preserving project/metric state.
"""
import argparse,csv,io,json,hashlib,re
from collections import Counter,defaultdict
from pathlib import Path
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
from backend.db import engine_for,Revision,Mapping,ProgramMapping,entity_id,now
from backend.service import HomeService
from backend.publication_reviews import save as decide,queue
from backend.publication_supplements import save as save_body
from backend.hold_review import save as save_note
from backend.hold_evidence_integrity import sha,quote_check,exported_text
from backend.publication_evidence import safe_value,text_quality
from backend.publication_review_export import cell
from backend.source_authority import authority
from backend.stage_reconciliation import reference
REPORT='EVIDENCE_REVIEW_20261112'
ACTOR='261113 업무담당자 확인(김민) · 사용자 위임 AI 교차검토'
PROTECTED=['project','project_profile','goal','policy','policy_profile','stage_evidence','stage_proposal','execution_schedule']

def read_csv(path):return list(csv.DictReader(io.StringIO(path.read_text().lstrip('\ufeff'))))
def write_csv(path,rows):
 if not rows:return
 keys=list(dict.fromkeys(k for r in rows for k in r))
 with path.open('w',encoding='utf-8-sig',newline='') as f:
  w=csv.DictWriter(f,fieldnames=keys);w.writeheader()
  for r in rows:w.writerow({k:cell(json.dumps(safe_value(v),ensure_ascii=False,default=str) if isinstance(v,(dict,list)) else v) for k,v in r.items()})
def protected(s):
 with s.sessions() as db:
  values=list(db.execute(select(Revision.kind,Revision.entity_id,Revision.revision_no,Revision.payload_hash).where(Revision.kind.in_(PROTECTED),Revision.superseded_at.is_(None)).order_by(Revision.kind,Revision.entity_id)))
  mappings=[{c.name:getattr(r,c.name) for c in m.__table__.columns} for m in (Mapping,ProgramMapping) for r in db.scalars(select(m).order_by(m.id))]
 return sha(json.dumps([list(map(list,values)),mappings],sort_keys=True,default=str))

def run(folder,apply=False):
 p=Path(folder);targets=json.loads((p/'targets.json').read_text());assert len(targets)==len({r['id'] for r in targets})==409
 original={r['대상ID']:r for r in read_csv(p/'before.csv')};previous={r['대상ID']:r for r in read_csv(p/'previous-before.csv')}
 oldq={r['id']:r for r in json.loads((p/'queue.json').read_text())['items']};oldst={r['id']:r for r in json.loads((p/'stages.json').read_text())}
 roles=json.loads((p/'officer.json').read_text())+json.loads((p/'collection.json').read_text())
 history=[json.loads(l) for l in (p/'revisions.jsonl').open()];current={r['id']:r for r in history if not r['superseded_at']}
 audit=json.loads((p/'audit.json').read_text());by_entity=defaultdict(list)
 for e in audit:by_entity[e['entity_id']].append(e)
 captures=[json.loads(f.read_text()) for f in (p/'fetch').glob('*.json')];captured={tid:r for r in captures for tid in r['target_ids']}
 actions=json.loads((p/'actions.json').read_text());actionmap={a['id']:a for a in actions}
 ids={r['id'] for r in targets};gone=set(previous)-ids;new=ids-set(previous);assert len(gone)==70 and len(new)==44
 report_hash=hashlib.sha256((p/'original-report.txt').read_bytes()).hexdigest()
 engine=engine_for();conn=engine.connect();tx=conn.begin();s=HomeService(engine,'/app/data');s.sessions=sessionmaker(bind=conn,expire_on_commit=False)
 out=p/('results' if apply else 'preflight');out.mkdir(exist_ok=True)
 try:
  before=protected(s)
  with s.sessions() as db:
   existing={r.entity_id:r for r in db.scalars(select(Revision).where(Revision.entity_id.in_(ids|{x['source_ref']['id'] for x in oldst.values()}),Revision.superseded_at.is_(None)))}
   for t in targets:
    expected=current[t['id']];actual=existing[t['id']]
    assert actual.payload_hash==expected['hash'],('source changed',t['id'])
  recovered=[];capture_saves={};recovery_documents={}
  for target in targets:
   tid=target['id'];capture=captured.get(tid)
   if not capture or capture['status']!='RECOVERED' or authority(capture['url'])!='OFFICIAL':continue
   ref=oldst[tid]['source_ref'] if tid.startswith('STA_') else dict(kind='document_evidence',id=tid)
   if ref['kind']=='evidence_bridge':
    bridge=existing.get(ref['id'])
    if not bridge or bridge.payload_hash!=ref.get('hash'):continue
    did=bridge.payload.get('source_entity_id')
    if not str(did).startswith('DOC_'):continue
    with s.sessions() as db:
     doc=db.scalar(select(Revision).where(Revision.entity_id==did,Revision.kind=='document_evidence',Revision.superseded_at.is_(None)))
    if doc:existing[did]=doc
   elif ref['kind']=='document_evidence':
    did=ref['id'];doc=existing.get(did)
   else:continue
   if not doc:continue
   from backend.ai_collection_fetch import canonical
   if canonical(doc.payload.get('evidence_url',''))!=canonical(capture['url']):continue
   recovery_documents[tid]=did
   if did in capture_saves:continue
   raw_hash=capture['metadata']['sha256'];artifact=Path('/app/data/raw/ai_publication')/(raw_hash+'.raw')
   assert artifact.is_file() and hashlib.sha256(artifact.read_bytes()).hexdigest()==raw_hash
   if apply:
    saved=save_body(s,did,doc.revision_no,capture['body'],'11월 12일 보류 검토 후 11월 13일 공식 원문 재수집 · '+capture['metadata'].get('body_source','HTML')+' · 상세 URL: '+capture['metadata']['url']+' · 사건·일자·호수 승인은 별도',capture['metadata'].get('attachments',[]),ACTOR,raw_hash,allow_existing=True)
   else:saved=dict(id=entity_id('publication_supplement','publication_manual',did),revision_no=None)
   capture_saves[did]=saved;recovered.append(dict(document_id=did,source_revision_no=doc.revision_no,**saved))
  print('recovered documents',len(recovered),flush=True)
  changed=[]
  for action in actions:
   did=action['id'];d=oldq[did];r=original[did]
   assert action['quote'] in r['수집본문']
   pkg=json.loads(r['증빙패키지_JSON']);assert pkg['exported_body_sha256']==sha(r['수집본문'])
   # Pin both the discovery and evidence body used for this explicit decision.
   with s.sessions() as db:
    for entry in pkg['evidence_registry']:
     ref=entry['requested_ref'];row=db.scalar(select(Revision).where(Revision.entity_id==ref['id'],Revision.superseded_at.is_(None)))
     assert row and row.payload_hash==ref['hash'],('decision evidence changed',did,ref['id'])
   assert d['status'] in ('HOLD','REVIEW'),('already decided',did,d['status'])
   reason=ACTOR+' · '+action['reason']+' · 저장 원문 직접 대조 인용: '+action['quote']+' · 원본 의견서 SHA256 '+report_hash
   result=decide(s,did,d['source_revision_no'],d['review_revision_no'],action['status'],'UNASSIGNED',action['project_ids'],[],ACTOR,reason,True) if apply else {}
   assert not result.get('conflict'),('concurrent review',did)
   changed.append(dict(document_id=did,before=d['status'],after=action['status'],reason=reason,result=result))
  print('business decisions',len(changed),flush=True)
  diff=[]
  for tid in sorted(gone|new):
   st=oldst.get(tid);doc=oldq.get(tid);review_id=entity_id('publication_review','publication_review',tid) if doc else tid
   chain=[r for r in history if r['id']==review_id]
   rr=[{k:r.get(k) for k in ('role','state','stage','reason','verdict','run_id','created')} for r in roles if r['subject']==tid]
   status=st['status'] if st else doc['status'] if doc else 'NOT_FOUND'
   cause='EXECUTION_ERROR_EXCLUDED_BY_OLD_HOLD_FILTER' if tid in gone and st and any(r.get('state')=='ERROR' for r in rr) else 'REGISTRATION_WAIT_RESTORED' if tid in gone and status=='REGISTRATION_REQUIRED' else 'EXCLUDED_WITH_REVIEW' if tid in gone and status=='EXCLUDED' else 'NEW_IN_REPORT' if tid in new else 'REQUIRES_TRACE'
   diff.append(dict(target_id=tid,change='LEFT_REPORT' if tid in gone else 'ENTERED_REPORT',old_state=previous.get(tid,{}).get('현재업무상태',''),current_state=status,exit_reason=cause,
    decision_event_id=[e['id'] for e in by_entity[review_id]],history=[dict(revision_id=r['revision_id'],revision_no=r['revision_no'],recorded_at=r['recorded_at'],status=r['payload'].get('status'),actor=r['payload'].get('actor'),reason=r['payload'].get('reason')) for r in chain],
    agent_records=rr,approved_metric_id=(st or {}).get('applied_profile_revision'),stage_event_id=(st or {}).get('applied_evidence_id'),evidence_ref=(st or {}).get('source_ref'),deleted=False if tid in existing or tid in current else None))
  qrows=[];notes=[];stage_rows=[];business_rows=[]
  for t in targets:
   tid=t['id'];old=original.get(tid,{});pkg=json.loads(old.get('증빙패키지_JSON') or '{}');capture=captured.get(tid)
   findings=[]
   for n,q in enumerate(pkg.get('quote_checks',[])):
    if q['status']!='NOT_FOUND':continue
    matches=[]
    # Check archived body versions for this document only, never cross-document text.
    for r in history:
     if r['payload'].get('document_id')==tid and r['kind'] in ('publication_supplement','ai_publication_analysis'):
      body=exported_text(r['payload'].get('body_text',''));qc=quote_check(body,q['quote'])
      if qc['anchor']:matches.append(dict(ref={k:r[k] for k in ('id','kind','revision_no','hash')},body_sha256=sha(body),anchor=qc['anchor'],status=qc['status']))
    classification='OTHER_SAVED_BODY' if matches or q.get('other_agent_body_matches') else 'UNRESOLVED_NONVERBATIM_OR_UNAVAILABLE_VERSION'
    qrows.append(dict(target_id=tid,quote_index=n,quote=q['quote'],source_revision=old.get('원문판본'),current_body_sha256=pkg.get('exported_body_sha256'),cause=classification,
      saved_matches=matches,package_alternatives=q.get('other_agent_body_matches',[]),correction=matches[0]['anchor']['matched_text'] if matches else '',
      action='대체 판본과 동일 사건 확인 전 인용 승인 금지' if matches else '기존 인용을 증거로 채택하지 않음 · 원문/첨부 확보 후 정확 인용으로 재분석',verified=False))
   missing_quotes=sum(r['target_id']==tid for r in qrows)
   if missing_quotes:findings.append(f'현재 본문 인용 재현 실패 {missing_quotes}개 · 정밀 원문 대조 전 승격하지 않음')
   if capture:findings.append('공개 원문 재조회: '+capture['status']+' · '+capture.get('error',capture.get('metadata',{}).get('body_source','HTML')))
   with s.sessions() as db:
    target=db.scalar(select(Revision).where(Revision.entity_id==tid,Revision.superseded_at.is_(None)))
    refs=[reference(target)]
    if tid in actionmap:
     review=db.scalar(select(Revision).where(Revision.entity_id==entity_id('publication_review','publication_review',tid),Revision.superseded_at.is_(None)))
     if review:refs.append(reference(review))
   if t['kind']=='STAGE':
    st=oldst[tid];sr=st['source_ref'];src=existing.get(sr['id'])
    if src:refs.append(reference(src))
    saved=capture_saves.get(recovery_documents.get(tid,sr['id']))
    if saved and apply:
     with s.sessions() as db:refs.append(reference(db.scalar(select(Revision).where(Revision.entity_id==saved['id'],Revision.superseded_at.is_(None)))))
    registry_status='PINNED_REVISION_MATCHED' if src and src.revision_no==sr.get('revision_no') and src.payload_hash==sr.get('hash') else 'CURRENT_DIFFERS_OR_MISSING'
    findings.append('기존 후보 참조 '+registry_status+' · 자료 복구와 실적 승인은 구분')
    stage_rows.append(dict(target_id=tid,project_id=st['project_id'],stage=st['stage'],source_ref=sr,reference_status=registry_status,url=st['url'],
     resolved_url=(capture or {}).get('metadata',{}).get('url'),capture_status=(capture or {}).get('status','NOT_ATTEMPTED'),attempts=(capture or {}).get('attempts',0),
     failure=(capture or {}).get('error',''),body_sha256=sha((capture or {}).get('body','')),raw_sha256=(capture or {}).get('metadata',{}).get('sha256'),supplement=saved,
     stored_proposed=st['proposed'],stored_quotes=st['quotes'],status=st['status'],auto_eligible=st['auto_eligible'],approved_this_review=False,
     unresolved='복구 본문에서 해당 사건의 실제 일자·전체 물량·사업 동일성 재검증 필요',same_project_stage_candidates=[r['id'] for r in oldst.values() if r['project_id']==st['project_id'] and r['stage']==st['stage']]))
   else:
    d=oldq[tid];decision=d.get('decision') or {};action=actionmap.get(tid);recommendation=re.search(r'\*\*독립 권고 유형:\*\* (.*)',t['opinion']);rec=recommendation[1] if recommendation else ''
    findings.append('업무 결론: '+(action['status']+' · '+action['reason'] if action else d['status']+' · 기존 판단 및 미확정 조건 유지'))
    ids2=action['project_ids'] if action else decision.get('project_ids',[])
    business_rows.append(dict(document_id=tid,title=d['title'],url=d['evidence_url'],source_revision=d['source_revision_no'],source_hash=d['source_hash'],
     project_ids=ids2,block_ids=[current.get(i,{}).get('payload',{}).get('block') for i in ids2],notice_id=current.get(tid,{}).get('payload',{}).get('notice_no') or current.get(tid,{}).get('payload',{}).get('announcement_no',''),
     event_group=pkg.get('event_group') or (json.loads(old.get('분석결과_JSON') or '{}')).get('event_group',''),
     current_state=action['status'] if action else d['status'],review_recommendation=rec,body_quality=text_quality(old.get('수집본문',''),d['title']),
     evidence_refs=[e['requested_ref'] for e in pkg.get('evidence_registry',[])],policy_id=decision.get('policy_id'),policy_related='REFERENCE_ONLY' if '정책' in rec else 'NOT_DETERMINED',policy_performance_attributed='NOT_ESTABLISHED_BY_THIS_REVIEW',
     inventory_scope='EXISTING_STOCK_NOT_NEW_CONSTRUCTION' if '공가' in t['opinion'] or '기존재고' in rec else 'REQUIRES_EVENT_SCOPE_CHECK',
     quantities='전체720=임대240+공공분양480; 합산 증가 없음' if tid=='DOC_d4b44661456b40904352e042' else '4+1+2+14=21 기존 재고 매각' if tid=='DOC_f8232f0120db28222376c0e9' else '',metric_added=0))
   reasons=[]
   if missing_quotes:reasons.append('원문 인용 재현 실패')
   if capture and capture['status']=='RECOVERED':reasons.append('복구 본문과 이전 AI 분석 동기화 필요')
   if t['kind']=='STAGE':reasons.append('단계 실적의 법적 사건·물량 범위 재검증 필요')
   next_action=re.search(r'\*\*(?:권고조치|후속 검증):\*\* (.*)',t['opinion'])
   note=dict(subject=tid,kind=t['kind'],report_id=REPORT,report_sha256=report_hash,actor=ACTOR,
    recommendation=t['opinion'][:4500],findings=findings or ['원문·업무상태·기존 판단 대조 완료'],outcome='업무 처리 및 근거 재점검',next_action=next_action[1] if next_action else '정확 원문·사업 동일성·사건 범위 대조',
    refs=list({(r['kind'],r['id']):r for r in refs}.values()),evidence_revalidation_required=bool(reasons),revalidation_reasons=reasons,
    business_approval=tid in actionmap and actionmap[tid]['status']=='APPROVED',metric_approval=False,review_scope='USER_ASSISTED_OFFICER_REVIEW',external_independent_verification=False,
    collection_check=dict(status=capture['status'],error=capture.get('error'),resolved_url=capture.get('metadata',{}).get('url')) if capture else {})
   if apply:save_note(s,note)
   notes.append(note)
  assert len(qrows)==88 and len({r['target_id'] for r in qrows})==54
  assert protected(s)==before,'unexpected metric/project/mapping change'
  summary=dict(report_targets=len(targets),documents=len(business_rows),stages=len(stage_rows),original_report_csv_attached=False,
   snapshot_export_rows=len(original),target_export_hash_mismatch=sum(sha(original[i]['수집본문'])!=json.loads(original[i]['증빙패키지_JSON'])['exported_body_sha256'] for i in ids if i in original),
   targets_found_in_snapshot=len(ids&set(original)),gone=len(gone),new=len(new),exit_reasons=dict(Counter(r['exit_reason'] for r in diff if r['change']=='LEFT_REPORT')),
   capture_status=dict(Counter(r['status'] for r in captures)),recovered_documents=len(recovered),stage_recovery=dict(Counter(r['capture_status'] for r in stage_rows)),
   quote_failures=len(qrows),quote_targets=len({r['target_id'] for r in qrows}),quote_causes=dict(Counter(r['cause'] for r in qrows)),
   business_changes=dict(Counter(a['after'] for a in changed)),annotations=len(notes) if apply else 0,metric_added=0,protected_sha256=before,applied=apply)
  for name,rows in [('hold_diff_20261109_20261112',diff),('stage_research_resolution',stage_rows),('quote_recheck',qrows),('business_event_mapping',business_rows),('business_decisions',changed),('review_all_409',notes)]:write_csv(out/(name+'.csv'),rows)
  reg18=json.loads((p/'previous-changed18.json').read_text());write_csv(out/'registration_wait_18.csv',[dict(document_id=i,status=oldq[i]['status'],decision=oldq[i]['decision'],events=by_entity[entity_id('publication_review','publication_review',i)]) for i in reg18])
  (out/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2));(out/'notes.json').write_text(json.dumps(notes,ensure_ascii=False))
  if apply:tx.commit()
  else:tx.rollback()
  print(json.dumps(summary,ensure_ascii=False),flush=True)
 except BaseException:tx.rollback();raise
 finally:conn.close()

if __name__=='__main__':
 a=argparse.ArgumentParser();a.add_argument('folder');a.add_argument('--apply',action='store_true');v=a.parse_args();run(v.folder,v.apply)
