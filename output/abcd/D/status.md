# D 스킬 반입과 평가

기준 d7471e6d4de409a0e4ba7143ef67b38e5bd205ea (FETCH_HEAD 일치, S0-1 포함). 전용 0749, codex/d-skill-intake-app. 공유 환경 파일 로드 중지, DATA_ROOT=/tmp/d0749/data, 전용 Docker PostgreSQL moldy_abcd_d 신규 생성 후 i118_execution_contract 조회. 테스트는 단일 프로세스.

## 0A·1A 및 0B·0C 1차
- H1–4, T05. skills/{staging,packager,package_hash,file_service,service}, skill_revision_service, skill_sandbox에 임시 경로와 리비전별 저장, 공통 파일 목록, 전체 바이트 검사, 선언 검증을 적용. ASGI 요청 한도는 skills/intake/body_limit. H6 운영 기본 격리. H7 업로드와 마켓 자동 생성 제거.
- tests/skill_intake/test_manifest 최초 7건 실패. 1차 회귀 95 통과 4 실패. 복원 오류 변환, 변경된 경로 새로 읽기, 등록된 Naver 필드 사용, 내장 셋 오류 주입과 생성 0회 검증 후 101 통과 (sandbox, package_hash*, packager_limits, revision*, upload*, skills_api_regression, skill_intake).
- SkillSpector 2.14.0 wheel SHA256 c3e5b68d1094562676cfaf2b12c15935cac06f7b9e9916498cec6b61419109af. 로컬 Linux Docker CPU 2, RAM 2 GiB, 네트워크 없음. 합성 메모 SAFE 0 complete, 의존성 + 빈 OSV CAUTION incomplete. Apache-2.0, webshells.yar 내 DRL-1.1 참조 별도 배포 검토 필요. 배포하지 않음.
- 진행 중. 저장 증거와 사용 권한 연결, 검사 작업, 관리자 정책, 신규 출처, 평가와 화면, 후속 검증은 아직 완료 전.
