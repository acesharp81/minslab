"""Evidence-scoped policy references. Never writes membership or performance facts."""
import re
from urllib.parse import urlparse
from sqlalchemy import select
from .db import Revision, Mapping, Audit, upsert_revision

KIND = 'project_policy_relation'
SOURCE = 'policy_reference_review'
LABELS = {'A': '지구 연관 · 블록 귀속 확인 필요', 'B': '공공택지 정책수단 관련',
          'C': '정비사업 정책수단 관련', 'D': '개별 정책 귀속 근거 미확보'}


def evidence_context(project):
    url = project.get('evidence_url') or ''
    intro = urlparse(url).hostname in ('data.go.kr', 'www.data.go.kr') and '/openapi.do' in url
    return dict(source_object_id=project.get('source_object_id'),
                source_reference_id=project.get('source_reference_id'),
                source_reference_revision=project.get('source_reference_revision'),
                address=project.get('address'), district=project.get('district'), block=project.get('block'),
                source_start_plan_date=project.get('start_plan_date'),
                source_start_actual_date=project.get('start_actual_date'),
                evidence_status='PER_PROJECT_EVIDENCE_MISSING' if intro else 'SOURCE_REVIEW_REQUIRED',
                evidence_note=('사업별 공개 URL 미확보 · 원시 레코드 ID는 별도 대조' if intro else '원천자료 확인과 정책 귀속 승인은 별도'))


def validate_reference(payload):
    if payload.get('relation_type') != 'POLICY_REFERENCE':
        raise ValueError('관련성 참고 전용 기록입니다')
    if payload.get('category') not in LABELS or payload.get('relation_level') not in ('DISTRICT','BLOCK','PROJECT','THEMATIC'):
        raise ValueError('관련성 분류를 확인하세요')
    if payload.get('inclusion_in_97_supply_target') is not False or any(payload.get(k) is not None for k in ('credited_housing_units','credited_start_date','approved_by','approved_at')):
        raise ValueError('참고 관계로 정책 실적을 승인할 수 없습니다')
    if payload.get('relation_status') not in ('CANDIDATE','NO_EVIDENCE'):
        raise ValueError('대상 확정은 별도 귀속 심사가 필요합니다')
    if not re.fullmatch(r'[a-f0-9]{64}', payload.get('report_sha256','')) or not payload.get('actor') or not payload.get('reason'):
        raise ValueError('검토 원문 해시와 검토자·사유가 필요합니다')


def save_reference(service, payload):
    validate_reference(payload)
    if payload['policy_id'] not in {p['policy_id'] for p in service.mapping_policies()}:
        raise ValueError('실제 정책대장에 없는 정책입니다')
    pid=payload['project_id'];key=f"{pid}:{payload['policy_id']}:{payload['report_sha256']}"
    with service.sessions.begin() as db:
        project=db.scalar(select(Revision).where(Revision.entity_id==pid,Revision.kind=='project',Revision.superseded_at.is_(None)).with_for_update())
        mapping=db.scalar(select(Mapping).where(Mapping.project_id==pid).with_for_update())
        if project is None or mapping is None:raise KeyError(pid)
        if project.payload_hash!=payload['project_sha256'] or mapping.revision_no!=payload['mapping_revision_no']:
            raise ValueError('사업 또는 연결 판본이 변경되었습니다. 다시 대조하세요')
        record,change=upsert_revision(db,KIND,SOURCE,key,payload,'policy-reference-review')
        if change!='unchanged':
            db.add(Audit(entity_id=pid,action='POLICY_REFERENCE_REVIEW',before={},after=dict(payload,relation_id=record.entity_id)))
        return dict(id=record.entity_id,revision_no=record.revision_no,change=change)


def policy_named(policy_id, policy_name, quote):
    """Recognize explicit official policy aliases, never mere housing vocabulary."""
    compact=re.sub(r'\s+', '', quote)
    if re.sub(r'\s+', '', policy_name) in compact:
        return True
    if policy_id=='POL_2025_0907' and re.search(r'2025[.년]9[.월]7',compact) and '주택공급확대방안' in compact:
        return True
    aliases={'POL_2025_0907':r'9[·.ㆍ･]7(?:대책|주택공급|정책)',
             'POL_2026_0813':r'8[·.ㆍ･]13(?:대책|주택|정책)'}
    return bool(policy_id in aliases and re.search(aliases[policy_id],compact))


def save_verified(service, *, project_id, policy_id, program_id, document_id,
                  source_revision_no, quote, body, actor, reason,
                  link_kind='POLICY_APPLIED', report_sha256=None):
    """Audited secondary relation. Does not reparent a project or credit a KPI."""
    import hashlib
    from .db import ProgramMapping, now
    from .source_authority import authority
    if link_kind not in ('POLICY_APPLIED','POLICY_RELATED') or not actor.strip() or not reason.strip():
        raise ValueError('관련성 유형·담당자·사유가 필요합니다')
    if not quote.strip() or quote not in body:
        raise ValueError('정확한 원문 인용이 필요합니다')
    policies={p['policy_id']:p for p in service.mapping_policies()}
    if policy_id not in policies:
        raise ValueError('등록되지 않은 정책입니다')
    if link_kind=='POLICY_APPLIED' and not policy_named(policy_id,policies[policy_id]['name'],quote):
        raise ValueError('개별 적용은 해당 정책을 명시한 공식 원문이 필요합니다')
    with service.sessions.begin() as db:
        project=db.scalar(select(Revision).where(Revision.kind=='project',Revision.entity_id==project_id,Revision.superseded_at.is_(None)).with_for_update())
        mapping=db.scalar(select(Mapping).where(Mapping.project_id==project_id).with_for_update())
        doc=db.scalar(select(Revision).where(Revision.kind=='document_evidence',Revision.entity_id==document_id,Revision.superseded_at.is_(None)).with_for_update())
        program=db.get(ProgramMapping,program_id)
        if not project or not mapping or not doc or doc.revision_no!=source_revision_no:
            raise ValueError('사업·원문 판본이 변경되었거나 없습니다')
        if not program or program.policy_id!=policy_id or program.status!='CONFIRMED':
            raise ValueError('해당 정책의 확정 프로그램을 선택하세요')
        if link_kind=='POLICY_RELATED':
            families=[(r'도심.*복합',r'도심(?:공공주택|주택)?복합'),(r'공공택지|공공주택|신도시',r'공공(?:택지|주택지구)|신도시'),
                      (r'매입임대',r'신축매입임대'),(r'민간임대',r'공공지원민간임대'),(r'정비|재건축',r'정비사업|재개발|재건축'),
                      (r'유휴|학교용지',r'유휴부지|학교용지|학교부지')]
            name=re.sub(r'\s+','',program.name);text=re.sub(r'\s+','',quote)
            if not any(re.search(a,name) and re.search(b,text) for a,b in families):
                raise ValueError('개별 사업 인용과 정책 프로그램 수단의 대응 근거가 필요합니다')
        if authority(doc.payload.get('evidence_url',''))!='OFFICIAL':
            raise ValueError('공식 원문만 검증 관계의 근거로 사용할 수 있습니다')
        bodies=[doc.payload.get(k) for k in ('text','full_text','body_text','content_text')]
        from .db import entity_id
        for kind,source in [('publication_supplement','publication_manual'),('ai_publication_analysis','ai_publication')]:
            r=db.scalar(select(Revision).where(Revision.entity_id==entity_id(kind,source,document_id),Revision.superseded_at.is_(None)))
            if r and r.payload.get('source_revision_no')==source_revision_no:bodies.append(r.payload.get('body_text'))
        if body not in bodies:raise ValueError('저장된 현재 원문과 대조한 본문이 다릅니다')
        value=dict(project_id=project_id,policy_id=policy_id,program_id=program_id,program_name=program.name,
            relation_type='VERIFIED_POLICY_RELATION',link_kind=link_kind,relation_status='VERIFIED',
            category='개별 적용' if link_kind=='POLICY_APPLIED' else '정책수단 관련',
            label='공식 근거 확인 · 실적 승인 별도',relation_level='PROJECT',policy_mechanism=program.name,
            reason=reason,actor=actor,source_url=doc.payload['evidence_url'],evidence_source_id=document_id,
            source_revision=source_revision_no,source_hash=doc.payload_hash,evidence_quote=quote,
            body_sha256=hashlib.sha256(body.encode()).hexdigest(),report_sha256=report_sha256,
            project_sha256=project.payload_hash,mapping_revision_no=mapping.revision_no,
            primary_policy=mapping.policy_id,metric_owner_policy=None,metric_eligible=False,
            inclusion_in_97_supply_target=False,credited_housing_units=None,credited_start_date=None,
            decision_basis='OFFICIAL_PROJECT_SOURCE',verification_scope='POLICY_PROGRAM_PROJECT_RELATION',
            decision_authority='DELEGATED_OFFICER',base_date=now().date().isoformat(),
            next_action='실제 단계 사건·시점·범위는 별도 실적 심사. 주된 정책 귀속은 유지합니다.')
        key=f'{project_id}:{policy_id}:{program_id}:{document_id}:{link_kind}'
        record,change=upsert_revision(db,KIND,SOURCE,key,value,'verified-policy-relation')
        if change!='unchanged':db.add(Audit(entity_id=project_id,action='POLICY_RELATION_VERIFIED',before={},after=dict(value,relation_id=record.entity_id)))
        return dict(id=record.entity_id,revision_no=record.revision_no,change=change,metric_eligible=False)
