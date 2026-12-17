# B 스킬 실행과 승인

시작점 d7471e6d4de409a0e4ba7143ef67b38e5bd205ea (FETCH_HEAD 동일, S0-1 포함), codex/b-skill-approval-app, 6329. PostgreSQL 16 s0_abcd_b 전용 포트 54362, 빈 DB i118 적용 확인. MOLDY_DISABLE_ENV_FILE, MOLDY_TEST_RUN_ROOT로 격리. 테스트 단일 프로세스.

- 01 기획서 내장 입력 tests/test_skill_plan_contract.py. base.log 3 통과. 명령 14건과 재개 형식은 모의 응답, 최종 초안 Docker 실렌더(수식 30, 한글 10쪽 그림 3개, 발표 3장). 제품 승인 횟수와 파일 등록은 별도 검증 대상.
- red.log 기존 reserve_dispatch에서 계획 없이 선점 성공하는 결함 재현. mutation.log에서 검토 누락과 PDF 버전 교체를 따로 재현.
- 02~05 진행 예정. S0 예약, 효과, 정산, ToolDispatch, approval_requests 재사용. D의 설치·검사와 A 연결 세대, C 회신은 별도 통합 필요. 범위 G01~08,10~12 및 T01,02,04,05,06,08~11. 원격 CI, 병합, 배포 제외.
