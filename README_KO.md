<div align="center">

<img src="docs/images/moldy-mascot.webp" alt="Moldy 마스코트" width="132">

# Moldy

**몰디(Moldy)는 직접 설치해 쓰는 오픈소스 노코드 AI 에이전트 빌더입니다.**

[English README](README.md) · [시연 영상 2편](#시연-영상) · [빠른 시작](#빠른-시작) · [기능](#기능) · [문서](#문서)

</div>

## Moldy란

채팅으로 맡길 일을 설명해 에이전트를 만들고, 워크플로 편집기에서 에이전트들을 연결하거나
프로젝트 룸에서 팀원·에이전트와 함께 일할 수 있습니다. 에이전트는 LangChain의 Deep Agents SDK로
실행하고, LangGraph가 대화의 체크포인트를 저장합니다.

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/product/ko/chat.webp"><img src="docs/images/product/ko/chat.webp" width="100%" alt="팀 위키 개선 브리프를 요청하고 답변을 받은 에이전트 채팅"></a><br>
      <strong>에이전트 채팅</strong></td>
    <td width="50%" valign="top">
      <a href="docs/images/product/ko/builder.webp"><img src="docs/images/product/ko/builder.webp" width="100%" alt="주간 리서치 에이전트를 만들어 달라는 요청을 입력한 대화형 빌더"></a><br>
      <strong>대화형 빌더</strong></td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/product/ko/workflow.webp"><img src="docs/images/product/ko/workflow.webp" width="100%" alt="입력, 자료 조사, 요약 출력을 연결한 워크플로 편집기"></a><br>
      <strong>워크플로 편집기</strong></td>
    <td width="50%" valign="top">
      <a href="docs/images/product/ko/office.webp"><img src="docs/images/product/ko/office.webp" width="100%" alt="여섯 에이전트가 책상에 앉아 있는 Research Lab 프로젝트 룸의 선택형 3D 보기"></a><br>
      <strong>몰디 오피스 · 프로젝트 룸 3D 보기</strong> · <a href="#몰디-오피스">업무 배정과 승인</a></td>
  </tr>
</table>

### 시연 영상

실제 몰디 화면을 녹화했습니다. 예제 모델이 답하고, 파일 생성과 승인은 몰디에서 실행됩니다.

<details>
<summary>대화로 위키 편집자를 만들고 팀에 브리프 공유하기 · 45초</summary>

대화형 빌더에서 이름과 답변 방식을 고르고 추천 도구와 지침을 승인합니다. 완성된 에이전트에게 온보딩 동선을 물으면 Mermaid 도식과 점검표로 답합니다. 이어서 Markdown 브리프를 만들어 달라고 요청하고, 그 파일을 프로젝트 룸에 공유합니다.

<img src="docs/media/ko/agent-demo.webp" width="720" alt="대화형 빌더의 이름 선택과 도구 승인, 채팅의 Mermaid 도식과 표, 생성된 브리프와 프로젝트 룸 파일 미리보기">

[고화질 영상 보기 (MP4)](docs/media/ko/agent-demo.mp4)

</details>

<details>
<summary>몰디 오피스에서 일 맡기고 승인하기 · 26초</summary>

Pip에게 현재 시각을 물어보고 조회를 승인합니다. 마지막에는 팀이 룸에 공유해 둔 위키 브리프를 서가에서 엽니다.

<img src="docs/media/ko/office-demo.webp" width="720" alt="프로젝트 룸의 3D 오피스에서 Pip에게 일을 맡기고 손을 든 Pip의 요청을 승인한 뒤 서가에서 공유 파일을 여는 시연">

[고화질 영상 보기 (MP4)](docs/media/ko/office-demo.mp4)

</details>

<details>
<summary>로그인과 에이전트 설정</summary>

**몰디에 로그인**

![한국어 몰디 로그인 화면](docs/images/product/ko/login.webp)

**에이전트 설정**

![모델과 지침을 설정하는 한국어 에이전트 설정 화면](docs/images/product/ko/settings.webp)

</details>

## 빠른 시작

Docker와 Compose를 설치한 뒤 다음 명령을 실행합니다.

```bash
git clone https://github.com/YooSuhwa/natural-mold.git
cd natural-mold
docker compose up -d --build
```

1. [Docker 터미널에서 첫 운영자 계정을 만들고](docs/docker-quickstart.md#4-첫-로그인)
   [로그인합니다](http://localhost:3000/login).
2. [설정 → 자격증명](http://localhost:3000/settings/credentials)에서 개인 LLM 자격증명을
   등록합니다. OpenAI 호환 엔드포인트는 `https://your-host/v1`처럼 버전 경로를 포함한
   Base URL을 입력합니다. 회사가 현재 조직에 해당 제공자의 공용 키를 배정했다면 이 단계는 건너뛰어도 됩니다.
3. [에이전트 직접 만들기](http://localhost:3000/agents/new/manual)에서 이름을 입력하고, 키를 발급한
   제공자의 모델을 골라 저장합니다. 쓸 모델이 목록에 없으면 운영자가 [설정 → 모델](http://localhost:3000/settings/models)에서 추가할 수 있습니다.
4. 에이전트 채팅을 열고 “문서를 검토할 때 확인할 사항을 세 가지로 정리해 줘”처럼 첫 메시지를 보내 보세요.

대화형 빌더를 쓰려면 운영자가 [시스템 자격증명](http://localhost:3000/settings/system-credentials)에
키를 등록하고 [시스템 LLM](http://localhost:3000/settings/system-llm)에서 빌더에 쓸 모델을
설정합니다. 어시스턴트와 이미지 생성도 시스템 모델을 쓰고, 에이전트 채팅은 개인 또는 회사 공용
자격증명을 사용합니다.

구성 요소, 호스트 포트 변경(예: `MOLDY_POSTGRES_PORT`), 처음부터 다시 시작하는 방법
(`docker compose down -v`는 볼륨을 지웁니다)은
[Docker Compose 설치 가이드](docs/docker-quickstart.md)에 있습니다.

[문서 묶음](scripts/document-engines/README.md#docker-compose에-문서-편집-추가하기)을 설치한 환경에서는
`python3 scripts/document-engines/deploy.py auto up -d --build`로 시작합니다.
검증을 통과하면 편집·변환과 OCR을 자동으로 켭니다. 묶음이 없거나 손상된 경우에는 기본 미리보기를 유지합니다.

가입 인증과 비밀번호 재설정 메일은 Resend로 보냅니다. 운영자가 **설정 → 시스템 자격증명 → 계정 메일**에서
발송 키와 발신 주소를 저장하고, 테스트 메일을 확인해 활성화합니다. 저장한 키는 몰디가 암호화합니다.
필요한 환경 변수와 HTTPS 설정,
배포 순서는 [운영 가이드](docs/operator-setup.md)에 있습니다. 운영 환경의 접근 제어는
[권한 운영 가이드](docs/org-authz-operations.md)를 참고하세요.

## 기능

### 채팅

위키 편집자에게 새 팀원을 위한 온보딩 문서 개선안을 부탁했습니다. 파일 작성을 승인하면 채팅 옆에서 `wiki-brief.md`를 열어 개선 순서와 확인 방법을 읽을 수 있습니다.

<a href="docs/images/product/ko/wiki-brief.webp"><img src="docs/images/product/ko/wiki-brief.webp" width="360" alt="팀 위키 개선 브리프의 우선순위, 개선안과 확인 방법 표"></a>

- **스트리밍 실행.** 일반 채팅과 사이드 채팅은 assistant-ui와 AG-UI 1.0을 사용합니다.
  실행 중인 채팅을 다시 열면 저장된 메시지, 도구 결과, 미결 승인이 복원됩니다.
  실행 중에 입력한 메시지는 대기열에 넣을 수 있습니다.
- **목표와 백그라운드 작업.** 관련 설정을 켜면 완료 조건을 정해 목표를 맡기고,
  실행 중인 에이전트나 특정 서브에이전트에 보충 지시를 보낼 수 있습니다. 별도 작업은
  부모가 응답한 뒤에도 계속되며, 완료 알림에서 결과나 특정 파일 버전을 열 수 있습니다.
- **분기.** 사용자 메시지를 고치거나 답변을 다시 생성하면 LangGraph 체크포인트가
  갈라집니다. `<N/M>` 화살표로 형제 분기를 오갑니다.
- **사람 승인(HITL).** 위험한 도구 호출은 승인 카드에서 승인·거부하거나 인자를 고칠
  수 있고, 도구마다 허용된 결정만 보입니다. 대기 중인 호출 여러 건을 한 번에 승인할
  수도 있습니다. 에이전트가 사용자에게 질문(`ask_user`)할 수도 있습니다.
- **생성형 UI.** 도구 결과를 JSON 대신 표, 차트, 수치 카드, 터미널 출력으로 보여 줍니다.
- **첨부.** 올린 파일은 메시지와 대화 파일 목록에 나옵니다. 텍스트 파일은 모델에
  맥락으로 전달됩니다. 조직에서 별도 비전 모델을 설정하면 텍스트 전용 채팅에서도
  첨부 이미지의 설명을 사용할 수 있습니다.
- **찾기, 내보내기, 다시 시도.** Ctrl/Cmd+F로 대화 안을 찾고, 대화를 Markdown이나
  JSON으로 내보내며, 실패한 실행은 오류와 함께 다시 시도 버튼을 보여 줍니다.
- **긴 대화.** 맥락 압축(compaction) 뒤에는 요약 표시가 남고, 입력창에 컨텍스트 창
  사용량 게이지가 있습니다. 고정한 대화 요약과 오른쪽 레일의 개요로 위치를 찾습니다.
- **서브에이전트.** 위임받은 서브에이전트가 이름이 붙은 카드와 팀 스트립으로 보입니다.
- **사이드 채팅.** 답변의 텍스트를 선택해 그 부분을 인용한 별도 대화를 엽니다.
- **이전 대화 참조와 대화 간 요청.** 기능이 켜져 있으면 에이전트가 사용자와 나눈 이전
  대화를 찾아보거나, 같은 사용자의 다른 대화에 요청을 보내 회신을 받을 수 있습니다.
  요청을 받으려면 사용자가 직접 수신을 켜야 합니다.
- **공유 링크와 추적.** 읽기 전용 `/shared/<id>` 페이지, 대화별 추적(trace) 화면,
  메시지별 토큰 사용량(TTFT, 초당 토큰 포함), 선택적 LangSmith·Langfuse 전송.
  MLflow, Phoenix처럼 OpenTelemetry GenAI 추적을 읽는 서비스 한 곳에도 같은 기록을 보낼 수
  있습니다. 채팅 내용은 어디에도 보내지 않습니다.
- **MCP Apps.** MCP 서버가 제공하는 UI 리소스를 채팅 안에 그립니다.

### 에이전트 만들기

- **대화형 에이전트 빌더.** 맡기고 싶은 일을 설명하면 빌더가 필요한 내용을 묻고 선택지를
  제안합니다. 양식을 직접 채우거나 템플릿으로 시작할 수도 있습니다.
- **에이전트 런타임.** 몰디는 LangChain의 Deep Agents SDK(`deepagents`)로 에이전트를 실행합니다.
  LangGraph가 대화의 체크포인트를 PostgreSQL에 저장하므로 이전 대화 분기로 돌아갈 수 있습니다.
- **런타임 정책.** 에이전트의 런타임 정책은 버전으로 관리되고, 대화마다 시작 시점의
  정책 스냅숏을 바꾸지 않고 유지합니다([ADR-022](docs/design-docs/adr-022-runtime-policy-lifecycle.md)).
- **모델.** 자격 증명으로 모델 목록 가져오기, 모델 테스트와 상태 확인, 에이전트별
  대체 모델 목록. 운영자는 빌더·어시스턴트·이미지 생성에 쓸 시스템 모델
  (`text_primary`, `text_fallback`, `image`)을 고릅니다.
- **어시스턴트 패널.** 에이전트 설정 편집을 돕는 앱 내 어시스턴트.

### 워크플로 자동화

몰디에서 게시한 워크플로는 일정에 맞춰 실행하거나, 웹훅으로 시작하거나, 에이전트가 채팅에서 도구로 호출할 수 있습니다.

- 시각적 워크플로 편집기에서 에이전트와 모델이 할 일을 조건 분기, 횟수를 정한 반복, 병렬 처리, 승인, 질문, 알림
  단계로 연결합니다.
- 초안을 검사하고 버전을 게시한 뒤 시험 실행, 실행 이력, 단계별 결과를 확인할 수 있습니다.
  AI 편집기가 제안한 변경 사항은 검토한 뒤 적용합니다.
  자세한 내용은 [워크플로 실행 방식](docs/design-docs/adr-026-workflow-execution.md)을 참고하세요.

### 프로젝트 룸

프로젝트 룸은 팀원과 여러 에이전트가 협업하는 공간입니다. **프로젝트**(`/projects`)에서 담당자를
배정하고 에이전트 간 인계와 승인 요청을 확인하며, 결과 파일의 특정 버전을 룸 파일 목록에
공개합니다. **Always-on**에서는 담당 에이전트와 사용할 연결을 정하고, 예약이나 웹훅으로
작업을 룸에 보낼 수 있습니다.

개인과 신규 회사는 프로젝트 룸과 몰디 오피스를 바로 쓸 수 있습니다. 기존 회사는 이전 기본값과 관리자 선택을 유지합니다.
[업그레이드 안내](docs/operator-setup.md#91-기존-설치-업그레이드)에서 적용과 원복 방법을 확인하세요.

#### 몰디 오피스

몰디 오피스는 프로젝트 룸의 에이전트 활동을 3D 가상 오피스로 시각화하는 추가 보기입니다. 업무를 맡기면 전서구가 담당 몰디의 책상으로 봉투를 배달합니다. 결재가 필요한 몰디는 그 자리에서 손을 들고, 사용자는 바로 승인할 수 있습니다. 화이트보드에서는 동료와 주고받은 대화를, 서가에서는 작업으로 남긴 파일의 해당 버전을 열 수 있습니다.

<a href="docs/media/ko/office-demo.mp4"><img src="docs/images/product/ko/office-approval.webp" width="760" alt="오피스 전경과 손을 든 Pip의 승인 요청"></a>

[오피스 시연 보기 (MP4)](docs/media/ko/office-demo.mp4)

기존 룸의 에이전트는 입장과 동시에 몰디로 나타납니다. 몰디를 누르면 사원 카드에서 업무를 확인하거나 외형을 꾸밀 수 있습니다. 쉬는 동안에는 탁구를 치거나 커피를 마시고, 메뉴에서 크리스마스·할로윈 스킨을 고르면 사무실 분위기도 달라집니다.

[몰디 오피스 시작하기](#몰디-오피스-시작하기)

### 도구, 스킬, MCP

- **내장 도구:** 웹 검색, 웹 스크래퍼, 현재 날짜·시각, Tavily, 네이버·Google 검색,
  Gmail, Google Calendar, Google Chat 웹훅, HTTP 요청.
- **Model Context Protocol(MCP).** 에이전트에 MCP 서버의 도구를 연결합니다. stdio, SSE,
  Streamable HTTP 전송과 MCP OAuth를 지원하며, 레지스트리에서 서버를 고르거나 저장 전에 도구를 확인할 수 있습니다.
- **스킬.** 스킬은 `SKILL.md`와 부속 파일입니다. 편집기에서 직접 쓰거나 `.skill`
  패키지로 올리거나, 스킬 빌더(`/skills/builder`)와 대화하며 만듭니다. 스킬마다 소스,
  버전과 되돌리기, 평가(스킬 있음/없음 비교와 비용 포함), 사용자 피드백을 다루는
  스튜디오가 있습니다. 스킬 스크립트는 `execute_in_skill`로 실행되며 기본적으로 승인을
  거치고, `SKILL_SANDBOX_ENABLED`(Docker 스택에서는 켜짐)이면 샌드박스에서 실행됩니다.
- **승인과 등록 정책.** 회사는 도구·MCP·스킬·서브에이전트의 승인 모드를 제한하고,
  등록 검토와 공유 범위를 정할 수 있습니다. 회사 정책이 허용하면 사용자가 현재 대화에
  한해 도구를 허용하고 철회할 수 있습니다. [도구 운영 정책](docs/exec-plans/active/tool-governance-plan.md)

### 마켓플레이스, 아티팩트, 기억, API, 일정

- **마켓플레이스.** 스킬, MCP 서버 템플릿, 에이전트 명세를 게시하고 독립된 사본으로
  설치합니다. 설치할 때 자격 증명을 연결하고, 게시물은 운영자가 검토합니다.
- **기본 제공 스킬.** 마켓플레이스에서 이미지 생성, 출처를 붙이는 Deep Research,
  DOCX·XLSX·PPTX·특허 HWPX 생성 스킬을 설치할 수 있습니다. Deep Research를 쓰려면
  조직에서 검색 공급자를 허용하고 월 검색 한도를 0보다 큰 값으로 설정해야 합니다.
  사용할 에이전트에 `research_search` 도구도 연결하세요. 스킬에 적힌 도구 이름은
  설치할 때 등록된 도구와 대조하며 도구 사용 권한은 따로 확인합니다.
- **아티팩트.** 에이전트가 쓴 파일은 `/artifacts`에 모이고 채팅 오른쪽 레일에서
  미리 봅니다.
- **기억.** 사용자·에이전트 기억과 설정, 승인이 필요한 기억 제안, 채팅의 회상 칩.
  에이전트에는 공유 메모도 있습니다.
- **Agent API.** 에이전트를 API 키 뒤에 배포해 다른 시스템에서 호출합니다
  ([docs/agent-api.md](docs/agent-api.md)).
- **일정.** cron·간격 트리거, 실행 횟수 한도, 종료 시각, 연속 실패 시 자동 일시 중지,
  실행 이력.

### 조직과 권한

조직·권한 계층([ADR-023](docs/design-docs/adr-023-org-authz.md))은 머지되어 있지만
엄격한 동작은 기본으로 꺼져 있습니다(`AUTHZ_MODE=legacy`, `DB_RLS_ENABLED=false`).
기존 설치는 업그레이드할 때 기본 회사와 기본 조직으로 옮겨집니다.

- **회사와 조직.** 회사(tenant) 아래에 조직, 구성원, 그룹, 역할이 있습니다. 조직은
  사이드바에서 바꿉니다. `DEPLOYMENT_MODE`로 단일 회사(`single_tenant`)와
  SaaS(`multi_tenant`)를 고릅니다.
- **초대와 가입 정책.** 조직·회사 초대(`/invite/<token>`). `REGISTRATION_POLICY`는
  `default_org`, `personal_tenant`, `invite_only`, `closed` 중 하나입니다.
  `personal_tenant`(`multi_tenant` 전용)는 초대 없이 가입한 사람마다 그 사람이 관리하는
  개인 회사와 조직을 만들어, 모르는 사용자끼리 회사 경계로 분리합니다.
- **공유.** 에이전트, 스킬, 도구, MCP 서버, 자격 증명을 사용자·그룹·조직과 공유합니다.
  자원마다 접근 목록과 소유권 이전이 있습니다.
- **OpenFGA.** 권한 모델은 [`backend/app/authz/model.fga`](backend/app/authz/model.fga)에
  있습니다. `legacy` → `shadow`(OpenFGA 판정은 기록·비교만) → `enforce` 순으로 옮기고,
  `AUTHZ_ENFORCE_TYPES`로 자원 유형을 하나씩 강제합니다. 동기화 상태는
  `/settings/admin/authz`에서 봅니다.
- **실행 준비와 연결.** 실행 전에 에이전트의 자격 증명과 연결을 쓸 수 있는지 확인하고
  빠진 것을 보여 줍니다. 자격 증명은 공유 또는 사용자별로 둘 수 있고, 도구에 본인
  로그인이 필요하면 채팅에 연결용 `auth_required` 카드가 나옵니다.
- **접근 요청과 알림.** 사용자는 자원 접근을 요청하고, 관리자는
  `/settings/organization/requests`에서 검토합니다. 사이드바에 알림 종이 있습니다.
- **감사와 사용 한도.** 감사 기록, 사용량 보고, 회사·조직·사용자·에이전트별 비용
  한도(80%에서 경고, 100%에서 차단).
- **구성원 예산.** 채팅 입력창과 **설정 → 사용량**에서 주간·월간 잔액, 현재 조직의 제한을
  반영한 사용 가능액과 한도 초기화 시점을 확인할 수 있습니다. 관리자는 기본 설정에서
  구성원별 주간·월간 한도를 정할 수 있습니다. 회사·조직·에이전트 총액은 월간 기준입니다.
- **회사 SSO.** OIDC와 LDAP/Active Directory, DNS 도메인 확인, 첫 로그인 시 계정 생성,
  그룹→역할 매핑.
- **데이터 격리.** 선택적 회사 단위 PostgreSQL RLS, 회사별 데이터 키, 회사 내보내기·
  삭제 예약·영구 삭제, 그리고 허용하지 않은 평문 내부 연결이면 운영 모드 기동을 거부하는
  점검.
- **관리 화면.** 회사(`/settings/company`: 구성원, 모델, 정책, SSO), 조직
  (`/settings/organization`: 구성원, 그룹, 역할, 카탈로그, 요청), 플랫폼
  (`/settings/admin/tenants`, `multi_tenant`에서만).
- **가드레일.** 회사는 **설정 → 회사 → 가드레일**에서 실행에 적용할 기본값과 에이전트가
  변경할 수 없는 규칙을 정할 수 있습니다. 별도의 텍스트 보호는 일반 웹 채팅과 프로젝트 룸에서
  메시지를 저장하기 전에 가리거나 차단하고 답변에도 적용됩니다. 각 경로의 [설치 설정](#설정)을
  켜고 회사 정책을 지정해야 합니다.

### 자격 증명

- **Cipher V2.** 자격 증명은 HKDF-SHA256 + AES-256-GCM으로 암호화하며, 여러 키를 두고
  정기적으로 활성 키로 다시 암호화합니다.
- **시스템·사용자 자격 증명.** 시스템 자격 증명은 운영자가, 개인 자격 증명은 사용자가
  `/credentials`에서 관리합니다. 외부 비밀은 Vault나 환경 변수 참조로 둘 수 있습니다.
- **회사 공유 키.** 회사 관리자가 등록해 조직에 지정한 키는 그 조직 구성원의 에이전트 채팅
  (본인 키가 없을 때, 또는 모델 기본 키로 지정됐을 때)과 공유 계정 모드의 도구·MCP 서버에
  쓰입니다. 플랫폼(운영자) 키는 에이전트 채팅에 쓰지 않습니다(ADR-016 §9).
- **국내 서비스.** SRT, KTX, 숲나들e, KIPRIS, DART, ODsay, 쿠팡 파트너스, K-Skill 프록시
  정의가 있습니다.

## 아키텍처

| 구성 | 기술 |
|---|---|
| 프론트엔드 | Next.js 16 (App Router), React 19, TailwindCSS v4, shadcn/ui, assistant-ui, TanStack Query, Jotai, next-intl |
| 백엔드 | FastAPI, SQLAlchemy 2.0 async, Alembic, APScheduler, Python 3.12 |
| 에이전트 런타임 | LangChain 1.x, LangGraph 1.3.6, `deepagents` 0.7.58 (`create_deep_agent`), LangGraph `AsyncPostgresSaver` |
| 데이터 | PostgreSQL 16, Alembic head `i100_agent_office_appearance` |
| 권한 | 소유자 판정(legacy) 또는 OpenFGA(shadow / enforce), 선택적 PostgreSQL 행 단위 보안(RLS) |
| 라이선스 | MIT |

```mermaid
flowchart LR
  UI["Frontend<br/>Next.js 16 + assistant-ui"] -- "REST + SSE" --> API["Backend<br/>FastAPI routers → services"]
  API --> RT["agent_runtime<br/>deepagents create_deep_agent"]
  API --> AZ["authz<br/>legacy / shadow / enforce"]
  AZ --> FGA[("OpenFGA")]
  API --> PG[("PostgreSQL 16<br/>app data + checkpoints")]
  RT --> PG
  RT --> EXT["LLM providers · MCP servers · tools"]
  SCH["APScheduler<br/>triggers, sync, retention"] --> API
```

- 백엔드 계층: `routers/`(HTTP와 권한 정책) → `services/`(업무 로직) →
  `models/`(SQLAlchemy).
- `agent_runtime/`은 모델, 도구, 스킬, 기억, 서브에이전트, 미들웨어를 조립해
  `create_deep_agent`로 실행합니다. 채팅 서비스는 저장된 LangGraph 실행 이벤트를
  AG-UI로 변환해 SSE로 전송합니다.
- 권한 원본은 PostgreSQL에 있고, OpenFGA는 아웃박스로 동기화되는 파생 사본입니다.
- 프론트엔드: `lib/api/` → TanStack Query 훅 → 컴포넌트, 클라이언트 상태는 Jotai.

자세한 내용은 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)에 있습니다.

## 배포와 운영

### 몰디 오피스 시작하기

기본 Compose에 오피스 게이트웨이가 포함됩니다. 8080 포트도 열려면 `docker-compose.office.yml`을 함께 지정하세요.

```bash
docker compose up -d --build
```

1. 처음 설치했다면 [Docker 터미널에서 첫 운영자 계정을 만듭니다](docs/docker-quickstart.md#4-첫-로그인). [몰디](http://localhost:3000)에 로그인한 뒤 [빠른 시작](#빠른-시작)에 따라 모델을 설정합니다.
2. 기존 회사라면 회사 정책과 조직 설정의 기능 화면에서 **프로젝트 룸**과 **몰디 오피스**가 켜져 있는지 확인합니다.
3. [프로젝트](http://localhost:3000/projects)에서 볼 수 있는 룸을 엽니다. 처음이라면 **룸 만들기**를 누르고 에이전트를 추가합니다.
4. 룸 상단에서 **3D로 보기**를 누릅니다. [오피스 홈](http://localhost:3000/office/)으로 바로 들어가도 됩니다. 볼 수 있는 활성 룸이 하나면 그 룸이 열리고, 여러 개면 목록에서 고릅니다.

사무실을 먼저 둘러보려면 [몰디 여섯 명이 있는 시연 룸](http://localhost:3000/office/studio)을 여세요.

시연 룸만 로컬에서 띄우려면 Node.js 26.15.1과 Bun 1.4.5를 준비한 뒤 저장소 루트에서 실행합니다.

```bash
bun install --frozen-lockfile
bun run --cwd office dev
```

Vite가 출력한 로컬 주소에서 `/office/studio`를 여세요. 개발 서버를 기존 몰디 웹과 API에 연결하는 방법은 [오피스 가이드](office/README.md)에 있습니다.

### 스킬 반입과 평가

개인과 회사 모두 스킬을 설치하기 전에 검사합니다. 기존 스킬의 근거가 없거나 파일이 바뀌면 스킬 화면에서 다시 검사하세요. 회사가 허용한 출처만 쓸 수 있고, 공개 GitHub를 조회하기 전에 전송에 동의해야 합니다. 관리자가 저장한 빈 저장소 허용 목록은 모든 저장소를 거부합니다.

로컬 개발에서는 API와 작업 워커가 같은 파일 경로와 검사기 버전을 사용해야 합니다. Docker를 실행하고 로컬에 준비한 `python:3.12-slim` 이미지와 [검사기 파일 목록](docker/skill-inspector/SHA256SUMS)의 Linux ARM64용 wheel 파일로 저장소 루트에서 설치하세요.

```bash
bash docker/skill-inspector/install.sh /path/to/wheels
```

설치 스크립트는 네트워크 없이 파일 해시를 확인하고 SkillSpector 2.14.0 이미지 ID를 `docker/skill-inspector/local-image.id`에 저장합니다. API와 워커를 재시작한 뒤 스킬 화면에서 **다시 검사**를 선택하세요. 직접 지정한 `SKILL_INSPECTOR_IMAGE`가 있으면 빈 값도 우선합니다. 검사 워커는 로컬 Docker CLI로 네트워크를 끈 컨테이너를 실행하며, 검사할 파일만 읽기 전용으로 연결합니다. 기본 Compose 워커에는 Docker 실행 권한이 없습니다. 이 절차는 호스트에서 API와 워커를 실행하는 로컬 개발용입니다. 검사 이미지나 격리 실행 환경이 없으면 관련 동작이 차단됩니다.

의존성 목록이 있는 패키지는 수집한 지 7일 미만인 OSV 자료가 필요합니다. `SOURCE/PyPI/all.zip`과 `SOURCE/npm/all.zip`을 준비하고 수집 시각과 별도로 확인한 SHA-256을 입력하세요.

```bash
cd backend
uv run --no-sync python -m app.skills.intake.osv "$SOURCE" "$DEST" "$COLLECTED_AT" "$PYPI_SHA256" "$NPM_SHA256"
```

`COLLECTED_AT`은 시간대를 포함한 ISO 8601 형식입니다. `SKILL_OSV_ROOT`를 `DEST/current`의 절대 경로로 설정하고 API와 워커를 재시작하세요. 설치 도구는 확인한 자료만 교체합니다. 버전이 불분명한 의존성은 먼저 고정하세요.

공식 OSV 자료를 직접 받으려면 검사 이미지가 준비된 호스트의 `backend/`에서 `uv run --no-sync python -m scripts.refresh_skill_osv --download "$DEST"`를 실행하세요. 이 명령은 공개 PyPI·npm 자료만 내려받습니다. 전송 체크섬과 압축 구조를 확인하고 네트워크를 끈 검사기가 두 표본에서 모두 일치 항목을 찾으면 `$DEST/current`를 교체합니다. 실패하면 현재 자료를 유지합니다. 오래된 자료의 유효기간이 늘어나지 않도록 두 자료 중 더 이른 수정 시각부터 7일이 지나기 전에 다시 실행하세요. 이전 묶음은 복구용으로 남습니다. 자동 갱신은 등록하지 않습니다.

비공개 채팅 반입과 평가 워커는 기본으로 켜집니다. 각각 `SKILL_INTAKE_CHAT_ENABLED=false`, `SKILL_EVALUATION_ENABLED=false`로 끌 수 있습니다. 유료 평가에는 모델과 단가 설정, 견적별 비용 승인과 외부 전송 동의가 모두 필요합니다. 설치 확인은 평가나 명령 실행을 승인하지 않습니다.

기존 설치를 업그레이드할 때는 새 유료 평가의 접수를 닫고, 진행 중인 평가를 끝낸 다음 업그레이드하세요. 끝나지 않은 유료 평가가 있으면 마이그레이션이 데이터를 바꾸지 않고 멈춥니다. 단계별 명령은 [업그레이드 안내](docs/operator-setup.md#91-기존-설치-업그레이드)에 있습니다.

LiteLLM으로 유료 평가를 실행하려면 서버의 `SKILL_EVALUATION_LITELLM_ORIGIN`에 신뢰하는 HTTPS 주소를 지정하고 시스템 모델의 OpenAI 호환 연결 주소를 해당 주소의 `/v1`으로 설정합니다. `SKILL_EVALUATION_LITELLM_CALL_MAX_USD`에는 게이트웨이에서 보장하는 수수료 포함 호출당 최대 금액을 입력합니다. 실제 실행 평가에서 작업 모델의 호출 한도는 `SKILL_AGENT_EVALUATION_LITELLM_CALL_MAX_USD`에 따로 지정할 수 있습니다. 생략하면 채점 모델과 같은 한도를 적용합니다. 어느 한쪽이라도 해당 모델의 토큰 상한 기준 비용보다 작으면 견적을 발급하지 않습니다. 게이트웨이는 요청마다 고유한 `x-litellm-call-id`와 USD 금액인 `x-litellm-response-cost`, 입력·출력 토큰 수를 반환해야 합니다. 증빙이 누락되면 해당 비용은 확인 대기로 남기고 자동으로 재전송하지 않습니다. 한도를 넘는 응답이 오면 실제 응답 금액을 기록하고 후속 호출을 중지합니다.

다음 금액은 예시입니다. 사용하는 게이트웨이에서 보장하는 상한을 입력하세요.

```dotenv
SKILL_EVALUATION_LITELLM_ORIGIN=https://gateway.example.com
SKILL_EVALUATION_LITELLM_CALL_MAX_USD=0.00330000
SKILL_AGENT_EVALUATION_LITELLM_CALL_MAX_USD=0.00900000
```

### 스킬 샌드박스

개인용 로컬 Docker에서는 직접 올린 패키지를 포함해 조건을 충족한 모든 스킬이 같은 대화에서 각자의 작업환경을 기본으로 재사용합니다.
매번 설치된 파일과 현재 사용 권한을 확인합니다. 네트워크나 자격증명이 필요한 스킬은 호출마다 새 컨테이너에서 실행합니다.
개인용 설치에는 비용 증빙이나 조직 승인이 필요 없습니다. [적용 조건과 예외](docs/design-docs/skill-sandbox-docker.md#7-대화별-작업환경-재사용)를 참고하세요.
스크립트는 일반 사용자로 실행되고, 그 스킬의 파일과 대화의 출력 파일만
보며, 자격 증명은 그 명령에만 들어갑니다. 네트워크는 스킬이 `requires_network`를 선언했을 때만
열리고, 그때도 내부 주소는 막힙니다.

```bash
docker compose ps opensandbox                       # 샌드박스 서버: healthy
docker compose logs opensandbox                     # 서버 로그
docker ps --filter name=sandbox-                    # 실행 중이거나 보존 중인 샌드박스
GOAL_SANDBOX_ENABLED=false docker compose up -d backend run-worker  # 재사용만 끄기
SKILL_SANDBOX_ENABLED=false docker compose up -d    # 격리가 필요한 스킬 명령 중지
```

처음 기동할 때 OpenSandbox 이미지(약 730 MB)를 받습니다. `opensandbox` 서비스는 Docker
소켓으로 컨테이너를 만들기 때문에 Docker 호스트를 제어할 수 있습니다. 로컬 개발
(`uv run uvicorn`)에서는 기본으로 꺼져 있습니다. 로컬에서 쓰는 방법은
[docs/design-docs/skill-sandbox-docker.md](docs/design-docs/skill-sandbox-docker.md) 5절에 있습니다.

### 가드레일 한국어 모델

**Docker로 설치하면 채팅 보호도 바로 켜지나요?** 미설정 회사는 프로젝트 룸에서만 기본으로
로컬 공통·한국어 규칙으로 개인정보를 가리고 원문 보관을 금지합니다. 첫 기동 때 `pii-model-fetch`가 고정 리비전의 schift-ko-pii-v7 파일(약 160 MB)을
받아 해시를 확인합니다. `pii-detector`의 `healthy`는 모델을 읽었다는 뜻입니다.

일반 웹 채팅은 관리자가 정책을 게시하면 적용됩니다. 보호 중에는 실행 중 추가 지시, 대기열 편집과 일부 도구 화면이
제한되고 공개 링크에서 파일과 실행 기록이 숨겨집니다. 회사 관리자는 **설정 → 회사 → 가드레일**에서
**사용 안 함**, **관찰**, **강제 적용**을 선택할 수 있습니다.
기존 설치에서 명시한 `false`와 게시하지 않은 초안은 유지됩니다. 관찰 모드는 탐지 건수를 기록하고, 강제 적용 모드는
정책에 따라 가리거나 차단합니다. 회사의 필수 규칙은 두 모드에서 우선합니다. 로컬 ko-pii 규칙을 쓸 수 있으며,
한국어 모델을 필수로 지정한 정책은 모델을 사용할 수 없을 때 해당 요청을 보류합니다.
[Docker 채팅 보호 설정 절차](docs/docker-quickstart.md#웹-채팅과-프로젝트-룸의-텍스트-보호)

```bash
docker compose logs pii-model-fetch          # downloaded / reusing / download failed
docker compose ps pii-detector               # 모델을 읽으면 healthy
GUARDRAIL_PII_MODEL_URL= docker compose up -d   # 기본 연결 주소를 비움 (탐지 서비스는 기동)
```

운영자는 **설정 → 가드레일 모델**(`/settings/guardrail-model`)에서 모델 연결을 켜고 끄고, 주소를
바꾸고, 연결 테스트를 할 수 있습니다. 저장한 값은 되돌리기 전까지 환경변수보다 우선합니다.

TLS를 검사하는 사내망에서는 이미지 빌드가 PyTorch CPU 인덱스에 닿도록 루트 `.env`에
`MOLDY_BUILD_EXTRA_CA=<회사 CA 파일 경로>`를 넣습니다. 받아 둔 모델을 직접 넣는 방법은
[docs/docker-quickstart.md](docs/docker-quickstart.md)에 있습니다.

### 설치 프로필과 시스템 구성

루트 `.env`의 `INSTALL_PROFILE`로 설치 환경에 필요한 구성 요소를 정합니다. 기본값은 `minimal`이며
`external_api`, `gpu`, `kubernetes`, `airgapped`를 선택할 수 있습니다. 운영자는
**설정 → 시스템 구성**(`/settings/system-status`)에서 DB, pgvector, 워커, 파일 저장소, MCP 런타임,
한국어 모델, 스킬 샌드박스가 프로필의 기준을 충족하는지 확인합니다. 프로필은 점검 기준이며,
서비스는 Compose 설정에서 켜고 끕니다. 파일 저장소는 기본으로 로컬 볼륨을 사용합니다.

```bash
STORAGE_BACKEND=s3 docker compose --profile s3 up -d   # 번들 SeaweedFS 사용
```

프로필별 요구 사항은 [Docker 실행 가이드](docs/docker-quickstart.md#설치-프로필과-시스템-구성)를
참고하세요.

### MCP 게이트웨이와 도구 검토

`bun run dev`와 Docker는 기본적으로 `MCP_GATEWAY_ENABLED=true`를 사용합니다.
로컬에서 별도 중계 주소를 지정하지 않으면 실행할 때마다 중계 프로세스를 함께 시작하고
API와 워커에만 임시 인증 정보를 전달합니다. 외부 MCP 서버의 도구 호출, MCP Apps, 도구 탐색,
연결 테스트, 상태 점검과 OAuth 메타데이터 조회가 `mcp-runtime`을 거칩니다. 새 도구는 서버 관리자가
검토해야 에이전트에서 쓸 수 있고, 정의가 바뀌면 다시 검토할 때까지 실행을 보류합니다.
중계는 공인 주소에만 연결합니다. 사내 서버처럼 사설 주소에 있는 MCP 서버는 운영자가
`OUTBOUND_PRIVATE_ALLOWED_HOSTS`에 호스트를 넣어야 연결됩니다. `APP_ENV=dev`에서 이 값을 비워 두면
`localhost`, `127.0.0.1`, `host.docker.internal`을 허용합니다. 허용하지 않은 서버의 등록 정보는 그대로 남고,
연결 테스트에서 연결하지 않은 이유를 보여 줍니다.
중계를 명시적으로 끄면(`MCP_GATEWAY_ENABLED=false`) 기존 직접 연결 경로를 사용합니다.

`MCP_READ_ONLY_TRUSTED_ORIGINS`는 기본으로 비어 있습니다. MCP 도구가 선언한 읽기 전용 속성이나
이름·설명에 있는 힌트를 판정에 쓰려면 운영자가 해당 서버의 출처를 신뢰 목록에 추가해야 합니다.
[MCP 게이트웨이 운영 안내](docs/docker-quickstart.md#mcp-게이트웨이와-도구-검토)

### 승인함, 무인 실행과 긴급 정지

실행이 승인을 기다리면 승인함(`/approvals`)에서 요청을 볼 수 있습니다. 채팅 카드와 승인함에서는
먼저 내린 결정이 반영됩니다. 요청은 기본 24시간 뒤 만료됩니다(`APPROVAL_TTL_MINUTES`).

- **에이전트 일정.** 새 일정은 기본으로 승인함에서 기다립니다. `blocked`로 설정하면 해당 도구
  호출을 건너뛰고 실행을 이어갑니다. 일정은 최소 15분 간격이며 사용자당 최대 20개입니다.
  새 일정은 기본으로 10회 연속 실패하면 일시 중지됩니다.
- **Agent API.** 배포의 기본 정책은 `blocked`입니다. `inbox`로 설정하면 네이티브 `runs/wait`
  요청은 배포 소유자의 승인을 기다리고 호출자가 나중에 결과를 조회할 수 있습니다. 스트리밍과
  OpenAI·Dify 호환 경로는 차단된 도구 결과를 반환합니다.
  [Agent API 승인 동작](docs/agent-api.md#tools-that-need-approval)
- **긴급 정지.** 에이전트, 특정 사용자의 에이전트 또는 MCP 서버를 정지하면 관련 신규 실행과 호출을
  차단하고 진행 중인 작업과 대기 승인을 취소합니다. 관련 일정은 일시 중지하고 API 배포는 비활성화합니다.
  정지를 해제할 때는 사유가 필요합니다.

## 로컬 개발

개인과 회사의 일반 개인 대화는 새 실행부터 스킬의 설치·검사 결과, 명령과 현재 권한을 확인합니다.
기존 요청은 시작할 때의 승인 방식을 유지합니다. 회사가 기존 방식에서 새 방식으로 전환하면 이후 만든 대화부터 적용됩니다.
검사 결과가 없거나 보류 중이면 스킬을 사용할 수 없습니다. 설치 허용만으로 명령 실행이나 외부 전송에 동의한 것으로 처리하지 않습니다.

문서 작성과 도식에는 설치된 Docker 이미지의 `sha256:` ID를 각각 `DOCUMENT_STUDIO_IMAGE`, `DOCUMENT_DIAGRAM_IMAGE`로 지정합니다.
오피스 차트와 한글 PDF에는 각각 `DOCUMENT_ENGINE_IMAGE`, `DOCUMENT_HANGUL_IMAGE`가 필요합니다.
API와 워커에 같은 값을 사용하세요. 로컬 격리 스크립트는 `SKILL_SANDBOX_IMAGE`에 고정한 이미지가 있어야 하며 호스트에서 대신 실행하지 않습니다.
`SKILL_SANDBOX_ENABLED=false`를 명시하면 이 경로도 중지합니다.

필요한 것: [uv](https://docs.astral.sh/uv/)(Python 3.12 자동 설치), Node.js 26.15.1
(`.node-version`)와 [Bun 1.4.5](https://bun.com/), PostgreSQL용 Docker.

### 로컬 HTTPS로 한 번에 실행하기 (macOS·Linux)

기본 체크아웃에서 아래 DB와 백엔드 초기 설정을 마이그레이션까지 한 번 마칩니다.
추가 워크트리에서는 `bash scripts/worktree-setup.sh`로 준비된 환경과 데이터를 연결합니다.
그다음 작업할 저장소 루트에서 실행합니다.

```bash
bun install --frozen-lockfile
bun run dev
```

첫 실행 때 [Portless](https://portless.sh/https)가 로컬 인증 기관을 등록하면서 관리자 권한을 요청할 수 있습니다.
`Moldy ready`에 표시된 주소로 접속하세요. 기본 체크아웃은 `https://moldy.localhost`,
추가 워크트리는 브랜치 이름의 마지막 부분을 앞에 붙입니다. 브랜치가 없으면 워크트리 경로로 고유값을 만듭니다.
이름이 겹치면 `PORTLESS_PREFIX=chat bun run dev`처럼 지정합니다.

Office의 Vite 서버가 `/office/`와 `/office/studio`를 제공하고 웹과 API 요청을 Next.js와
FastAPI로 전달합니다. 두 워커도 함께 실행합니다. 포트와 로그인 쿠키는 주소별로 분리되며,
같은 DB를 쓰는 워크트리는 데이터와 작업 큐를 공유합니다. `PROJECTS_ROOMS_OFFICE_ENABLED=false`로
설정한 경우에도 해당 설정을 유지합니다.

새 터미널에서도 같은 워크트리 루트에서 `bun run dev:status`로 주소와 상태를 확인할 수 있습니다.
처음 지정한 접두사는 다시 입력할 필요가 없습니다. `ready`는 HTTPS로 `/api/health`와 `/login`을
확인한 상태입니다. `starting`, `unhealthy`, `stopping`, `stopped`일 때는 종료 코드가 1입니다.
API가 리로드 중에 응답하지 않으면 30초간 복구를 기다린 뒤 계속 실패할 경우 해당 실행을 종료합니다.

`bun run dev:stop` 또는 실행 터미널의 Ctrl+C로 현재 워크트리의 서버와 워커를 종료하고 주소 등록을
해제합니다. 공용 프록시까지 종료하려면 다른 작업이 끝난 뒤 `bun run portless proxy stop`을 실행합니다.

### HTTP로 개별 실행하기

```bash
# DB
docker compose up -d postgres

# 백엔드 (http://localhost:8001/docs)
cd backend
cp -n .env.example .env         # 처음 생성할 때 ENCRYPTION_KEYS, JWT_SECRET 설정
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --reload-dir app --port 8001

# 런 워커, 새 터미널에서 저장소 루트 기준
cd backend
uv run python -m app.jobs.worker --types conversation.run,conversation.run@v2,conversation.run@v3,conversation.run@v4,conversation.run@v5,conversation.room.run@v1,conversation.room.run@v2,conversation.room.run@v3,conversation.room.run@v4,conversation.room.run@v5,conversation.room.run@v6,conversation.room.run@v7,trigger.run,agent_api.run

# 워크플로와 기타 백그라운드 작업을 처리하는 일반 워커, 다른 터미널에서
cd backend
uv run python -m app.jobs.worker

# 프론트엔드 (http://localhost:3000), 다른 터미널에서
cd frontend
cp .env.example .env.local      # NEXT_PUBLIC_API_BASE_URL=http://localhost:8001
bun install
bun run dev
```

`backend/.env.example`은 `E2E_SEED_USER_ENABLED`를 켜 두어 기동할 때 로컬 Playwright용
`super_user`를 만듭니다(`APP_ENV=production`에서는 건너뜀). 이 계정이 먼저 생기므로
직접 가입한 계정은 첫 사용자가 아닙니다. E2E 계정으로 로그인하거나 처음 기동하기 전에
시드를 끕니다.

**worktree.** git worktree에서는 `bash scripts/worktree-setup.sh`를 한 번 실행합니다.
`backend/.env`를 main checkout으로 연결해 모든 worktree가 같은 DB, `ENCRYPTION_KEYS`,
`JWT_SECRET`을 쓰고, Git 훅은 그 worktree의 `.husky`에 있는 것을 씁니다. 백엔드를
여러 개 띄울 때는 프론트 포트, 백엔드 포트, `CORS_ALLOWED_ORIGINS`,
`NEXT_PUBLIC_API_BASE_URL`을 한 쌍으로 맞추고
`bun run dev -- --port <port>`로 포트를 고정합니다. 같은 DB를 쓰는 백엔드 중 하나가
PostgreSQL advisory lock을 얻어 예약 작업을 맡습니다. 리더가 연결을 잃으면 다른 백엔드가
승계하며, 다른 백엔드를 통해 변경한 예약도 리더가 반영합니다.

### 채팅 통신과 원복

브라우저 채팅에는 AG-UI를 사용합니다. 기존 설치를 갱신할 때는 백엔드
마이그레이션을 `i100_agent_office_appearance`까지 적용합니다. 배포를
원복하기 전에 현재 스키마를 적용한 복제 DB에서 직전 호환 서버와 프런트엔드
이미지 조합을 검증합니다.

## 설정

전체 설정은 [환경 변수 예시 파일](backend/.env.example)에서 확인할 수 있습니다.

개인과 신규 회사에서는 프로젝트 룸, 3D Office, 실행 중 보충 지시, 목표와 완료 조건, 작업 종료 알림, 백그라운드 하위 에이전트를 기본으로 사용할 수 있습니다. 기존 회사는 이전 설정을 유지합니다.

예전 `.env.example`을 복사해 쓰던 설치를 업그레이드할 때는 `backend/.env`에 빈 `GUARDRAIL_DEFAULT_TEMPLATE=`이 남아 있는지 확인하세요. 남아 있으면 회사 정책을 저장하기 전까지 비밀값 차단과 카드 번호 가림이 꺼집니다. 그 줄을 지우거나 `kr-minimum`을 넣고 재시작하세요.

<details>
<summary>주요 환경 변수와 기본값 보기</summary>

| 변수 | 기본값 | 설명 |
|---|---|---|
| `DATABASE_URL`, `DATABASE_URL_SYNC` | 로컬 `moldy` DB | 앱용 async URL과 LangGraph 체크포인터용 sync URL. DB를 바꾸면 둘 다 바꿉니다. |
| `ENCRYPTION_KEYS` | 없음 | 콤마로 구분한 64자 hex 키, 첫 번째가 활성 키. `python -c "import secrets; print(secrets.token_hex(32))"` |
| `JWT_SECRET` | 없음 | 액세스 토큰 서명 키. |
| `APP_ENV` | `dev` | `production`이면 기동 안전 점검을 하고 개발용 시드를 건너뜁니다. |
| `ALLOW_FIRST_USER_AS_ADMIN` | `true` | 개발 환경에서 `ACCOUNT_MAIL_SIGNUP_ENABLED=false`로 기존 가입 방식을 쓸 때만 적용됩니다. 운영에서는 `false`로 둡니다. |
| `ACCOUNT_PUBLIC_ORIGIN` | 빈 값 | 비밀번호 재설정 링크에 쓰는 공개 HTTPS 주소입니다. 예를 들어 `https://moldyai.com`을 입력합니다. |
| `ACCOUNT_MAIL_TEST_RECIPIENT` | 빈 값 | 계정 메일 설정을 활성화하기 전에 테스트 메일을 받는 고정 주소입니다. |
| `ACCOUNT_MAIL_ISSUANCE_PAUSED` | `false` | `true`이면 새 계정 메일 발급을 멈춥니다. 이미 받은 유효한 코드와 링크는 계속 확인할 수 있습니다. |
| `NEXT_PUBLIC_MOLDY_LOGIN_3D` | `true` | 로그인 화면에 3D 몰디를 표시합니다. 빌드할 때 `false`로 설정하거나 동작 줄이기를 켠 경우, WebGL2를 쓸 수 없는 경우에는 기본 이미지를 표시합니다. |
| `WEEKLY_LIMIT_WRITES_ENABLED` | `true` | 구버전과 혼용할 때는 모든 인스턴스에 `false`를 지정합니다. 저장된 주간 한도는 계속 적용되며 관리자가 해제할 수 있습니다. |
| `CONVERSATION_GATE_WEB_ENABLED`, `CONVERSATION_GATE_ROOM_TEXT_ENABLED` | `true` | 웹과 룸의 텍스트 처리 경로를 각각 설치합니다. 미설정 회사의 룸은 자동 가림을 적용합니다. 룸 스위치를 끄면 새 글과 수정도 중단됩니다. |
| `CONVERSATION_GATE_WEB_DEFAULT_ENABLED` | `false` | 웹 보호를 설치한 환경에서 정책과 게시 기록이 없는 회사의 일반 웹 채팅에 자동 가림을 적용합니다. |
| `CONVERSATION_GATE_NEW_COMPANY_MODE` | `observe` | 새 회사와 개인 워크스페이스의 입력 검사를 관찰로 시작합니다. `off`와 `enforce`도 선택할 수 있습니다. 이미 저장한 설정은 유지됩니다. |
| `MCP_READ_ONLY_TRUSTED_ORIGINS` | `[]` | 읽기 전용 속성이나 힌트를 신뢰할 MCP 출처의 JSON 목록입니다. |
| `REGISTRATION_POLICY` | `default_org` | `default_org`, `personal_tenant`(`multi_tenant` 전용), `invite_only`, `closed`. |
| `DEPLOYMENT_MODE` | `single_tenant` | `multi_tenant`이면 플랫폼 회사 관리가 열립니다. |
| `AUTHZ_MODE` | `legacy` | `legacy`, `shadow`, `enforce`. |
| `AUTHZ_ENFORCE_TYPES` | 빈 값 | `enforce`에서 강제할 유형. 빈 값은 전체 유형입니다. |
| `OPENFGA_API_URL`, `OPENFGA_API_TOKEN`, `OPENFGA_STORE_ID`, `OPENFGA_MODEL_ID` | `http://openfga:8080`, 빈 값 | `shadow`부터 필요. store·model ID는 `python -m app.authz.cli bootstrap` 결과로 정합니다. |
| `DB_RLS_ENABLED` | `false` | 회사 단위 RLS. 운영 가이드의 DB 역할 분리 뒤에만 켭니다. |
| `CORS_ALLOWED_ORIGINS` | `http://localhost:3000,...` | 모든 프론트엔드 origin을 넣습니다. |
| `NEXT_PUBLIC_API_BASE_URL` | `http://localhost:8001` | 프론트엔드. 빌드할 때 번들에 들어갑니다. |
| `LANGSMITH_TRACING` | `false` | `true`이면 에이전트 실행을 LangSmith에 기록합니다. 실행 순서, 걸린 시간, 토큰 수, 도구 이름을 보내고 채팅 내용은 보내지 않습니다. |
| `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`, `LANGSMITH_ENDPOINT` | 빈 값, `moldy`, 빈 값 | LangSmith 키와 프로젝트입니다. 미국 밖의 리전이나 자체 설치를 쓰면 `LANGSMITH_ENDPOINT`에 그 주소를 적습니다. |
| `LANGSMITH_CAPTURE_INPUT_OUTPUT` | `false` | `true`이면 예약, Agent API, 워크플로 실행의 입력과 출력도 LangSmith에 보냅니다. 채팅 내용은 `true`여도 보내지 않습니다. 보호 규칙이 적용된 에이전트의 실행도 보내지 않으며, 기본 템플릿 `kr-minimum`도 보호 규칙입니다. `DEPLOYMENT_MODE=multi_tenant`에서는 적용되지 않습니다. |
| `TRACE_OTLP_ENDPOINT` | 빈 값 | Langfuse로 보내는 실행 기록을 OpenTelemetry GenAI 이름으로 바꿔 한 곳에 더 보냅니다. `http://localhost:6006/v1/traces`처럼 `/v1/traces`까지 적습니다. 입력과 출력은 보내지 않습니다. LangSmith 주소를 적으면 `LANGSMITH_TRACING`을 꺼야 같은 실행이 두 번 기록되지 않습니다. 기록 비율은 `LANGFUSE_SAMPLE_RATE`를 따릅니다. |
| `TRACE_OTLP_HEADERS` | 빈 값 | `x-mlflow-experiment-id=1`처럼 `이름=값`으로 적고 여러 개면 쉼표로 나눕니다. 값에 든 쉼표는 `%2C`로 적습니다. |
| `CHAT_RUN_RECOVERY_ENABLED` | `true` | 등록된 채팅의 소유 API가 heartbeat를 보내지 않으면 다른 API가 같은 런을 이어받습니다. `false`로 두면 새 채팅 등록을 멈추고, 소유자를 잃은 기존 런은 일반 스위프에서 종료합니다. |
| `CHAT_RUN_EXECUTION` | `worker` | 새 채팅·트리거·Agent API 실행은 해당 유형의 런 워커가 맡습니다. 해당 워커가 없거나 `api`로 설정하면 요청을 받은 프로세스가 직접 실행합니다. 부모 에이전트가 시작한 백그라운드 작업을 실행하거나 재개하려면 설정과 관계없이 호환 런 워커가 필요합니다. |
| `CONVERSATION_GOALS_ENABLED` | `true` | 완료 조건이 있는 목표의 운영자 비상 정지. 사용 여부는 기능 설정 `chat.goals`(회사, 조직 순)로 정합니다. 목표가 혼자 갈 수 있는 범위도 같은 화면에서 정합니다: `chat.goals.max_followups`(기본 3), `chat.goals.max_no_progress`(기본 3), `chat.goals.max_cost_usd`(후속 실행 추정 비용, 기본 20). 조직은 회사 상한 안에서 고릅니다. 에이전트 편집자는 그 에이전트 대화에서 목표를 끌 수 있습니다(실행 정책 `goals.enabled`). |
| `CONVERSATION_GOAL_ORG_IDS` | `[]` | `chat.goals` 설정이 생기기 전에 등록한 조직. 회사나 조직이 설정을 저장하기 전까지 목표를 계속 사용하며, 새 등록은 설정으로 합니다. |
| `CHAT_STEER_ENABLED` | `true` | 실행 중 보충 지시의 비상 정지입니다. 사용 여부는 회사 설정과 조직 설정의 기능 항목에서 정합니다(개인과 신규 회사는 기본 켬). |
| `INDEPENDENT_CHAT_JOBS_ENABLED` | `true` | 독립 작업(에이전트 시작, 사용자 시작)의 설치 전체 긴급 정지 스위치입니다. 서버는 기능을 제공하고, 회사와 조직이 설정 → 기능 화면(`agents.async_subagents`)에서 켭니다. `.env` 편집이나 재시작이 필요 없습니다. |
| `CHILD_TASKS_ENABLED` | `true` | 실행 중인 하위 에이전트 하나에 지시를 보내는 기능(F04)의 설치 전체 긴급 정지 스위치입니다. 켜면 회사와 조직이 설정 → 기능 화면(`agents.async_subagents` 아래 `agents.async_subagents.child_instructions`)에서 정합니다. 끄면 새 지시 경로가 모두 닫히고, 이미 실행에 묶인 하위 작업은 그대로 끝납니다. |
| `CHAT_WORK_NOTIFICATIONS_ENABLED` | `true` | 사용자 알림함으로 가는 작업 종료 알림(`chat.work_notifications`)의 설치 전체 긴급 정지 스위치입니다. 다른 것은 멈추지 않습니다. 알림을 꺼도 자식 작업을 맡길 수 있고 결과는 맡긴 대화로 옵니다. 정지 전에 쌓인 알림은 발송됩니다. 사용자는 설정 → 화면에서 받을 알림을 고릅니다(`chat.work_notifications.delivery`: 모두, 내가 할 일이 있을 때만, 받지 않기). |
| `CHAT_STEER_ATTACHMENTS_ENABLED` | `true` | 실행 중인 런에 바로 반영하는 지시("지금 반영")에 첨부와 자료 참조를 함께 보낼 수 있게 합니다. 런의 입력과 같은 방식으로 처리합니다. 혼합 버전 배포 중에는 모든 API와 워커 교체가 끝날 때까지 `false`로 둡니다(`docs/operator-setup.md` 10절). `false`는 비상 정지로, 새 지시는 거절하고 이미 받은 지시는 첨부와 함께 다음 런으로 넘깁니다. |
| `TEAM_MESSAGING_ENABLED` | `true` | 같은 대화에서 위임한 작업끼리 질문하고 답할 수 있습니다. 개인과 회사 모두 기본으로 허용합니다. 회사·조직과 양쪽 에이전트 중 한 곳이라도 끄면 해당 방향으로 보낼 수 없습니다. 에이전트 설정에서 메인과의 메시지와 동료 간 메시지를 따로 끌 수 있습니다. |
| `TEAM_SPLIT_ENABLED` | `true` | 실행 권한과 체크포인트를 확인할 수 있는 일반 채팅에서 위임 시작과 결과 대기를 분리합니다. 필수 질문을 기다리는 동안 작업 슬롯을 반환합니다. 끄면 새로운 분할 위임을 막습니다. |
| `TEAM_MESSAGING_BUDGET` | `1.00` | 팀 메시지 수신과 자동 재개에 적용하는 협업별 누적 예약 상한(USD)입니다. 1달러는 개발 기본값입니다. API와 워커에 같은 값을 지정하세요. 0으로 설정하면 새 협업 호출을 막습니다. 모델의 입력·출력 단가와 토큰 한도를 등록해야 하며, 예상 최대 비용이 남은 예산을 넘으면 자동으로 재개하지 않습니다. 기존 지출 한도와 승인 조건도 적용됩니다. |
| `INBOX_AGENT_SOURCES_ENABLED` | `true` | 에이전트가 대화에 입력을 넣을 수 있게 합니다(백그라운드 서브에이전트 결과, 부모의 후속 지시, 다른 대화의 요청과 회신). 구버전 서버가 남아 있는 롤링 업그레이드 동안에는 `false`로 두었다가 모든 서버가 이 행을 읽는 버전이 되면 지웁니다(`docs/operator-setup.md` 9.2). 긴급 정지로도 씁니다. 다른 대화의 요청은 사용자가 수신을 켠 뒤 받습니다. |
| `INBOX_AUTO_RUN_LIMIT`, `INBOX_AUTO_RUN_COST_LIMIT` | `5`, `0` | 사용자가 입력하지 않았는데 한 대화가 연달아 시작할 수 있는 런 수와 그 비용 합계 상한입니다(`0`은 상한 없음). 조직은 횟수를 더 낮출 수 있습니다. |
| `TOOL_CONNECTION_CARD_ENABLED`, `TOOL_CONNECTION_WAIT_ENABLED`, `TOOL_CONNECTION_RUNTIME_ENABLED`, `TOOL_MANIFEST_PROMPT_ENABLED` | `true` | 새로 설치하면 연결 카드, 연결 후 자동 재개, 실행 중 재연결, 도구 정보 블록을 기본으로 사용합니다. 끌 항목은 `backend/.env`에서 `false`로 지정하고 API와 두 워커를 다시 시작합니다. 새 대기와 실행 중 재연결에는 카드가 필요합니다. 이전 클라이언트가 남은 설치는 [운영 안내](docs/operator-setup.md) 14절을 따릅니다. |
| `OPENAI_PROMPT_CACHE_ORG_IDS` | `[]` | 공식 OpenAI API 캐시 키를 사용할 조직의 초기 목록. 회사 설정 → 모델에서 이 회사에 해당하는 조직을 확인하고 저장하면 다음 런부터 회사 목록을 쓴다. 빈 목록도 회사 설정으로 적용한다. 같은 선택을 다시 저장해도 변경 이력이 늘지 않는다. ‘설치 설정 따르기’로 되돌릴 수 있다. |
| `SKILL_POLICY_MODE` | `enforce` | 개인 대화의 실행 계획과 승인을 검사합니다. `compare`는 비교 기록용이며 `legacy`는 기존 방식입니다. |
| `SKILL_INTERNAL_AUTO` | `true` | 검증된 내부 문서 작업만 자동 실행합니다. 사용자·회사 제한과 별도 승인 규칙이 우선합니다. |
| `SKILL_IMAGE_CONSENT` | `true` | 사진 비용과 전송 내용을 확인하는 절차를 제공합니다. 전송하려면 당사자의 승인이 필요합니다. |
| `SKILL_IMAGE_PROVIDERS` | 생략 | 검증된 공급자를 사용합니다. `openai`, `openrouter`, `openai_compatible`, `apimaster` 중 허용할 이름을 JSON 배열로 지정할 수 있습니다. `[]`는 새 전송을 모두 차단합니다. |
| `IMAGE_MODEL_CONTRACTS_FILE` | 빈 값 | [등록 모델의 비용과 결과 확인](#등록-모델의-비용과-결과-확인)에 쓰는 검증된 요금표 파일의 절대 경로입니다. |
| `IMAGE_MODEL_RESULTS_FILE` | 빈 값 | 응답이 유실된 등록 모델의 최종 처리 기록을 대조할 때만 사용합니다. |
| `SKILL_APIMASTER_CONTRACTS_FILE` | 빈 값 | 이전에 설정한 APIMaster 계정별 요금표와 영수증 조회용 파일의 절대 경로입니다. |
| `SKILL_SANDBOX_ENABLED` | `false` (Docker 스택은 `true`) | 스킬 스크립트를 OpenSandbox에서 격리 실행. 서버가 없으면 호스트로 대신 실행하지 않고 실패합니다. |
| `SKILL_SANDBOX_DOMAIN`, `SKILL_SANDBOX_API_KEY` | `127.0.0.1:18080`, 빈 값 | 샌드박스 서버 주소와 키. Docker 스택이 둘 다 설정합니다(`opensandbox:8090`, 생성된 키). |
| `SKILL_SANDBOX_USE_SERVER_PROXY` | `false` (Docker 스택은 `true`) | 서버를 거쳐 샌드박스에 접속. 백엔드가 컨테이너 안에 있을 때 필요합니다. |
| `SKILL_SANDBOX_IMAGE` | `python:3.12-slim` (Docker 스택은 `moldy-skill-sandbox:local`) | 샌드박스 이미지. `moldy-skill-sandbox`에는 Node 26.15.1과 skill-node 패키지도 있습니다. |
| `SKILL_SANDBOX_CPU`, `SKILL_SANDBOX_MEMORY` | `1`, `512Mi` | 샌드박스 하나의 한도. |
| `GUARDRAIL_PII_MODEL_URL` | 빈 값 (Docker 스택은 `http://pii-detector:8095`) | 설정 → 가드레일 모델의 기본 주소입니다. 규칙만 쓰는 정책은 ko-pii를 사용할 수 있습니다. 텍스트 보호 정책이 한국어 모델을 필수로 지정했다면 모델 장애 시 해당 요청을 보류합니다. |
| `GUARDRAIL_PII_MODEL_API_KEY`, `GUARDRAIL_PII_MODEL_TIMEOUT_SECONDS` | 빈 값, `15` | 서비스가 `PII_DETECTOR_API_KEY`를 설정했을 때만 쓰는 키, 요청 시간 제한. |
| `GUARDRAIL_DEFAULT_TEMPLATE` | `kr-minimum` | 회사 정책을 저장하기 전의 기본 템플릿입니다. `kr-minimum`은 입력의 비밀값을 차단하고 출력의 비밀값과 카드 번호를 가립니다. `kr-default`, `kr-natural`, `kr-strict`, `common-basic`, `kr-observe`도 지원합니다. 빈 값이면 템플릿을 선택한 에이전트에만 적용하고, 알 수 없는 이름을 지정하면 실행을 중단합니다. |
| `MOLDY_BUILD_EXTRA_CA` | 빈 값 | 루트 `.env`, Docker 전용. TLS를 검사하는 망에서 `pii-detector` 이미지 빌드가 신뢰할 CA 묶음. 이미지에 남지 않습니다. |

</details>

LLM 키는 화면에서 등록하는 것을 권장합니다. 개인, 회사, 시스템 자격 증명에서 키의 만료일을 정할 수 있습니다. 비워 두면 만료되지 않습니다. 만료일을 지정하면 30일 전부터 해당 키를 관리하는 사용자에게 알림이 오고, 지정한 날짜가 UTC 기준으로 끝나면 키를 사용할 수 없습니다. 자동으로 갱신되는 OAuth 연결에는 만료일을 따로 지정하지 않습니다.

- 로컬에서 직접 실행할 때는 `backend/.env`에 공급자 키를 둘 수 있습니다. 개발 모드에서는 앱을 처음 실행할 때 이 키를 시스템 자격 증명으로 등록합니다.
- Docker Compose에서 OpenAI, Anthropic, Google의 환경변수 키는 `backend/.env.llm.example`을 복사해 만든 `backend/.env.llm`에만 넣고 `backend/.env`에서는 제거하세요. 인가 서버(`llm-authz`)만 이 파일을 읽습니다. 공식 주소로 가는 요청은 워커가 자격 증명 ID를 보내고 인가 서버가 전송 직전에 키를 확인합니다.
- 등록 주소, 연결 시험, 모델 목록 조회, 내용 검사와 같은 직접 호출에는 저장한 키가 필요합니다. 서비스 모델에는 설정의 **시스템 자격 증명**에서 키를 등록하세요. `OPENROUTER_API_KEY`와 가드레일 전용 모델의 키는 `backend/.env`에 둡니다. 도구 키 설정은 [도구 설정 안내](docs/tool-setup-guide.md)를 참고하세요.

### 사진 생성과 편집 연결

대화에서 연결이 필요할 때 **다시 연결**을 누르면 설정 창이 열립니다. 저장한 뒤 대화로 돌아와 **다시 시도**를 누르세요. 창을 닫거나 연결을 저장해도 메시지와 사진을 자동으로 보내지 않습니다.

- **대화 모델**은 기존 모델 목록에서 선택합니다. 소유자는 자신의 활성 API 키를 지정하거나 기본 연결을 사용할 수 있습니다. 에이전트에 저장하면 이후 대화에도 적용됩니다. 공유 에이전트의 연결 위임과 회사의 키 사용 제한도 적용됩니다.
- **이미지 모델**은 관리자가 모델 설정에서 등록하거나 기존 모델을 수정할 때 **이미지 출력 지원**을 선택합니다. 이미지 입력만 지원하는 모델은 대상에서 제외합니다. 사진 스킬의 기존 연결을 고르거나 **OpenAI Compatible Endpoint**를 새로 등록하세요. 등록된 이미지 모델을 선택하면 주소와 모델 이름이 채워집니다. 이 주소의 키를 입력하세요. 주소를 바꾸면 이전 주소의 키를 복사하지 마세요.
- 사진 스킬은 본인이 연결한 `image_endpoint`만 사용합니다. 회사나 플랫폼이 서비스용으로 설정한 이미지 생성 키를 개인 작업에 자동으로 쓰지 않습니다. 에이전트에 별도 키가 고정되어 있다면 해당 연결이 우선합니다.
- 개인 채팅에서 설치 검사와 실행 프로필이 일치하고 격리 엔진을 사용할 수 있어야 합니다. 연결과 요금표를 다시 확인한 뒤 사진 설명, 참조 파일, 전송 대상과 최대 금액을 보여줍니다. 승인한 범위에서만 한 장씩 전송합니다. 모델, 연결 버전, 내용, 요금이 바뀌면 기존 승인을 사용할 수 없습니다. `legacy`와 `compare`에서는 이 연결로 사진을 전송할 수 없습니다.

#### 등록 모델의 비용과 결과 확인

모델을 등록하면 목록에서 선택할 수 있습니다. 유료 호출에는 별도로 확인한 요금 근거가 필요합니다. API와 두 워커에 같은 관리자 전용 JSON 배열 파일을 지정하세요. 각 파일은 최대 1 MiB입니다. API 키는 넣지 마세요.

`IMAGE_MODEL_CONTRACTS_FILE`의 각 항목에는 다음 정보를 넣습니다.

- `model_id`, `provider`, `model`, `base_url`은 등록된 모델 UUID, 공급자, 모델 이름, HTTPS 주소입니다. 공식 OpenAI와 OpenRouter는 각각 `https://api.openai.com/v1`, `https://openrouter.ai/api/v1`만 허용합니다. 호환 엔드포인트는 등록한 주소와 일치해야 합니다.
- `version`, `expires_at`, `evidence_sha256`은 요금표 버전, 시간대가 있는 만료 시각, 검증 자료의 SHA-256입니다. `maximum_usd`와 `fixed_usd`는 한 장당 상한과 성공 시 확정되는 고정 요금을 소수점 이하 8자리 이내의 문자열로 적습니다. 이 요금이 적용되는 모든 연결과 요청 조합에서 실제로 보장돼야 합니다. 변동 단가를 임의로 넣지 마세요.
- `operations`에는 이미지 API가 지원하는 `generations`, `edits`를 넣거나 대화형 이미지 생성에 `["chat"]`을 지정합니다. OpenRouter는 대화형 생성만 허용합니다. `sizes`는 검증한 이미지 크기 배열입니다. 대화형 요청은 반환 크기를 지정하지 않을 수 있으므로 지원되는 모든 출력에서 요금이 같아야 합니다.
- 동기 응답의 인라인 이미지, 같은 요청 키의 중복 처리 방지, 키별 최종 결과 확인을 검증한 경우에만 `inline_result`와 `idempotency_verified`를 `true`로 지정하세요. 외부 결과 URL을 추가로 열지 않습니다. 이전 요금표는 `lookup_only: true`로 보관할 수 있습니다.

응답 유실 시 새로 전송하지 말고 공급자의 최종 내역을 확인하세요. 관리자는 확인한 기록을 `IMAGE_MODEL_RESULTS_FILE`에 넣고 아래의 `skill_receipts` 명령으로 대조합니다. 각 기록은 원래 `request_key`, `model_id`, `credential_id`, 연결 `revision`, 공급자 `submission_id`, `status`(`accepted` 또는 `not_accepted`), 달러 금액 문자열 `amount_usd`, 최종 확정을 뜻하는 `billing_final`과 `acceptance_final`(모두 `true`), 증빙의 `evidence_sha256`이 필요합니다. 확정 내역은 관리자가 검증하며 파일 자체에는 공급자 전자서명 검증 기능이 없습니다. 중복되거나 원 요청과 맞지 않는 내역으로는 예약을 해제하지 않습니다.

#### 기존 APIMaster 연결

기존 `https://apimaster.ai/v1` 연결과 `gpt-image-2` 모델의 계정별 설정도 계속 사용할 수 있습니다.

관리자는 [생성과 편집 규격](https://apimaster.ai/docs/en/api/images/gpt-image-2)과 [중복 방지와 영수증 조회 규격](https://apimaster.ai/docs/en/api/images/idempotency)을 확인하세요. 공개 단가만 보고 상한을 추정하지 마세요. 계정에 적용되는 요청당 최대 청구액, 같은 키의 중복 방지와 결과 조회, 최종 달러 금액 대사, 동기 응답의 인라인 이미지 반환을 확인한 뒤에만 등록하세요. URL을 받아 추가로 내려받는 경로는 지원하지 않습니다.

API와 두 워커가 읽을 수 있는 동일한 서버 관리 파일을 `SKILL_APIMASTER_CONTRACTS_FILE`로 지정합니다. 사용자 업로드와 분리하고 관리자만 수정할 수 있게 하세요. 파일은 1 MiB 이하의 JSON 배열입니다. 다음은 형식 예시입니다. 실제 요금과 계정 정보는 검증 기록으로 채우세요. API 키나 개인 정보는 넣지 마세요.

```json
[
  {
    "credential_id": "<연결 UUID>",
    "revision": "<연결의 connection_revision>",
    "account": "<공급자 계정의 고정 식별자>",
    "version": "<요금표 버전>",
    "maximum_usd": "<한 장당 달러 상한을 소수점 이하 8자리 이내로 표기>",
    "expires_at": "<시간대가 포함된 ISO 8601 만료 시각>",
    "sizes": ["1024x1024", "1536x864"],
    "operations": ["generations", "edits"],
    "inline_result": true,
    "evidence_sha256": "<검증 자료의 SHA-256 소문자 64자리>"
  }
]
```

- 검증한 크기와 작업만 기재하세요. 상한은 등록한 모든 조합과 허용할 참조 이미지 수에 적용되어야 합니다. 서버는 관리자가 확인한 기록을 신뢰하고 승인 시점의 값과 비교합니다. 증빙 해시는 자료를 식별하는 값이며 공급자가 발급한 전자서명을 검증하지는 않습니다.
- 같은 연결 버전에 신규 전송용 기록은 하나만 두세요. 변경 전 기록은 `"lookup_only": true`를 추가해 미확정 비용 조회용으로 남길 수 있습니다. 만료된 기록으로 새 전송은 불가능합니다. 연결이 해제되거나 키가 바뀌면 원래 계정의 기록을 별도로 확인해야 합니다.
- 전송 중지는 `SKILL_IMAGE_CONSENT=false` 또는 `SKILL_IMAGE_PROVIDERS=[]`로 설정하고 API와 두 워커에 반영하세요. 승인이나 정산 기록은 유지됩니다.

#### 공통 중지와 비용 대조

- 응답을 잃었다면 같은 요청을 다시 보내지 마세요. 서버에서 DB와 원래 연결에 접근할 수 있는 담당자가 `backend/`에서 `python -m app.services.skill_receipts TENANT_UUID ORG_UUID ITEM_UUID`로 원래 키의 최종 금액만 조회하고 대사할 수 있습니다. 사진을 내려받거나 새로 만들지 않습니다.
- 공급자가 생성 전 미접수와 최종 무과금을 모두 확인한 경우에만 위 명령에 `--confirm-unsent`를 붙여 예약을 해제하세요. 실행 호스트와 OS 사용자 번호로 만든 감사 식별자와 근거가 기록됩니다. 응답 지연, 조회 실패, 접수 여부가 불확실한 환불은 미처리 증명이 되지 않습니다.

## 테스트

| 묶음 | 명령 | 걸리는 시간 |
|---|---|---|
| 개발하면서 고친 파일과 관련된 테스트 | `bun run test:related` | 보통 1~2분, 컴퓨터가 바쁘면 더 걸림 |
| PR을 올리기 전 빠른 점검(정적 검사와 목록 검사) | `bun run check` | 약 2~4분 |
| Docker 없이 돌릴 수 있는 전체 점검 | `bun run check:full` | 백엔드 단위 테스트 전체와 비슷함 |
| 백엔드 단위(SQLite) | `cd backend && uv run pytest -n 4` (빠른 장비는 `-n 8`까지) | 약 5~7분 |
| 백엔드 린트 | `cd backend && uv run ruff check .` (Ruff 0.16.5) | 수 초 |
| 프론트엔드 단위(vitest) | `cd frontend && bun run test -- --run` | 약 2.5분 |
| 프론트엔드 점검 | `bun run lint`, `bun run tsc --noEmit`, `bun run build` | 수 분 |
| 고른 PostgreSQL 통합 테스트(Docker 필요) | `bash scripts/run-isolated-postgres-tests.sh paths tests/integration/test_x.py` | 약 1분 + 테스트 시간 |
| PostgreSQL 통합 테스트 전체(Docker 필요) | `bash scripts/run-isolated-postgres-tests.sh shard-1 --manifest <file>.json`을 `shard-4`까지 차례로 실행 | CI에서 묶음마다 5~8분 |
| E2E(Playwright) | `cd frontend && bun run test:e2e` | 프로젝트에 따라 다름 |

- CI에서 실패한 PostgreSQL 테스트를 고칠 때는 로그에 나온 이름을 그대로 복사해 `paths` 뒤에
  따옴표로 묶어 적습니다. 예: `"tests/integration/test_x.py::test_name[param]"`. 파일이나 테스트를
  여러 개 적을 수 있고, 경로는 지금 폴더, 저장소 루트, `backend/` 가운데 어디를 기준으로 적어도 됩니다.
- 전체를 돌릴 때는 네 묶음(`shard-1`~`shard-4`)을 씁니다. `shard-1`부터 `shard-3`까지는 테스트를 네 개씩
  함께 돌리고, 작업자마다 DB를 따로 씁니다. `shard-4`는 컴퓨터가 바쁘면 실패할 수 있는 파일
  (`backend/tests/integration/time_sensitive.txt`)을 한 번에 하나씩 돌립니다. `MOLDY_PG_WORKERS=1`을 주면 모든
  묶음을 한 번에 하나씩 돌립니다.
- `all`은 같은 테스트를 한 번에 하나씩 끝까지 돌리지만 1,800초가 지나면 멈추므로, 다 돌기 전에 끊길 수 있습니다.
- 이 명령들은 일회용 PostgreSQL 16 컨테이너를 띄워 마이그레이션하고 통합 테스트를 돌린 뒤, 만든
  것을 기록해 정리할 수 있게 합니다. `paths`는 정리까지 스스로 확인합니다. 묶음을 돌린 뒤에는
  `cd backend && uv run python ../scripts/check-isolation-cleanup.py ../<file>.json`으로 확인합니다.
  `<file>.json`은 `.omo/evidence/project-restart-consolidated-roadmap/`에 새로 만들 파일이어야 합니다.
- `tests/integration/`은 기본 pytest 실행에서 빠집니다. 실행기가 띄우는 DB가 있어야 하므로 위
  명령으로 실행합니다.
- 로컬 E2E와 [verify-moldy](.agents/skills/verify-moldy/SKILL.md)는 실행마다 별도 Portless HTTPS 주소와 임시 인증서를 사용합니다. 개발 서버를 미리 켤 필요가 없습니다. 고정 포트로 E2E를 실행하려면 `E2E_PORTLESS=0`을 지정하세요.
- E2E는 기본으로 scripted 모델을 써서 LLM 키가 필요 없습니다. 포트 격리와 시드 계정은 [E2E 가이드](docs/e2e-coverage.md)를 참고하세요.
- 실제 모델로 확인할 때는 셸에 `LITELLM_BASE_URL`과 `LITELLM_API_KEY`를 두고 `bun run --cwd frontend test:e2e:live`를 실행합니다. 모델 사용료가 들고, 한 번에 250번까지 부릅니다.
- CI는 백엔드, PostgreSQL, 타입 검사, 프론트엔드, OpenFGA 모델, E2E smoke 작업을 병렬로
  돌리며 전체 약 20분 걸립니다.
- Git 훅은 저장소 루트에서 `bun install`을 실행하면 켜집니다.
- `bun run test:related`는 커밋하지 않은 변경을 봅니다. 그런 변경이 없으면 브랜치에서 바뀐 파일을 모두 봅니다.
  백엔드는 고친 테스트와 바뀐 모듈을 불러오는 테스트를 가까운 순서로 30개 파일까지 돌립니다. 프론트엔드는
  Vitest가 찾은 관련 테스트를 모두 돌리므로 공용 파일을 고치면 오래 걸립니다. 바뀐 프론트엔드 파일이 60개를
  넘으면 Vitest를 건너뜁니다. PostgreSQL 통합 테스트, E2E, `office`와 `packages`의 테스트는 돌리지 않습니다.
- `git push`를 하면 push하는 파일에 필요한 정적 검사와 관련 테스트가 먼저 돕니다. 실패하면 고치는
  방법도 함께 나옵니다. 검사와 고치는 방법은 [scripts/pre_push_checks.py](scripts/pre_push_checks.py)에
  모여 있습니다. 전체 테스트는 PR에서 실행합니다.
- 훅이 6분쯤 넘게 걸리면 GitHub이 기다리던 SSH 연결을 끊습니다. 오래 걸리는 push는
  `GIT_SSH_COMMAND="ssh -o ServerAliveInterval=30" git push`로 보냅니다.

## 문서

| 문서 | 내용 |
|---|---|
| [docs/docker-quickstart.md](docs/docker-quickstart.md) | Docker Compose로 전체 스택 실행 |
| [docs/operator-setup.md](docs/operator-setup.md) | 운영 설정, 첫 운영자, 계정 메일, TLS, RLS |
| [docs/org-authz-operations.md](docs/org-authz-operations.md) | 조직·OpenFGA 권한 단계적 적용 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 시스템 아키텍처 |
| [docs/PRD.md](docs/PRD.md), [docs/PRD-screens.md](docs/PRD-screens.md) | 제품 요구 사항과 화면 |
| [docs/design-docs/index.md](docs/design-docs/index.md) | 기억 정책(ADR-025), 워크플로 실행(ADR-026) 등 아키텍처 결정 기록 |
| [docs/exec-plans/index.md](docs/exec-plans/index.md) | 실행 계획 |
| [docs/marketplace-resources-prd.md](docs/marketplace-resources-prd.md) | 마켓플레이스 |
| [docs/agent-api.md](docs/agent-api.md) | Agent API |
| [docs/tool-setup-guide.md](docs/tool-setup-guide.md) | 내장 도구 키 설정 |
| [docs/e2e-coverage.md](docs/e2e-coverage.md) | E2E 범위 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 개발 규칙 |

## 메인테이너

| 메인테이너 | 역할 |
|---|---|
| [@YooSuhwa](https://github.com/YooSuhwa) | 프로젝트 소유자 |
| [@ranian963](https://github.com/ranian963) | 리드 메인테이너: 에이전트 런타임, 권한, 백엔드와 프런트엔드 |

새 PR의 리뷰 요청은 [`.github/CODEOWNERS`](.github/CODEOWNERS)를 따릅니다.

## 기여와 라이선스

[CONTRIBUTING.md](CONTRIBUTING.md)를 봅니다. 보안 문제는 [SECURITY.md](SECURITY.md)의
절차로 알려 주세요.

[MIT](LICENSE). Copyright (c) 2026 Moldy contributors.
