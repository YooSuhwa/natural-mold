# D 스킬 반입과 평가

기준 d7471e6d4de409a0e4ba7143ef67b38e5bd205ea (FETCH_HEAD 일치, S0-1 포함). 전용 0749, codex/d-skill-intake-app. 공유 환경 파일 로드 중지, DATA_ROOT=/tmp/d0749/data, 전용 Docker PostgreSQL moldy_abcd_d 신규 생성 후 i118_execution_contract 조회. 테스트는 단일 프로세스.

## 0A·1A 및 0B·0C 1차
- H1–4, T05. skills/{staging,packager,package_hash,file_service,service}, skill_revision_service, skill_sandbox에 임시 경로와 리비전별 저장, 공통 파일 목록, 전체 바이트 검사, 선언 검증을 적용. ASGI 요청 한도는 skills/intake/body_limit. H6 운영 기본 격리. H7 업로드와 마켓 자동 생성 제거.
- tests/skill_intake/test_manifest 최초 7건 실패. 1차 회귀 95 통과 4 실패. 복원 오류 변환, 변경된 경로 새로 읽기, 등록된 Naver 필드 사용, 내장 셋 오류 주입과 생성 0회 검증 후 101 통과 (sandbox, package_hash*, packager_limits, revision*, upload*, skills_api_regression, skill_intake).
- SkillSpector 2.14.0 wheel SHA256 c3e5b68d1094562676cfaf2b12c15935cac06f7b9e9916498cec6b61419109af. 로컬 Linux Docker CPU 2, RAM 2 GiB, 네트워크 없음. 합성 메모 SAFE 0 complete, 의존성 + 빈 OSV CAUTION incomplete. Apache-2.0, webshells.yar 내 DRL-1.1 참조 별도 배포 검토 필요. 배포하지 않음.
- 진행 중. 저장 증거와 사용 권한 연결, 검사 작업, 관리자 정책, 신규 출처, 평가와 화면, 후속 검증은 아직 완료 전.

## 0A·1A–2C 저장과 권한
- i119d_skill_intake 단일 head. 신규 DB → i118 → i119d → i118 → i119d 성공. 별도 s0_abcd_d, PostgreSQL 16.15 DML 역할 S0 통합 6 통과. S0 실행 계약 포함 단위 77 통과.
- skills/intake/{workflow,evidence,scanner,policy,worker,review,sources}. 작업 종류 skill_inspect.v1, 대기·검토·확정·취소와 재검사. A는 내부 installation_id와 marketplace_installation_id를 구별하고, B는 Evidence.plan()을 고정한 뒤 check_skill_access로 S0 검증. 이 결과만으로 명령을 허가하지 않는다.
- 네트워크 차단 Linux CLI + 실제 로컬 작업 큐/SQLite로 재전송·충돌·중단·취소·확정·변조 3 통과. 1차 넓은 회귀 1113 통과 4 실패. 빌더 경로 불변성, 마켓 준비 시 모델 호출 0회 및 내장 자료 오류 보존으로 수정. 마켓 D API와 해당 회귀 24 통과 (검사기 대역). 재검증 진행 중.
- 관련 공용 경로는 authz, approvals, models, router_registry, jobs/builtin, scheduler, runtime_preparation, authorized_runtime, marketplace, tenant_guardrails 및 실행 파일 검사. 공통 서비스/테이블 복제 없음. 검사 정책 기본 off, S0-1 설정 유지. 중앙 정책과 신규 설치를 별도로 전환. 운영 배포와 A/B/C 실제 통합 전.

## 0C·4A–4C 평가 백엔드
- H5 수정 전 시험 스크립트 생성, 실제 연결 주입과 명령 허용을 잡는 3건 실패 확인. 평가 워커에서 연결 해석·실행형 점검을 제거하고 B의 제한 승인 없는 명령 차단. 큐 시험의 임의 회사·사용자를 실제 소유자로 수정. 직접 명령과 자동 생성 모델 호출은 승인 구현 전까지 중단.
- app/skills/intake/{evaluation,paid}, skill_evaluation_*와 skill_revision_service. 견적은 유효한 설치·검사, 사례·후보·가격·연결 버전과 만료를 묶음. 서로 다른 과금과 전송 동의, S0 reserve_bundle, 단일 전송과 정산, 누락 시 중단. v1 저장 결과 읽기 보존, 새 유료 요청은 v2만 허용.
- tests/skill_intake tests/test_skill_evaluation*.py tests/test_skill_builder*.py tests/authz/test_f13_skill_evaluation.py 300 통과. 실제 SQLite 워커, 로컬 검사기 및 모델 대역. 12회 예약/10회 실측/2회 해제, 응답 유실 시 재전송 없음, 변조 0회, PUT·DELETE와 이전 자료 유지. macOS 정규식 실행은 별도 프로세스 CPU·벽시계 제한, Linux에서는 주소 공간도 제한. 운영 모델·약관·청구 검증 미수행.

## 2B–3B 출처와 운영 검증

- app/skills/intake/{attachments,github,maintenance,osv,tools}. 검사기 Docker 이미지는 사전 수집 wheel의 SHA256SUMS 검증과 --network none으로 빌드. OSV 저장소 교체와 손상 시험은 합성 자료만 사용했다. 실제 GitHub 통신·외부 취약점 피드와 LLM 전송은 하지 않았다.
- tests/skill_intake/test_lifecycle.py 및 test_workflow.py 10 통과. 관찰 모드 201 유지, 강제 모드 레거시 409 재개, 승인 후 별도 설치, 빌더 버전, 주기 작업, 만료 정리. 테스트용 검토 권한 대역 사용. tests/skill_intake/test_sources.py 합성 GitHub·첨부 검증.
- 전용 PostgreSQL s0_abcd_d 제한 역할에서 tests/integration/test_execution_contract.py 및 test_skill_intake_pg.py 7 통과. tests/authz/test_private_skill*integration* 별도 PostgreSQL 복제 DB 6 통과. 초기 드라이버 psycopg2 누락은 URL을 설치된 psycopg로 지정해 해결.
- 평가 단가와 중지 회귀 재현 후 제공자와 모델을 함께 조회하고 예약 직전 재검증. 중도 취소 시험의 잘못된 대역도 교정. 재시작 시 조직·사용자가 같은 S0 요청만 정리. test_evaluation 및 test_h07_skill_evaluation_tenants 합계 14 통과. 권한 검사 규칙에 맞춰 부모 조건은 authz/skill_binding_scope.py로 통합.
- 문서 등록 docs/document-inventory.yaml 갱신. docs consistency 286건, ADR 36건 통과. 프런트엔드, 전체 회귀 재검증과 항목별 인수표 후속 기록 예정.

## 1C·2C·3B·4C 화면 검증

- 전용 3314/8314 및 일치하는 CORS, 별도 DATA_ROOT. Next 실제 화면과 FastAPI 라우터, SQLite, 테스트용 사용자와 CSRF 대역. 영문과 한국어, 1280·390·320px. upload 탭 → 검사 → 새로고침 → 설치, 첨부 전용 업로드 201 → 접수 202 → Linux 격리 검사 → 설치 → 재검사 대기 → 완료 확인. 관리자로 검토 정책 저장·원복 각각 200. 평가 항목 생성 → 합성 단가 견적 → 한쪽만 동의 시 버튼 비활성, 실행 요청 0건. 로그인, 실모델과 외부 사이트는 사용하지 않았다.
- 로컬 화면은 output/playwright/d의 intake.png, mobile.png, attachment.png, admin.png, consent.png, eval-en.png. 제품에 포함하지 않는다. 명령 기록은 /tmp/d0749 한시 보관. 전체 제품 E2E를 통과했다는 의미는 아니다.
- 변경 경로 Vitest 18개 파일 113 통과. tsc, 변경 파일 ESLint, lint:design-system, lint:i18n, lint:a11y, lint:type-safety, lint:frontend-architecture:strict 통과. 기존 구조 경고는 남아 있다. 신규 두 시험에서 주의 31점 판정 교체 시 확인 초기화, 견적 교체 시 동의 초기화 확인.

## 독립 검수와 수정

- 최초 검사기 대조에서 탐지 결과가 있는 8개 시드가 scanner_failed였다. 2.14.0 출력의 id와 location.file을 사용하도록 교정했다. 수정 전 KeyError 재현, 교정 후 실제 고정 이미지로 12개 모두 파싱했다. 기밀 원문을 남기지 않고 규칙과 상대 경로, 시작·끝 줄을 저장한다. 분석이 부분 완료된 두 건은 자동 허용하지 않는다.
- 변조한 텍스트의 소유자 조회 200을 재현했다. 파일 및 본문 GET에서 응답에 담는 바이트의 검사 해시를 대조하고, 도구와 모델 호출 직전에도 마운트를 확인한다. 재현 시험 409. 기존 조회·실행 권한과 별도로 확인한다.
- 견적 ID 재전송 시 평가 셋을 잠그고 같은 실행 ID를 반환한다. 기존 셋에서 항목 생성을 별도 1회 견적으로 요청할 수 있다. 생성안은 검토 후 새 셋으로 저장한다. 제안이 통과율과 버전 통계에 섞이던 오류, 종료 후 목록에 대기 상태가 남던 오류를 수정했다. 설치를 다시 실행하지 않는다. 준비 API의 구형 모델 생성은 409로 제한했다.
- 신규 엔드포인트 27개를 반영한 권한 수 검증, 70개 스킬 라우트의 정책별 수, CSRF 및 익명 접근 검사. 기존 의존성 기준표는 그대로 두고 DB 조회를 intake/requests로 옮겼다. 테스트 DB가 없는 런타임 픽스처에는 실제 소유 스킬과 회사·조직을 등록했다. 기본 경로 검증은 DATA_ROOT 직접 설정 대신 MOLDY_TEST_RUN_ROOT=/tmp/d0749로 격리했다. 네 가지 실패가 포함된 묶음 재실행 176 통과.
- 실제 권한을 부여하지 않은 사용자 거부, 회사 관리자 역할 부여, 잘못된 digest 거부, 승인 후 중복 거부까지 재검증. 기존 관리자 대역 제거. 생성·통계·사용성 후속 회귀 22건 및 변경 후 17건 통과. 브라우저의 후속 생성 실행은 로컬 대역만 사용했고 최초 견적 검증과 별도다.

### 내장 시드 12개

사용자 파일을 사용하지 않았다. 저장소의 app/seed/system_skill_packages를 전용 임시 디렉터리에 복사해 L0 및 격리 CLI만 실행했다. 패키지 내 명령은 실행하지 않았다. 개발 환경, 샌드박스 설정 꺼짐, 빈 OSV, 한 번씩 순차 실행, 2 CPU, 2 GiB, 네트워크 없음, cgroup memory.peak 기준이다. 파싱 수정 직후 p50 3.24초, 최근접 순위 p95 8.14초, 최대 177,979,392바이트, 재검사 2/12다. 이후 미완료 사유 라벨을 추가했다. 운영 성능 보장이나 담당자 오탐 판정에 쓰지 않는다.

|시드|초|점수·원권고|몰디 판정|확인할 규칙|
|---|---:|---|---|---|
|deep-research|1.92|0 SAFE|허용|없음|
|docx-document|3.23|32 CAUTION|재검사|AE1 LP3 ME1, 부분 분석|
|hwpx-studio|3.09|0 SAFE|허용|없음|
|image-generation|4.84|65 DO_NOT_INSTALL|차단|TT3 LP3 ME1|
|markdown-document|4.28|7 SAFE|확인|LP3 ME1|
|openwiki|3.50|37 CAUTION|확인|AST4 LP3 ME1 TT2|
|patent-hwpx-generator|8.14|7 SAFE|확인|LP3 ME1 MN1|
|pptx-presentation|3.10|32 CAUTION|재검사|AE1 LP3 ME1, 부분 분석|
|pptx-studio|3.25|0 SAFE|허용|없음|
|verified-document|2.92|7 SAFE|확인|LP3 ME1|
|xlsx-spreadsheet|4.48|7 SAFE|확인|LP3 ME1|
|xlsx-studio|2.80|0 SAFE|허용|없음|

원본 시드와 배포 상태는 변경하지 않았다. TT3와 부분 분석 2건은 운영자가 원인을 분류하고 재검증할 때까지 공개 전환 대상에서 제외한다.
