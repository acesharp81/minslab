# ChatGPT Dot 운영 및 검증 기록

2026년 12월 24일 KST 기준

- [보고서 목록](https://www.minslab.kr/dot) · [인사이트](https://www.minslab.kr/dot#analysis) · [관리](https://www.minslab.kr/admin/dot)
- Dots에 전달할 자료는 [전송 안내](https://www.minslab.kr/dot/integration)와 [JSON Schema](https://www.minslab.kr/api/v1/dot/schema)다. [문서 원본](dots-api.md)에는 호출 예시와 재시도 규칙이 있다. 이 운영 문서에는 배포 정보가 포함되므로 송신자에게 전달할 필요가 없다.

## Google Drive 첫 연동

1. 관리자로 로그인한 뒤 [Dot · 모델 관리 → Google Drive](https://www.minslab.kr/admin/dot#drive)를 연다. Google Cloud에서 프로젝트를 선택한 뒤 관리자 화면의 **연결 명령 복사**를 누르고 Cloud Shell에서 명령을 한 번 실행한다. 명령은 Drive·IAM API를 활성화하고 전용 서비스 계정을 생성한다. 이 계정에 프로젝트 역할이나 도메인 전체 위임을 부여하지 않는다. 서버에서는 개인키를 보관하고 [공개 인증서만 등록](https://docs.cloud.google.com/iam/docs/keys-upload)한다. 소속 조직이 공개키 등록을 차단하면 조직의 Google Cloud 관리자에게 문의한다.
2. 관리자 화면에서 서비스 계정 주소 또는 프로젝트 ID를 입력하고 **연결 확인 및 저장**을 누른다. 계정 인증이 성공했지만 폴더를 아직 찾을 수 없으면 처음 등록한 프로젝트는 **폴더 공유 대기** 상태로 저장된다. 이 경우 재등록할 필요가 없다. **폴더 링크 복사** 또는 QR 코드로 전용 폴더를 열고 **이메일 복사**로 가져온 주소를 **뷰어**로 추가한다. 일반 액세스는 **제한됨**으로 유지한다. 이 계정에 다른 폴더를 공유하지 않는다. [Drive 읽기 범위](https://developers.google.com/workspace/drive/api/guides/api-specific-auth)는 그 계정이 접근할 수 있는 자료 전체에 적용되므로 전용 계정의 공유 범위 관리가 중요하다. 수집기는 매번 폴더를 조회해 읽기 전용 권한을 확인한 뒤 파일을 받는다. QR 코드는 관리자 인증을 거쳐 서버에서 생성하며 전용 폴더 주소만 담는다.
3. Dot에는 폴더 링크와 ID, JSON 작성 규칙만 전달한다. 기존 채팅 발송은 독립적으로 유지한다. AI 뉴스 매거진에는 `ai-news`, 엔비디아 투자 브리핑에는 `nvda-investment`를 쓴다. 한 보고서당 UTF-8 JSON 하나를 전용 폴더 바로 아래에 저장한다. 첫 자동 수집 후 **Google Drive**의 마지막 정상 조회 시각과 파일별 처리 상태를 확인한다.
4. 현재 운영 설정은 `DOT_DRIVE_AUTO_PUBLISH=1`이다. 수집기가 API 수신 기록과 최신 송신 버전을 대조해 실제 보고서와 정정본을 공개한다. 직접 API 등록과 관리자 편집은 초안으로 남는다. 설정을 0으로 바꾸면 이후 수집분은 검토 후 공개하며 기존 공개 글의 열람 권한은 그대로다.
5. 시험용 키는 `test-`로 시작한다. 이 글은 게시판과 관리자 보고서 목록에서 제외하고 수신 이력만 보존한다. 예시·샘플 키, 시험·비공개 표시가 있는 제목, 대표 이미지가 있는 글은 자동 공개에서 제외한다. 이미지 권리 등 검토를 마친 실제 초안은 **저장본 공개**로 공개한다. 정정본은 공개 시 같은 URL에서 교체된다. **비공개**로 숨긴 글은 재수집이나 정정으로 다시 공개되지 않는다. 분류를 비활성화하면 해당 분류의 공개본이 모두 숨겨지고 재활성화하면 기존 승인본이 다시 노출된다.

기존 Dots 채팅 발송, 외부 스케줄 및 송신 측 재시도 큐는 변경하지 않았다. 홈페이지는 수신자 역할을 한다.

## 수집기 운영

- `minslab-dot-drive.timer`가 매시 00·05·10분 등의 시각에 별도 일회성 서비스를 실행한다. [서비스와 타이머 원본](../deploy/systemd/)을 사용한다. 서버의 `DOT_DRIVE_FOLDER_ID`가 가리키는 폴더에서 직계 파일만 [페이지 단위로 조회](https://developers.google.com/workspace/drive/api/reference/rest/v3/files/list)한다. 바로가기, 하위 폴더와 Google 문서는 제외한다. API 요청 전에 [다운로드](https://developers.google.com/workspace/drive/api/guides/manage-downloads)한 파일과 Drive의 SHA-256을 대조한다.
- 신규 호스트에서만 `.venv/bin/python3 -B dot_drive.py --init-key`로 최초 키를 만든다. `data/dot-drive`는 소유자 전용이고, `private.pem`을 웹이나 Drive로 내보내지 않는다. 공개 인증서 유효기간은 365일이다. 교체 시 새 인증서에 대응하는 별도 계정 연결을 확인한 뒤 이전 계정의 공유와 키를 회수한다. 기존 인증서의 만료 일자는 관리자 화면에서 확인한다.
- 수집 이력은 `data/dot-drive/queue.sqlite3`에 기록한다. 처리 완료한 파일 ID·버전은 재다운로드하지 않는다. 파일이 바뀌거나 다른 파일 ID로 재업로드되면 홈페이지 수신 API에서 동일 키·송신 버전·내용을 대조한다. 수신 성공 뒤 대기 중 원문은 해제되고 원본은 Drive에 남는다. API 호출 직전 기록된 원문은 전송이 중단되더라도 재시도할 때 그대로 사용한다.
- 파일별 실패 이유, 다음 시도 시각, 원문 해시, 게시물 ID와 요청 ID는 Google Drive 탭에서 확인한다. 묶음당 최대 40건을 처리한다. 통신 및 인증 오류는 자동 재시도한다. 잘못된 파일명, 형식, 공개 요청, 동일 버전 내용 충돌은 검토 대상으로 남긴다. 수정 후 필요하면 **다음 수집 때 재시도**를 사용한다. 같은 요청이 중복 처리되어도 홈페이지 공개 상태는 변경되지 않는다.
- `systemctl list-timers minslab-dot-drive.timer`와 `systemctl status minslab-dot-drive.service`로 동작을 확인한다. `waiting`은 서버와 Google 서비스 계정이 아직 연결되지 않은 상태다. 타이머 기동과 폴더 조회 성공을 별도로 관리한다.

**2026년 12월 24일 검증** — 비공개 폴더에 가상 보고일 2000-01-01의 r1, r2를 저장했다. 연결된 Google Drive 앱을 통해 서버로 재다운로드한 두 JSON은 Drive의 SHA-256과 일치했다. 수집기와 운영 HTTPS API를 통한 신규 등록·동일 파일 건너뛰기·강제 재전송·정정이 같은 ID를 유지했다. 이 기록은 관리자 화면에서 수동 연결 시험으로 구분한다.

**운영 연결 완료** — 전용 서비스 계정의 폴더 조회 권한과 편집·추가·공유 권한이 없음을 확인했다. 10시 25분 03초 KST에 5분 타이머가 두 파일을 직접 수집했다. 수동 시험 때와 원문 해시가 일치했고 운영 API는 두 요청 모두 동일 게시글의 기존 버전으로 판정했다. 관리자 화면의 완료 4건은 수동 검증 2건과 정기 수집 2건의 합계다. 원본 파일은 2개, 게시글은 1건, 내부 버전은 2개다. 10시 25분 37초 재조회 때 추가 전송은 없었다. 공개 HTML과 API는 모두 404를 반환했다.

**전체 공개 전환** — 운영 DB 백업 후 Drive 수신 기록과 일치한 AI 뉴스 매거진 29건과 엔비디아 투자 브리핑 9건을 공개했다. 비로그인 목록·SQL 집계가 각각 38건이며 테스트 3건의 HTML과 API는 모두 404였다. 관리 API는 비로그인 요청에 401을 반환했다.

Drive 테스트를 포함한 홈페이지 검사 79개가 통과했다. Google 인증과 API 페이지 순회, 자동 공개와 비공개 유지, 금지된 쓰기 권한, 파일 변경, 잘못된 형식, 영구 저장한 원문 재시도 및 관리자 접근 검사는 `.venv/bin/python3 -B -m unittest tests.test_dot_drive`로 재현한다. 자동 검사는 임시 DB와 모의 Google 응답을 사용한다.

## 모델 관리 및 공용 원장

| 역할 | 최초 연결 | 공용 한도 |
| --- | --- | --- |
| daily_mini | gpt-5.4-mini | 일 1,000만 토큰 |
| daily_main | gpt-5.4 | 일 100만 토큰 |
| light_luna | gpt-6-luna | 월 크레딧 합산 100 USD |
| light_terra | gpt-6.1-terra | 같은 월 크레딧 |
| standard_astra | gpt-6.3-astra | 같은 월 크레딧 |

일일 초기화는 한국시간 09시, 월 갱신은 매월 1일 00시다. 한도 표시는 연결된 서비스의 내부 추정치다. 홈페이지와 Dot의 월 모델은 관리자 전용이다. 기존 PoC7 등과 같은 PostgreSQL 예산을 사용한다. 기존 PoC 내부 모델 선택은 별도로 남아 있다.

**공용 GPT** 탭에서 역할별 모델 ID, 표시명, 백만 토큰당 USD 단가를 바꿀 수 있다. 사용 계정이 바뀐 ID에 접근할 수 있는지 서버가 확인한다. Responses 스트리밍, 표준 단문 요율, 캐시 요율과 일일 무료 적용 여부는 운영자가 사전에 확인한다. 지원되는 동작과 과금 형식이 달라지면 어댑터 변경이 필요하다. 사유와 확인을 입력하고 적용한다. 이전 버전을 불러와 다시 게시하면 새 버전으로 복귀한다. 변경은 홈 채팅과 Dot의 다음 요청부터 적용되며 사용 잔량은 유지된다.

공용 클라이언트는 입력 UTF-8 바이트와 메시지 여유분을 더해 최대 64,000까지 예약하고 초과하면 거절한다. 생성 전에 예약을 만들고 예약 시점 단가로 한 번 정산한다. 사용량이 없으면 미확정으로 처리한다. 캐시 쓰기 시간 구분을 받지 못하면 높은 단가로 보수적으로 계산한다. 서비스 중단으로 남은 대기 기록은 최대 30분 유예 후 미확정 정산을 시도한다. 정산 전송 실패는 60초 주기로 재시도한다. 재시도할 때 생성 호출을 다시 하지 않는다.

## 공용 GPT 잔여량 표시

홈 채팅은 `shared_gpt.quota_summary()`가 반환하는 세 그룹의 잔여량과 다음 갱신 시각을 표시한다. 같은 사이트 내 다른 서비스도 아래 리소스를 한 번씩 포함하면 된다.

```html
<link rel="stylesheet" href="/static/shared-gpt-quota.css">
<script defer src="/static/shared-gpt-quota.js"></script>
<minslab-gpt-quota></minslab-gpt-quota>
```

컴포넌트는 `GET /api/shared/gpt/quotas`에서 `checked_at`, `items[].group / label / unit / remaining / resets_at`을 받는다. `mini`와 `main`은 일일 토큰, `credit`은 Luna·Terra·Astra가 공유하는 월 USD 예산이다. 잔여량은 공용 원장의 예약·미확정분을 차감한 운영 수치다. 조회 실패 또는 만료된 수치를 0으로 표시하지 않는다. 호출 내역, 정책 이력, 인증 정보는 반환하지 않는다.

창에 다시 포커스가 오거나 화면이 보이는 동안 60초마다, 그리고 갱신 시각 직후에 조회한다. 채팅 정산 직후에는 `document.querySelector('minslab-gpt-quota')?.refresh?.()`로 갱신한다. 서버 캐시는 최대 10초이며 홈·Dot 정산 및 정책 변경 시 무효화한다. 한도 승인은 기존 예약 API에서 별도로 처리한다.

## 저장과 배포

- 홈페이지는 `main.py`의 ASGI 앱이다. `dot_web.py`에 공개·관리 경계를 두고, `dot_store.py`가 SQLite WAL에 버전·출처·지표·처리 기록을 한 트랜잭션으로 저장한다. `visible` 뷰는 활성 카테고리의 공개 승인본만 조회한다. Supabase 스키마는 변경하지 않았다.
- `data/dot.sqlite3`은 소유자 전용이다. 운영 중인 DB의 백업에는 SQLite 온라인 백업 API를 사용한다. 초기 백업은 `data/maintenance/dot-20261224/dot-initial.sqlite3`이다. 현재는 단일 서버의 로컬 사본이며 정기 외부 백업은 별도 구성 대상이다.
- Dots 전용 비밀값은 서버 환경변수 `DOT_REPORT_TOKEN` 또는 `data/.dot-report-token`이다. 환경변수 방식에서는 관리 화면의 발급 기능을 잠근다. 내부 전용 인증은 홈, Dot, 관리자마다 분리한다. 각 서비스의 `MINSLAB_GPT_HOME_CHAT`, `MINSLAB_GPT_DOT`, `MINSLAB_GPT_ADMIN` 또는 `data/.minslab-gpt-home_chat`, `data/.minslab-gpt-dot`, `data/.minslab-gpt-admin`을 사용한다. 게이트웨이에는 동일한 프로젝트별 값을 별도 주입한다. `data/gpt-outbox`에는 정산 식별자와 수치만 보관한다.
- 내부 게이트웨이는 `127.0.0.1:18071/internal/v2`다. [정책](../PoC/07-NationalAssembly/backend/app/services/gpt_policy.py), [공용 원장](../PoC/07-NationalAssembly/backend/app/services/shared_budget.py), [게이트웨이](../PoC/07-NationalAssembly/backend/app/openrouter_gateway.py), [마이그레이션 0072](../PoC/07-NationalAssembly/backend/migrations/0072_gpt_policy.sql)를 적용했다. 기존 컨테이너에 코드와 마이그레이션을 반영해 재시작했다. 기본 이미지 자체는 교체하지 않았다. 컨테이너 재생성 전에는 변경된 소스로 게이트웨이 이미지를 빌드하고 전용 키가 있는 데이터 마운트를 유지해야 한다.
- 재배포 후 홈페이지 `/api/home-chat/models`와 `/api/v1/dot/models`에서 다섯 모델을, 관리자 공용 GPT 화면에서 세 예산을 확인한다. 게이트웨이 연결 실패 시 무계량 호출은 차단된다. 보고서 수신·열람과 SQL 전용 조회는 독립적이다.

## A형 기사와 NVDA 차트

`dot_magazine.py`는 원본을 수정하지 않고 Markdown 블록의 위치로 분야와 기사를 구분한다. 홈 채팅 및 인사이트의 근거 발췌와 상세 화면이 동일한 기사 식별자를 사용한다. 링크 조각은 제목과 같은 제목의 등장 순번에 따라 정해진다. 제목 자체를 바꾸면 이전 링크는 기존 보고서 주소로 열린다.

차트는 보고서가 생성됐을 때 마감한 미국 정규장 30거래일을 대상으로 한다. [나스닥 거래 일정](https://www.nasdaq.com/market-activity/stock-market-holiday-schedule)에 맞춰 `holidays`의 XNAS 휴장일과 단축 거래일을 사용하며 미국 동부시간을 적용한다. 임시 휴장 공지가 있으면 달력 패키지 반영 여부를 확인한다. 공개된 엔비디아 브리핑의 관측 수치만 사용한다. 같은 날 같은 수치는 한 번만 표시하며 서로 다른 값은 상충으로 남긴다. 본문에서 수치를 추출하거나 누락일을 보간하지 않는다.

## 분석 범위

현재 목록의 기간·분류·검색어에 맞는 공개본을 전체 SQL로 집계한다. 최근 N일·주·개월·년은 목록 기간과 교집합을 적용한다. 엔비디아 하락률 예시는 수신한 NVDA 관측 지표 `change_pct`만 미국 기준일별로 비교하며 같은 날짜의 상충값은 집계에서 제외한다. 보고서가 없는 거래일에 변동률을 추정하지 않는다.

질문 난이도와 권한에 따라 규칙으로 해석 모델을 고른다. 보고서의 키워드 일치 순으로 3·5·10개를 발췌하며, 모델은 전체 SQL 결과와 해당 발췌만 받는다. 필터 전체 건수와 질문별 고유 사건 수는 구별해야 한다. 이 단계는 임베딩 검색, 본문 전체의 사건 추출·중복 통합, 거래일별 외부 주가 보충, 정책·사업별 전수 분류까지 수행하지 않는다.

## 검증 결과

| 범위 | 확인 결과 |
| --- | --- |
| 운영 HTTPS | 게시판, 전송 안내문, 스키마, 모델 목록 200. 비로그인 관리자 API와 잘못된 수신 인증 401 |
| 비공개 샘플 | AI 뉴스와 엔비디아 각각 201. 동일 재전송 200 duplicate. 동일 버전 변경 409. 엔비디아 v2 정정 200 corrected. 이전 v1 원본 재시도도 최초 v1 반환 |
| 공개 경계 | 운영 시험 직후 공개 목록·카테고리·SQL 건수 0. 두 보고서의 개별 HTML 및 API 404. 테스트 DB에서 공개·수정·재승인·숨김 및 답변 생성 중 비공개 전환 검증 |
| 중복과 전수 집계 | 격리 DB에 동일 요청 12건 동시 전송 시 신규 1건. 공개본 23건에서 발췌 개수 3·5·10으로 변경해도 SQL 모집단 23건 |
| 모델과 원장 | 운영 계정의 다섯 모델 ID 조회 200. PostgreSQL 임시 테이블에서 10회 예약·중복·정산, 월 6건 합산 및 정책 변경 뒤 이전 요율 정산 검증 후 롤백 |
| 화면 | Chromium 1366·390·320px 가로 넘침 없음. 높이 820px와 단문 제목 기준 데스크톱 13행, 모바일 9행. 운영 사이트 메뉴 이동과 로그인 제한 확인 |
| 자동 검사 | 홈페이지 관련 68개, 게이트웨이 12개 통과. 변경 모듈 10개 Ruff 검사 통과. 실제 유료 생성 및 외부 Dots 스케줄 실행은 하지 않음 |

재현 명령은 저장소 루트에서 실행한다.

```sh
.venv/bin/python3 -B -m unittest tests.test_dot tests.test_shared_gpt tests.test_home_chat tests.test_site_api tests.test_site_analytics tests.test_presentations
PYTHONPATH=PoC/07-NationalAssembly/backend .venv/bin/python3 -B -m unittest discover -s PoC/07-NationalAssembly/backend/tests -p test_gpt_policy.py
PYTHONPATH=PoC/07-NationalAssembly/backend .venv/bin/python3 -B -m unittest discover -s PoC/07-NationalAssembly/backend/tests -p test_openrouter_gateway.py
```
