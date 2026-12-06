from unittest.mock import patch
import pytest
from sqlalchemy import select
from test_ai_collection import env
from backend.db import Revision,Mapping,ProgramMapping,upsert_revision
from backend.project_policy_relations import save_verified,policy_named


def test_explicit_alias_does_not_infer_policy_from_similar_program():
 assert policy_named('POL_2025_0907','주택공급 확대방안','이 지구에 9·7대책에 따른 통합공모를 적용한다')
 assert not policy_named('POL_2025_0907','주택공급 확대방안','8.13대책에 포함된 학교용지 개발')
 assert not policy_named('POL_2025_0907','주택공급 확대방안','공공택지 공급 확대를 추진한다')


def test_secondary_policy_preserves_primary_and_never_credits_units(env):
 s,store,did,pid=env
 body='면목 사업에 9·7대책의 통합공모가 적용된다.'
 with s.sessions.begin() as db:
  m=db.scalar(select(Mapping));m.policy_id='POL_2026_0813'
  db.add(ProgramMapping(id='urban',name='도심복합',seed_policy_id='POL_2025_0907',policy_id='POL_2025_0907',status='CONFIRMED',basis='정책 원문',evidence_url='https://www.molit.go.kr/p'))
  upsert_revision(db,'publication_supplement','publication_manual',did,dict(source_revision_no=1,body_text=body),'test')
 args=dict(project_id=pid,policy_id='POL_2025_0907',program_id='urban',document_id=did,source_revision_no=1,quote=body,body=body,actor='검증',reason='정책 적용 사실 확인')
 with patch.object(s,'mapping_policies',return_value=[dict(policy_id='POL_2025_0907',name='주택공급 확대방안')]):
  r=save_verified(s,**args)
  assert save_verified(s,**args)['change']=='unchanged'
  with pytest.raises(ValueError,match='판본'):save_verified(s,**dict(args,source_revision_no=2))
  with pytest.raises(ValueError,match='원문'):save_verified(s,**dict(args,quote='원문에 없는 주장'))
  with pytest.raises(ValueError,match='프로그램'):save_verified(s,**dict(args,program_id='unknown'))
 with s.sessions() as db:
  assert db.scalar(select(Mapping)).policy_id=='POL_2026_0813'
  assert db.scalar(select(Revision).where(Revision.kind=='project_profile')) is None
  rel=db.scalar(select(Revision).where(Revision.entity_id==r['id'])).payload
  assert rel['metric_eligible'] is False and rel['credited_housing_units'] is None


def test_unassigned_project_metadata_can_be_completed_without_policy_or_actuals(env):
 from backend import project_profile
 s,store,did,pid=env
 with patch.object(s,'projects',return_value=[dict(id=pid,source_values=dict(name='면목',planned_units=100))]):
  r=project_profile.save(s,pid,0,1,dict(overview='공식 계획 대조',planned_units=110),'검증','독립 사업 정보 갱신')
  assert not r.get('conflict')
  with pytest.raises(ValueError,match='단계·실적'):
   project_profile.save(s,pid,1,1,{},'검증','정책 범위 밖 실적은 금지',progress={'CONSTRUCTION':dict(event_date='2026-01-01',units=110)})
 with s.sessions() as db:assert db.scalar(select(Mapping)).policy_id=='UNASSIGNED'


def test_program_confirmation_synchronizes_previously_unassigned_policy(env):
 s,store,did,pid=env
 with s.sessions.begin() as db:
  db.add(ProgramMapping(id='urban',name='도심복합',seed_policy_id='POL_2025_0907',policy_id='POL_2025_0907',status='CONFIRMED',basis='정책 원문',evidence_url='https://www.molit.go.kr/p'))
 result=s.confirm_project_program(pid,'urban',1,'CONFIRMED','사업별 공식 근거 확인','https://www.molit.go.kr/p')
 assert result['policy_id']=='POL_2025_0907' and result['program_id']=='urban'
 with s.sessions() as db:assert db.scalar(select(Mapping)).policy_id=='POL_2025_0907'


def test_undated_document_link_retains_unknown_publication_day_and_safe_reference_date(env):
 from backend.publication_reviews import queue,save
 s,store,did,pid=env
 with s.sessions.begin() as db:
  doc=db.scalar(select(Revision).where(Revision.entity_id==did));doc.payload=dict(doc.payload,source_date=None)
 d=queue(s)['items'][0]
 save(s,did,1,0,'APPROVED','UNASSIGNED',[pid],[],'검증','발행일 미상 공식 본문과 사업 확인',True)
 bridges=s.rows('evidence_bridge')
 assert len(bridges)==1 and bridges[0]['base_date_basis']=='REVIEW_DATE_SOURCE_UNDATED'
 assert bridges[0]['facts']==[]
 assert queue(s)['items'][0]['source_date'] is None
