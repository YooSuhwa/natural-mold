# 대화 입출력 보호 1단계 개발 기록

2026년 12월 2일 원격 `main`을 갱신한 결과는 `35f20c6ae`였다. 기획서가 검수한 커밋과 일치한다. 신규 회사 설정은 기본 꺼짐이다. 1단계 서버는 모든 제품 경로를 미적용으로 보고한다. 웹 한 턴의 실시간 집행은 2단계 검수 대상이다. [기획서와 단계별 통과 기준](2026-12-02-moldy-web-slack-ingress-pii-plan.html#plan)

## 접수와 저장 계약

| 경계 | 1단계에서 확인할 수 있는 동작 |
|---|---|
| 정책 읽기 | `conversation_gate.policy.read_admission_policy`가 회사 설정, ETag, 템플릿과 발행판, 필수 검사기와 적용 상태로 정책 버전을 계산한다. 회사가 잠근 규칙을 포함한다. |
| 접수 | `ingress.admit`는 일반 사용자 텍스트와 등록된 식별자를 검사하고 저장할 값과 `Admitted`를 돌려준다. 증표가 주체·대화·용도·출처·정책 버전·값의 해시를 묶는다. 미적용 경로는 검사 상태가 `not_required`이다. |
| 첫 기록 | `post_to_inbox`, `seal_delivery`, 채팅·채널의 `accept_owned_execution`에서 증표를 확인한다. 누락·변조는 쓰기 전에 거절한다. 편집·재개 명령의 암호화된 전달 정보는 기존 명령 영수증에 남는다. |
| 접수 정책 고정 | `pin_admission_guardrails`가 대기 입력에 증표의 정책 버전·검사 상태·검사기 버전을 적는다. 커밋은 호출자가 맡는다. 회사 정책을 적용해 검사한 입력은 정책 내용도 함께 고정한다. 배정 전에 회사 설정이 바뀌어도 그 입력의 기준을 복원할 수 있다. |
| 저장 출력과 공개 출력 | `egress.protect_storage_event`는 실행의 업무 경로로 대상을 구분한다. `protect_recipient_frame`은 읽기 권한을 확인한 대상과 현재 정책을 받는다. 이번 계약이 처리하는 출력은 루트 assistant의 완결된 텍스트와 허용된 숫자형 사용량이다. 강제 모드의 미지원 이벤트는 보류한다. |
| 정책 오류 | 정책 거부·미등록 필드·입력 한도·증표 오류는 422, 필수 검사기·시간 제한·정책 변경·필요한 키 부재는 재시도 가능한 503이다. `decisions.record_decision`은 본문 없이 서버 상관 ID·범위·판정 이유·정책 버전만 감사 기록에 남긴다. |
| 관리 권한 | 회사 가드레일의 `conversation-gate` 설정은 구성원 조회(SELF), 회사 관리자 변경(GOVERNANCE), CSRF 및 회사 공통 If-Match를 따른다. 회사 감사 화면은 관리자와 감사자가 자기 회사의 요약만 읽는다. |

### 가장 먼저 쓰는 곳과 공개하는 곳

아래 표는 백엔드의 저장·표시 담당과 화면 프리셋을 연결한다. 회사 설정 API의 `effective`에서 현재 보호하는 경로를 확인할 수 있다.

| 입력과 수신자 | 첫 저장 또는 표시 담당 | 보호 연결 시점 |
|---|---|---|
| 일반 웹 전송, 본인 | `ag_ui_start.accept_start` → 자료 동결 → Inbox 입력 → `ag_ui_start_effects.apply_start_effects`의 제목·첨부·감사 | 2단계 일반 텍스트. 원본 digest 후 탐지하고, `find_or_reserve` 잠금 안에서 권한·버전·해시를 재대조한다. |
| 실행 저널·라이브·이어보기, 현재 열람자 | `langgraph_event_delivery`의 저널·브로커·트레이스 분기, `ag_ui_read_target`·`ag_ui_read`·`ag_ui_snapshot`의 프레임·커서·스냅숏 | 2단계. 저장 전 검사와 전송 직전 검사를 함께 연결한다. |
| 인용·설정 테스트·Steer·에이전트 출처 입력 | `conversation_runs.inbox`, `conversation_run_steers`, `async_tasks`, `conversation_messages` | 별도 출처와 소유권을 유지한다. 인용·자료 발췌 및 그 밖의 프리셋은 일반 텍스트 한 턴 이후 검수한다. |
| 채팅 편집·재생성·승인 카드, 승인함 결정 | `ag_ui_fork`, `ag_ui_accept_resume`, `approvals.inbox`, `conversation_runs.commands`의 실행 미리보기·전달 정보·승인 메모 | 봉인·미리보기 경계는 1단계. 자유 메모와 변경 인자의 정책 집행은 3단계다. |
| 빌더·설정 Assistant·워크플로 편집 | `builder_session_service`, `skill_builder_service`, `assistant_conversation`, `workflows`의 세션·수동 인계·초안 | 3단계. 전용 세션과 브라우저 쪽 첫 저장을 함께 검사한다. |
| 파일·대화 메타·피드백·기억 | `routers/uploads`, 대화 제목·목표·고정 요약, `routers/feedback`, `services/memory_checks` | 별도 쓰기·소유권·기억 쓰기 규칙을 유지한다. 파일과 공유 화면은 별도 검수한다. |
| 예약·외부 채널·외부 Agent API | 트리거·워크플로 예약, 채널 설치·발신, Agent API의 전용 접수 서비스 | 예약은 확장 범위, Slack은 4단계 이후, 외부 Agent API는 별도 개발이다. |

### 스키마와 운영

`i68_conversation_gate`는 `i67_workflow_edit_conversation` 다음의 추가형 마이그레이션이다. `conversation_run_inputs`의 새 정책 열 네 개는 기존 행에서 NULL이다. `ag_ui_command_receipts.request_digest_version`의 기본값은 `sha256-v1`이다. 원문 보관 금지 접수 계약은 완전한 요청의 정규 digest에 회사별 파생 키로 HMAC을 적용한다. 재시도는 기존 영수증에 기록한 알고리즘과 키 판을 사용한다. 보관 중인 키를 확인할 수 없으면 접수를 보류한다.

선택적 웹 요청 크기 제한은 `CONVERSATION_GATE_AG_UI_MAX_BYTES`로 설정한다. 미설정 시 기존 클라이언트의 전송 한도를 유지한다. 새 정책 설정 PUT은 16 KiB로 제한한다. 두 경로 모두 실제 수신 바이트를 세며 한도 초과 시 JSON을 파싱하기 전에 413을 반환한다. Uvicorn 접근 로그와 앱의 해당 권한 거부 감사는 경로 템플릿을 사용한다. 앞단 프록시 로그·디스크 버퍼와 운영 탐지기의 시간 예산은 배포 환경 검수 항목이다.

## 검증 기록

코드 변경 전 백엔드 48개 파일 605건, OpenAPI·경계 검사 13건, 격리 PostgreSQL의 Inbox·명령 영수증 9건이 통과했다. 605건에는 외부 Agent API 8개 파일 전체 87건이 포함된다. 프런트엔드 회사 설정·메뉴 기준선은 7개 파일 43건이다.

변경 후 통합 검수에서 백엔드 1,280건이 통과했다. JUnit 결과에는 92개 테스트 모듈이 기록됐다. 외부 Agent API의 87건도 이 실행에 포함된다. 프런트엔드 회사 설정·메뉴·감사 컴포넌트 8개 파일 53건이 통과했다.

일회용 PostgreSQL 16에서 기존 데이터가 있는 DB를 i68로 올렸다. 마이그레이션과 Inbox·명령 영수증·승인·워커 배정 회귀 13개 파일 46건이 통과했다. 기존 열 조회와 새 접수, 두 회사로 나눈 제한 DB 역할의 읽기·쓰기 격리, 불일치한 검사기 버전 거절, 증거가 남은 상태의 다운그레이드 거절을 확인했다.

백엔드 Ruff 린트와 Pyright가 통과했다. 저장소 전체 포맷 검사는 기준 커밋과 이번 브랜치에서 같은 기존 파일 50개를 지적했다.

격리 PostgreSQL·FastAPI·Next.js·Chromium으로 회사 관리자와 같은 회사 일반 구성원을 검증했다. 관리자가 강제와 원문 보관 금지를 저장한 뒤 새로고침해도 설정과 버전이 유지됐다. 웹·외부 Agent API를 포함한 여섯 경로의 실제 상태는 모두 미적용이었다. 새 감사 1건의 메타데이터는 설정 모드와 정책 버전만 포함했다. 구성원의 설정 변경과 회사 감사 조회는 403이었다. 두 브라우저 시나리오에서 콘솔 경고·오류가 없었으며 검증 스택을 종료했다.

로컬 실행 로그·JUnit·테스트 파일 목록은 저장소 아래 `output/analysis/conversation-gate-phase1/`, 관리 화면 결과·캡처는 `output/e2e-captures/20261202-conversation-gate-settings/`에 있다. 원본 기획서의 검수 기준을 따라 2단계는 사용자 확인 후 진행한다.
