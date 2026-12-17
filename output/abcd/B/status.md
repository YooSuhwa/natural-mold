# B 스킬 실행과 승인

**최종 검수** · [d871660ea 기준 승인 9건 재검증](#브라우저-승인-9건-최종-재검증)과 [호출별 결과](replay.json)를 확인한다. 앱 코드는 276fd12d4부터 동일하다. [워크플로와 기능 복귀 검증](rollout.json)은 276fd12d4 기준이다. 아래에는 이전 검수 기록도 보존했다.

시작점 d7471e6d4de409a0e4ba7143ef67b38e5bd205ea (FETCH_HEAD 동일, S0-1 포함), codex/b-skill-approval-app, 6329. PostgreSQL 16 s0_abcd_b 전용 포트 54362, 빈 DB i118 적용 확인. MOLDY_DISABLE_ENV_FILE, MOLDY_TEST_RUN_ROOT로 격리. 테스트 단일 프로세스.

- 01 기획서 내장 입력 tests/test_skill_plan_contract.py. base.log 3 통과. 명령 14건과 재개 형식은 모의 응답, 최종 초안 Docker 실렌더(수식 30, 한글 10쪽 그림 3개, 발표 3장). 제품 승인 횟수와 파일 등록은 별도 검증 대상.
- red.log 기존 reserve_dispatch에서 계획 없이 선점 성공하는 결함 재현. mutation.log에서 검토 누락과 PDF 버전 교체를 따로 재현.
- 02~05 진행 예정. S0 예약, 효과, 정산, ToolDispatch, approval_requests 재사용. D의 설치·검사와 A 연결 세대, C 회신은 별도 통합 필요. 범위 G01~08,10~12 및 T01,02,04,05,06,08~11. 원격 CI, 병합, 배포 제외.

## 02~04 실행 경계

- 82deb9be6 기준선 재실행 s0base.log 19 passed. 임시 변이 두 건 실패 확인 후 제거.
- models/skill_execution.py 및 b119_skill_plans는 S0 i118에서 단독 분기. 실행 규격·설정·승인 위치·묶음만 별도 보관. 비용 효과, 선점, 예약, 정산은 S0 사용. bmig.log 실제 PG16 적용.
- marketplace/skill_execution_profiles.py 및 runtime_preparation.py에서 D 리비전 검증 후 실행 트리만 복사. D read_inspection 미연결 시 차단. app/agent_runtime/execution_plans.py, skill_approval.py, skill_dispatch.py에서 호출을 체크포인트, 승인 위치, 재개 실행과 S0 effect에 결합. 기존 무표식 요청과 S0 모드는 유지. 신규 B 스위치는 legacy, 내부 자동·사진 모두 꺼짐.
- graph3.log 7 passed. 실제 LangGraph 승인 중단 → approval_requests 기록·결정 → 다른 run/worker로 재개 및 Docker 실행. 대역은 모델·D, 재개 실행 행은 시험에서 생성. 보류·변조·거절·만료·OFF 효과 0. 전용 시험 이미지 TEST_STUDIO_IMAGE 사용. 미완료 사항은 결제 연결, 설정과 UI, 보존과 통합 회귀.

## 04·07 비용과 사진

- f2926cc42 후속. skill_images.py에서 원본 요청 구성 확인, 묶음별 동의 및 항목별 S0 선점, 비용 예약, 미확정 보존, 조회 및 중복 영수증 검증. 실 제공자는 인증된 어댑터가 없어 차단. 가격과 영수증은 대역. images2.log 6 passed, reg1.log 148 passed, pg1.log 실제 PG 6 passed. down2.log 신규 미리보기 열 포함 빈 B 테이블 왕복 확인.

## 05 설정과 승인 카드

- d04914d57 영수증 조회 재시험 images3.log 6 passed. routers/tool_approval.py, approvals/overrides.py, conversation_runtime_policy.py, tool-approval-settings.tsx 에서 기존 권한과 승인만 변경하는 요청을 분리. 설정 충돌 시 초안 유지. settings-red.log 405 재현, settings2.log 전체 저장의 다른 경로 초기화 결함 재현 후 settings3.log 177 passed. 이전 대화 스냅샷, 전체 정책과 경로별 설정 동기화, 문서·도식·사진 스크립트 회귀 포함.
- 채팅·승인함 비용 표시, 읽기 전용 금액 합계·위치 검사와 일회성 선택. ui2.log 90 passed. 타입, 다국어, 디자인, 프런트 구조 검사 성공. 관리자 전환과 격리 화면은 추가 검증 중.

## 05·09 전환과 보존

- 585cb2393 후속. 관리자 회사 실행 설정에서 전환 시각 이후 만든 개인 대화에만 enforce 적용. 기존 정책·비용 확인과 서버 스위치는 별도로 유지. admin-red.log에서 미연결 확인.
- retire-red.log 실패 재현 후 skill_plan_lifecycle.py로 S0 취소와 보존 처리 연결. b119 복합 참조와 원문 제거 처리, down3.log PG 왕복 성공, retire1.log 82 passed. 검증 스택은 전용 스크립트 사본에 3312, 8312, moldy_abcd_b를 적용해 실행.

## 08 첫 브라우저 검수와 수정

- fd459339e admin1.log 20 passed. 20261217-135808-23341 로그인·스트림 성공. 승인·거부 재개에서 기존 S0 소유 워커가 Command를 신규 입력으로 처리해 RecoveryCheckpointBlocked, 설정에서 동일 React 키와 라벨 선택 오류 확인. 해당 스택 정리. parent·run·conversation·계약 버전을 확인한 재개만 허용. 별도 재개·승인함 회귀 resume1.log.
- 실제 파일 등록 중 첫 이미지 시도에서 같은 거래에서 S0 권한 잠금을 재획득해 거절됨(seq1.log), 이미 선점한 실행 잠금에서 비용 선점을 이어가도록 수정. seq3.log 두 장 전송 후 도식 원본 검사에서 SVG 접근성 누락으로 차단 확인. 기획서 그대로의 기준선을 보존하고 통합 시험에 제목과 설명을 추가.

## 06·08 파일 등록과 복구

- bb0c3eda5 후속 격리 브라우저 20261217-140352-11480. 3312·8312, 전용 moldy_abcd_b, Portless HTTPS, doctor, 로그인과 일반 채팅, 1440·390 설정 변경 및 새로고침, 승인함 DOCX 저장 및 거부 후 파일 0개 확인. journey.log, inbox2.log, down-browser2.log. 승인함 선택자가 여러 보조 패널에 일치해 제목 기준으로 한정. 응답은 스크립트, D와 결제 미연결. 브라우저는 기존 대기 호환과 설정 검증용. 증거는 .verify-moldy/runs/20261217-140352-11480/evidence 아래 보관하고 실행기 종료.
- profiles-red.log 판정 해시 교체 후 허용 결함 수정, profiles2.log 19 passed. 배포 버전과 실행본을 둘 다 검증. 설치 폴더와 마운트 재확인, 파일 내용을 설정에 넣지 않음. 독립 컨테이너에서 CSV 빈 행만 제거, 입력·출력·형제 작업 격리 검증.
- seq5.log와 header-red.log에서 첫 쪽 머리말을 중복 본문으로 판정. scripts/document-engines/hangul/hangul_pdf.py에서 첫 위치와 전체 본문 일치를 확인. 원본 04ee347c 기반 로컬 이미지 2ac441da 사용, 배포 없음. seq6.log 4 passed. 실제 14건, DB 파일 8개 등록, 최초 시험에서 승인 상태 직접 주입. matrix1~3에서 재개 run의 기록기·소유권·CHAT 출처를 실제 경로와 맞추고 승인 서비스로 교체 중.
- replay-red.log에서 완료된 실행 재개 차단 재현. replay2.log 35 passed. 결과는 S0 선점과 일치하는 완료된 계획 및 마스킹 검사 통과 결과만 복구. 명령 변경, 패키지 변경, 보류, 만료, 거절, 중지 시 추가 효과 없음. 문서 명령 안내 갱신 및 시드 버전 2.1.1. PG4(pg4.log) 6 passed, 에이전트 범위 복합 FK 적용. ui3.log 121 passed. fs.log에서 접근성 포함 최종 일곱 항목 통과.

## 08·09 두 번째 검수

- e2d8e7bdb 이후 pgred.log에서 조회 전용 규격의 DELETE 성공 재현. 일반 계정의 SELECT와 플랫폼 DML을 분리. guard.log에 남은 행이 있는 다운그레이드 거절, 미적용 확인 후 해당 시험 행만 정리. pg5.log PG16 i118 → b119 및 통합 7개 통과. pg6.log 조직·규격 격리 단독 통과.
- register_profile은 배포자용으로 동일 규격은 재사용하고 폐기·교체된 규격은 거부. review_installed는 설치 원본을 변경하지 않고 조직·소유자별 기존 설치를 페이지로 재검사. D 판정과 전송 파일, 접속 세대, 명령, 승인 시점과 단가를 검증. S0 권한 잠금 이후 자료를 읽고 같은 거래에서 비용 예약. compare·동일 인자 병렬·D 누락·사전 허용 변조·OFF·계정과 리비전 변경을 추가.
- matrix4.log 4개 통과. 14건씩 4회. 사전 허용은 서버 동의 함수에 동일한 요청 지문을 전달. 묶음 1회는 03, 개별 2회는 03·04, 두 도구에 명시한 always는 01~14. 승인 요청 생성·결정, 새 run과 워커, Docker 렌더 및 저장은 실제 처리. 모델·D·제공자와 재개 실행 생성은 시험에서 공급. 브라우저 카드 수와 별도. 각 8개 파일과 사진 2장 합계 0.068 USD 대역.
- reg2.log 635 통과, 실패 2, 건너뜀 1. DOCX·HWP 업로드에 필요한 리더가 격리 환경에 빠졌고 한글 PDF 시험 플래그도 빠짐. 전용 reader 442138e88ba0 및 TEST_HANGUL_PDF=enabled 적용. reg3.log 640 통과, reg4.log 관련 220 통과(일부 중복). 비동기 Connection._cancel 및 LangGraph v3 베타 경고. alltypes.log 변경된 백엔드 앱·시험 Pyright 0, ruffall2.log Ruff 통과. docs2.log 286개 문서 등록 확인.

## 04b1fd416 시점의 인수 결과

기능 커밋 42a6b06ef까지 반영한 뒤 비용 카드 시각 표시와 실행 횟수 시험을 추가했다. 소스는 이 워크트리 안의 backend/app, 시험은 backend/tests 기준이다. 로그는 이 파일과 같은 디렉터리에 두고, 시나리오별 14건의 결정과 사유, 등록된 파일별 버전과 SHA-256, 엔진 해시는 acceptance.json에 기록했다. 각 단계의 테스트 수는 서로 겹친다.

|검증|근거와 인수 기준|확인 결과 및 남은 범위|
|---|---|---|
|01 순차 실행|test_skill_plan_contract, execution_contract/test_skill_sequence, matrix5.log|4회 모두 14건 완료. 기본 내부 12건은 확인 0회. 사진을 포함해 사전 허용 0, 묶음 1, 개별 2, 명시적 항상 확인 14회. 준비 도구는 기본 정책의 묶음 시나리오에만 별도 사용. 승인 서비스 건수이며 실모델 화면 횟수는 미측정.|
|02 설치와 입력|marketplace/skill_execution_profiles, skill_runtime, test_skill_profiles, test_skill_package_hash, test_marketplace_install|원본·마운트·배포 버전·검사 해시와 입력 파일 제한 대조. 재검사는 읽기 전용. D 미연결 설치 자동 승격 0. 운영 설치 데이터는 사용하지 않았다.|
|03 연결|runtime/connection_guard, skill_approval, test_skill_connection_p16, test_connection_skip*, test_tool_connection_wait_resume*|실행 전 차단은 연결보다 앞선다. 기존 연결 건너뛰기·거절·재개 회귀 통과. A·D가 실제 바인딩을 반환하는 사진 계정 재연결은 통합 전이다.|
|04 설정|routers/tool_approval, approvals/overrides, test_tool_approval_modes, test_company_execution_settings|신규 확인 설정, 412 충돌, 저장 전후 권한과 이전 대화 스냅샷 확인. 기존에 실행 권한이 없는 설정은 유지한다.|
|05 환경|execution_plans, skill_adapters/isolated, test_skill_sandbox, test_diagram_skill|고정 Docker 이미지에서 실행. 일반 스크립트는 네트워크 없는 일회용 컨테이너, 도식은 전용 엔진에서 확인. 운영 소켓·개인 작업 환경의 검증되지 않은 조합은 자동 실행 보류. 전체 운영 조합 인수는 남았다.|
|06 일반 스킬|test_skill_profiles, test_skill_plans|CSV 원본 값과 순서 유지, 다른 패키지·변경 파일·폐기된 버전 규격 재사용 금지. 일반 스크립트는 검사 통과와 실행 확인을 모두 요구한다.|
|07 격리|skill_executor, skill_sandbox, skill_dispatch, test_skill_executor_sandbox_denials|상위 경로, 임의 인자, 형제 파일, 변조된 결과 거부. 장애 시 수집 방지. 허용되지 않은 연결과 통신은 중단.|
|08 문서|document_studio, artifacts/chat_revisions, test_studio_publication, test_chat_document_revisions, test_hangul_print|수식 결과 30, HWPX 10쪽·그림 3개, PPTX 3장, PDF 10쪽과 3쪽. proofs의 13쪽 렌더를 육안 확인. 5·6쪽 모의 단색 PNG, 7쪽 도식. 실제 사진 품질은 미평가. 내장 SVG는 기존 검사에서 거부돼 통합 입력에 title과 desc를 추가했다. 원본 기준선은 유지.|
|09 승인과 복구|skill_approval, skill_dispatch, chat_recovery/receipts, test_skill_plans|실제 LangGraph 중단·재개, 다른 실행 소유자, 취소·보류·거부·만료·명령 변경 시 효과 0, 승인 1회. duplicate-red.log에서 완료 명령 재실행 변이가 실패. 새 B 승인 복구의 워커 행은 시험에서 준비했다.|
|10 지출|skill_images, test_skill_images, test_execution_contract|묶음과 개별 동의, 합계 조작, 계정·연결·검사·단가·기간 변경, 한도 부족, 잔여 예약 해제, 미확정 후 같은 영수증 2회 조회, 공통 예산 경합 검증. 실제 제공자 호출과 실결제는 0. 사전 허용은 서버 함수 시험만 수행.|
|11 강제 정책과 표시|tool_modes, approvals/service, ag_ui_v1_interrupt_payload, image-consent, test_guardrail_approval, test_guardrail_tool_risk|규칙·마스킹 회귀, 금액과 결정 위치 확인. 미리보기 누락 시 거절만 허용. 운영 조직의 실제 정책과 민감값은 미사용.|
|12 다른 경로|execution_contract/admission, test_parallel, test_agent_api_approval_wait, test_connection_subagent*, test_skill_builder_trigger_eval|대상은 S0 v1 신규 개인 UI 채팅. 기존 비대화형 경로는 종전 정책 유지. C 실제 마감·회신, 워크플로 화면 새로고침, 혼합 워커 실배포는 미확인.|
|13 복귀|config, company_execution_settings, skill_plan_lifecycle, test_operations, test_skill_images, test_skill_plans|compare에서 효과·예약 0. OFF, 취소, 보존, 영수증 대조, 빈 DB 왕복 및 기록 보유 시 중단 확인. 실제 운영 전환·복귀는 미실시.|

## 전환과 공동 작업 경계

- S0의 기본값과 기존 요청 버전은 그대로 둔다. B 기본은 SKILL_POLICY_MODE=legacy, SKILL_INTERNAL_AUTO=false, SKILL_IMAGE_CONSENT=false. 비교 후 조직 설정과 신규 개인 채팅에 한해 enforce를 적용한다. 회사·대화·워커가 모두 지원해야 한다.
- D의 read_inspection이 설치와 판정 근거를 검증하고 A의 연결 세대를 확인하기 전에는 자동 실행을 켜지 않는다. provider_for에 가격 상한과 중복 방지, 영수증 조회가 검증된 제공자가 없으면 전송을 막는다. 준비 도구와 모델이 사전 동의를 발급할 수 없다.
- 복귀는 이미지부터 중지하고 unknown은 조회만 한다. 내부 자동화를 끄고 대기·전송·게시 여부를 확인한 뒤 legacy로 돌아간다. S0 중단 시 v1 신규 효과를 보류한다. 승인과 정산 기록이 있으면 다운그레이드하지 않는다.
- 공통 수정 지점은 execution_contract/admission·effects·operations, chat_recovery/fence·receipts, approvals/service, RLS 목록·정책, 설정 및 번역, docs/document-inventory.yaml. B 마이그레이션은 i118의 단독 자식이며 다른 브랜치의 head는 통합하지 않았다.
- G01·02·05는 요청·재개·효과, G03·04는 격리와 철회, G06~08은 인계와 공동 예산, G10·11은 S0 기존 인터페이스·전환 회귀로 대조했다. G12 원격 CI·병합 뒤 검증은 이번 범위 밖이다. T01·02·04·05·08·09는 로컬 경계와 대역, T06·10·11은 C 회신·A의 실제 MCP 계정·혼합 워커 검증이 남았다.

## 04b1fd416 시점의 재검증

- matrix5.log에서 4개 조건 모두 저장된 모든 버전을 다시 읽고 두 PDF의 모든 쪽을 렌더했다. 한글 검증 조건을 같은 의미로 정돈한 최종 로컬 이미지 c69bd8cdf2b8로 hangul-final.log 6개, newimage.log 묶음 14건과 중복 복구 2개 통과. 이전 이미지와 보고서 PDF SHA-256이 같았다.
- noimage-red.log에서 이미지 미지정 시 단위 시험이 실패했다. finalgraph.log에서 컨테이너 호출과 전달 파일을 직접 검사하는 대역으로 11개, 실제 이미지가 있는 환경에서 요금·규격 포함 35개 통과. 이미지가 없는 시험을 Docker 실행으로 집계하지 않았다.
- card7.log는 실제 ApprovalRequestCard·CompanyExecutionFields를 임시로 번들해 Chromium에서 390px·1440px로 확인한 결과다. 금액이 있으면 두 장 허용, 누락되면 승인 불가. 실제 관리자 저장이나 실결제는 하지 않았다. card-390-false.png 등은 로컬 전용이다. ui4.log 121개, 시간 표시 변경 후 ui5.log 관련 55개 통과. fs.log 마지막 7개, static-final.log 및 comment-final.log 통과.

## 04b1fd416 이후 전체 변경 재검수

- 03·06·09. recheck/red.log에서 완료 메시지 직후 엑셀 버전이 없음을 재현했다. 호출별 임시 폴더, 요청별 검토본, 등록한 버전의 재조회·해시 검증, S0 완료와 같은 트랜잭션을 적용했다. recorder는 이미 등록한 결과만 한 번 알린다. PDF의 별도 커밋과 권한 잠금 순서를 바로잡아 pdf3.log 27개 통과. 기존 PDF 호출 규격은 유지했다.
- 02·04·11. approval-red.log에서 계획·결정자·개수·호출 위치·세션 허용·가격 표시·묶음 입력 7개 실패를 재현했다. skill_approval, approvals/service, ag_ui_v1_interrupt_payload, skill_images에 검증을 추가해 approval.log 32개 통과. 실행 중 보류도 완료되지 않음을 확인했다.
- 05·10. charge-red.log의 두 실패를 수정해 charge.log 17개 통과. 상한을 넘긴 실제 금액도 S0 대사에 반영하고 해당 공급자 계정의 신규 전송을 막는다. b120_image_transport는 b119의 단독 자식이다. 전송 시작 여부와 이미지 해시만 추가한다. 이전 예약은 전송 권한으로 쓰지 않는다. 저장 실패 시 같은 소유 세대가 같은 키로 결과만 조회한다. PostgreSQL 16에서 b120 왕복과 pg.log 7개 통과. 제공자·D·모델은 대역이다.
- 04·10·11. 82c2cc5e3에서 에이전트 전환 시 편집 중이던 설정이 다른 에이전트로 넘어가는 문제와 비용 요약·항목 참조 불일치를 수정했다. 결제 요청의 편집·세션 허용을 막았다. recheck/ui-red.log 2건 재현, ui.log 11개 파일 122개 통과. fs.log 마지막 일곱 항목은 타입, 번역, 디자인, 구조, 타입 안전성, 접근성, 채팅 규격이다. 커밋 훅의 ESLint·E2E 검사도 통과했다.
- 04·09·11. verify-moldy 20261217-145633-27602에서 3312·8312, 전용 moldy_abcd_b와 일치하는 API 주소로 doctor 통과. 로그인, 설정 저장과 새로고침(1440px·390px), 일반 대화, 거절, 승인함 다섯 경로를 확인하고 종료했다. 스크립트 응답을 사용했다. 비용 카드는 실제 컴포넌트를 별도로 번들해 Chromium에서 한국어·영어, 밝은 화면·어두운 화면, 두 너비, 정상·누락·불일치 24개 조합을 확인했다(recheck/extended.log). 관리자 저장이나 유료 제공자 실거래를 확인한 증거로 쓰지 않는다.
- 02·05·07·10. recheck/edit-red.log의 4개 실패와 refs-red.log를 재현했다. 참조 편집의 한글 설명을 UTF-8로 읽고 원본 요청의 파일 순서·MIME·이름·바이트 해시를 대조한다. OpenRouter 등록 주소와 편집 요청 경로를 제한했다. 실행할 입력 버전을 잠그고 파일 식별자와 해시를 계획에 포함한다. 특수 파일·링크 검증을 더했다. edit.log 56개, refs.log 111개 통과.
- 04·09·13. revoked-red.log에서 승인 결정 변경 후 실행을 재현했다. 실행 선점, 전송, 등록 전 원래 결정과 재개 실행, 만료 시각을 대조했다. rollback-red.log에서 취소를 롤백했을 때 검토 파일이 지워지는 문제를 확인해 최상위 커밋 후에만 정리하도록 수정했다. decision.log 18개, rollback.log 1개 통과. origin-red.log의 설정 출처 오분류도 수정해 대화 스냅샷으로 출처를 정하고 권한과 승인 규칙 해시를 분리했다.
- 04·11·13. company-red.log 2개, off-red.log 3개 실패. 도구 조립 이후 회사가 금지한 실행이나 파일 쓰기, 정책 복귀와 전환 시점 변경을 사전 검사·계획 작성·실행·사진 사전 동의에 반영했다. final-target.log 183개 통과. consent-red.log에서 승인 대기 중 회사 차단, 두 번째 사진 전 첫 승인 기록 변경 두 건을 재현했다. 승인 저장 시 정책 해시를 대조하고 두 번째 사진에도 원래 결정·금액·항목·만료·첫 작업 완료 여부를 재확인한다.
- 추가로 맞춰야 할 공용 파일은 agent_runtime/ag_ui_v1_interrupt_payload.py, services/artifacts/{document_output,conversions,chat_revisions,recorder}.py, tools/saved_documents.py와 approvals/service.py다. 비용 요청 표시와 마스킹, S0의 효과·예약·영수증, PDF 저장 시점, 이미 등록된 파일의 알림 중복을 통합할 때 다시 확인한다. B의 마이그레이션 순서는 i118 → b119_skill_plans → b120_image_transport다.

## 재검수 후 인수 기록

- 637501f10은 결과 등록과 비용·승인 복구, 82c2cc5e3은 설정과 승인 화면, 60eeb5354는 회사 정책·원래 결정·참조 편집·취소 처리를 수정했다. 이 절의 로그는 recheck 아래에 있다.
- 01·08·09·10. consent.log에서 회사 차단 후 승인 저장 거부, 묶음과 사전 허용 3개가 통과했다. 첫 사진 저장 장애 때 결제를 반복하지 않고 같은 키로 한 번 조회했다. 원래 결정을 거절로 바꾼 상태에서 두 번째 사진을 차단하고 다시 복원한 후 정상 진행했다. remaining.log의 개별·강제 조건도 통과했다. 14건씩 4회 모두 완료하고 각 8개 버전과 해시, 두 PDF의 13쪽을 다시 확인했다. matrix-final.log, verified.log와 호출별 결정과 사유가 모두 일치한다. acceptance.json의 matrix는 60eeb5354의 기록이고 final_image_pair는 해당 묶음 결과다. 승인 횟수는 서버 기록 기준이다. 실모델·실결제·D 검사·재개 워커 스케줄링은 포함하지 않았다.
- 60eeb5354 기준 final.log 676개 통과, final-pg.log 7개 통과. LangGraph v3 베타 경고 두 건과 비동기 Connection._cancel 경고 한 건이 남았다. 건수는 중복 합산하지 않는다.
- 05·06·07. 혼합 도구 시험에서 드러나지 않았던 도식 단독 연결 실패를 alone-red.log 두 건으로 재현했다. marketplace/skill_execution_profiles에서 등록 규격과 실행 이미지 가용성을 대조하고 tools/saved_documents에서 문서·도식 노출을 분리했다. runtime_preparation에서 등록된 사진 실행기만 묶음 도구를 제공한다. 일반 샌드박스 유무와 무관하게 등록된 도식은 격리된 도식 엔진만 쓴다. 실행 전 세 스크립트가 검증한 트리에 있는지도 확인한다.
- 도식 변경 후 diagram-final.log에서 단독·스튜디오 동시 연결과 일반 샌드박스 켜기·끄기 네 조합 모두 실제 Docker로 PNG 생성, 저장한 버전 재조회 및 이미지 검증에 성공했다. D 검사와 테스트 설치 경로를 대역으로 제공했다. 이름만 같은 항목과 다른 이미지의 노출을 막고, 소켓과 운영 설정은 미지원으로 차단했다. 운영 환경에 연결하지 않았다. diagram-target.log 관련 회귀 274개 통과. static7.log 백엔드 63개 Ruff 검사·포맷 및 Pyright 오류 0개, 문서 286개·ADR 36개와 주석 검사 통과.
- 실연동 전에는 기본값을 유지한다. D 판정, A 연결 및 인증된 결제 제공자가 없으면 해당 실행을 차단한다. C 회신·혼합 워커·실계정·실결제·원격 CI·배포 검증은 포함하지 않았다.

## 경고 3건의 원인과 변경 전후 비교

2026-12-17에 기준 커밋 d7471e6d4의 backend와 scripts를 전용 임시 경로로 추출하고 B의 cee91bfa6과 비교했다. 두 소스에 같은 Python 3.12.13 환경, 전용 PostgreSQL 16과 서로 분리된 데이터 경로를 사용했다. DB 스키마는 b120까지 적용한 동일한 시험 DB다.

|검증|기준 커밋|B 커밋|
|---|---|---|
|계측 없이 스킬 3개와 AG-UI 5개 순차 실행|8개 통과, 경고 3건|8개 통과, 경고 3건|
|연결 생성·취소를 추적하며 관련 범위 확장|68개 통과, 경고 3건|68개 통과, 경고 3건|
|감사와 사용량 기록을 모두 TestSession으로 연결한 대조 시험|8개 통과, 베타 안내 2건|8개 통과, 베타 안내 2건|

- 비동기 취소 경고 1건. test_skill_builder_consent.py의 test_test_skill_draft_inherits_interpreter_allowlist에서 거부 감사를 기록하는 skill_executor_audit._write_sandbox_denial이 앱의 PostgreSQL 연결을 열었다. 해당 테스트의 이벤트 루프가 종료된 뒤 test_skill_executor_credential_audit.py의 test_execute_in_skill_records_credential_audit_without_secret_payload에서 skill_usage_service.record_chat_execution_nonfatal이 같은 연결을 재사용하려 했다. SQLAlchemy가 연결을 폐기할 때 asyncpg가 닫힌 루프에 Connection._cancel을 등록하지 못했다. 미실행 코루틴이 회수되는 시점에 따라 경고가 표시되는 테스트는 달라졌다. 두 버전 모두 같은 연결의 생성·무효화·취소 순서를 추적했다.
- 재현 순서는 위 두 테스트와 test_execute_in_skill_blocks_undeclared_network_and_audits, tests/execution_contract/test_agui.py 전체다. RuntimeWarning과 PytestUnraisableExceptionWarning을 오류로 처리한 별도 대조 시험에서 두 기록 경로에 테스트 세션을 주입하자 PostgreSQL 연결과 취소 경고가 모두 사라졌다. 주입은 진단 프로세스에서만 했다.
- LangGraph 베타 안내 2건. test_agui_trial[off]가 기존 langgraph_stream_ingestion.open_v3_stream에서 version="v3"를 요청할 때 LangGraph 1.2.24의 Pregel._apregel_stream_v3와 AsyncGraphRunStream 생성에서 각각 발생했다. 기준 커밋과 B의 호출부와 의존성 잠금 파일이 같다.
- 세 건 모두 B 변경 전부터 재현됐다. B 제품 코드·기존 테스트·경고 필터는 유지했다. 이번 검증은 원인 비교에 필요한 범위로 진행했다. 로컬 근거는 warnings 아래 normal-*.log, first-*.log, detail-*.trace, isolated-*.log에 보관했다.

## 테스트 DB 세션 분리 후 재검증

- bdc771a77에서 앞서 확인한 8개 테스트를 같은 순서로 실행해 경고 3건을 재현했다. 스킬 초안 거부 감사와 정상 실행 사용량을 테스트 DB에서 한 건씩 확인하는 검사를 추가했을 때 두 경로 모두 기록이 없어 실패했다.
- test_skill_builder_consent.py의 거부 감사와 test_skill_executor_credential_audit.py의 사용량 기록에 각 테스트 동안만 TestSession을 연결했다. 사용량 기록은 테스트에 등록한 에이전트와 스킬을 사용한다. 제품 코드와 저장소 경고 필터는 변경하지 않았다.
- 수정 후 같은 8개 테스트에서 PostgreSQL 연결 0건을 확인했다. RuntimeWarning과 PytestUnraisableExceptionWarning을 오류로 처리한 백엔드 회귀 676개가 모두 통과했다. test_agui_trial[off]에서 LangGraph v3 베타 경고 2건만 남았다. 변경 파일의 Ruff 검사·포맷, Pyright와 주석 검사도 통과했다. 로컬 근거는 warning-fix 아래 before.log, before.trace, red.log, after.log, after.trace, suite.log, type.log에 보관했다.

## 추가 작업 1 · b28a17217 이후 제품 경로와 공개 계약

- 격리된 개인 대화에서 준비한 사진 두 장을 본인만 확인하는 GET과 CSRF 검사를 거치는 POST를 추가했다. 모델이 돌려준 가격을 받지 않고 서버가 보관한 항목과 총액·만료·요청 지문을 대조한다. 기존 동의나 새 실행 권한을 부여하지 않는다. 사전 선택이 없으면 첫 전송의 동의 절차가 그대로 동작한다.
- 미정산 처리 명령은 tenant, org, item으로 전송 사실과 원래 효과를 대조한 뒤 기존 키로 영수증만 조회한다. 재조회·잘못된 조직·기능 OFF 검사를 추가했다. 외부 제공자가 등록되지 않은 환경에서는 조회를 거절한다.
- 계획·권한·견적·한도·결제 미확정·저장 대기를 고정된 코드로 분리하고 채팅과 이력에서 한국어와 영어로 표시한다. 미확정·저장 대기는 새 입력으로 다시 실행하지 않는다.
- 제품 재생 중 화면용 실행 ID로 조회해 422가 발생했고, 관리자 사용자의 PDF 변환은 실행 주체의 부가 플래그 차이로 중단됐다. 실제 실행 ID를 사용하고 사용자·회사·조직이 같은 경우에 한해 실행 주체의 권한으로 변환한다. 설정에서 누락됐던 PDF 확인 규칙도 추가했다.
- finish/red 8개 실패와 pdfred 설정 실패 재현 후 pdfgreen 69개, authz2 22개, pg 7개 통과. 승인 규칙 PATCH와 사전 허용 GET·POST를 합친 3개 보호 경로와 공개 스키마를 대조했다. ui2 158개 통과, 타입·다국어·디자인·접근성·구조·채팅 검사 통과. 첫 백엔드 묶음 684개 통과, LangGraph 베타 안내 2개 유지. Docker 동시 부하에서 별도 렌더 시험 1건은 발표 PDF 변환 시간 초과. 순차 재검증과 전환 훈련을 이어간다.

## 추가 작업 2 · 59a08ec69 이후 재생과 전환 검수

이 절과 아래 결과가 앞선 시점의 미검증 항목을 갱신한다. 기준은 S0-1 d7471e6d4de409a0e4ba7143ef67b38e5bd205ea다. B의 기존 b119 → b120 외에 새 DB 변경은 없다.

- 승인 근거를 재검수했다. 최초 재생에서 자동 허용의 사유가 빈 배열로 남았다. execution_plans와 skill_approval에서 비교와 실제 판정 시 회사 강제 여부를 같은 방식으로 확인한다. 신규 자동 허용에는 verified_internal 또는 matched_batch_item을 저장하고 재개할 때도 저장된 계획과 사유가 같은지 확인한다. 이전 계획의 기존 해시와 사유는 다시 쓰지 않는다.
- verify-moldy의 선택 실행 옵션과 tests/skill_replay.py는 127.0.0.1의 전용 moldy_abcd_b, 개발 모드, 격리된 데이터 경로, 스크립트 모델을 확인한다. 실제 HTTPS 채팅, API, PostgreSQL 16, 워커, 문서 렌더링, 저장, 승인과 정산을 사용한다. 모델·설치 검사·사진 제공자와 연결 정보는 대역이다. 전송은 키별 시도 수, 비용은 S0 정산 연결, 게시는 계획 해시·버전과 파일 목록을 대조한다. 모의 청구액은 사진 한 장에 0.034달러다.
- 재현 절차와 영수증 조회 방법은 .agents/skills/verify-moldy/features/hitl-approval.md에 정리했다. 장비의 API 키, 개인 파일, 원본 DB는 사용하지 않았다. 운영 중인 제공자에 비용을 청구한 사례는 없다.
- 중간 실패를 확인한 뒤 다시 실행했다. 특정 응답을 잃는 시험은 재개 POST의 서버 처리 후 브라우저 연결을 끊는 방식으로 고쳤다. 첫 전환 시험에서 about:blank로 이동할 때 저장소 접근 오류가 발생해 같은 출처의 상태 확인 페이지로 이동한다. 브라우저 예외 검사는 유지한다. 별도 Docker 시험의 발표 PDF 시간 초과는 기존 제한 시간을 유지한 순차 재실행에서 8건 모두 통과했다.
- finish/suite2 685건 통과. RuntimeWarning과 pytest의 회수 불가 예외 경고를 오류로 검사했다. LangGraph v3 안내 두 건은 유지했다. finish/wtests 워크플로 실행·승인 대기 47건, finish/pg2 실제 PostgreSQL 통합 7건 통과. finish/strict 변경된 Python 75개 Ruff 검사·포맷 및 Pyright 오류 0건. 문서 286개, ADR 36개, 주석과 셸·모듈 문법 검사 통과.

### 승인 직후 취소 경합

- 격리 재생 j14에서 거절까지 통과한 뒤 승인 직후 취소가 30초 안에 끝나지 않았다. 첫 실행은 DB에서 90.495482초 뒤 복구가 취소를 확정했다. 취소된 작업의 일반 실행 검사가 RunOwnershipLost를 돌려줄 때 원래 워커도 종료 기록을 생략하는 경합을 test_conversation_run_output_fence에서 재현했다. cancel-red에서 동일 소유자 시험만 실패하고 교체된 소유자 시험은 통과했다.
- conversation_run_execution은 enforce 실행의 소유 세대·토큰·회사·사용자·대화를 다시 잠금으로 확인한다. 취소 중이고 소유자가 그대로인 경우에만 기존 종료 처리로 보낸다. 종료 처리 자체에서도 소유권을 다시 잠근다. 작업 임대 상실, 교체된 워커, 기본 모드에는 적용하지 않는다. 실행과 게시 허용 조건은 유지한다.
- cancelgreen 22건, worker 126건 통과. strict2에서 Python 77개 통과. 워커를 새 코드로 재시작한 j15에서 같은 30초 기준을 유지했고 승인 직후 취소가 0.102521초에 확정됐다. 두 시간은 같은 로컬 DB에서 각 한 번 관찰한 값이다.

### 08·09 최종 브라우저와 전환 증거

- verify-moldy b6329-161925. doctor 통과. 3312·8312, HTTPS, 별도 PostgreSQL 16 moldy_abcd_b. 앱이 동작하는 동안 커밋을 바꾸지 않았다. 아래 결과는 59a08ec69 위에서 검수 중이던 코드로 실행했다. 워커 수정 뒤 해당 격리 환경의 두 워커를 재시작했다.
- 12번 추가 검증 w2. 최초에는 스크립트 모델의 기본 응답 문구가 캡처 검사에 걸렸다. 스키마에서 배송 일정과 반품 접수를 선택지로 정하고 기존 검사를 통과했다. 실제 워크플로의 접수 → 승인 대기 → 두 워커 재시작 → 화면 새로고침 → 승인 → 완료를 확인했다. ID, 결과, 완료 시각을 포함한 접수 단계 전체와 승인 단계 ID가 보존됐다. 재개 전후 개인 대화용 스킬 계획은 0건이었다.
- 09·10·13번 rout3. rollout.json에 대조 결과를 담았다. legacy 대기 1건을 남겨 두고 compare에서 자동 허용 후보와 사유 두 건을 기록했다. 기존 정책으로 승인 2회, 파일 1개, 신규 계획 0개였다. 문서만 활성화하면 승인 0회, 파일 1개였다. 사진을 켠 뒤 영수증 유실을 재현하자 채팅에서 결제 상태 확인 문구가 표시됐다. 전송 1건, 원장 0건, 미정산 1건이었다.
- 사진 기능 OFF에서 원래 항목을 두 번 조회한 결과 전송 1건, 원장 1건, 미정산 0건이었다. 별도 SQL로 paid 효과가 completed이고 영수증이 저장됐으며 원장 합계가 0.034달러임을 확인했다. 파일을 게시하지 않은 원래 실행 계획은 unknown을 유지한다. 정산 확인만으로 사진을 재전송하거나 새 파일을 만들지 않는다. 문서 자동화도 끄고 기존 요청 ID를 재개해 대기 0건, 파일 1개를 확인했다. 새 문서 호출 2건에 모두 확인을 받고 legacy 복귀 후 거절한 대화는 게시 0건이었다. 과거 영수증과 완료 파일 수는 변하지 않았다.
- 최종 finish/sequence3에서 새 사유 검증과 PDF 권한 회귀를 포함한 실제 Docker 8건 통과. finish/suite3 685건 재통과. 같은 LangGraph 베타 경고 2건만 남았다. 이 수치는 이전 재실행과 합산하지 않는다.

### 최종 인수 결과

- 01·08·09·10·11번 재생 j16과 j15가 각각 PASS였다. replay.json은 두 성공 기록을 합치고 DB에서 승인 대기 수와 연결 대기 수를 별도로 확인한 결과다. 각 새 대화의 첫 승인 전 새로고침과 카드 키 유지, 종료 뒤 다시 열어 파일 버전 대조를 확인했다. 사전 허용에서는 대기 카드가 없어 종료 뒤 다시 열었다. 클릭 수는 승인 동작 횟수다. 사전 선택은 prior_clicks로 분리한다.
- 사전 허용(390px)·묶음(1440px)·개별(390px)·항상 확인(1440px) 순으로 승인 대기 0·1·2·14회, 비용 포함 카드 0·1·2·2회, 연결 대기 각 0회다. 모의 계정이 이미 연결된 조건이다. 각 14단계·게시 8개·전송 시도 2건·원장 2건이다. 실행 근거 누락 0건이다. 사전 허용에서는 사용자가 정확히 두 장의 금액과 내용을 보고 한 번 선택했다.
- 거절과 취소는 그전에 발행한 엑셀만 남았다. 추가 전송·과금·사진 게시 0건이다. 이중 클릭, 승인 응답 유실 후 재접속, 대기 중 실제 워커 두 개 재시작은 각각 같은 승인 1건, 사진 두 장의 전송·정산 각 2건, 엑셀 포함 파일 3개였다.
- 이전 검증표 02·03·04·05·06·07번의 설치·연결·설정·엔진·일반 스킬·격리 검사도 유지했다. 이번 총 변경에는 승인 대기와 취소를 처리하는 conversation_run_execution, verify-moldy의 선택 실행 옵션·여정, 승인 경로 공개 스키마가 포함된다. 다른 팀과 합칠 때 같은 경로의 처리 순서와 권한 재확인을 함께 검증해야 한다.
- B 단독 범위에서 확인된 미해결 결함은 없다. D의 실제 설치 검사, A의 실제 계정 연결 세대·재연결, C 회신 및 혼합 워커 통합은 별도다. 실제 모델·유료 제공자·운영 전환은 검증하지 않았다. 실 제공자와 D 판정이 없는 경로는 닫혀 있다. PR, 원격 CI, 푸시, 병합, 배포는 수행하지 않았다.

## 85f34e987 이후 기획서 재대조와 수정

- 기준은 S0-1 d7471e6d4와 85f34e987의 누적 변경이다. 02~05 구현, 08 재생과 09 전환을 다시 검토했다. 공통 변경은 execution_contract/effects.py에서 미전송을 입증할 수 있는 유료 이미지에 한해 기존 예약 해제를 호출하는 부분이다. 테이블, 마이그레이션, 설정 기본값은 그대로다.
- 02·03 execution_plans, skill_dispatch, skill_approval에서 저장한 정책이 없는 요청은 명시적으로 확인하고 과거 AUTO 재개도 거절한다. 실제 정책 스냅샷을 쓰는 순차 시험으로 보완했다. 잘못된 PDF 인자와 버전은 파일 조회 전에 차단한다.
- 04·05 skill_images와 approvals에서 사전 허용 조회와 결정에 같은 계정·연결 세대·가격·만료 검사를 적용한다. 새 미리보기에는 암호화한 묶음·순번·항목 지문을 넣고 화면 응답에서 제거한다. 이전 버전으로 이미 대기하던 카드는 계속 검증하고, 미리보기 버전이 맞지 않는 새 승인은 막는다. 전송 직후와 운영자 복구 조회는 같은 영수증 검사를 거친다.
- 05·09 skill_plan_lifecycle에서 전송 전 중단이 입증된 건만 미사용 예약을 해제한다. 이미 보냈거나 과거 이력으로 전송 여부를 모르면 영수증을 확인할 때까지 보류한다. 첫 장과 두 번째 장을 각각 중단하고 전송 여부 및 앞 장의 정산 보존을 검사했다.
- audit85/red, red2, red4, red5, red6에서 수정 전 실패를 확인했다. green2에서 발견한 정상 사전 허용 거절도 고쳤다. green6은 계획·선택·이미지 72건 통과, pg2는 별도 PostgreSQL 16에서 RLS와 공통 계약 7건 통과다. 순차 Docker 시험은 첫 회 8건 통과했다. 최종 재생과 회귀 결과는 아래에 추가한다.
- 08 tests/skill_replay.py에서 준비 호출을 03 직전으로 옮겼다. 사전 허용은 모의 모델이 8초 기다리는 사이에 본인이 직접 선택해야 한다. verify-moldy 문서에서 재생·업무 승인·전환 여정을 찾을 수 있도록 정리했다.

### 3222beda7에서 다시 실행한 승인과 기능 복귀

- 3312·8312와 전용 PostgreSQL 16 moldy_abcd_b를 사용한 b6329-171026이다. 시작과 종료 직전 doctor 통과. 재생 9건은 replay.json에, 워크플로와 전환 결과는 rollout.json에 기록했다. 브라우저와 워커, 승인 API, DB, 원장, 파일 생성·등록은 실제 경로다. 모델 응답과 D 판정, 계정 및 유료 제공자는 격리 시험 대역이다.
- 390px의 사전 허용은 사진 두 장과 각각의 금액, 합산 상한을 보고 한 번 미리 선택했다. 대기 0·1·2·14회 모두 14단계, 파일 8개, 전송과 정산 각 2건, 한 장당 0.034달러, 연결 대기 0건이다. 03 직전의 준비 호출도 워커 로그에서 확인했다. 거절과 취소는 엑셀 1개 외 추가 게시와 전송·과금이 없었다. 이중 클릭·응답 유실·재시작은 각각 승인 한 번과 이미지 두 장만 정산했다.
- 워크플로 대기 복원, 비교, 문서 활성화, 사진 활성화와 미확정, 사진 끄기 후 영수증 두 번 조회, 문서 끄기, 이전 대기의 승인과 기존 방식 복귀까지 통과했다. 콘솔에는 Next 정적 자원 사전 로드 안내 16건과 유실 시험에서 의도한 연결 초기화 1건이 남았다. Vitest는 13개 파일 158건이 통과했고 Node의 localStorage 실험 안내가 있었다.
- audit85/suite 699건, seq2 Docker 8건, worker 55건, runs 158건 통과. 같은 시험의 반복이나 겹치는 묶음은 합산하지 않는다.

### 05·09 장애 인계와 중복 영수증 재검수

- 이전에는 실행을 선점한 뒤 전송 표시 직전에 워커가 사라지면 일반 쓰기와 같이 복구를 막았다. conversation_run_recovery_checkpoint와 chat_recovery/receipts에서 현재 체크포인트가 요청했고 결과가 없는 호출만 후보로 정한다. 수동 재시도·완료·과거 호출은 포함하지 않는다. conversation_run_recovery의 소유자 변경 트랜잭션에서만 skill_handoff가 전송되지 않은 한 쌍의 도구·결제 시도를 닫고 세대와 시도 번호를 올린다. 기존 승인·효과·전송 키·예약을 유지하고 새 작업자가 권한과 계획을 다시 검사한다. 사용자 취소는 인계 없이 해제한다.
- test_skill_handoff와 test_skill_execution_rls에서 인계 롤백, OFF, 다른 호출, 이전 소유자의 전송·정산 거절, 새 소유자의 첫 전송 표시, 두 번째 전송 차단, 전송 후 중단과 영수증 조회를 검증했다. 실제 외부 호출은 없다. 인계는 실제 세대 변경과 DB 트랜잭션으로 중단 지점을 구성했다. 브라우저의 승인 대기 중 프로세스 재시작과는 다른 시험이다.
- pg3의 반복 시험에서 같은 제공자의 기존 영수증 번호가 다른 요청에도 들어오면 DB 중복 오류가 올라왔다. dup-red에서 같은 문제를 재현했다. skill_images는 중복 기록만 롤백하고 미확정으로 보류한다. 다른 회사에도 기존 영수증을 노출하지 않고 자기 요청의 영수증을 받으면 한 번만 정산한다. skill_receipts는 취소된 예전 시도를 제외한다.
- pg4 PostgreSQL 통합 28건, rec2 체크포인트·인증 거절·재개·룸 등 179건을 통과했다. 테스트 전용 s0_abcd_b와 moldy_pg_lane_6329_abcd_b를 별도로 마이그레이션했다. 저장된 호출의 결과가 대기 쓰기에만 남아 있어도 재실행하지 않도록 호환성 시험을 보강했다. Python 82개 파일의 정적 검사와 포맷 검사가 통과했다.

## 최종 검증 결과

- 기준은 S0-1 d7471e6d4, 이번 재검수 시작은 85f34e987, 제품 코드는 276fd12d468c86b505aedb349ec6d7e93e99e993이다. 전체 128개 파일의 누적 변경을 다시 검토했다. 마지막 검수에서 B가 단독으로 수정할 추가 결함은 확인하지 못했다.
- 전체 승인 재생 9건은 3222beda7 기준이다. 이후 전송 전 워커 인계와 중복 영수증 처리를 추가했다. 276fd12d4에서 전용 환경 b6329-173322를 새로 만들어 승인 대기 중 실제 워커 재시작, 워크플로, 단계별 활성화와 복귀를 다시 통과했다. rollout.json의 restart_recheck는 승인 1건·이미지 전송과 정산 각 2건·게시 3개다. images-off는 미확정 1건을 두 번 조회한 뒤에도 전송·정산 각 1건이다. 기존 대기 승인과 복귀 후 거절도 확인했다. 브라우저 콘솔 오류 0건, 정적 자원 사전 로드 안내 4건이다.
- audit85/seq3에서 최종 코드로 Docker 8건 통과. 14단계씩 네 번, 승인 요청 17건과 자동 실행 39건이다. suite2는 701건, rec2는 179건, pg4는 28건을 통과했다. 범위가 겹쳐 합산하지 않는다. 비동기 실행 경고와 회수 불가 예외 경고는 오류로 처리했고 LangGraph v3의 기존 베타 경고 두 곳은 유지했다. handMutation에서 전송 전 인계 근거를 빼면 예전 차단이 재현되고, 실제 코드에서는 같은 시험이 통과했다.
- 프런트엔드 회귀 158건. 타입·다국어·디자인·채팅 계약·타입 안전성·접근성·아키텍처 검사 통과. Python 82개 파일 Pyright·Ruff·포맷, 주석·문서 일관성·누적 diff 공백 검사 통과. DB 스키마는 b120 그대로다. 두 격리 서버 모두 종료 직전 doctor 통과 후 정리했다.
- 공통 파일은 재개 체크포인트, 도구 실행 기록, 실행 소유권 교체와 S0 효과 종료 처리다. 실제 A 계정 세대·D 설치 판정·C 회신과 신구 워커 동시 운영은 통합 확인이 필요하다. 모델·설치 판정·연결 계정·유료 제공자는 시험 대역이고 실제 결제나 외부 전송은 하지 않았다. 검증되지 않은 제공자와 설치 근거 누락은 계속 차단한다. 운영 전환과 원격 작업은 수행하지 않았다.


## 브라우저 승인 9건 최종 재검증

- 앱 기준은 d871660eafc6642e79349fc5d7b71936b5e32675다. 이 기준에서 재생 시험 파일 하나만 고쳤다. 검증한 Git 트리 b63cb8660c9d4eb3c93f9dc339f83ff3e8d27c8d는 시험 수정 커밋 c47e6cd1c4eb8d20f05419ab0255afb48b4b0093의 트리와 일치한다. 이 절과 replay.json은 그 뒤에 보관한 증거다.
- 첫 실행 b6329-174518에서 모바일 엑셀 미리보기가 사전 허용 버튼을 가렸다. 드라이버가 패널 뒤의 버튼을 누르려다 시간 초과가 났다. 승인 대기 1건, 비용 예약 0건이었다. .agents/skills/verify-moldy/journeys/skill-approval-replay.mjs에서 전체 화면 파일 패널이 열렸을 때 화면을 기록하고 ‘패널 닫기’를 누른 다음 닫혔는지 확인한다. 강제 클릭이나 제한 시간 변경은 없다.
- 새 격리 환경 b6329-174911에서 각 사례를 독립 브라우저와 새 대화로 순차 실행했다. Chromium 한국어 화면, Next.js 3312, FastAPI 8312, 워커 2개, PostgreSQL 16 moldy_abcd_b, Docker 문서 엔진을 사용했다. 모델 응답·설치 검사·연결 계정·유료 이미지 제공자는 시험 대역이다. 금액은 시험 원장 기준이다.

| 사례 | 화면 폭 | 승인 대기 | 비용 카드 | 전송 | 정산 | 게시 파일 |
|---|---:|---:|---:|---:|---:|---:|
| 사전 허용 | 390 | 0 | 0 | 2 | 2 | 8 |
| 묶음 승인 | 1440 | 1 | 1 | 2 | 2 | 8 |
| 개별 승인 | 390 | 2 | 2 | 2 | 2 | 8 |
| 매번 확인 | 1440 | 14 | 2 | 2 | 2 | 8 |
| 거절 | 1440 | 1 | 1 | 0 | 0 | 1 |
| 승인 직후 취소 | 1440 | 1 | 1 | 0 | 0 | 1 |
| 이중 클릭 | 1440 | 1 | 1 | 2 | 2 | 3 |
| 승인 응답 유실 | 1440 | 1 | 1 | 2 | 2 | 3 |
| 승인 대기 중 워커 재시작 | 1440 | 1 | 1 | 2 | 2 | 3 |

- 사전 허용은 당사자가 두 장의 내용과 합산 상한을 보고 한 번 선택했다. 모바일 미리보기는 사전 허용에서 1번, 개별 승인에서 2번 닫았다. 승인 대기 시 첫 새로고침 전후 카드 키와 종료 후 기록을 확인했다. 거절·취소 시 먼저 저장한 엑셀만 남았다. 전송된 사진은 각 0.034달러로 두 장에 0.068달러씩 확정됐다.
- 74개 호출의 도구·승인 판정과 사유·응답·종료 상태·전송·비용·게시 결과를 이전 기록과 비교했다. 별도 읽기 전용 DB 조회에서 모든 대화의 연결 대기·활성 실행·미확정 예약은 0건이었다. 성공한 9건에서 화면과 접근성 스냅샷 각 42개, 추적 파일 9개를 확인했다. 콘솔에는 승인 응답 유실을 위해 의도한 연결 초기화 1건만 있었다. 인증 정보와 원시 추적 파일은 커밋하지 않았다.
- 실행 전후 doctor, 시험 파일 구문과 포맷 검사를 통과했다. 두 전용 환경을 종료하고 원래 데이터 링크를 복원했다. 이번 재검증 대상은 브라우저 승인 9건이다. 별도 워크플로와 기능 전환 결과는 종전 기준을 유지한다.
