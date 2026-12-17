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
