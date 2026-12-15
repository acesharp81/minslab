# 업무 데이터와 MCP 호출 규약 초안

구현 전 합의할 최소 규약이다. 아래 JSON은 같은 가상 사례의 서로 다른 시점이다. 실제 실행 결과가 아니다. 표시명은 한국어, 내부 식별자는 표시명과 분리한다. 파일 참조는 현재 작업 안에서만 유효하다.

## 1. 서식과 위치

이 시험의 중괄호 서식은 다음 세 줄이다. 줄마다 다른 문단이다. ‘개최계획’과 사선 양쪽 공백은 고정한다.

```text
{행사명} 개최계획
○ (명칭) {행사명}
○ (일시/장소) {행사일시} / {행사장소}
```

```json
{
  "template_id": "event",
  "version": 1,
  "file_ref": "tpl-01",
  "fields": [
    {"id":"name","label":"행사명","key":"event.name","required":true,"instruction":"연도를 포함한 공식 행사명을 기재"},
    {"id":"date","label":"행사일시","key":"event.date","required":true,"instruction":"확인된 개최일을 기재"},
    {"id":"place","label":"행사장소","key":"event.place","required":true,"instruction":"확인한 시설명과 회의실을 기재"}
  ],
  "bindings": [
    {"field_id":"name","block":"s0/p0","range":[0,5],"expect":"{행사명}"},
    {"field_id":"name","block":"s0/p1","range":[7,12],"expect":"{행사명}"},
    {"field_id":"date","block":"s0/p2","range":[10,16],"expect":"{행사일시}"},
    {"field_id":"place","block":"s0/p2","range":[19,25],"expect":"{행사장소}"}
  ]
}
```

문자 범위는 정규화하지 않은 표시 문자열의 유니코드 코드 포인트 기준으로 시작 포함, 끝 제외다. 브라우저 선택값의 UTF-16 단위는 변환한다. 예시의 block은 가상 경로다. 실제 문서는 섹션·표·셀·문단의 경로, 문맥, 대상 버전 해시를 추가한다.

## 2. 확인한 사실과 배포용 서식의 결합

아래는 가상 업무자료 B의 두 문단이다.

```text
행사명은 2027년 정책실험 워크숍이다. 개최일은 2027. 4. 9.로 확정했다.
개최 장소는 가상연수원 2회의실이다.
```

```json
{
  "job_id":"demo-01",
  "project_id":"policy-lab",
  "template_id":"event",
  "version":1,
  "facts":[
    {"id":"f1","key":"event.name","value":"2027년 정책실험 워크숍","source":"src-01","block":"s0/p0","quote":"2027년 정책실험 워크숍"},
    {"id":"f2","key":"event.date","value":"2027. 4. 9.","source":"src-01","block":"s0/p0","quote":"2027. 4. 9."},
    {"id":"f3","key":"event.place","value":"가상연수원 2회의실","source":"src-01","block":"s0/p1","quote":"가상연수원 2회의실"}
  ],
  "snapshot_id":"review-01",
  "confirmed_by":"reviewer-demo",
  "confirmed_values":{"name":"f1","date":"f2","place":"f3"}
}
```

실행 시에는 담당자가 검토한 뒤 서버가 확정본 참조를 만든다. 위 예시는 단독 생성 시험에서만 미리 주입할 수 있다. 클라이언트가 보내는 확정 표시나 검토자 문자열을 실제 승인으로 인정하지 않는다. 직접 입력은 근거·사유·확인자를 기록하고 자동 추출과 구별한다.

## 3. 상태와 규칙

| 대상 | 상태 및 처리 |
|---|---|
| 서식 | 초안 → 위치·조건 검토 → 출력 시험 → 발행. 이전 버전으로 작업 중이면 묵시적으로 교체하지 않는다. |
| 항목 | 미확인·후보·상충 → 검토 → 확정. 근거·값·조건 변경 시 영향 항목은 재검토. |
| 필수값 | 누락·충돌·미확정·길이 위반이 남으면 최종본 생성 거부. 선택값은 서식에 정의한 빈칸 정책 적용. |
| 표현 | 원천 사실 ID와 버전, 조건 버전, 출력 변수를 저장한다. 문구를 바꿔도 원천 사실은 그대로 둔다. |

## 4. MCP에서 노출할 업무 단위

처음부터 별도 서버 여러 개를 만들 필요는 없다. 단독 실행과 화면에서 검증한 업무 함수에 어댑터를 붙인다. 도구 이름은 초안이며 변경 시 호출 예시와 시험도 함께 바꾼다.

| 제공 시점 | 도구 | 주요 입력 → 출력 |
|---|---|---|
| 실증 필수 | template_get | 서식 ID·버전 → 허용된 항목과 작성 조건 |
| 실증 필수 | metadata_extract | 작업·자료 참조·항목 → 후보와 근거, 누락·상충 |
| 실증 필수 | metadata_validate | 작업·서식 버전·검토본 → 위반 목록과 필드 ID |
| 실증 필수 | document_generate | 작업·서식 버전·확정본 참조 → 결과 파일 참조와 검사 결과 |
| 확장 | template_analyze | 원본 참조·용도 → 위치와 조건 후보 |
| 확장 | expression_compose | 사실·규칙 버전 → 작성 문구 후보 |

### document_generate의 도구 인자와 반환 예

```json
{"job_id":"demo-01","template_id":"event","version":1,"snapshot_id":"review-01"}
```

```json
{"ok":true,"file_ref":"out-01","field_count":3,"binding_count":4,"unresolved":[]}
```

```json
{"ok":false,"code":"REVIEW_REQUIRED","fields":["place"],"message":"행사장소 근거를 확인해 주세요."}
```

권한 없음은 ACCESS_DENIED, 버전 불일치는 VERSION_MISMATCH, 위치 모호는 AMBIGUOUS_BINDING, 조건 위반은 INVALID_VALUE, 출력 검증 실패는 OUTPUT_INVALID로 구분한다. 실패 응답에는 최종본 파일 참조를 넣지 않는다. 동일한 확정본 재출력은 AI를 재호출하지 않는다.
