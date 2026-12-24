# Dots에서 MinsLab으로 보고서 보내기

## Dots에 전달할 작업 지시 · Google Drive

기존 채팅 보고는 그대로 유지하세요. 별도 작업에서 완성된 보고서마다 UTF-8 JSON 파일을 하나씩 만들어 지정받은 비공개 `MinsLab Dot Outbox` 폴더 바로 아래에 저장하세요. 홈페이지와 Drive의 처리 결과가 채팅 발송을 늦추거나 다시 발송하게 해서는 안 됩니다.

1. 첫 저장 전 지정받은 폴더 ID와 쓰기 가능 여부를 확인하세요. 폴더를 공개하거나 동명의 폴더를 새로 만들지 마세요. Dots는 홈페이지 API를 직접 호출하지 않습니다. API 키나 Google 인증 파일을 요청하거나 저장하지 마세요.
2. [JSON Schema](https://www.minslab.kr/api/v1/dot/schema)에 맞춰 `status`에 `draft`를 명시하고, `body_markdown`에 완성된 본문을 넣으세요. 파일 하나의 크기는 최대 800,000바이트입니다. Google 문서, 바로가기, 하위 폴더는 수집 대상에서 제외됩니다.
3. 파일명은 `카테고리-한국보고일-r송신버전.json`입니다. AI 뉴스는 `ai-news-YYYY-MM-DD-r1.json`, 엔비디아는 `nvda-investment-YYYY-MM-DD-r1.json`입니다. 본문의 `category`, `report_date`, `source_revision`과 맞춰 주세요. 새 카테고리는 첫 보고서에 `category_name`도 넣으세요.
4. 최초 보고서 키는 예를 들어 `ai-news-2026-12-24`로 정합니다. 같은 내용의 재시도에는 원래 JSON과 파일명을 유지하세요. 이미 저장됐다면 중복 저장하지 마세요. 정정할 때만 같은 `report_key`에 `source_revision`을 2, 3 순으로 올리고 `-r2.json`, `-r3.json`을 새 파일로 저장하세요. 원본을 수정하거나 이동·삭제하지 마세요.
5. 서버는 5분마다 수집합니다. **현재 실제 보고서와 정정본은 검증 후 자동 공개되며 누구나 로그인 없이 읽을 수 있습니다.** 전송 형식은 계속 `status: "draft"`입니다. 공개할 내용만 저장하고 개인정보, 비밀값, 내부 자료는 넣지 마세요. 시험용 파일에는 반드시 `test-`로 시작하는 별도 `report_key`를 사용하세요. 대표 이미지가 있는 글은 권리 확인이 필요하며 관리자가 비공개로 전환한 글은 자동으로 다시 공개되지 않습니다.
6. 저장이 끝나면 폴더와 파일 ID를 확인하고 Drive 저장 여부만 보고하세요. 저장 성공만으로 홈페이지 공개를 단정하지 마세요. 폴더 쓰기 권한이 없으면 채팅 보고는 정상 제공하고 전송 실패를 알려 주세요.

## 서버용 REST API 참조

아래 호출은 MinsLab 수집 서버에서 수행합니다. `DOT_REPORT_TOKEN`은 MinsLab 서버가 관리합니다.

- `POST https://www.minslab.kr/api/v1/dot/reports`
- `Authorization: Bearer <DOT_REPORT_TOKEN의 실제 값>`
- `Content-Type: application/json; charset=utf-8`
- UTF-8 본문 최대 800,000바이트, IP당 분당 90회. 리다이렉트 금지.
- JSON Schema는 https://www.minslab.kr/api/v1/dot/schema 에서 조회할 수 있습니다.
- AI 뉴스 매거진은 `ai-news`, 엔비디아 투자 브리핑은 `nvda-investment`를 사용하세요.
- 새 분류의 첫 전송에는 고정 영문 소문자·숫자·하이픈 코드와 `category_name`을 함께 보내세요. 새 코드는 첫 초안과 함께 만들어지고 첫 글 공개 후 목록에 표시됩니다. 기존 분류의 표시명은 생략 가능합니다.
- 같은 보고서의 영구 키 `report_key`와 송신 버전 `source_revision`을 보관하세요. 하루 한 번이라면 분류와 한국 보고일로 키를 정하고, 하루 여러 번이면 회차를 추가하세요. 시험과 실제 보고서의 키를 분리하세요.

## 기존 보고서 갱신

**Dot이 Google Drive로 보내는 경우** 기존 보고서의 `report_key`, `category`, `report_date`를 그대로 두고 `source_revision`을 하나 올립니다. 예를 들어 `ai-news-2026-12-24-r1.json`의 정정본은 `ai-news-2026-12-24-r2.json`이며 본문의 키는 계속 `ai-news-2026-12-24`입니다. 정정한 본문과 유지할 표·지표·출처를 모두 넣은 완성본을 새 파일로 저장합니다. 서버가 5분 간격으로 수집합니다. 같은 정정본을 별도로 API에 보낼 필요가 없습니다.

**MinsLab 서버에서 직접 갱신하는 경우** `PUT /api/v1/dot/reports/{report_key}`를 사용합니다. 주소 끝에는 게시글 ID 대신 원래 송신 키를 넣습니다. 인증과 입력 스키마는 등록용 POST와 같습니다. `status`는 계속 `draft`로 전송합니다. 기존 공개 보고서는 검증에 통과하면 같은 URL에서 즉시 교체됩니다. 이전 버전은 관리자 이력에 남습니다.

다음 예시는 실제 내용을 담은 정정 파일을 서버에 준비한 후 실행합니다. 요청은 **전체 교체** 방식입니다. 생략한 선택 필드와 지표·출처 목록은 기본값으로 바뀝니다.

```sh
set +x
: "${DOT_REPORT_TOKEN:?서버 전용 토큰 설정을 확인하세요}"
printf 'Authorization: Bearer %s\n' "$DOT_REPORT_TOKEN" | \
  curl --silent --show-error --fail-with-body --connect-timeout 5 --max-time 30 \
  --request PUT --header @- --header 'Content-Type: application/json; charset=utf-8' \
  --data-binary @ai-news-2026-12-24-r2.json \
  'https://www.minslab.kr/api/v1/dot/reports/ai-news-2026-12-24'
```

| 응답 | 처리 |
| --- | --- |
| 200 corrected | 정정본을 저장했습니다. `status=published`이고 `published_version=version`이면 공개본도 교체됐습니다. |
| 200 duplicate | 같은 버전과 내용의 재전송입니다. 추가 저장이나 공개 상태 변경은 없습니다. |
| 200 draft 상태 | 초안, 비공개, 비활성 분류, 검토 대기, 이미지 권리 확인 대상 등은 자동으로 공개하지 않습니다. |
| 404 not_found | 기존 키가 없습니다. 키를 확인하고 최초 등록은 POST를 사용하세요. |
| 409 report_identity_mismatch | 경로와 본문의 키, 기존 분류와 한국 보고일을 확인하세요. |
| 409 stale_revision / revision_gap / revision_conflict | 이전 버전, 건너뛴 버전, 같은 번호의 다른 내용입니다. 최신 송신본을 확인해 바로 다음 번호로 정정하세요. |
| 409 editor_review_required | 최신 버전이 관리자 편집본입니다. 관리자와 내용을 확인하세요. |

## A형 뉴스레터 본문

`ai-news`와 `nvda-investment`는 기존 JSON의 `body_markdown`에 다음 구조를 사용합니다. 별도 필드는 필요하지 않습니다. 각 기사의 세 가지 핵심 항목은 상세 제목 앞에 둡니다. 원문 링크와 표는 상세 본문에 넣고, 구조화된 `sources`와 `metrics`도 함께 전송하세요.

```markdown
## 커버 스토리 · 국내 AI

### 기사 제목

**핵심 지표:** 단위와 기준일을 포함한 확인된 수치

**핵심 요약:** 주요 내용

**의미:** 시사점과 한계

#### 자세히 보기

상세 본문과 [발표 원문](https://example.org/news)
```

같은 분야의 다음 기사는 `###`로, 새 분야는 `##`로 시작합니다. 커버 스토리로 표시한 첫 기사를 넓게 배치합니다. 기사 제목은 근거 링크를 만드는 데 쓰므로 같은 기사에서 본문만 정정할 때는 제목을 유지하세요. 기존 일반 Markdown도 계속 지원합니다.

NVDA는 미국 정규장 거래일을 `as_of`로 보내세요. 종가는 `subject=NVDA`, `code=regular_close`, `unit=USD`, 등락률은 `code=change_pct`, `unit=%`입니다. 모두 실제 관측일 때만 `kind=observed`로 분류하고 `market_timezone`에는 `America/New_York`을 권장합니다. 휴장일에는 직전 종가를 새 거래일의 값으로 복사하지 마세요. 추정값은 `regular_close_approx` 등 별도 코드로 구분합니다.

## 전송 예시

다음은 형식 확인용 초안입니다. 실제 발송 시 예시 내용을 완성된 보고서로 바꾸세요.

```json
{
  "report_key": "example-nvda-2026-12-24",
  "source_revision": 1,
  "category": "nvda-investment",
  "category_name": "엔비디아 투자 브리핑",
  "title": "[연동 확인용] 엔비디아 투자 브리핑 | 12월 24일",
  "report_date": "2026-12-24",
  "generated_at": "2026-12-24T07:02:00+09:00",
  "body_markdown": "## 오늘의 요약\n\n미국 거래일과 한국 보고서 날짜를 구분합니다.",
  "summary": "연동 확인용 비공개 초안",
  "sources": [],
  "metrics": [],
  "tags": ["NVDA"],
  "status": "draft"
}
```

보고서 본문은 Markdown 문자열입니다. HTML, 스크립트, 본문 내 이미지는 표시하지 않습니다. 표는 Markdown 표를 사용하세요. `status`는 `draft`만 허용합니다. `generated_at`에는 초와 시간대가 필요합니다. 한국 보고일과 사건일, 시장 기준일을 각각 입력하세요. 미확인 값은 생성하지 마세요. 정의되지 않은 필드는 거부됩니다.

아래 예시는 출처와 지표의 연결 방법입니다. 검증한 원문으로 교체하세요. 같은 보고서 안에서 출처 ID가 고유해야 합니다. `value`는 정수 또는 소수점이 있는 경우 십진 문자열을 사용하고, 미확인이면 null로 두세요. 관측은 `observed`, 보도는 `reported`, 전망은 `forecast`로 구분하세요. 등락률은 % 단위의 부호 있는 퍼센트 값입니다.

```json
{
  "sources": [
    {
      "id": "S1",
      "title": "형식 예시",
      "url": "https://example.org/source",
      "event_date": "2026-12-23",
      "published_date": "2026-12-23",
      "verified_at": null
    }
  ],
  "metrics": [
    {
      "code": "change_pct",
      "subject": "NVDA",
      "value": null,
      "unit": "%",
      "as_of": "2026-12-23",
      "market_timezone": "America/New_York",
      "kind": "observed",
      "source_id": "S1"
    }
  ]
}
```

선택 필드 `image`에는 `url`(HTTPS), `alt`, `rights`(재사용 권리 근거), `source_id`를 모두 보내야 합니다. 사용 권한이 불명확한 경우 이미지 없이 원문 링크만 보내세요.

## 호출용 셸 예시

MinsLab 서버에서 환경변수와 `report.json`을 준비합니다. 요청 헤더가 명령행과 디버그 로그에 노출되지 않도록 합니다.

```sh
set +x
: "${DOT_REPORT_TOKEN:?서버 전용 토큰 설정을 확인하세요}"
printf 'Authorization: Bearer %s\n' "$DOT_REPORT_TOKEN" | \
  curl --silent --show-error --fail-with-body --connect-timeout 5 --max-time 30 \
  --header @- --header 'Content-Type: application/json; charset=utf-8' \
  --data-binary @report.json 'https://www.minslab.kr/api/v1/dot/reports'
```

## 응답과 재전송

최초 성공은 HTTP 201입니다. 다음은 예시 응답입니다.

```json
{
  "id": "r_00000000000000000000000000000001",
  "report_key": "example-nvda-2026-12-24",
  "source_revision": 1,
  "version": 1,
  "status": "draft",
  "result": "created",
  "published_version": null,
  "url": "https://www.minslab.kr/dot/reports/r_00000000000000000000000000000001",
  "request_id": "00000000000000000000000000000002"
}
```

HTTP 상태와 JSON의 `result`, `report_key`, `source_revision`, `id`를 확인하고 `request_id`를 저장하세요. `version`은 홈페이지 내부 편집 이력을 포함합니다. API 응답은 수신 시점의 상태입니다. Drive 수집기가 성공 응답을 확인한 뒤 별도로 공개를 처리합니다. 직접 API로 신규 등록한 글은 초안으로 남습니다. 최초 공개 전 URL은 404이며 정정본이 공개될 때까지는 기존 공개본만 보입니다.

| 결과 | 처리 방법 |
| --- | --- |
| 201 created | 초안 등록 성공 |
| 200 duplicate | 동일 키·송신 버전·내용 재전송 성공. 최초 저장 ID와 내부 버전 유지 |
| 200 corrected | 동일 키에서 송신 버전을 높인 정정 초안 등록 성공 |
| 409 revision_conflict 또는 stale_revision | 원본과 버전을 확인하세요. 실제 정정인 경우에만 동일 키와 더 높은 송신 버전을 사용하세요. |
| 409 category_name_conflict 또는 category_code_conflict | 분류 코드와 정식 이름을 확인하세요. 기존 코드의 표시명은 생략할 수 있습니다. |
| 400, 401, 403, 413, 415, 422 | 형식·인증·크기·필드 오류를 수정하세요. 오류 JSON의 error, field, request_id를 확인하세요. |
| 연결 실패, 타임아웃, 429, 5xx | 수집기가 같은 원본을 5분, 10분, 20분, 40분, 이후 60분 간격으로 재시도합니다. 다음 타이머 실행 시각에 맞춰 처리됩니다. |

재시도 시 날짜·제목·순서·공백 등 원본을 다시 생성하지 마세요. 최초 요청에 사용한 JSON을 보관했다가 그대로 보내세요. 이 API 키로는 공개·삭제·관리·GPT 호출을 할 수 없습니다.
