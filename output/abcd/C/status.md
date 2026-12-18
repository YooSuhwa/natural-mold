# C 에이전트 메시징

## 2026-12-18 PR #620 통합 후속 검증

아래 기록은 각 시점의 결과다. 상대 경로로 표시한 원시 로그는 전용 워크트리에만 보관한다. 원격 검사와 병합 상태는 [PR #620](https://github.com/YooSuhwa/natural-mold/pull/620)에서 확인할 수 있다.

- 0bba119f1까지 선행 변경을 반영했다. 로컬 렌더링 엔진과 전체 도구가 있는 다이어그램 패키지로 문서·다이어그램 9건을 추가 확인했다. 앞선 기록의 실렌더 미검증 항목을 보완했다. 유료 이미지와 실제 모델 전송은 대역으로 확인했다.
- 인계 테스트에서는 이전 워커가 대기 상태를 저장한 시점에 멈추도록 고정했다. 회신 소비와 후속 도구 조회를 각각 제한 시간 안에 검증한다. 분할과 인계 83건을 커버리지 측정과 함께 통과했다. 실제 프로세스를 종료하는 PostgreSQL 테스트는 별도로 유지했다.
- PostgreSQL 결과 파일 검사에서 권한 검증 테스트의 이름이 민감정보 규칙과 겹쳐, 검증 내용을 유지하고 이름을 변경했다. 실제 PostgreSQL 메시징 7건 통과.

## 2026-12-18 D·A·B와 C 로컬 통합

- 전용 브랜치 codex/c-agent-messaging-app. C 93bf0affd와 선행 9f59f9d44의 첫 병합은 feebb8e9a45cb506df5c6b6fcef90e06806d9bd2. b120_image_transport 다음에 c7118_team_policy를 연결하고 c7118_team_calls 단일 head를 확인했다. B fd953b9e2와 d6af56a3c까지 순서대로 반영했다. 첫 통합 SHA는 요청된 /tmp/moldy-merge-1218/C-merged에 기록했다.
- a88a0267e에서 부모와 대기 식별자 대조, 1abe1efc8에서 설치본·검사·계정 정보·권한 철회와 첨부 격리, 4d0baf1e1에서 승인·연결 후의 수신함과 연속 재개를 처리했다. 기존 수신함 실패 (로컬 `integrate/runtime-before`), 재중단 실패 (로컬 `integrate/runtime-middle`), 수정 후 20건 (로컬 `integrate/runtime-after`). 470153cbb에서 설치 검토 유무를 모두 유지했다.
- Docker 검사·격리 실행 48건 (로컬 `integrate/combined-latest.log`). 실제 마켓 설치 API, 합성 계정 연결, 명령 승인, 동일 요청의 이미지·팀 도구 영수증과 회신 중복 억제를 확인했다. 팀 구성과 물리 실행 전환은 테스트 헬퍼, 모델과 이미지·검색 제공자는 대역이다. 실제 결제 없음. 회사 공용 한도 (로컬 `integrate/mixed2.log`)에서 팀 입력 0.020, 이미지 0.040을 예약한 뒤 검색 0.010을 더할 때 0.069에서는 보류, 0.070에서는 허용한다. 차액 반환 후 각각 0.017, 0.034, 0.010으로 한 번씩만 확정했다.
- 22c20e735에서 공통 검사 1차 (로컬 `integrate/common-ci.log`) 1,507건 통과, 소스 목록·OpenAPI·실행 프로필 읽기 정책 실패. 게이트웨이 대조 (로컬 `integrate/gateway.diff`)에서 봉인된 회신 경로 두 곳 누락 확인. 프런트 정적 검사 (로컬 `integrate/frontend-new.log`), 문서 인벤토리 (로컬 `integrate/docs-latest.log`) 통과.

### 후속 통합 검수

코드 기준 22e92e5a3ec74b3df9e2e66236bc5c5d57cd3977. e5c9bae79에서 B의 검수 문서 6c9c44bea까지 합쳤다. 아래 시험은 단계별로 중복되므로 합산하지 않았다. 표시한 로그는 전용 워크트리의 로컬 증거다.

- b5e9e0f83에서 팀 회신의 신원 확인과 봉인 해제 두 곳, 재개와 스킬 권한 분기 다섯 곳을 룸 목록에 등록했다. 03ac19d1d에서 D 90c5d6137, A 후속 변경, B 7f831de70을 반영하고 C의 OpenAPI 응답 이름을 TeamPolicyView로 분리했다. 정책 필드와 D의 기존 PolicyView를 유지했다. 목록·스키마·프로필 88건 (로컬 `integrate/reviewed.log`), 공통 회귀 2,174건 (로컬 `integrate/common-final.log`) 통과.
- ea89584da에서 B 817833775와 cab3a5d9c를 반영했다. 복구 미들웨어와 승인·이미지 시험의 참조를 app.skills.execution으로 맞췄고 이전 실행 모듈을 가리키는 Python 경로 및 테스트 대역 문자열은 남아 있지 않다. 실제 Docker 검사·격리 실행 51건 (로컬 `integrate/live-relocated.log`) 통과. 인터넷 공급자 전송과 모델 응답은 대역이다.
- 권한 철회 12건 (로컬 `integrate/queue-before.log`)의 실패 정리 중 실행 메타데이터를 읽는 문제와 본문 조회·정리 실패 2건 (로컬 `integrate/idle-red.log`)을 재현했다. 22e92e5a3에서 원 실행과 다른 요청의 활성 전달 기록을 같은 사용자·조직·대화와 부모 작업에 묶고 질문 본문과 해시를 조회하지 않고 종료한다. 수정 사본 87건 (로컬 `integrate/queue-green.log`), 병합 후 큐·실행 의존성·팀 회귀 165건 (로컬 `integrate/queue-post.log`) 통과.
- 실제 PostgreSQL 16 131건 (로컬 `integrate/pg-latest/pg-tests.log`)은 두 이관 시작점, 구 데이터·명시적 OFF, 재시작과 승인·연결 순서, 분할과 RLS를 포함한다. 검사 중 B가 프로필 분류를 바꿔 새 클러스터 79건 (로컬 `integrate/pg-confirm/pg-tests.log`)을 재실행했다. 모듈 이동 후 검색·한도·워커·RLS 107건 (로컬 `integrate/pg-moved/pg-tests.log`) 통과. 이번 통합에 쓴 독립 클러스터를 종료하고 임시 DB와 비밀번호 파일을 제거했다.
- 팀·실행 954건 통과, 환경 의존 14건 건너뜀 (로컬 `integrate/latest/teams.log`). 스튜디오 이미지 의존 5건은 별도 Docker 검사에서 통과했다. 다이어그램·문서 9건은 설치된 패키지에 export_png.py와 verify-geometry.py가 없어 C에서 실렌더 검증하지 못했다. B의 별도 검증과 구분한다.
- 백엔드 정적 검사 (로컬 `integrate/back-moved.log`)에서 변경 Python 184개 포맷·타입, 전체 Ruff, 소유권 조건, 주석 검사를 통과했다. 변경 Python 직접 Pyright (로컬 `integrate/changed-fixed`)와 전체 Pyright (로컬 `integrate/full-fixed`)도 오류·경고 0건. 실행기 하위 프로세스에 가상환경이 빠진 경우 5건이 실패했다. 가상환경 PATH로 재실행 72건 (로컬 `integrate/runner-env.log`) 통과.
- 프런트 커버리지 623개 파일 4,774건 (로컬 `integrate/coverage-stable.log`), 빌드 (로컬 `integrate/build-latest.log`), 전체 린트 오류 0건·기존 경고 10건 (로컬 `integrate/clean-latest.log`), 브라우저 46건 (로컬 `integrate/e2e.log`)과 정리 (로컬 `integrate/cleanup.log`) 통과. 이력 복원 1건이 첫 재실행에서 실패해 단독 3건 (로컬 `integrate/read-recovery.log`)과 전체를 다시 검증했다. 빌드·린트는 추적된 프런트 파일을 복사해 로컬 생성 자산이 없는 상태에서 실행했다. 이후 프런트 코드 변경은 없었다.
- 최종 모듈 경로에서 권한·룸·승인·실행 의존성 등 2,408건 (로컬 `integrate/moved/common-final.log`)과 위임·작업 복구·분할·검색 등 244건 (로컬 `integrate/moved/teams-post.log`)이 통과했다. LangGraph 스트리밍 실험 기능 경고 1건이 있다. 최종 Chromium 46건 (로컬 `integrate/moved/e2e.log`)은 단일 워커, 전용 3313·8313, DB 접미사 abcd_c로 실행했다. c7118_team_calls까지 두 번째 업그레이드도 동일했고 정리 검사 (로컬 `integrate/moved/cleanup.log`)도 통과했다.
- 이번 통합은 로컬에서만 검증했다. 실계정 연결·유료 호출, GitHub 원격 CI 재실행, push·PR 변경·main 병합·배포는 수행하지 않았다.

## 2026-12-18 PR #620 단독 CI 수정

93bf0affd583ced419bb9a675b0088640eee819a 로컬 커밋. 이전 원격 a1cdda128의 프런트 직접 API 참조 위반을 기존 훅 타입으로 수정했다. 로컬에서 신규 소유권 조건 16개와 설명 주석 19줄을 발견해 공통 권한 모듈로 처리하고 주석을 정리했다. 검사 정의와 허용 목록은 유지했다.

- origin/main의 SHA d7471e6d4를 사용했다. 검사기는 브랜치명 문자열을 받지 않는다. 변경 Python 173개·포맷·권한 (로컬 `pr620/recheck.log`) · 전체 Pyright (로컬 `pr620/full-fixed`) · 주석 단위 18건 (로컬 `pr620/comments-unit.log`) · 권한 조건 제거 시 실패 4건 (로컬 `pr620/scope-negative.log`) · 권한 16건 (로컬 `pr620/auth-final.log`).
- 백엔드 회귀 680건 (로컬 `pr620/teams.log`) · 전용 PostgreSQL 7건 (로컬 `pr620/pg-tests.log`) · 프런트 4,713건 및 커버리지 (로컬 `pr620/front-coverage.log`) 통과. 로컬 생성 PDF.js 자산에서 ESLint 오류가 발생해 추적 파일을 복사한 CI 조건에서 전체 린트 (로컬 `pr620/clean-lint.log`)와 빌드 (로컬 `pr620/build.log`)를 통과했다. 검사 대상 제외 규칙을 변경하지 않았다.
- 실모델 추가 호출 없음. 아래 실모델·Q35·Q36 결과는 당시 제품 후보에 한정된다. 이 커밋의 원격 CI 및 다른 브랜치와의 통합은 별도다.

## 2026-12-18 L04~06 및 Q35·Q36 로컬 검수 완료

후보 보고서 (로컬 `accept/finalist/findings.md`) · Q35 (로컬 `accept/finalist/Q35.json`) · 최종 색인 (로컬 `accept/finalist/index.json`) · 모델 관측 (로컬 `accept/run5/observations.json`)

- 공식 5차에서 11건 실행과 정리, 신규 18회 소비·비용 확인. 4차 17/18과 합산하지 않았다. 이번 한도 1,000회 중 839회 사용. 신규 190호출 추정 4.575744달러. 전체 프록시와 개별 DB 지출 간 1건 차이 및 공급자 청구액 미확인.
- 백엔드 JUnit 중복 제외 3,659건, 워커 PostgreSQL 41건 포함. 한·영 12조합, 기본·OFF·0, 40건 이력과 개별 중지, 혼합 워커와 하향 이관 검증. 중단 훈련 (로컬 `accept/finalist/ui/drill.log`)에서 409, 1개 취소, 나머지 6개와 이력 40건 유지.
- Q35에서 41+12+18, Q36 후 43+12+18개 기록을 같은 제품 후보에 연결했다. 실제 모델은 claude-sonnet-4-6만 확인했다. 모의 장애·모델 대역과 수동 검증 범위는 보고서에 명시했다. 독립 승인과 원격 CI, 다른 브랜치와의 통합은 별도다.
- 개인·회사에서 TEAM_MESSAGING_ENABLED, TEAM_SPLIT_ENABLED, inbox_agent_sources_enabled는 기본 활성화, TEAM_MESSAGING_BUDGET은 개발 기본 1달러다. 명시적 OFF와 0, 기예약액, 더 낮은 한도와 거부를 우선한다. 아래 과거 OFF 기록은 당시 기준이다.

판정 문서 커밋 a1cdda12890e2b4abee4760d3962f6f2f546ed09. 제품 후보 이후 docs/e2e-coverage.md만 변경했다. 워크트리는 깨끗하고 main d7471e6d4를 포함한다. 전용 DB와 서버를 종료하고 임시 복사본과 설정 파일을 정리한 뒤 색인 해시를 재확인했다.

기준 1b775a8ec37adc1220e76102730581eb86c9e7f4. 고정 후보 f7f7e769464a26743e1530f6d501ef4f0ac83ad0. 이번 변경 14건 (로컬 `accept/finalist/commits.txt`).

- d8e8724c0에서 공식 3차 (로컬 `accept/run3/summary.json`)는 8/11에 그쳤다. L01은 리서처가 보고한 3건이 메인 답변에서 빠졌고 L02는 브라우저 통과 후 첫 회차의 동시 실행 부족을 발견했다. L04는 사용자 결정 시점에 권한 검사가 실패했다. L06은 리서처가 카탈로그 이름을 수신자 ID로 해석했다. 원인 기록 (로컬 `accept/run3/denial.log`) · L01 반환 (로컬 `accept/run3/l01-child.log`) · L06 반환 (로컬 `accept/run3/l06-child.log`).
- f802f37bf에서 팀의 메시지 수와 메시지 목록을 같은 SQL 조회로 읽는다. SQLite 재현 (로컬 `accept/sequence-red.log`) · PostgreSQL RLS 재현 (로컬 `accept/seq-pg-red.log`) · 정상·누락·철회 (로컬 `accept/sequence-green.log`) · PostgreSQL 재검증 (로컬 `accept/sequence-pg-green.log`).
- f7f7e7694에서 카탈로그 이름, 수신 주소, 결과 보고 방법을 도구에 구분해 안내한다. L01의 보고 형식과 L02 디자이너의 참여자 확인 업무를 보완했다. 사용자 요청, L06 전달 방법 비지정, 검증 기대값을 유지했다.

- 4671e49c4의 공식 11개·18회 (로컬 `accept/run2/summary.json`) 통과 이후 브라우저 회귀 (로컬 `accept/previous-4671e49c4/scripted/execution.log`)에서 4건 실패. 후보별 결과는 합산하지 않는다.
- 157798636에서 저장된 소유자와 실행 중 지시를 대조할 때 런타임 전용 값을 분리했다. 재현 (로컬 `accept/steer-red.log`) · 173건 (로컬 `accept/finalist/steer.log`) · PostgreSQL (로컬 `accept/finalist/steer-pg.log`).
- a579537b4에서 체크포인트가 먼저 닫힐 때도 유효한 소유자와 중단 요청을 잠금 안에서 재확인하고 취소를 마치도록 수정했다. 재현 (로컬 `accept/cancel-red.log`) · 131건 (로컬 `accept/finalist/cancellation.log`).
- 906c40be1에서 승인한 사용자·조직·대화·실행·체크포인트와 응답 내용이 일치할 때만 그래프에 승인 응답을 전달한다. 재현 (로컬 `accept/resume-red.log`) · 91건 (로컬 `accept/finalist/resume.log`) · 승인·권한 (로컬 `accept/finalist/auth.log`) · 기존 승인 이력 (로컬 `accept/finalist/auth-pg.log`).
- d8e8724c0에서 주석 검사 오류를 수정했다. 14개 검사 (로컬 `accept/finalist/results`).

- a72a77d6d에서 창을 열 때 조회가 중단되던 문제를 고쳤다. 재현 (로컬 `accept/focus-red.log`), 재시험 (로컬 `accept/focus-green.log`).
- b0a3cc5a7에서 권한을 재검사한 뒤 이미 소비한 답을 최초 모델 응답 앞에 복원한다. 새 전송·재실행은 만들지 않는다. 추가 도구와 권한 철회 (로컬 `accept/history-check.log`).
- acf56eb59, 09228109a, c8c2abd61에서 자료와 응답자 구분, 자동 보고 안내와 오류 기록을 보완했다. 대화 요청과 검사 조건은 유지했다.
- a776aad7b에서 실행 행과 체크포인트 저장소의 잠금 순서를 수정했다. 실제 대기 위치 (로컬 `accept/final/waits.log`), 기존 결함 (로컬 `accept/order-red.log`), 수정 후 (로컬 `accept/order-green.log`), 읽는 사이 변경 (로컬 `accept/order-stale.log`), 실제 워커 강제 종료 후 교체 (로컬 `accept/listen-green.log`).
- d3ac68a3d에서 회차 전환 시 동일 출처를 유지한다. 브라우저 예외 재현 (로컬 `accept/navigation.log`). 수정 전 11개 중 5개 통과 (로컬 `accept/run1/execution.log`).
- 4671e49c4에서 PostgreSQL 실행 목록에 분할 워커 시험이 누락되면 실패하도록 기대값을 동기화했다. 1,178건 (로컬 `accept/finalist/changed.log`), PostgreSQL 40건 (로컬 `accept/finalist/native.log`), 수동·정시 발송 (로컬 `accept/finalist/origins.log`), 이력 경계 (로컬 `accept/finalist/windows.log`), 호환 이관 (로컬 `accept/finalist/migration.log`), 혼합 워커 (로컬 `accept/review/mix.log`) 통과. 공식 L01~05 각 3회 통과. L06과 Q35·Q36 검수 중.

## 2026-12-18 실모델 및 공유 파일 정리

기준 f84dbe9ab8a5263dab43393ce82a0f68b5d47147. 최종 로컬 커밋 1b775a8ec37adc1220e76102730581eb86c9e7f4. 이번 검수 기록 (로컬 `followup/report.md`) · 결과 색인 (로컬 `followup/final-index.json`) · 18개 커밋 (로컬 `followup/commits.txt`) · 36개 변경 파일 (로컬 `followup/files.txt`).

- 이전 합성 파일 47개와 시험이 만든 빈 하위 폴더 124개만 확인해 제거했다. 잔여 0개 (로컬 `followup/cleanup.log`). 공유 환경 설정·원래 DB는 변경하지 않았다.
- 첫 질문 대기·워커 교체, 위임 이력 링크, 동시 발송과 회신 검증, 작업 ID 마스킹과 잘린 인수 처리, 사용자 판단 직후 대기를 수정했다. 개인·회사 기본 노출, 협업당 개발 기본값 1달러, 명시적 OFF·거부·하위 한도 우선은 아래 설정 표를 유지한다.
- 최종 코드에서 대화 등 75건, 팀·복구 672건, 도구 기록 63건, PostgreSQL 16 동일 40건을 네이티브 (로컬 `followup/native-final.log`)와 Docker (로컬 `followup/docker-final.log`)에서 각각 재검증했고, E2E 도우미 422건, 프런트 194건, 실행기 계약 71건과 14개 검사가 통과했다. 실모델과 함께 실행했던 이전 후보에서 첫 질문 대기 워커 교체가 20초를 넘겼던 이력은 남겨 둔다. 전용 환경 종료 확인 (로컬 `followup/closure.log`).
- 실모델 시도 889건으로 종료했다. 공식 11개 시험은 순서대로 5·7·7·8·10·8건이 통과했다. 5차는 다른 컨테이너의 보존 판정 실패도 있다. 6차 L01~03은 데스크톱과 모바일에서 통과했다. L04 결정 반영, L05 브라우저 API 중단, L06 응답 소비에서 실패했다. 후속 수정 뒤 별도 실모델 그래프에서 L04와 L06 각각 성공과 실패를 관측했다. 최종 커밋으로 공식 11개·신규 18회 전부를 통과하지는 못했다. Q35·Q36과 팀 통합은 보류한다.

## 2026-12-17 원문 재검사와 혼합 워커

기준 `2a72943d6d3275fab92afa22dacf762c0c5e473d`. 원문 대조와 재구성 `566a7d6ed`, 지출 선반영과 중복 정산 `d1694c32e`, v4 실행 라우팅 `090626931`. 파일 회귀 (로컬 `lineage/read2.log`) · 정산 (로컬 `lineage/cost2.log`) · 구버전 워커 동시 기동 (로컬 `lineage/mix.log`). 이번 차수 최종 커밋 `f84dbe9ab8a5263dab43393ce82a0f68b5d47147`까지 로컬 커밋 10개, 변경 파일 52개. 검수 결과와 실패 이력 (로컬 `lineage/report.md`) · 커밋 (로컬 `lineage/commits.txt`) · 변경 파일 (로컬 `lineage/files.txt`).

- D19·Q28~29 원본 객체 바이트 재확인, 허용된 원문 재구성, 복원 불가 시 자동 실행 차단. D21·Q31 예약 직후 장애 인수 수정과 6개 시점 프로세스 중단 (로컬 `lineage/restartfinal.log`). Q32 암호화 저널과 환불·기간 경계 (로컬 `lineage/cost4.log`). Q34 구버전 읽기 (로컬 `lineage/compat.log`)와 워커 혼합 실행 (로컬 `lineage/mix2.log`).
- 일반 회귀 993건 (로컬 `lineage/reg1.log`), 팀 PostgreSQL 33건 (로컬 `lineage/pg2.log`), 실행기 119건 (로컬 `lineage/d25b.log`), 프런트 74건 (로컬 `lineage/ui-final.log`) 통과. 이 수치는 항목별이며 재검증 결과와 중복 합산하지 않는다. 최초 7개 실패와 1개 설정 오류는 전용 DB의 이름 조건을 맞춘 뒤 8건 통과 (로컬 `lineage/lane2.log`).
- 실모델은 사용자 지시에 따라 55건 시도에서 중지했다. 54건의 응답을 확인했다. L01 (로컬 `lineage/round1d.log`)과 L04 (로컬 `lineage/round4c.log`)는 실제 모델과 시험용 그래프를 결합한 경로로 검증했다. L05의 조기 신호 재현 (로컬 `lineage/barrierred.log`) 후 `f84dbe9ab`의 제어 장치와 취소 (로컬 `lineage/barrier2.log`), PG 동료 회신 (로컬 `lineage/latepg3.log`)은 모델 대역으로 통과했다. 공식 11건 목록 대조 (로컬 `lineage/selection.log`)와 실제 실행을 구분한다. 실모델 18회 반복과 기존 5개, 같은 후보의 Q35~36 판정은 보류했다. 이전 차수의 기본 제공과 중지 조건은 유지했다.

초기 파일 회귀 시험에서 DATA_ROOT와 별개인 ARTIFACT_STORAGE_DIR가 공용 backend/data/artifacts에 연결돼 있었다. 시험 시간·합성 본문과 일치하는 47개 경로 (로컬 `lineage/initial-artifacts.txt`)를 확인했다. 공유 파일은 삭제하지 않았다. 이후 모든 저장 경로와 시험 픽스처를 분리했다. 원본 DB와 공유 .env는 변경하지 않았다.

## 2026-12-17 워커 교체와 설정 생략 경로

작업 트리 `~/.codex/worktrees/7118/natural-mold` · 브랜치 `codex/c-agent-messaging-app` · 이번 시작점 `c6f12aff3bc9a273910fe39fd54a751397d4e0a5` · S0-1 `d7471e6d4de409a0e4ba7143ef67b38e5bd205ea` 포함. 커밋 (로컬 `takeover/commits.txt`) · 변경 파일 (로컬 `takeover/files.txt`) · 단계별 검수 (로컬 `takeover/report.md`) · 전체 인수 항목 (로컬 `coverage.md`).

새 개발 지침은 `e2f243894`에서 AGENTS.md만 별도로 커밋했다. 별도 운영·STG·점진 배포를 기다리던 차단은 해제했다. 배포나 외부 호출에 대한 동의를 새로 부여하지 않는다. 아래 표가 이전 기록의 기본 OFF 설명보다 우선한다.

| 기능 | 이전 실효값 | 이번 실효값과 보호 조건 |
|---|---|---|
| 팀 메시지 | TEAM_MESSAGING_ENABLED=false | true. 발신·수신·회신은 양쪽의 현재 권한과 시작 당시 권한을 함께 검사한다. false를 저장한 조직·사용자·에이전트는 유지한다. |
| 일반 위임 분할 | TEAM_SPLIT_ENABLED=false | true. 권한 있는 기본 채팅 위임에 시작·대기, 등록·임시 역할을 제공한다. 기존 task와 독립 작업의 실행 ID를 변경하지 않는다. |
| 개인·새 회사·기존 회사 | 상위 또는 에이전트 기본 거절 | agents.team_parent·agents.team_peer 기본 허용, null은 상속. 기존 회사의 암묵적 하위 지시 차단만 조건부 해제한다. 명시적 거절과 긴급 중지는 우선한다. inbox_agent_sources_enabled=true, 준비 실행과 S0 강제 모드는 유지한다. |
| 메시지 수신·자동 재개 예약 | TEAM_MESSAGING_BUDGET 미지정 시 차단 | 협업별 누적 1.00 USD는 기획서에 금액이 없는 **개발 기본값**이다. API와 워커의 TEAM_MESSAGING_BUDGET을 같은 USD 소수로 조정한다. 0 또는 유효 한도 부재, 미등록 단가, 잔액 부족 시 호출을 차단한다. 회사·조직·사용자 주간 및 월간·에이전트·실행의 낮은 한도와 미정산 예약, 승인·연결 대기를 우선한다. 전체 대화 청구 상한이나 신규 결제 동의로 사용하지 않는다. |
| 화면 | 미설정 시 꺼짐 | 상위 허용 시 두 스위치 기본 켜짐. 분리 저장·초기화·차단·예산 중지 안내를 지원한다. |
| 메모리와 이전 대화 | 개인 기본값으로 분할 실행이 일반 실행으로 돌아감 | 권한이 있는 메인만 사용한다. 메모리 리뷰 정책은 유지하고 협업 원문을 장기 기억으로 옮기는 도구 호출을 차단한다. |

진행 근거는 인수와 복구 (로컬 `takeover/pg6.log`), 35건 소비·5건 미소비 (로컬 `takeover/pg8.log`), 권한·중지·예산 (로컬 `takeover/stop2.log`), 메모리 회귀 (로컬 `takeover/memory4.log`), 설정 복구 (로컬 `takeover/admit1.log`), 기존 버전의 읽기 (로컬 `takeover/compat2.log`)에 남겼다. 실모델·실결제·실제 외부 연결은 사용하지 않았다. 강제 종료는 PostgreSQL과 별도 프로세스로 실행했고 모델과 인증 공급자의 응답은 대역이다.

### 이번 차수의 최종 검수

- 최종 로컬 커밋 `2a72943d6d3275fab92afa22dacf762c0c5e473d`. 시작점 이후 17개 커밋·65파일이다. 마지막 제품 변경은 `867d4a23f`다. 이후 세 변경은 PostgreSQL 정산 시험, 정책 응답 스키마 검토본, 격리 세션을 적용한 시험이다. S0-1 이후 전체 기록 (로컬 `commits.txt`).
- 최종 SHA에서 관련 회귀 812건 (로컬 `takeover/reg7.log`) 모두 통과. RuntimeWarning과 pytest 비동기 미처리 예외 경고를 오류로 올렸다. LangGraph v3 실험적 스트리밍 안내 한 건이 남았다. 프런트 단위 28건 (로컬 `takeover/vitest.log`), 백엔드 타입 (로컬 `takeover/types-final.log`)과 후속 시험 타입 (로컬 `takeover/test-types.log`), 프런트 타입 (로컬 `takeover/tsc-final.log`), Ruff 55파일, 문서·주석·다국어·접근성·디자인·구조·E2E 검사 통과. 기존 프런트 구조 경고 40건과 카드 구조 주의는 검수표 (로컬 `takeover/report.md`)에 구분했다. 격리 자원 정리 (로컬 `takeover/cleanup.log`)에서 전용 DB와 임시 인증 환경 파일 삭제, 포트 종료, 깨끗한 브랜치를 확인했다.
- 실제 PostgreSQL 16 통합 40건 (로컬 `takeover/pg10.log`)과 선·후집계 및 환불을 포함한 6건 (로컬 `takeover/settlement2.log`)이 통과했다. 두 묶음의 기존 4건은 중복이다. 실제 SIGKILL, 새 워커의 실행 권한 재발급, 승인과 연결 대기 순서, 사용자 필수 질문, 동일 에이전트 호출, 35건 소비·5건 미소비, 명시적 거절·취소·중복 방지, 이관 중단을 확인했다. 가격과 사용량은 합성값이다. 예약 70, 미확정 보존, 확정 52, 2 환불 재처리, 순액 50 확인 후 50.01 거절과 50 예약에 성공했다.
- 실제 브라우저 설정 생략 4건 (로컬 `takeover/defaultfinal.log`), 긴급 중지 2건 (로컬 `takeover/stopui2.log`), 예산 0 상태 2건 (로컬 `takeover/zerofinal.log`) 통과. 기본 권한으로 40건을 생성하고 한글 (로컬 `takeover/qa40.log`)·영문 (로컬 `takeover/qa40en.log`) 1440·390·360px에서 필터와 판단 경로를 확인했다. 모바일에서 답변과 초점 복귀, 재접속 후 회신 한 건, 해당 위임만 중지 (로컬 `takeover/stopqa.log`)와 다른 6건 유지를 확인했다. 시드는 수동으로 준비했고 조회·제출·저장·취소는 실제 API와 DB를 썼다.
- 기존 대화의 임베딩 중복 조회, 권한 없는 하위 역할의 과거 대화 도구 상속, 기본 메모리 정책에서 분할 도구 누락, 해제된 예산의 기존 전송과 협업 자료의 장기 기억 전환을 수정했다. 115건 재검증 (로컬 `takeover/finalcross2.log`)에는 런타임 경고를 오류로 처리했다. 변경 파일 (로컬 `takeover/files.txt`)과 단계별 근거 (로컬 `takeover/report.md`)에 실패 재현과 재시험을 연결했다.
- 자동 인수는 소유권과 체크포인트를 입증한 부모 대기 지점에 한정한다. 전송 여부를 입증하지 못한 호출은 자동 재실행하지 않는다. 외부 OAuth 공급자와 실모델·실과금 및 L01~06 실등록·18회는 제외했다. 파일별 원문 재구성, Q31~32의 모든 장애·저널 교차 조합, 구버전 전체 워커 혼합, 타 팀과 합친 앱 전체 판정은 남는다. 운영·STG가 없어 생긴 제한은 남기지 않았다. 권한·안전 조건을 증명하지 못하는 조합은 중지한다. PR·push·병합·배포·공유 환경 변경은 하지 않았다.

## 이전 검수 이력 · c6f12aff3 일반 위임

**인수 보류 · 기본 OFF**. 최종 로컬 커밋 `c6f12aff3bc9a273910fe39fd54a751397d4e0a5` · 브랜치 `codex/c-agent-messaging-app`. 이번 기준 `d4cbdff17ea447bc566907abb8269a956cc90576`에서 7건·37파일. S0-1 `d7471e6d4de409a0e4ba7143ef67b38e5bd205ea` 포함. 전체 75건 (로컬 `commits.txt`) · 항목별 판정 (로컬 `coverage.md`) · 이번 검수와 재현 근거 (로컬 `split/report.md`).

- 시작할 때 협업을 선택한 일반 위임만 시작과 대기를 분리한다. 임시 역할은 호출별 ID를 쓴다. 등록·임시 필수 질문, 사용자 결정·정지, 동명 2개와 등록 1개 슬롯·지출 분리, 체크포인트·권한 철회·중복 결과를 검증했다.
- PostgreSQL 별도 연결에서 실제 값을 읽었다. 모델 응답과 새 리스 발급은 대역이다. 공통 준비 실행의 기존 고아 워커는 리스 상실 시 종료한다. 해당 워커가 새 실행을 자동 발급하고 승인·연결 중간부터 이어 가는 기능은 미완료다. 발송 의도 이후 결과가 불확실하면 자동 재호출하지 않는다.
- 팀 메시지 또는 반영한 결과가 있는 대화는 공개본에서 개별 원문의 열람 권한을 증명할 수 없어 대화 단위로 가린다. 허용된 내용만 재구성하는 처리, 파일별 권한과 파생 요약·내보내기 결합, 구버전 혼합 복귀 및 외부 통합은 미검증이다. 실모델 시험과 신규 L01~06 실등록·18회 검증은 제외했다.
- 신규 설정 `TEAM_SPLIT_ENABLED=false`. `TEAM_MESSAGING_ENABLED=false`, 한도 기본 미지정. DB 이관은 `c7118_team_receipts → c7118_team_calls` 단독 확장. 공유 환경·원격 브랜치·배포를 변경하지 않았다. 이번 변경에는 프런트 수정이 없어 기존 브라우저 결과는 지난 버전의 증거로만 남겼다.

관련 회귀 563건 (로컬 `split/reg3.log`), 최종 제품 코드 PostgreSQL 8건 (로컬 `split/pgfinal.log`), 추가 검사 29건 (로컬 `split/final.log`), 공유·비용 등 139건 (로컬 `split/extra.log`) 통과. 중복 항목이 있어 합산하지 않는다. 563건에서 발견한 DB 연결 경고를 기존 스트림 재시도 시험만으로 재현했다. 마지막 커밋은 해당 시험의 DB 연결 한 줄만 변경했다. 이후 경고를 오류로 올린 64건 (로컬 `split/warnings3.log`)이 통과했고 별도 PostgreSQL 접속은 없었다. 타입 검사 (로컬 `split/types-post.log`), Ruff (로컬 `split/ruff-final.log`), 문서 (로컬 `split/docs-final.log`), 주석 (로컬 `split/comments-final.log`) 통과. 정리 결과 (로컬 `split/cleanup.log`)에서 격리 DB·환경 파일 삭제와 리스너 종료를 확인했다.

## 이전 검수 이력 · d4cbdff17


**인수 보류 · 추가 전송 기본 OFF**. 최종 로컬 커밋 `d4cbdff17ea447bc566907abb8269a956cc90576`. 커밋 68건 (로컬 `commits.txt`) · 요구사항별 대조 (로컬 `coverage.md`) · 단일 슬롯 (로컬 `slot/peer5.log`) · PostgreSQL (로컬 `slot/ps6.log`) · 모바일 (로컬 `slot/cursor/team40-360.png`) · 승인과 분리 (로컬 `slot/jobs-360.png`)

0단계 지원 조합과 복구·예약 대조 (로컬 `phase0.md`) · PostgreSQL 80건과 정리 결과 (로컬 `slot/queue-result.json`) · 승인·연결·철회 등 7건 (로컬 `slot/interlocks1.log`) · 대기 전 답변 (로컬 `slot/interlocks2.log`) · 구버전 승인 이력 (로컬 `slot/legacy2.log`)

최종 커밋 검증 108건 (로컬 `slot/postcommit.log`) 통과. 격리 DB 컨테이너와 임시 환경 파일을 제거했다. 3313·8313 리스너 없음.

직전 인계 28a0a11ea 이후 로컬 19건. 구현 최종 274aaaf16, 이후 d4cbdff17은 조기 답변 시험만 추가했다. 기준 d7471e6d4de409a0e4ba7143ef67b38e5bd205ea 포함, Git 변경 144파일. 아래 진행 기록은 시점별 이력으로, 현재 판정은 이 표와 항목별 최종 대조를 기준으로 한다.

| 단계 | 확인한 범위 | 인수에 남은 조건 |
|---|---|---|
| 0 | 등록 위임 단일 슬롯, 부모·형제 자동 재개, 회사 한도 및 승인·연결 대기 | 재개 큐 커밋 전후 강제 종료는 확인. 모델 호출·자식 결과 저장 시점의 인수 및 동적 구성 복구가 남음 |
| 1 | 예약·독립 위임 출처와 회차, 원문 이동, 접근 재확인 | 긴 이력·분기·탭 복귀, 대기열·공유·룸 전체 |
| 2 | 독립 위임의 필수 질문, 전용 중단·슬롯 반환·체크포인트·재개, 유휴 부모 질문 1회, 실행 중 묶음 입력과 재개 호출의 예약·정산 | 일반 보충 지시와 공통 큐의 전체 출처·분기, 요약·재시도와 실제 지출 대조 |
| 3 | 같은 에이전트에 맡긴 두 독립 작업 간 전달과 취소, 열람자별 커서, 최근 3건·전체 내역·사용자 판단 | 갱신은 현재 폴링 방식. 서버 푸시·공유·장문 재접속 통합 |
| 4 | 도구 결과 서명, 중복 차단, 소비 문맥 재검사 | 별도 시작·대기 도구, 동적 권한 복원, 파일·공유본 계보와 실제 가격 대조 |
| 5 | 40건 동시 처리, PC·모바일, 하향 이관 보호, 한영 검증 | L01~06 신규 실등록 및 모델별 18회 평가, 구버전 혼합·복귀, 같은 후보 전수 검증과 승인 |

TEAM_MESSAGING_ENABLED=false, TEAM_MESSAGING_BUDGET 기본 미설정. 한도를 설정하지 않으면 새 협업 도구를 제공하지 않는다. S0 실행 기본값 유지. 전송 중단 시에도 이력은 권한 재검사 후 열람하며 불확실한 비용은 보류한다. 소비·자격 참조·메시지·정책이 남아 있으면 하향 이관을 차단한다. 실제 운영 복귀 훈련은 미실시.

통합 시 S0 실행 전이·회계·복구, prepared 실행 구성과 권한, 조직 설정, 스케줄러, 룸 인벤토리, OpenAPI·번역·채팅 UI 대조 필요. 이관은 i118 → c7118_team_policy → c7118_team_messages → c7118_team_receipts. 다른 팀 리비전과 병합하지 않았다. G 및 T 표의 타 팀 결합과 원격 CI·배포는 미실시.

## 단계별 실행 기록

- 기준 d7471e6d4de409a0e4ba7143ef67b38e5bd205ea = FETCH_HEAD. 7118, codex/c-agent-messaging-app, danger-full-access / never.
- 인계 fd71bece2. installCommand 1회, 등록 10파일, 문서 287개/ADR 36개. 공용 링크 확인 후 테스트는 .env 비활성화, DATA_ROOT 분리, 임시 PostgreSQL 16 moldy_test_abcd_c i118.
- D01 진행 중. lane.log 70 통과. Node 26.8.2 목록 거절 후 지정 26.15.0 사용. 실모델 시험용 환경변수 없음. 단계 판정 보류.
- 공통 변경 주의 대상은 execution_contract, feature_settings, chat_recovery, runtime_preparation, conversation_runs, 모델 등록 및 마이그레이션, 번역. S0 소유 예약·지출·효과·경로를 재사용한다.
- D01 base.log 기존 선택 770 통과, basefront.log 34 통과. 기존 S0 test_parallel.py에서 부모와 같은 에이전트 자식 2개의 도구 결과와 모델 비용 item_key 구분 확인 (모델 대역).
- D02 6e2de1528 계약 10건 통과. red.log 구현 전 모듈 부재, contract.log 구현 후. UI 기본 v1 유지. 일반 위임은 recovery_pin 필수, 독립은 별도 수신 요청과 prepared 필수, 동적·혼합 증명 부재 시 거절. 일반/동적은 루트 한도, 독립은 자식 한도. 승인·연결과 회신은 별도 결정이다.
- D25 079f27410, list-node.log 실등록 5건 조회. d25.log 합성 영수증 비정규 JSON 실패 후 d25b.log 2통과. 선택·실행 영수증·정리·최종 심사를 실등록/합성11 각각 검증. 실제 모델 전송 없음. 대시보드 판정 별도.
- D03/D04 483f24ea6 판정 분기와 기존 S0·준비 워커·실행기 123 통과(phase0.log). PostgreSQL 초기 통합 DSN 드라이버 및 DB 접두사 오류(pgbase.log)를 psycopg / moldy_pg_lane_abcd_c로 수정, pgbase2.log 24 통과. 두 조직 예약·실제 롤 RLS·인수 경합 포함. 협업 워커의 단일 슬롯 실제 왕복은 아직 미검증.
- D05~08 ec8397372/b702657eb. 양쪽 예약 경로 ID, 권한 조회, 이력 단건, 채팅 출처. origin.log 107, front1.log 34, pyright/tsc 통과. 이전 페이지의 정확한 호출 위치와 룸·큐 검증 남음.
- D26/D09 7eb4419e2. c7118_team_policy → c7118_team_messages, i118 왕복 후 단일 head. policy.log 12, feature.log 59 통과. 새 방향 모두 기본 OFF. 대시보드 단계 승인 전.
- D27 38bd9f35c 설정 화면, D05~08 보완 92054d35a. 1440·390·360 설정 편집 및 초기화, 실서버의 수동 예약 실행과 대화 복원. 예약 출처 누락과 번역 키 노출을 수정하고 1440·360 회차 창 Escape 초점 복귀 확인(verify.log, verify360.log, detail360.png). 모델은 scripted. fix1.log 131 통과.
- D09·11·13 7ba8e5015. 신규 전송·양쪽 정책 재검사, 메시지 키·회신·순환 대기. red3.log 대기 중 발송/무관한 설정 변경 2건 실패 재현 후 team4.log 4통과. 실행 주체 CHAT 명시. 현재 서비스 계층 검증.
- D10·D28·D21 07218cc03 S0 예약 + 처리 시도·정산, 인수/입력/소비 분리. delivery1.log 2 통과. pgteam1.log 가짜 주체의 정책 해시 불일치 거절 → 실제 주체의 버전으로 고친 pgteam2.log 1 통과. 격리 PostgreSQL 16 queue→실제 v1 run에 7개 위임 시드, 8명·40건 동시 저장과 이중 회신, RLS 확인. 모델 실제 소비나 재시작 시험은 별개.
- D12 d99489238, D14 ee1b39089. 전송 전 취소는 예약 반환, 전송 뒤 미확정은 보존, 필수·선택과 수락 후 기한 분리, 사용자 판단 버전·회수 검증. life1.log 2건은 running→canceled 잘못된 시험 전이. canceling과 담당 워커 확인을 넣은 life2.log 5 통과, life3.log 92 통과. lifety.log 0건. 기존 실행 종료와 S0 정리 경로 변경은 병렬 팀 검토 대상.
- D15~16 실서버 모바일 검증. 기존 MSW 응답 누락·키 규칙 11건 실패(fullfrontend.log) 수정 뒤 settingsfix.log 34 통과(261f8c2d6). 첫 위임 시드에서 자식 목록이 비는데 협업 조회가 성공하는 문제 발견. redpin.log 재현 후 c768dfa8d 양쪽의 최초 실행 자격 및 위임 이력 권한 재검사, pin2.log 25 통과. 실제 서버에서 승인된 위임 시드 2개와 질문+보고 4건, UI 필터·360px 답변 POST·원래 질문 초점 복귀(teamqa.log, team360.png, answered.png). 사용자 직접 응답이며 워커 모델 응답이 아님. 수정 서버 재검증 필요.
- D15·16 29c2060b3 필수 질문 건너뛰기 거절과 선택 생략 UI, 최근 3건 밖 판단 요청 접근성 2 통과(uitest.log). D19 797272f99 c7118_team_receipts 이관 및 연결 변경 후 이력·결정 접근 차단. pin4.log 5 통과. 기존 회차 중 자격 증명 버전 증거가 없으면 숨긴다.
- D11·13·17·19·29 87936ce19. LangGraph 실제 체크포인트와 대역 모델로 일시 입력·출력 확인, 서로 다른 두 위임의 도구 발신과 S0 결과 연결. 승인과 연결 대기의 순서 양쪽 및 큐 중단 시험. live2.log 134 통과, ty4.log 오류 0. 준비형 실행과 필수 질문 워커 재개는 별도. 권한 수정 서버에서 teamqa.log 재확인, PostgreSQL 이관 왕복 및 정리 exit 0(pgstatus).
- D10·11·17·19 준비형 2b4f809c4. prepared-red.log 리스에서 도구 부재 확인 후 준비 시 정책·상대·대화 고정과 호출 시 권한 재검사. batch-red.log 2실패 → batch1.log 15통과. 기본 OFF, 실제 준비·리스·하위 그래프와 대역 모델에서 목록 조회→보고→자식 완료→메인 일시 입력과 소비, 여러 건의 순서 및 동일 호출 비용 ID. 독립 작업의 슬롯 회수는 별도.
- D07·D27 6beba823c. e2espec.log 디바이스 1440 및 360 다크 모드 4통과. 전용 Playwright 구성, 로그인·실제 DB·수동 예약·설정·브라우저와 대역 모델. frontfinal.log 4700통과. preparedall.log 641통과. 팀·리스·S0, 경고 2건.
- ea4ecfca4 신규 경로 6개 등록과 응답 스키마. 전체 회귀에서 누락 확인, routes-red.log 6실패 → routes.log 1실패 → routes2.log 45통과. 기존 OpenAPI 경로와 스키마 내용 불변 대조.
- D12 273cff079 정기 회수 누락 sweep-red.log 재현 → sweep1.log 34통과. 플랫폼 조회는 만료 범위 식별자만, 원 소유자 범위에서 팀 잠금 후 정리. scheduler.py는 다른 작업과 겹칠 수 있음.
- checks 참조. 타입·포맷·다국어·디자인·접근성·구조·채팅 계약·E2E 위생 통과. 전체 ESLint는 기존 public/vendor/pdfjs 10건 오류. 변경 범위 0오류(E2E 2개는 기본 무시 경고, E2E 위생 별도). 항목별 대조 (로컬 `coverage.md`) D29개 Q43개 R12개 L6개 G12개 T8개. 개별 단계 승인 보류.
- D25 81f20fa8e. 전체 pyright에서 테스트 타입 6건 발견. 영수증·대상 타입 검사를 추가하고 ty6.log 0, cleanupfinal.log 80 통과. 문서 287개·ADR 36개, 댓글·Ruff 통과.
- D11·17·19 37b7a4a9b 일치한 서명과 동시 커밋한 S0 시도만 복구. replay-red.log 기존 미확정 거절 재현 → replay3.log 호출 중복, 다른 인자, 변조, 철회 후 차단 등 38통과. 일반 외부 쓰기와 사용자 재시도는 그대로 차단.
- D19 context-red.log 원문 회수 후 재전달한 요약 노출 재현. 현재 요청 내 소비 시점·순번·발신 경로 역추적 후 context2.log 103 통과, ty8.log 0. 다른 대화·과거 요청·파일·공유본 전체 회수 별도.
- e6fcaa152 룸 범위·개인 대화 분리 등록. native2.log 룸 인벤토리 포함 37통과. 78826a496 실제 LangGraph 하위 중단의 부모·자식 체크포인트, 원 요청과 봉인 검증. 일반 전달로 우회하는 native-red.log 1실패 재현 후 폐쇄. 실제 InMemorySaver 및 대역 위임, 같은 실행에서 1회만 재개. 독립 실행 워커 슬롯 반환과 새 시도는 미연결. ty11.log 오류 0.
- 5fd503890 예약 입력 UUID 기대값 및 대화 경계 등록, 스케줄러 세션 범위. fullfix1.log 실패 5건 → fullfix2.log 21통과 및 동시 파일 변경 없이 collector3.log 15통과. collector2.log 60통과.
- 10f62994b 서버 TEAM_MESSAGING_ENABLED 기본 false. true인 전용 검증 환경도 조직·소유자·양쪽 권한 필요. 중단 후 내역 열람과 새 발송·답변 거절, 시계 역행 시 순번 보장. stop-red.log 실패 → stop1.log 38통과. PostgreSQL 일괄 모드는 1800초 제한 종료. 컨테이너 제거 확인, 검증기 실패. 4분할 순서대로 재실행 중.
- 6063c57ef 40건 요약·검토 필요 표시·중복 식별. uired.log 1실패 → ui40.log 3통과. 실서버 DB 1+7명, 질문 1 및 보고·공유 39건. 1440·390·360 한글 라이트와 영문 다크 필터, 360에서 실제 사용자 답변·원문 초점·재조회 중복 없음(qa40.log, qa40en.log, team40-360.png, en40-360.png). 워커 자동 생성은 미검증. e2espec2.log 4통과, build1.log 57페이지 1워커 성공.
- a4da7a25a D19 이전 요청의 권한 회수 누락 roll-red.log → roll1.log 107통과. 현 대화 v1 경계에서 과거 요청도 재검사. 시계 역행도 고려해 원문 누락 시 보수적 차단. 모든 파일·다른 경로까지의 계보 확인은 남음.
- 879980213/10ed2194a D06·08 job_run_lineage 대조와 최초 입력 ID, 원문 클릭 시 재조회·초점. link-red.log → link1.log 30통과. uilink-red.log → uilink.log 4통과. tslink.log 0. 실제 장문 독립 대화와 후속 실행 원문 위치 미검증.
- PG 1번 묶음 205/205 실행, 실패·건너뜀 없음. 다른 컨테이너 보존 확인 실패(foreign_containers_preserved=false). 소유 컨테이너·포트·임시 경로는 제거 확인. 정리 검사 실패로 통과 판정 보류. 네 묶음 뒤 1번 재실행 예약.
- 15b241659 취소 경로 통합. cancel-red.log 동명 위임 양쪽 실패 → cancel1.log 거절 트랜잭션 증명 재사용 실패 → cancel2.log 45통과. 사용자 중지와 기존 작업 패널에서 해당 위임만 취소. 도구 승인 상태는 별도.
- 6e2d0f09c 독립 위임별 S0 요청. job-red.log 활성 상태만 1실패 → job1.log OFF/ON 2통과. a6daa3a72 소유권 검토 및 전용 PG 모듈을 queue-concurrency에 등록, lanes1.log 26통과. pgstatus 2번 183건 + 정리 통과.
- 2eca7854f 부모·독립 작업 동시 권한 확인과 전용 실행의 준비 도구 연결. job2.log 실제 작업 시작·DB 상태 전이와 수동 워커 소유권, 대역 실행 해시에서 질문·회신. job3.log 부모 대화 내역 누락 → job4.log 3통과. job5.log 관련 455통과. jobcontext-red.log 독립 작업에 남은 회신 권한 철회 실패 → jobcontext1.log 과잉 차단 → jobcontext2.log 2통과. 독립 워커를 별도 프로세스로 구동한 시험과 유휴 기동·슬롯 대기 미완료. 모델은 별도 판정.
- e43913c20 예약 입력 식별자 의존 관계를 수정. 479de41e9 부모 화면과 독립 작업의 양방향 중지. jobstop-red.log → jobstop1.log → together.log 173통과. stopqa.log 중지 창에서 돌아가기와 확정 후 7개 중 1개 취소, 6개 진행. 동일 에이전트 7회 시드 기반 실서버 UI. stop-confirm.png, stopped.png.
- 773a29e1f prepjob2.log 2통과. 동일 에이전트 2건 각각 별도 실행·도구 증명. 준비된 독립 실행의 질문을 실행 중인 부모 그래프가 받아 도구로 답변하고 원 작업이 1회 소비. 실제 체크포인트 및 서로 다른 모델 이벤트 키 확인. 모델은 스크립트, 청구·유휴 기동·별도 워커 프로세스 미검증.
- frontlast.log 615파일 4705통과, e2espec3.log 실제 서버 4통과, build2.log 두 번째 프로덕션 빌드 성공. fullbackend.log 개발 도중 시작한 전수 검사 21543통과 28실패 59건너뜀 762별도. firstfailed.json에 실패 목록 보존. 워크플로 핀 분류, OpenAPI 링크 필드와 룸 경계 검증 진행.
- a94a1248c 새 설정은 워크플로에 적용하지 않음. 게시 해시 보존. 원문 식별자와 독립 작업의 룸 제외 조건 등록. retry-all.log 실패 파일 재실행 586통과 2실패 → retry-rest.log 12통과, path2.log 임시 cwd에서 기본 경로 1통과. 초기 28건 모두 재검사 통과. 같은 최종 커밋의 전체 재실행은 아님.
- 5551923f4 D21. pg40.log PostgreSQL 16 권한 제한 계정에서 사용자 1명·작업 8개·발송 41회 중 1건 중복. 40개 원문을 첫 모델에 순서대로 전달하고 후속 모델에 0건. 1개 물리 호출 식별자, 각 행의 체크포인트 확인. 실제 모델 비용은 검증하지 않음.
- 731e84757 독립 작업 완료 시 미답변 질문과 응답 예약 반환. terminal-red.log 잘못된 부모 발송 거절, terminal2-red.log 완료 뒤 running 상태 재현 → terminal3.log 2통과, runtime-final.log 160통과.
- 13b525ea6 장기 기억의 외부 자료 표시와 이미 응답한 질문이 다음 입력을 막는 문제 3건(memory-red.log) → memory1.log 489통과. 경고 3건 중 SQLAlchemy 취소 코루틴 경고 1건. 인수·장애 복구 전체 통과 의미는 없음.
- 8e5c6823c D04 같은 회사 잔액 100. 같은 조직 2건 또는 다른 조직 2건이 각각 70 동시 요청. 1건 성공, 전송 전 취소 뒤 나머지 1건 성공. pgbudget1.log 테스트 조직 가입의 tenant_id 누락 → pgbudget2.log 3통과. pgbudget4.log 소비 경합, RLS와 이관 차단 포함 재검사 3통과.
- 57f165ae9 독립 작업의 부모 소유권이나 실행 구성이 없을 때 기존 실행을 보존. enroll-red.log 2실패 → enroll1.log 118통과. 기본 OFF·허용·소유권 없음·실행 구성 없음.
- ee621110b DB 복제본 moldy_rollback_abcd_c의 136건 메시지·33건 작업. rollback1.log 자격 참조 존재 시 하향 차단. 복제본에 합성 소비 기록만 남기자 하향 시 소실(rollback-red.log). 이관 방어 추가 후 rollback2.log 하향 차단. 별도로 pgbudget3.log와 pgbudget4.log에서 그래프가 기록한 40건을 실제 DB에서 보존 확인.
- 37a7d98b2 같은 출력 ID에 다른 물리 호출이 대응할 때 마지막 지출에 잘못 연결됨(ambiguous-red.log). 확인 필요로 격리. ambiguous1.log 기존 복구 인자 불일치 1건 → ambiguous2.log 224통과. 제외된 체크포인트 워커 종료 1건은 별도 PostgreSQL 1번 묶음에서 통과.
- 28a0a11ea 상위 한 방향 차단 중 다른 방향을 끌 수 없는 HTTP 422(revoke-red.log) → revoke1.log 28통과. 차단 방향을 새로 켤 수 없음. 일반 위임의 유휴 메인 상태를 서비스에서 설정하고 두 방향과 지시 가용성을 8조합으로 나눠 20건씩 직접 발송. 권한 충족 시 20건만 기록. 추가 실행·입력·전달 예약 0건. 지시 가용성 대역, 실제 유휴 워커 기동 없음.
- head-tests.log 최종 199통과. pgcompare.log 205+183+160+214, 최초 762개와 일치, 누락·중복·실패·건너뜀 없음. 1번 재검사와 4묶음 모두 정리 통과. pgbudget4.log 신규 경합 2건 포함 3통과. pgstatus 마지막 migration-roundtrip과 정리 통과. 일괄 제한시간 초과와 최초 1번 정리 실패 기록 유지.
- uilast.log 152파일 1255통과. tyfull4.log 전체 Pyright 0, 설정 수정 후 ty-settings.log 0. checks 및 head-comments.log 검사. 전체 ESLint는 기준 브랜치와 동일한 vendor/pdfjs 세 파일 10건 실패. 변경 범위 통과. 개발 도중 전체 검사와 최종 커밋 재검증은 구분한다.
- cleanup-head.log 전용 컨테이너와 세 포트 정리. 임시 인증 환경 파일 삭제. output은 이 워크트리의 로컬 기록이다.
- 1495a63ed D03·D12. slot/slot1.log 필수 질문 거절 재현 → slot/slot2.log 단일 슬롯에서 첫 작업의 실제 그래프 중단·S0 team_reply 기록, 승인 없음, 두 번째 작업 시작 가능 확인. 모델은 대역. 재개 구현 진행 중.

## 후속 구현 · 단일 슬롯과 필수 질문 재개

- f0d82976b. slot/slot3.log 대기 후 재개 없음 → slot4.log 예산 저장점 후 소유권 검증 실패 → slot5.log 같은 트랜잭션 안에서 봉인과 예약 순서 변경. slot6.log 승인 응답 해석 실패 → slot7.log 회신 없이 호출되는 오류 재현 → slot8.log 재개와 단일 소비 확인. slot9.log 큐 정지·재시작 후 1회 재개 포함 2통과. 실제 중단 ID와 저장 명령, 새 실행 ID, 단일 작업 슬롯, 기존 위임, 예약 11, 물리 호출 식별자·소비 확인. 모델과 자식 결과는 대역, 그래프 체크포인트는 메모리, 워커 메서드 직접 실행.
- slot/reg1.log 305통과·권한 경계 목록 2실패. 사설 명령만 허용하고 룸 제외, 등록 경로 확인 뒤 guards.log 6통과. types2.log 변경 파일 Pyright 0. pgstatus queue-concurrency PostgreSQL 격리 실행 및 정리 성공. 새 슬롯 테스트의 PG 검증과 구분.
- e2abd9aea. slot/front-red.log → front1.log, front2-red.log → front2.log 작업 번호·두 종류의 대기와 승인 분리 17통과. slot/qa1.log와 qa3.log 시드 상태 대기 2건, 전용 실제 API·Next.js 1440·360, 같은 이름 구분. qa2는 dev 서버 갱신 전 실패. e2espec.log 4통과. i18n.log, frontend-ts.log, ds.log, es.log. 모델 호출·실제 중단 증명과 별도인 상태 표시 검증.
- 1528f552a slot/slot10.log 만료·취소 2실패 → slot11.log, slot12.log 8통과. 워커 실제 종료 처리, 사용자 결정·중지, 승인용 재개 차단, 만료 통지 1건, 미완료 2→1, 재개 직전 취소·환급, 비용 예약 실패 주입 후 복구. ps1.log PG 단독, ps2.log PG16 중복 스캔 2개에서 1건 재개·완료. 초기 시드·조회 admin, 그래프와 재개 경합은 RLS 제한 계정. 스크립트 모델·메모리 체크포인트. 별도 프로세스 종료는 미검증.
- cf69a5487 slot/cost-red.log 예약 액수 미정산 재현 → slot13.log 8통과, ps3.log PostgreSQL 동시 재개 통과. 기록한 0.05·0.07 중 소비된 물리 호출 하나의 0.05만 기존 지출과 연결. 근거 없음은 unknown 보존. 사용량 영수증 합성. 공급자 실청구는 별도.
- 70340eef0 slot14.log 회사 정책 갱신 시 기존 문맥 차단 → slot15.log 다른 대화가 회사 마지막 자리를 점유 후 해제, 요청 한도 1개에 중복 차감 재현 → slot16.log 성공. slot17.log 권한 회수 뒤 대기 잔존 → slot18.log 49통과. 승인·연결 순서 2가지, 지연 결정 버전과 수락 후 만료 포함.
- 2bad9b9de slot/stream-red.log → stream1.log. 공개 스트림에서 승인 카드가 없는 팀 대기를 완료로 분류하던 경로를 고쳤다. 실제 체크포인트 일치 시에만 중단하고 승인 조회 두 경로에서 숨긴다.
- 919403d4f slot/peer-red.log → peer1.log·peer2.log 잠금 순서 → peer3.log 형제 답변 수신, peer4.log 중지 중 1건 → peer5.log 중지 완료 뒤 0건과 형제 정상 종료 모두 통과. ps4.log PostgreSQL 16 제한 역할로 같은 에이전트 A가 미시작 B에 질문, A 슬롯 반환, B가 첫 호출로 질문 수신·답변 후 종료, 큐 정지 해제 후 동시 복구 2개 중 1개만 성공. 별도 OS 프로세스 강제 종료 없이 실제 그래프와 대역 모델 사용. 공용 변경 파일 authz/independent_job_execution.py, scripts/rooms_contract/source_inventory.tsv. reg2.log 418통과, 개발 중 변경한 조건 1개 검토 후 목록 갱신.
- f41f11cd7 slot/streak1.log → streak2.log. 대화별 연속 1회와 비용 상한 10·11, 예약 후 하향 검사. 일반 승인·수신함의 계산은 유지. reg3.log 421통과, inbox4.log 39통과.
- e11eddf09 slot/history0.log → history1.log → history2.log 14통과. 권한별 커서 체인, 시간 만료·비공개·판단 변경 시 전체 교체. cursor0.log → cursor1.log 4통과. MSW 38→40 중복 후 39 복구·권한 변경 39건. 실제 3313/8313·전용 PG16 cursor/full.log 40건, 1440·390·360, 필터와 모바일 답변·초점 복귀. cursor-e2e.log 4통과. 푸시 없이 주기 조회 시 이벤트를 받음.
- 2a2dc9192 slot/parent0.log 두 순서 실패 → parent1.log 2통과. 부모가 먼저 완료한 경우 독립 형제 실행과 부모의 수락된 답변을 유지한다.
- 123575f1c slot/idle0.log → idle3.log 권한 증명 만료 → idle4.log 부모 실행을 자식 점유와 분리 → idle5.log 계보 재확인 → idle6~8.log. 유휴 부모에 질문 1회, 예약 실패 시 실행·입력 롤백 후 스캔, 부모 시작 실패 때 반환. 부모용 chat 실행에 team_message 출처의 본문 없는 안내와 원 위임을 묶는다. ps5.log 별도 PG16 실험에서 독립 실행의 입력 처리와 슬롯 왕복 성공. 모델·워커 기동은 대역. 공용 변경은 conversation_run_queue_launch, inbox, execution_contract/admission, metrics, 스케줄러·허용 목록.
- 795fe9139 등록된 독립 위임·역할·옵션 복원. slot/pins0.log → pins1.log 40건. 저장된 실행을 꺼내는 경로에서 지연 읽기 제한 두 곳이 드러나 조회 필드를 지정했다. idle12.log·queue10.log·reg6.log 539건 통과. 부모 턴 기동은 대역, 큐와 저장 입력 검사는 실제 서비스.
- 2fff18313 slot/usercase0.log → usercase2.log 2건. 부모 완료 뒤 소유자가 직접 답하거나 중지할 수 있고, 끝난 부모의 발송은 계속 금지.
- a83eb3723 slot/replay0.log → replay1.log 4건. 사용자 판단 요청을 보관된 도구 결과에서 복원하기 전 질문·권한·마스킹을 재확인. 원 질문을 중복 전송하지 않음.
- 157b78df0 slot/kill1.log·kill2.log. PostgreSQL 16 전용 스키마에 LangGraph 체크포인트 저장. 제한된 앱 역할의 별도 재개 프로세스를 flush 직후 SIGKILL하고 전달·예약이 되살아나지 않는지 확인. 같은 답변을 새 프로세스에서 읽어 commit한 직후 다시 SIGKILL. 중복 스캔 2개가 각각 0개 추가, 기존 실행 1개 소비. 격리 DB 설정·체크포인트 연결은 관리 역할, 모델은 대역. 기존 동시 스캔 시험도 유지. reg7.log 실행 중 추가한 시험 파일의 목록 누락 1건을 queue-concurrency 대상과 계약 양쪽에 등록. slot/last-queue-concurrency.log 격리 실행·정리 통과.
- df706267a slot/batch0.log → batch1.log 40건. 복구 대상 조회를 100건으로 분할하고 동일 시각은 메시지 ID로 정렬. 시험에서 2건 단위로 5건 중 앞 4건 보류, 마지막 처리. 페이지마다 공용 조회 연결을 먼저 반환.
- 274aaaf16 실행 중인 모델 호출에도 공통 지출 예약 적용. slot/bill0.log 3건 실패 → bill1.log·bill2.log 권한 재검사 실패 → 예약과 발송을 별도 트랜잭션으로 분리. bill3.log 수신 예약을 새로 반영, bill4.log 형제 수신 0.09 누락 재현 → bill5.log 6건, bill6.log 7건, bill7.log 7건. 예약 후 중단·새 입력 합류 차단·가격 변경·사용량 누락, 기존 준비형 위임 및 예산 미설정 시 비활성 확인.
- 같은 커밋에서 미등록 범용 서브의 부모 도구 상속을 차단했다. slot/general0.log 재현 → general1.log 178건. 별도 등록 도구 유지. 실행 구성·명시적 자식·권한 경계·직접 스트림 회귀가 포함된다. Connection._cancel 코루틴 경고 1건이 있었으며 실패로 처리되지는 않았다.
- slot/reg8.log 547건 통과, 경고 2건. 여기서 제외된 PostgreSQL 구버전 승인 2건은 임시 DB 이름 보호 조건으로 legacy1.log에서 거절됨. 전용 PostgreSQL의 moldy_pg_lane_legacy_abcd_c로 분리한 legacy2.log 2건 통과.
- 40건 수신 시험에서 단가 없는 설정의 본문 전달이 막힌 것을 확인했다. slot/bill-queue-concurrency.log의 실패 기록은 자원 제거·포트 반환·프로세스 종료를 직접 확인했다. 시험용 단가와 한도를 명시하고 예약 1건·3.21을 검사한다. pgbatch1.log 1건, candidate-queue-concurrency.log 80/80 통과, 정리 검사 통과. PostgreSQL 16에서 실제 체크포인트 강제 종료와 재개, 권한 제한·한도 경합. 원격 워커 및 공급자 호출은 대역.
- d4cbdff17 조기 답변은 새 실행이나 대기 없이 원 실행 한 번 수신. SQLite early0.log와 임시 PG16 interlocks2.log 각 1건. interlocks1.log 각기 다른 PG16 실험 DB에서 승인·연결 양 순서, 설정 철회·만료·회사 한도·유휴·큐 취소 7건 통과. 테스트 도우미 test_interlocks.py·test_first.py, 준비 세션은 관리 역할, 실행 서비스는 제한된 역할, 일부 인증·모델·프로세스 기동은 대역.
- Ruff 및 포맷 4,782개 파일, Pyright 전체와 최종 변경 영역, 문서 정합성·주석 통과. slot/checkstatus 참조. 관련 프런트 단위 15건, 브라우저 4건과 모바일 화면은 이번 변경 중 프런트 최종 버전에서 실행. 일부 데이터는 시험용으로 생성했고 이후 백엔드 변경을 브라우저에서 재실행한 결과로 간주하지 않는다.
- 주의할 공통 변경 파일은 app/agent_runtime/deep_agent_factory.py, prepared_subagent_catalog.py, app/services/conversation_run_metrics_service.py, scripts/postgres_runner_runtime.py, scripts/rooms_contract/source_inventory.tsv. 실모델 L01~06 및 비용, 외부 시스템 연동·타 팀 동시 후보, 구버전 혼합 배치와 롤백 훈련은 미실시. 설정 변경·원격 반영 없음.
- 초기 실패에서 설정 객체가 셸의 OpenAI·OpenRouter 키를 도구 출력에 표시했다. 로컬 로그를 가리고 이후 시험에서 두 환경변수를 제외했다. 키 교체 필요. 이 기록에는 키 값을 남기지 않았다.

## 일반 위임과 동적 권한 후속 작업

- 기준 d4cbdff17. 7118 전용 워크트리, 전용 PG16 moldy_pg_lane_split_abcd_c와 별도 DATA_ROOT 사용. 실모델 호출 제외.
- D17·18 시작 및 실행 시도를 team_invocations와 team_invocation_attempts에 저장한다. 미설정 시 TEAM_SPLIT_ENABLED=false. c7118_team_receipts → c7118_team_calls → 이전 버전 → head 왕복 통과 (split/migrate.log). 업무 데이터가 남으면 하향 차단. 기존 S0 실행 예약·효과·결과와 부모 권한 사용.
- a508a2cf3 등록·임시 역할별 도구 시작, 단일 결과·중복 억제와 인메모리 자식 체크포인트 대조. 별도 연결 SQLite + scripted model로 2건 통과 (split/run9.log). 공유 작업 수·동시 실행 수 계산 추가.
- b220c1ca9 필수 질문 기존 거절 재현(run10), 자식·부모 왕복 2건(run11), 결과 포함 4건(run12), 1슬롯 동명 두 명·등록 한 명 중 둘째에만 전송(run13). 대역 모델·실제 그래프, 독립 SQLite.
- cb3c95f9e D17·D18 서명 검증, 결과 커밋 직후 중단 시 세대 교체 대역·재호출 0·수집 1 검증(run15), 대역 모델과 실제 PG16 RLS 혼합 역할(pg1) 및 기존 5건(pg). 새 리스 발급 대역과 인메모리 체크포인터, 실제 고아 워커는 별개.

- bb266adf3 반환 결과 권한·체크포인트·공개 공유 검사. PG 중단 위치 검사 시 잠금 순서 회귀를 pgall.log, pgall2.log에서 재현. 본문을 반환하지 않는 대기 위치 확인으로 분리 후 pgall3.log 6건 통과.
- bb5f55376 형제 질문 알림, 슬롯 반환·철회, 세대별 비발송·불확실·결과 저장 경계, 별도 PG 체크포인트 리더. 검수표 (로컬 `split/report.md`) 참조.

- c6f12aff3 기존 스트림 재시도 정책의 시험 DB 격리. 단위 시험에서 워커의 지표용 체크포인터를 초기화하지 않아 기준값 없음 로그가 남았다. PostgreSQL 체크포인트 검증과 구별한다.

## 워커 교체와 복구 검수

- 기준 c6f12aff3bc9a273910fe39fd54a751397d4e0a5. f08f5985c에서 D03·17·18·20의 부모 대기 체크포인트 검증, 리스 재발급, 세대 교체, 결과 재연결, 승인·연결 동시 대기와 기존 워커 쓰기 차단을 구현했다. 실패 재현 (로컬 `takeover/red.log`), 일반 위임 시작 경로 (로컬 `takeover/red5.log`), 권한 변경·승인 거절 회귀 (로컬 `takeover/focused1.log`), 격리 PostgreSQL 16 (로컬 `takeover/kill3.log`). PostgreSQL 9건 중 6건이 첫 워커 강제 종료 후 새 워커에서 실제 준비 경로로 인수한 시험이다. 응답과 API 키 해석은 대역이다. 회신을 기다리던 자식의 중간 재개를 추가 검수 중이다.
