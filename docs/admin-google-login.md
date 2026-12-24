# MinsLab 관리자 Google 로그인

운영 홈페이지는 Google Identity Services 팝업으로 본인 계정만 인증한다. [관리자 페이지](https://www.minslab.kr/admin)에서 Google 계정으로 로그인한다. 로그인 버튼은 별도 화면에만 로드한다. 인증을 완료하면 서버 세션을 확인하고 로그인을 시작한 화면으로 돌아간다. 직접 접속하면 운영 대시보드가 열리며 췤미의 검토자·관리자 일일 비밀번호도 확인할 수 있다. 내부 로그인 링크에는 `/admin?next=` 뒤에 원래 경로와 쿼리, 해시를 URL 인코딩해 전달한다. 외부 주소는 허용하지 않는다.

## Google 설정

1. [Google Cloud 클라이언트](https://console.cloud.google.com/auth/clients)에서 기존 minslabs 프로젝트를 선택한다.
2. 웹 애플리케이션 유형으로 클라이언트를 만든다. 이름은 MinsLab 관리자 로그인으로 한다.
3. 승인된 자바스크립트 원본에 `https://www.minslab.kr`을 등록한다. 경로나 끝의 슬래시를 붙이지 않는다. 승인된 리디렉션 URI는 비워 둔다.
4. `.apps.googleusercontent.com`으로 끝나는 공개 클라이언트 ID만 사용한다. 서버는 OAuth 클라이언트 보안 비밀번호, Drive 접근 권한, 장기 갱신 토큰을 요구하지 않는다. [Google 설정 안내](https://developers.google.com/identity/gsi/web/guides/get-google-api-clientid)

## 서버 계정 설정

운영 서버에는 이미 계정과 웹 클라이언트가 등록돼 있다. 신규 설치의 경우에만 저장소 루트에서 아래 명령을 실행한다. 기존 파일은 덮어쓰지 않는다.

```bash
.venv/bin/python google_admin.py --email '소유자주소@gmail.com' --client-id '웹클라이언트ID'
```

- 운영 환경에서는 클라이언트 ID를 사전 등록한다. 이전 설치를 단계적으로 전환하는 경우에만 ID 없이 초기화할 수 있다. 이 경우 기존 홈페이지 관리자 인증을 통과해야 연결 화면에서 ID를 지정할 수 있다. Google 계정 인증이 끝나면 이 경로도 닫힌다.
- 인증 시작 시 서버는 10분짜리 일회성 난수와 브라우저 전용 쿠키를 발급한다. 같은 출처의 JSON 요청만 허용하며 인증 완료 요청에서 해당 난수는 한 번만 사용할 수 있다.
- Google의 공개 인증서와 `google-auth`로 토큰 서명, 발급자, 클라이언트 ID, 만료, 요청 난수, 이메일 인증 여부를 확인한다. 최초에는 미리 등록한 Gmail 주소와 정확히 일치해야 하며 이후에는 최초 인증된 계정의 고유 식별자 `sub`도 일치해야 한다. [Google ID 토큰 검증](https://developers.google.com/identity/gsi/web/guides/verify-google-id-token)
- Google 전용 모드에서는 이전 관리자 암호 API가 HTTP 410을 반환하며 이전 서명 쿠키는 통하지 않는다. 신규 쿠키는 `HttpOnly`, `Secure`, `SameSite=Strict`이며 수명은 최대 8시간이다. 세션 토큰의 해시만 서버에서 관리하고 로그아웃 시 해당 세션을 삭제한다.
- `data/google-admin.sqlite3`은 권한 0600으로 비공개 보관한다. 파일을 잃어버리면 로그인이 차단된다. 복구할 때는 안전한 백업을 복원하고 sessions 및 challenges를 비운다. 운영 중인 데이터베이스를 삭제하거나 임의로 초기화하지 않는다.
- Google 인증 문제가 생기면 브라우저에서 접속 주소, Cloud에 저장한 원본과 클라이언트 ID, 브라우저 팝업 제한, 서버 시간을 확인한다. 인증 정보와 쿠키를 운영 기록에 남기지 않는다.

## 서비스별 권한

| 대상 | 운영 방식 |
| --- | --- |
| 홈페이지, 통계, 설명자료, Dot, 홈 채팅, 마스터언론, 더주택, 문서 MCP | 공통 홈페이지 관리자 세션을 확인한다. 서비스 중지 상태는 그대로 둔다. |
| 국정온 | 브라우저의 운영자 토큰 입력을 없앴다. 홈페이지 서버만 로그인 확인 후 내부 인증 헤더를 전달한다. 독립 공개 도메인은 외부 운영자 헤더를 제거한다. |
| 조달췤 | 홈페이지가 자체 로그인과 기존 관리자 쿠키, 외부 인증 헤더를 차단한다. 설정은 공통 관리자 로그인 후 이용한다. 독립 백엔드는 루프백으로 제한한다. |
| 췤미 | 홈페이지 관리자는 바로 입장한다. 예외로 [역할별 일일 비밀번호](../PoC/11-image-inspection/README.md#독립-실행)를 유지한다. 췤미 관리자 암호를 받은 사람은 분석과 규칙 편집을 할 수 있다. 공통 관리자 권한은 얻지 못한다. |
| 현장점검플랫폼 | 업무와 물건 변경은 공통 로그인 후 서버 API를 거친다. 공개 점검 결과 체험은 유지한다. 별도 Supabase 프로젝트에서 직접 쓰기도 차단하려면 아래 정책 적용이 필요하다. |

## 현장점검플랫폼 데이터베이스

현장점검 전용 Supabase 프로젝트에서만 [관리자 쓰기 제한 SQL](../PoC/02-field-inspection-platform/supabase/admin-write-policy.sql)을 적용한다. 기존 공개 점검 결과 데이터와 읽기 정책은 유지한다. 서버의 `data/field-admin.key` 원문은 공개 파일이나 브라우저에 넣지 않는다. 배포 환경이 바뀌면 `.venv/bin/python field_admin.py`로 해당 서버의 키 지문을 확인하고 SQL의 SHA-256 지문과 맞춘다.

적용 전에는 직접 DB 요청까지 차단했다고 볼 수 없다. 적용 후 비로그인 쓰기 거부, 관리자 경유 쓰기 성공, 공개 읽기, 일반 점검 결과 입력을 각각 확인한다. [Supabase 요청 헤더와 API 접근 제어](https://supabase.com/docs/guides/api/securing-your-api)
