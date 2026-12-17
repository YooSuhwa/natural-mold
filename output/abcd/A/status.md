# A 도구·검색·MCP

- 전용 db34, codex/a-tools-search-mcp-app. 2026-12-17 origin/main = FETCH_HEAD = d7471e6d4de409a0e4ba7143ef67b38e5bd205ea. S0-1 포함, enforce 유지.
- 공용 환경/데이터 링크만 확인. MOLDY_DISABLE_ENV_FILE, 별도 DATA_ROOT와 db34-abcd-a 전용 PostgreSQL moldy_abcd_a. 빈 DB에서 i118_execution_contract 적용 후 SELECT 확인. 기준 tests/execution_contract 68 passed (12.67s).
- 00 점검 중. enqueue, link_retry, bind_chat, 승인 재개, 효과·예약·정산은 S0 재사용. 체크포인트 연결 대기와 승인 구별, 도구 정의·계정·목적지 고정 확인 필요.
- 이후 A, B01/02/03a/04/03b, C01, C02 순서. B05/06, C03, C04, B07, B08은 기획서의 품질·비용·의존성 조건별로 검증하고 미달 시 비활성 유지.
- B와 호출 계획·승인, C와 연결 대기·위임 중단, D와 설치 증거 경계가 겹침. 실제 병합·CI·배포 제외.

## 00
- 87·96·107 / G01·02·04·05·06·10 / T01·09·10. 서버 체크포인트 대기는 ag_ui_server_submission → execution_contract/chat에서 lease·대상·조직·사용자를 검증하고 connection으로 소비. input·retry는 기존 S0 유지.
- 46·48·62·80·110. services/chat/runtime_context → authz/tool_definitions, execution_pins, execution_access → execution_contract/effects. 계정 없는 MCP도 등록·승인·연결·목적지·차단 상태를 재확인하고 계획에 연결 버전과 필수 여부를 포함. chat_recovery/identity의 이전 해시 입력에서 추가 필드 제외.
- tests/execution_contract/test_tool_plans.py 신규 2건 미구현 실패 후 통과. 기존 회귀 375건 중 연결 수 호환 실패 2건 확인 후 ResourcePin에 정의를 결합. 변경 파일 pyright 오류 0. 재실행 중.

00 재실행 375 passed, pyright 0. 393586273.

## A · B01
- 27·28·49·108 basic_tools.py 계산기와 기간 계산, 프롬프트 및 일반·준비 조립, 재개·복구. basic_tools_v2 기본 OFF. a_db34_tool_plans가 i118 다음으로 버전을 보관하며 마감과 접수 시각은 S0 사용. 전용 PG upgrade 성공.
- 29·99·109 기존 memory_paths, memory_context 정책과 memory_write_boundary/writes/policy 회귀. 10~15 B01 기존 검색 전환 전 정책과 HTTP 대역. tests/execution_contract 포함 합계 161 passed. ruff, 변경 pyright 0.
- 사용자·브라우저 시간대, 예약 지연 실행, 메모리 후속 작업 철회는 추가 검증 필요. 실모델·실서비스 검증 전.

## B02
- 04·08·09 credentials/definitions/tavily, company_use, tenant_encryption, rotation, services/tenants/company_credentials, routers/credentials. 회사 전용·고정 목적지, 공용 시험 차단, 지정 조직 및 선택 키 보호. 회사 키 전용 0x02 봉인과 회전, 기존 공유 키 0x01 유지.
- 정의 총수 회귀 22 예상/23 실제를 확인하고 기존 22개 + 회사 전용 신규 1개로 명시. tests/test_tavily_company_keys.py, test_tenant_data_keys*, test_credential*, test_f10_decrypt_boundary 합계 115 passed.

## B03a
- services/search_credentials, tool_request_plan, research_search_policy, recovery_tool_middleware 및 research_dispatch, 독립 a_db34_search. 신규 경로 research_company_keys 기본 OFF. 승인·소속·연결 버전·긴급 중지 확인 후 S0 전송권/금액 예약과 월 집계를 원자적으로 저장. 응답 유실 시 unknown 보류. 테스트 중 잠금 순서 위반 수정 후 재검증.
- tests/execution_contract/test_search_dispatch.py 7건 포함 151 passed (HTTP 대역). PostgreSQL 공통·검색·연결 회귀 18 passed. 기존 단위 목록 1255 passed (작업 중 기준). ruff, 변경 pyright 통과. 실키 전환·과금 대사 별도.

## B04 API
- routers/tenant_search, org_research_search, services/search_probe, search_readiness. 회사 버전과 조직 버전을 따로 검사. 중복 시험은 기존 결과를 반환하고 조직 횟수와 분리. S0 identity/budget/effects는 search_probe 회사 작업에만 회사 범위를 허용. 서버가 꺼져 있거나 단가가 없으면 시험을 거부.
- tests/authz/test_e07_company_credentials의 신규 GET 404 실패 후 구현. 회사 경로·정책·복호화·검색 65 passed. 시험 HTTP는 CredentialTester 대역. 설정 UI와 별도 PG 시험 진행 예정.

## B04 화면
- frontend company-search-tab, company-credential-dialog, org-web-section. 공용 자격증명 외 Tavily 숨김, 시험 동의·탭 재시도 키 유지, 조직별 월 잔여 횟수와 초기화 시각, 웹 정책 분리 저장.
- 신규 API·S0 91 passed. 화면 회귀 7개 파일 143 passed. tsc, ESLint 오류 0, 번역·디자인·a11y 검사. 새 쿼리 키 위반 1건 수정 후 architecture strict 신규 0.
- 3311/8311, 전용 moldy_e2e_scripted_research_abcd_a. Playwright 실제 회사 설정 데스크톱 중지·단가 저장, 390px 가상 화면 합성 키 등록·조직 지정·선택 저장, 조직 웹 정책 수정·저장, 문서 가로 넘침 0. 실제 Tavily 전송 OFF. PR/CI 제외.

## B03b 로컬 전환
- 두 도구에서 hosted_api_key, 설정 예시, 조직 미설정 예외 제거. OFF·미지원 경로는 전송 차단. 배포·기존 운영 워커 정리·회사별 운영 키 등록은 하지 않음. tests/fixtures/search_dispatch는 전송 형식 단위 시험에서만 인증 범위를 공급. test_search_dispatch는 실제 S0 경로와 HTTP 대역 사용.
- 68 passed. 3311/8311, 전용 moldy_e2e_scripted_research_cut_abcd_a. deep-research-upgrade-fallback.spec.ts가 회사 키를 실제 API로 등록하고 이전 설치본을 갱신. 첫 실행에서 전송 전 기간 거절이 recovery_effect_unconfirmed로 처리되는 결함 재현. 검색 거절과 전송 개시를 구분한 뒤 1 passed (19.9s). 실제 채팅·PG·회복 경로, 스크립트 모델과 루프백 Tavily 503, SearXNG 200, 원본 인용 복원, 미지원 기간·권한 해제 시 추가 전송 0. 실제 외부 호출 없음.

## C01 및 C02 순환
- routers/agents, services/prompt_preview, tool_manifest_preview, agent_update_service, dependency_graph, form-mode/draft-preview. 조회와 편집 분리, 생성·편집 시 저장 전 현재 채팅 기준 추정, If-Match 충돌 검사. 기존 승인된 링크를 투영한 뒤 저장본 실행 조립 재사용. 3개 에이전트 순환 MissingGreenlet 재현 후 저장 전·조직 잠금 안 재검사.
- 미리보기 405 및 신설 에이전트 이름 규격 422 수정 후 71 passed, 위임 재확인 2건 실패 수정 후 48 passed. 실제 수동 생성 화면에서 1440/390px 초안별 본문 일치, 페이지 넘침 0. Next 언어·테마 전체 조합과 예약 실행·실행별 차이·토큰 정확도는 미확인. 신규 자식은 예상 상태.

## C02 검사 전 단계
- backend/app/services/skill_requirements, marketplace/dependency_plans, intake_boundary, a_db34_install 및 설치·갱신·생성 경계. 승인된 대상만 요구사항으로 저장. 리비전·ETag 분리, 15분 계획과 경로별 검사. 검사 결과를 클라이언트가 지정할 수 없음. tool_installation_v2 기본 OFF. v2는 OFF여도 기존 경로로 우회 불가.
- test_installation_dependencies, OpenAPI 5 passed. 마켓·스킬 회귀 330 passed, UI 회귀 44 passed, 전용 PG 19 passed. T03의 required+202 pending으로 활성·설치 0건 확인. D의 201 실검사·설치·활성화·재확인은 미통합. 전용 DB 실제 브라우저에서 스킬 설정에 필수 조회 추가·저장·새로고침, 390/1440px 확인.

## C04 승인 전 경계와 경합 검증
- delegated_child_control, child_tasks/persistence, agent_update_service 및 dependency_graph. 실제 실패 3건과 요청 비용 허용 근거가 없어 일반·준비 채팅의 1단계 유지. S0 요청의 부모 경로·실행 주체·마감과 정지 여부 확인. 모델 비용은 기존 S0 영수증, 검색은 회사 예약만 사용. 다단계 설정·추가 위임 예산은 출시 조건 전 보류.
- 중첩 task와 순환 코드 시험 2건 실패 재현 후 167 passed. 원래 마감·참여자 추가 시험 포함 test_parallel 4 passed, 변경 잠금 순서와 편집 55 passed. 전용 PostgreSQL 27 passed. 8311 인증 세션에서 실제 두 방향 동시 저장 200 1건, 422 delegation_cycle 1건. 합성 v2 설치 예제에서 1440/390px 필수 경로 2개, 검사 보류, 가로 넘침 0.

## C02 재검수
- 잘못된 D 해시, 같은 노드의 여러 경로 시험에서 2건 실패 확인. 두 해시 형식·고정 행 전체를 대조하고 필수 연결과 추가 동의를 분리. 게시 시 v2 모델 주소 제외. 사라진 도구를 명시적으로 해제할 수 있게 보완. 자동 연결은 금지. 계정별 실제 동의와 설치 완료는 D 검사 이후 통합 필요.
- 333건 중 새 리비전 인자 오류 1건을 고친 뒤 설치·리비전 50 passed, pyright·ruff 통과. 전체 재실행 예정.

## A 시간대
- me_settings, org_research_search, tool_request_plan, conversation_ag_ui_commands, execution-timezone-section. 사용자 preferences → AG-UI 브라우저 → 조직 → 회사 → 서울. 조직 If-Match, 개인 null 자동·잘못된 이름 거절. 채팅 기본 도구 v2일 때만 고정. CORS에 시험 멱등 키와 브라우저 시간대 허용. 스케줄러의 예정 시각 전달은 S0 일반 채팅 밖.
- API와 접수 기준 실패 2건 확인 후 75 passed. 개인 설정 누락 대역 및 번역 범위 수정 후 FE 19개 파일 244 passed. 실제 모바일 390 개인 뉴욕, 데스크톱 1440 조직 런던 저장 후 새로고침 200, 넘침 0. ruff·pyright, tsc·ESLint 변경 파일 통과.

## 검색·설정 통합 재검증
- 3311/8311 실제 API와 PostgreSQL, 스크립트 모델, 루프백으로 바꾼 HTTP 전송. 같은 Idempotency-Key 동시 2회 + 결과 재조회 1회. 공급자 시험 요청 1회, research_probes success 1건, execution_requests succeeded 1건, execution_company_charges 1건 USD 0.01000000. 실제 유료 호출 없음. 검사 도중 삭제된 키는 결과를 덮어쓰지 않음.
- deep-research-upgrade-fallback.spec.ts 1 passed (22.4s). 스킬 갱신, 채팅 대체 전송·기간·인용 복원·정책 변경 포함. ruff 4753개 파일 포맷, 변경 파일 pyright 0. 문서 검사에서 status.md 미등록 확인 후 docs/document-inventory.yaml에 등록, 286개 문서/36 ADR 통과.

## C01 재검수
- Assistant attach_guard 경로에서 반대 연결 저장 성공, 동명 도구 일괄 처리, 본문 자동 삭제 지시, 문서 도구 OFF 때 미지원 read_document 안내를 각각 재현. 조직 잠금 아래 순환 검증, 도구·MCP ID 지정, 기존 이름 요청은 유일한 대상만 처리. 안내를 최종 전달 도구 집합에 맞춤. prompt.md 지침 보존은 양쪽 설정에서 적용.
- Assistant·Builder·문서·미리보기·권한 회귀 262 passed. 이전 84개 경로 1624 passed, 권한·OpenAPI·자격 경계 114 passed. 실모델 지침 품질은 미확인.

## C02 갱신과 롤백
- keep_current가 파일은 유지해도 검사 전 v2로 설치 버전을 바꾸고 수정 표시를 지우는 사례를 재현. 해당 버전은 두 필드 모두 유지하고, 신규 설치·갱신에서 항목 잠금 후 대상 버전 확인. 검사 전 덮어쓰기·사본 추가 차단 포함 334 passed. 메모리·인증정보·MCP 261 passed.
- 비어 있는 전용 moldy_abcd_a에서 a_db34_install → i118_execution_contract → a_db34_install 왕복 성공. 기존 기록이 있는 운영 DB에서 데이터 삭제 실험은 하지 않음.

## A·B04·C01 경계 재검수
- 개인 설정 뉴욕을 브라우저 서울로 덮어 쓰는 미리보기 실패를 확인하고 calendar_zone을 접수와 미리보기에 같이 적용. 검사 응답 200·401·429·유실, 비용 미동의·중지 시 무전송, 결과 재사용과 단가 변경 409, 무관한 회사 변경 후 전송 1회까지 13 passed. HTTP·검사 응답은 대역.
- PostgreSQL 통합 27 passed 재실행. FE 번역·디자인·엄격 구조·접근성·타입 안전·E2E 위생·채팅 계약·tsc 통과. ESLint 변경 파일 오류 0, E2E 1파일 기본 제외 경고.

## 29·99·109 기억 후속 작업
- memory_trigger_memo, memory_consolidation, memory_settings_reads, memory_service, memory_writes. 모델 호출 전과 응답 후 정책 재조회, 읽기 금지 시 정리 제외, 예약 쓰기 기본 OFF에서 작업 생성 금지. 신규 예약 도구의 검토 제안에 출처 표시, 승인 직전 다시 검사. 직접 제안 API와 일괄 승인도 같은 경계 사용.
- 기존 코드에서 금지 시 예약 작업·제안 생성과 승인, 모델 대기 중 철회 등 8건 실패 후 통과. 거절된 입력은 예약 쓰기 허용 시에도 제외하는지 설정 두 상태로 확장. 전용 테스트 memory*, agent_memory_settings, member_quota_auxiliary, trigger_refused_request 428 passed, 경고 3건. 시간대 수정 후 전체 주요 84개 경로 1634 passed(기억 보완 전 시작). 기존 출처 없는 제안은 현재 저장 정책을 확인하되 이미 소실된 원래 예약 여부는 복원하지 못함.

## 08·27·28·47·58·108 독립 중지와 진단
- CALCULATOR_DISABLED는 날짜 v2를 유지하고 새 채팅 요청에서만 계산기와 안내를 제외한다. basic_version 1 기존, 2 날짜와 계산기, 3 날짜만. 3을 모르는 워커는 실행 거부. 기존 3요소 basic_tools_v2 메타데이터 유지. 예약은 S0 우선 규격대로 기존 경로. 미리보기에서 예약에 채팅 전용 안내를 붙이지 않음.
- 누락된 플래그 재현 중 pytest가 Settings를 출력해 상속된 두 공급자 키가 이 세션의 도구 출력에 노출됨. 해당 임시 로그 삭제, 이번 패치와 커밋 이력·전용 임시 파일에서 값 불검출, 이후 검증 환경에서 제외. 키 교체는 소유자 조치 필요. test_config 합성 표식 출력 실패 재현 후 app_env와 deployment_mode만 표시하도록 변경.
- 최신 3311/8311 스크립트 채팅 E2E 1 passed (26.9s), PG tool_request_plans basic_version=2, search_version=2 확인. 묶음 회귀 중 앞선 실행의 memory_tools 3회가 누적된 공용 테스트 카운터 때문에 준비 실행 6건 실패. 검증 본문은 유지하고 테스트마다 독립 Counter를 사용하여 재실행 중.

## 01·11·12·50·96·111 지출 재검수
- services/search_credentials.py에서 include_usage를 강제하고 search_depth별 최대치를 예약. 정수 사용량만 확정하고 빠지거나 잘못된 값·예약 초과는 unknown. 미상 시도에서 credits는 예약 기준이며 확정액은 execution_company_charges를 조회. 공급자 시험은 별도 basic 1크레딧 기준.
- 예상 금액과 다른 응답, 미상·잘못된 사용량, 전송 본문 등 8건 실패 후 72 passed. 실제 브라우저·전용 PostgreSQL·스크립트 모델·루프백 HTTP E2E 1 passed (32.0s). Tavily 성공 1크레딧 completed 1건 USD 0.01000000, 503 시도는 unknown·확정 원장 0, SearXNG는 0크레딧. 미지원 기간과 권한 철회 후 추가 전송 0건. 운영 지출 없음.
- 설정 진단·채팅·준비 실행·날짜·일반 도구 453 passed, 권한·OpenAPI·자격증명 117 passed. 경고 포함 세부 내역은 아래 최종 검증 참고.

## 92 미리보기 재검수
- 이전 초안 응답을 기다리는 중 편집하면 요청이 유지되는 사례를 재현. usePromptEstimate에서 초안·대상 변경, 화면 이탈 시 요청과 결과를 정리하고 AbortSignal을 apiFetch까지 전달. 취소 실패 1건을 재현한 뒤 훅·설정 25 passed. 실제 3311/8311 브라우저에서 첫 HTTP 요청을 지연시키고 지침을 바꿔 다시 실행. 1440·390px 모두 최신 지침만 표시, 가로 넘침 0.
- 연결 대기·도구 목록 회귀 342 passed. 전용 PG 연결 대기 경합·마이그레이션 37 passed, 공통·검색·MCP·위임 회귀 27 passed. 메모리 경고 재확인 49 passed.
