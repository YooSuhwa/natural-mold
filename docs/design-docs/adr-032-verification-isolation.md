# ADR-032 검증 환경의 격리와 실행 증거

**상태** 구현됨

브라우저 E2E, 데이터베이스 통합 테스트, 모델 평가에서 무엇을 통제하고 어떤 관찰로 성공을 판정하는지 기록한다.

## 실행마다 분리할 자원

네이티브 PostgreSQL의 전용 소켓은 macOS의 Unix 소켓 경로 길이 제한에 맞게 `/tmp` 아래 짧은 경로에 둔다. 검증할 소스를 `git archive`에서 펼칠 때는 tar 종료 표시 뒤의 패딩까지 읽어 아카이브를 생산하는 Git 프로세스가 정상 종료할 수 있게 한다. [PostgreSQL 소켓](../../scripts/ag_ui_acceptance/native_postgres.py) · [Git 소스 준비](../../scripts/ag_ui_acceptance/stack_sources.py)

테스트 수집 전에 개발 환경 파일을 끄고 테스트용 키와 평가 설정을 정한다. 브라우저 실행에는 전용 Playwright 출력 디렉터리를 준다. Playwright가 설정 검증에 앞서 출력 위치를 정리하기 때문이다. 프런트엔드 미러는 설치된 외부 패키지를 빌려 쓰되 로컬 패키지는 검증 중인 리비전에서 가져온다. 예전 리비전에 없는 패키지를 현재 워크트리에서 채우면 업그레이드 검증의 의미가 달라진다. 검색 E2E 미러에서도 pnpm 링크와 SSR 해석 경로가 그 경계를 따라야 한다. 백엔드 CI에 프런트엔드 의존성을 설치하는 이유는 이 미러에서 실제 Next 타입 생성을 검증하기 위해서다.

공유 백엔드의 회사 정책을 바꾸는 테스트는 원래 값을 읽고 복원한다. 기본 스크립트 모델은 공급자와 시드 모델 이름을 함께 확인한다. 같은 공급자에 다른 테스트가 만든 임시 모델이 있을 수 있다. 전체 대기열을 복구하는 워커가 다른 사례의 입력을 가져가지 않도록 공유 PostgreSQL에서는 복구 가능한 행을 정리한다. 대기 중인 승인이나 중단된 작업 자체를 남겨야 하는 룸 검증은 사례별로 폐기 가능한 클러스터에서 실행한다.

[백엔드 수집 설정](../../backend/tests/conftest.py) · [소스 미러](../../scripts/prepare-isolated-run.py) · [Playwright 출력](../../scripts/ag_ui_acceptance/playwright.cutover.cjs) · [회사 설정 복원](../../frontend/e2e/helpers/company-guardrails.ts) · [룸 작업 격리](../../scripts/rooms_verify/work_gate.py)

## CI가 실제로 실행한 범위

일반 E2E는 운영 구성처럼 API와 실행 워커, 일반 작업 워커를 따로 띄운다. 포트를 열지 않는 워커는 시작 로그로 준비를 확인한다. 스킬 평가와 이전 카탈로그를 필요로 하는 업그레이드 시나리오는 전용 설정으로 실행한다.

PostgreSQL 통합 테스트에는 디렉터리 단위로 integration 마커를 붙이고 전용 실행에서 명시적으로 선택한다. 기본 필터로 디렉터리만 지정하면 수집이 비어 pytest가 코드 5로 끝난다. 병렬 실행에서는 같은 모듈의 테스트를 한 작업에 두고 모듈 경로 해시로 작업을 배정한다. 각 작업의 커버리지 DB에 측정된 파일이 있는지 확인한 뒤 합친다. 병합 명령이 성공해도 일부 작업의 데이터가 빠질 수 있다.

마이그레이션 비용은 같은 권한으로 만든 빈 최신 스키마를 템플릿으로 복제해 줄인다. 복제 전에 연결을 종료하고 새 연결을 막는다. 앱 역할과 마이그레이션 역할이 분리된 검사는 권한 부여 과정을 실제로 거쳐야 하므로 직접 마이그레이션한다.

[Playwright 서버 구성](../../frontend/playwright.config.mts) · [워커 시작](../../frontend/scripts/e2e-lane-runtime.mjs) · [통합 테스트 선택](../../backend/tests/test_integration_marker_hook.py) · [모듈 분할](../../backend/tests/postgres_execution_plugin.py) · [커버리지 합산](../../scripts/combine_backend_coverage.py) · [DB 템플릿](../../backend/tests/authz/head_template_database.py)

## 원래 요청을 기준으로 한 실행 판정

실행 ID는 사용자가 전송한 요청의 접수 응답에서 얻는다. 화면의 스피너는 접수 전에 나타나고 짧은 실행은 활성 목록 조회 사이에 끝날 수 있다. 다음 턴을 보낼 수 있는지는 전송 버튼으로, 저장된 결과가 필요한 검사는 서버의 종료 상태로 판정한다. 지시 전달 평가에서는 제공자 응답까지의 시간과 이후 체크포인트·수신 기록의 커밋 대기를 따로 측정한다.

전송 중단을 설명하려면 어느 요청이 어느 문서에서 시작했는지 확인해야 한다. 이전 문서의 읽기나 정적 청크는 후속 주 프레임이 실제 문서를 교체한 경우에만 탐색 취소로 처리한다. 실행 응답을 끝까지 읽었다는 판정은 같은 문서·요청에서 접수, 해당 실행의 종료 프레임, EOF가 대응해야 한다. 취소는 같은 실행의 중지 영수증을, stale 종료는 확인된 물리 실행을 대조한다. 후속 제안이나 삭제 요청의 전송 취소는 HTTP 오류와 구분하고 삭제 결과는 서버에서 다시 읽는다.

완료 판정용 관찰기는 앱이 원래 응답에서 소비한 프레임과 EOF를 제한된 버퍼로 추적한다. 룸 전달 검증도 클라이언트 자신의 관찰 스트림을 읽는다. 독립 구독은 다른 커서에서 출발할 수 있다. 위임 승인 흐름의 전송 관찰에는 같은 응답의 복제본을 쓰며, 공식 SDK 호환성 검사는 이미 받은 바이트를 재생한다. SDK가 구독 콜백 예외를 기록만 하고 삼킬 수 있으므로 검증은 콜백에서 모은 결과가 반환된 뒤 수행한다.

[실행 접수](../../frontend/e2e/helpers/ag-ui-run-receipt.ts) · [문서 교체 판정](../../frontend/e2e/helpers/network-failure-diagnostic.ts) · [종료 응답 대응](../../frontend/scripts/ag-ui-complete-response-correlation.test.ts) · [앱의 응답 읽기](../../frontend/e2e/helpers/ag-ui-complete-response-reader.ts) · [SDK 재생](../../frontend/e2e/helpers/ag-ui-sdk-verification.ts) · [지시 전달 지연](../../backend/evals/continuous_work/measure_steers.py)

## 브라우저에서 증명할 범위

실모델 빌더의 완료는 고정 템플릿의 단계 전환과 구조화된 카드로 확인한다. 생성 문장은 실행마다 달라질 수 있다. SSR 화면에서는 버튼이 그려진 뒤에도 이벤트 처리가 준비되지 않을 수 있어 클라이언트 조회 결과까지 기다린다. 조직 권한 투어와 접근성 검사는 같은 경로를 방문하되 배포 모드에서 도달할 수 없는 운영자 화면과 일부 권한 상태는 응답을 대체한다. 여기서 확보하는 증거는 화면 표시까지이며 실제 인가 집행은 서버 경로에서 따로 확인한다.

캡처에서는 최초 경로 컴파일을 예열하고 네트워크 대기에 상한을 둔 뒤 필요한 화면 상태를 기다린다. 내부 스크롤 영역의 메시지는 해당 요소를 찍고 고정 오버레이는 원래 뷰포트를 찍는다. 목록 끝까지 보여야 할 때는 넘친 높이만큼 뷰포트를 늘렸다가 복원한다. 고정 시간 대기는 캡처의 애니메이션 장면 선택에만 허용한다. 일반 기능 검사는 상태 변화를 기다린다.

오피스 가시성·성능은 실제 전경 상태와 Three가 그린 프레임으로 확인한다. 헤드리스 탭과 포커스 에뮬레이션은 사용자의 창 전환을 그대로 재현하지 않는다. 탭 간 승인 갱신 테스트에서는 전경 이벤트에 이어 실제 재조회 응답이 왔는지도 확인한다.

[빌더 단계 검증](../../frontend/e2e/builder.spec.ts) · [조직 권한 투어](../../frontend/e2e/helpers/org-authz-tour.ts) · [캡처 준비](../../frontend/e2e/captures/_capture-helpers.ts) · [목록 캡처](../../frontend/e2e/captures/captures-org-authz.spec.ts) · [대기 검사](../../frontend/scripts/check-e2e-hygiene.mjs) · [오피스 프레임](../../scripts/rooms_verify/office_appearance_browser.mjs)

## 대체할 외부 경계와 장애 지점

외부 서비스를 대체해도 검증 대상인 제품 요청은 원래 코드로 만든다. MCP 앱은 고정한 shim 파일의 전송만 로컬에서 처리해 실제 위젯 프록시를 통과한다. 알려진 선택적 원격 측정 실패만 따로 집계한다. 룸 도구는 앱이 만든 경로와 쿼리, 인증을 확인하고 로컬 전송으로 넘긴다. 압축 검증에는 전용 모델의 입력 창을 써서 시스템 프롬프트와 도구 정의가 담긴 요약 후 요청이 들어가면서 다음 턴에는 압축을 일으키도록 한다. 스크립트 검색은 실제 검색의 읽기 전용 위험도를 따라 승인 대기 때문에 스트리밍 검사가 멈추지 않게 한다.

장애 검사는 전송 동작이 이미 가능한 화면에서 시작한다. 정책 장애 뒤 문서를 새로 열면 이력 조회에서 막혀 원래 확인하려던 보내기 동작에 도달하지 못한다. 승인 복원 경쟁은 대상 대화의 현재 스냅샷 fetch만 지연해 쓰기와 실행별 조회의 순서를 보존한다.

룸 복구와 세션 갱신은 원래 게이트웨이를 통과한다. 짧은 수명의 로그인 세션을 사용하고, 오프라인 전환 뒤에도 남을 수 있는 기존 읽기를 종료해 새 연결을 관찰한다. 유휴 리스 만료는 실제 비공개 내용을 전달하기 전 권한을 확인하는 경로에 일반 룸 이벤트를 보내 검증한다. 입장 검증의 스트림은 명단 조회 중에도 열어 둔다. 정원 검증은 전용 계정과 독립 HTTP 클라이언트를 사용하고 해제가 끝난 뒤 재입장해 브라우저 연결 수 제한과 서비스 정원을 구분한다.

[MCP 위젯](../../frontend/e2e/chat-mcp-apps.spec.ts) · [룸 도구 전송](../../scripts/rooms_verify/timeline_connection_endpoint.py) · [압축 입력](../../frontend/e2e/chat-compaction.spec.ts) · [승인 조회 지연](../../frontend/e2e/helpers/approval-readiness-fetch.ts) · [정책 장애](../../scripts/rooms_verify/timeline_browser_policy.mjs) · [구독 정원](../../scripts/rooms_verify/office_live_quota.mjs) · [권한 만료](../../scripts/rooms_verify/office_live_sessions.mjs)

## 검증 영수증에 남길 정보

룸 검증의 공개 실패 보고서에는 예외 메시지에 담길 수 있는 필드값이나 대화 내용이 실리지 않도록 한다. 결과 파싱 오류에는 검사 항목과 예외 종류를, 장애 추적에는 예외 종류와 관련 코드 위치를 기록한다. [결과 파싱](../../scripts/rooms_verify/report.py) · [장애 위치 수집](../../scripts/rooms_verify/timeline_faults.py)

접근성 스냅샷과 브라우저 오류, SQL, 모델 요청·응답에는 인증 정보와 대화 원문이 들어갈 수 있다. 임시 진단과 보관용 출력을 분리하고 내보내기 전에 검사한다. 보관용 영수증에는 허용한 단계·횟수·고정 결과·오류 코드·발생 위치만 쓴다. 성능 첨부에는 정해진 여섯 표본의 단계별 수치를 쓰고 임의 문자열인 식별자를 대조해야 하면 안정된 다이제스트를 사용한다.

CI 로그는 영수증과 따로 다룬다. PostgreSQL 실행기는 실패한 테스트의 출력에서 주소, 비밀번호, 토큰 모양의 글자를 가린 뒤 보여 준다. 비슷한 두 값을 비교한 출력에는 값의 뒷부분이 남을 수 있다. 이 잡은 만든 데이터와 실행마다 버리는 키만 쓰므로 실제 인증 정보를 넣지 않는다. E2E 실행기는 비밀값 검사를 통과한 결과에서만 실패 내용을 읽는다.

승인 카드와 전송 실패는 대상 대화에서 실제로 발생한 요청을 관찰한다. 추가 진단 요청이 실행 순서를 바꾸지 않게 한다. 마스킹 화면에서는 사용자가 입력 중인 편집 영역을 제외하고 실제 표시 영역을 검사해 위치와 횟수만 기록한다.

[로그 가림](../../scripts/ci_failure_output.py) · [산출물 내보내기](../../scripts/e2e_runner_export.py) · [접수 증거 허용 필드](../../scripts/ag_ui_acceptance/evidence.py) · [승인 카드 관찰](../../frontend/e2e/helpers/approval-card-observations.ts) · [표시 내용 검사](../../scripts/rooms_verify/timeline_browser_policy.mjs) · [성능 첨부](../../frontend/e2e/chat-stream-perf.spec.ts)

## DB의 실제 커밋과 경합 재현

이전 릴리스의 입력은 당시 테이블의 열과 식별자를 일반 앱 권한으로 기록하고 새 열은 마이그레이션 기본값을 따른다. 보관된 승인 재개의 시계는 원래 유효기간 안에 고정하고 같은 식별자 복원만 직렬화한다. 프로세스 중단 복구에는 중단 시점의 체크포인트 쓰기를 복제한다. 정상 취소를 요청하면 SDK가 뒤이어 남긴 취소 표시까지 복구 입력에 섞인다. 쓰기 격리 검증은 스키마 전체 원시 쓰기를 집계해 대응 체크포인트가 없는 잔여 행도 발견한다.

동시성을 검증할 때는 경과 시간보다 DB가 관찰한 경합을 사용한다. 마이그레이션이 실제 잠금 대기에 들어간 뒤 워커를 커밋하고, 삭제와 삽입의 충돌은 해당 삽입 세션의 잠금 제한시간으로 확인한다. 알림 발행 중단 검사는 삽입 뒤 커밋 전에 트리거에서 잠금 대기를 만든다. 별도 연결에서는 아직 그 행을 볼 수 없기 때문이다.

SQLite에서 운영 스키마의 제약을 검증하는 사례는 필요한 트리거, 시간 함수와 부분 유일 인덱스를 직접 설치한다. 단위 테스트는 사례마다 빈 스키마를 복사한 SQLite 파일을 새로 만들고 세션마다 연결을 따로 연다. 다른 세션에는 커밋한 내용만 보인다. SQLite는 쓰기를 한 번에 하나만 받으므로, 한 세션이 쓰고 커밋하지 않은 동안 다른 세션이 쓰면 5초를 기다리다 실패하고 그 테스트에 경고가 남는다. SQLite는 `FOR UPDATE`를 무시하므로, 여러 세션이 같은 행을 두고 다투는 사례는 `concurrent_sqlite_sessions`를 요청해 행 잠금 대신 쓰기 잠금을 잡고, 차례를 60초까지 기다린다. 자식 실행은 짧은 DB 작업만 직렬화해 그래프 호출이 겹치게 하고, 실행 종료 검증은 폴링 세션과 워커 종료 쓰기가 겹치지 않도록 한다.

[이전 큐 스키마](../../backend/tests/authz/test_ag_ui_queue_guard_migration_integration.py) · [보관된 승인 재개](../../backend/tests/integration/test_ag_ui_archived_child_approval.py) · [중단 체크포인트](../../backend/tests/agent_runtime/test_recovery_checkpoint_graph.py) · [마이그레이션 잠금](../../backend/tests/authz/test_ag_ui_queue_guard_migration_integration.py) · [알림 커밋 경계](../../backend/tests/integration/notification_process.py) · [SQLite 자식 실행](../../backend/tests/authz/test_child_followup_runtime.py) · [SQLite 원복 스키마](../../backend/tests/authz/scope_migration_fixture.py)

## 평가의 비교 기준

브라우저의 지연 기준은 반올림 전 시간에 엄격하게 적용한다. 정수 밀리초만 남은 영수증에서는 경계값을 허용하며, 각각 반올림한 전체 시간과 첫 토큰 시간의 차이는 기록된 구간 길이와 최대 1ms 어긋날 수 있다. 룸 전달 측정에서는 같은 호스트의 DB 커밋 시각을 클라이언트의 단조 시계로 환산한다. 두 시계를 대조하는 동안 1ms 넘게 지연된 표본은 버리고 세 번 모두 지연되면 측정을 실패로 처리한다. [브라우저 지연 판독](../../scripts/ag_ui_acceptance/evidence.py) · [룸 커밋 시각 환산](../../scripts/rooms_verify/timeline_observation.py)

독립 메모리 평가는 개발 환경을 자동으로 읽지 않고 합성 DB의 입력·시계·식별자를 고정한다. 운영자가 지정한 모델 비교에 필요한 설정만 별도로 읽는다. 결과를 본 뒤 추가한 지표는 사전 성공 기준과 구분한다. 기록의 근거는 회상 내용을 포함해 모델이 실제로 본 입력에서 찾는다. 누락률은 사례별로 계산해 정답 항목이 많은 사례 하나가 전체를 좌우하지 않게 한다. 프롬프트 캐시 실험은 시행마다 새 합성 접두사를 써 이전 시행의 예열 효과를 차단한다.

브라우저의 스트림 지연은 CDP가 받은 바이트 사본에서 관찰해 앱의 역압력과 취소를 보존한다. 처음 받은 버퍼에서 도착 시각을 정할 수 없는 바이트는 측정되지 않은 값으로 남긴다. 샌드박스 비용은 공급자의 청구 단위를 따른다. 두 단계가 한 샌드박스를 재사용하면 합계만 보고한다.

룸의 단독·혼합 부하 비교는 예열, 계정, 복제본 배치와 요청 주기를 맞춘다. 응답이 느려져도 다음 요청을 예정대로 보내고 유휴 관측은 입장이 끝난 뒤 시작한다. 복제본별 실제 관측 시간과 경계의 폴링 오차를 반영한다. 저널 조회가 없었던 구간도 워터마크 폴링 여부를 확인하고 합성 작성자의 하트비트 SQL을 분리한다. 전체 큐 대기 백분위에는 즉시 얻은 연결을 0으로 포함하고 실제로 대기한 요청의 분포도 따로 제시한다. CPU는 격리된 PostgreSQL 프로세스 트리만 측정한다. 수집 도중 자식이 종료되면 회수된 CPU 합계를 재확인해 누락이나 이중 계산을 피한다.

[독립 회상 평가](../../backend/evals/memory_recall/independent.py) · [기록 누락률](../../backend/evals/memory_writes/run.py) · [캐시 실험](../../backend/scripts/collect_prompt_cache.py) · [브라우저 스트림 시각](../../frontend/e2e/helpers/stream-perf-timing.ts) · [샌드박스 비용](../../backend/scripts/benchmark_goal_sandbox.py) · [부하와 유휴 구간](../../scripts/rooms_verify/timeline_performance.py) · [큐 대기 분포](../../scripts/rooms_verify/metrics.py)

## 저장·전달을 입증하는 관찰

스크립트 모델의 시나리오 표지는 브라우저 여정과 평가군에서 공유하는 입력 계약이다. 표지가 없는 기본 응답도 기존 호출자가 받던 형태를 지킨다. 대기 중 보낸 지시의 전달 여부는 승인한 도구의 결과 뒤 제공자에게 들어간 메시지에서 판정한다. 앞선 턴에 같은 문구가 있었다는 사실은 이번 전달의 증거가 될 수 없다. 목표 산출물은 완료 영수증에 고정된 버전과 생성 실행을 함께 확인한다. 승인 재생은 실행 행과 파일 버전에 더해 성공한 스킬 프로세스의 사용량 행을 센다. 같은 호출 ID로 실행한 중복 부작용까지 찾기 위해서다.

룸 검사는 실제 제품의 권한 조건과 공개 이벤트 전달 경로를 함께 본다. 정적 목록은 조건의 긍정·부정, SQL 조건 위치, 범위 변수의 출처, 명령별 허용 필드와 가져온 별칭·지연 콜백을 확인한다. 같은 이름이 다른 경로에 있다는 이유로 인가 검사가 남았다고 판단할 수 없기 때문이다. 저장 마스킹은 최신 연결 행뿐 아니라 격리 테넌트의 감사 기록·연결되지 않은 실행·모든 체크포인트 버전·공개 이벤트의 실제 내용까지 본다. 거절한 파일 명령은 최종 파일 해시와 행 수 외에 디렉터리 변경 시각을 확인해 중간에 썼다가 지운 흔적도 찾는다.

다른 복제본에서 비공개 항목이 전달되지 않았음을 확인할 때는 뒤따르는 공개 항목의 수신까지 기다린다. 잠시 비어 있는 버퍼만으로 전달 범위 전체를 확인할 수 없다. 역압력 복구는 EOF에서 마지막으로 실제 적용한 그룹을 읽고 미적용 항목이 남았는지 확인한 뒤 재개한다. 장애 해제 직전에 읽던 프레임이 끝날 수 있기 때문이다.

[지시 전달 표지](../../backend/app/agent_runtime/e2e_scripted_model.py) · [산출물 버전](../../backend/evals/continuous_work/worker_driver.py) · [승인 재생](../../scripts/ag_ui_acceptance/http_approval.py) · [인가 조건 목록](../../scripts/rooms_contract/entry_controls.py) · [룸 전달 목록](../../scripts/rooms_contract/system_scan.py) · [저장 마스킹](../../scripts/rooms_verify/timeline_policy_storage.py) · [복제본 간 전달](../../scripts/rooms_verify/timeline_faults_private.py) · [읽기 재개](../../scripts/rooms_verify/timeline_faults_backpressure.py)

## 중단된 검증의 정리와 종료

전용 모델을 쓰는 브라우저 테스트는 실행의 종료나 워커가 없는 시드 실행의 stale 전환을 확인한 뒤 에이전트를 보관하고 영구 삭제한 다음 모델을 정리한다. 보관 단계에서는 복구를 위해 모델 참조가 남는다.

하트비트가 계속 도착하면 읽기 유휴 제한시간은 갱신되므로 합성 SSE 요청 전체에도 경과시간 상한을 둔다. 검증 프로세스 그룹을 정리할 때는 자손이 종료되기까지 리더의 PID를 회수하지 않아 같은 번호의 다른 프로세스 그룹에 신호를 보내지 않도록 한다. 종료됐으나 회수되지 않은 프로세스와 실행 가능한 자손도 구별한다. 취소 뒤에는 제한시간 안에서 자손을 정리하고 최종 영수증을 원자적으로 기록하는 동안 두 번째 종료 신호가 정리를 끊지 않게 한다.

[에이전트와 모델 정리](../../frontend/e2e/helpers/agent-purge.ts) · [SSE 제한시간](../../scripts/ag_ui_acceptance/http_common.py) · [프로세스 그룹](../../scripts/ag_ui_acceptance/processes.py) · [최종 영수증](../../scripts/project_gate_composite.py)

## 같은 도구로 반복할 수 있는 정적 검사

프로세스 종료·정리 테스트는 pytest가 없는 기본 Python 이미지에서도 실행할 수 있게 표준 라이브러리의 unittest를 쓴다. 브랜드 검사는 외부 출처를 인용해야 하는 ADR과 실행 계획을 검사 범위에서 뺀다. 금지 이미지 해시 목록은 정책 검토를 거쳐 지정한 파일만 대상으로 하며 기본 목록은 비어 있다. [프로세스 테스트](../../scripts/ag_ui_acceptance/test_processes.py) · [브랜드 검사 범위](../../scripts/check_branding.py)

인가 모델 검사기는 배포 파일을 버전과 체크섬으로 고정한다. 릴리스 서버가 잠시 중단돼도 캐시로 실행할 수 있게 하고 캐시에서 꺼낸 파일도 설치 전에 검증한다. Playwright를 실행하는 PR 작업은 Chromium 설치를 확인한 Ubuntu 이미지를 지정한다. 백엔드 Ruff 회귀 검사는 CI가 동기화한 환경의 실행 파일을 우선 사용한다. Homebrew pnpm도 검증한 Node로 직접 실행해 PATH가 다른 런타임을 선택하지 않게 한다. 계획 이력 검사는 운영자의 작업 디렉터리 대신 검토 시점에서 끝나는 저장소 내 스냅샷을 사용한다.

백엔드는 Pyright basic 진단을 CI에서 차단 조건으로 삼는다. 검사 모드를 바꾸는 일과 현재 모드의 오류를 다시 허용하는 일은 별도로 검토한다. 프런트엔드에서 의도한 타입 오류를 재현할 때는 테스트에 사유가 붙은 expect-error만 허용한다. 번역 범위는 실제 레이아웃과 직접 가져오는 화면이 요구하는 네임스페이스를 대조한다. 모든 번역을 주입하면 누락을 놓치고 간접 의존성 전체를 세면 실제로 그리지 않는 화면까지 포함된다. 루트 오류 화면은 번역 공급자가 없어도 표시해야 하므로 번역 훅을 요구하는 문구 검사의 예외로 둔다.

Ruff의 보안 규칙은 테스트에서도 적용한다. pytest의 assert, 고정된 가짜 자격 증명, 임시 경로, 하네스가 지정한 하위 프로세스처럼 테스트 작성에 필요한 항목만 규칙별로 예외 처리한다. 같은 경로에서도 예외를 삼키는 코드는 검사하고, 제품과 테스트 모두 코드가 없는 일괄 억제 지시문을 거부한다. 이 범위가 넓어지지 않았는지는 같은 코드를 제품 경로와 테스트 경로로 검사해 확인한다. [Ruff 설정](../../backend/pyproject.toml) · [경로별 보안 규칙 검증](../../backend/tests/test_lint_security_rules.py)

[CI 도구와 러너](../../.github/workflows/ci.yml) · [런타임 선택](../../scripts/project_gate_toolchain.py) · [Pyright 범위](../../backend/pyproject.toml) · [TypeScript 진단](../../frontend/scripts/check-type-safety.mjs) · [번역 범위](../../frontend/tests/unit/i18n/route-message-scope.test.ts) · [루트 오류 화면](../../frontend/tests/unit/i18n/static-text-scanner.test.ts) · [계획 이력](../../backend/tests/plan_history_support.py)

## 브라우저 세션의 권한과 관찰 순서

같은 회사의 사용자끼리 수행하는 검증은 전용 사용자를 해당 조직에 초대한다. 일반 가입으로 배정된 기본 회사에서는 회사 범위 조회를 확인할 수 없다. 복제본 프록시는 연결 풀만 공유하고 쿠키와 리다이렉트를 브라우저 세션 간에 공유하지 않는다. 업로드를 한 곳에서 읽은 뒤 연결 종료 감시를 시작해 ASGI 요청을 두 소비자가 경쟁하지 않게 한다. DB 증거를 읽는 동안에도 릴레이가 브라우저 요청을 처리해야 하므로 DB 검증 프로세스는 비동기로 기다린다.

링크의 도착지는 사용자가 연 페이지에서 확인하고, 탐색으로 응답 본문을 잃었을 때는 원래 상태 코드를 보존한 채 같은 권한으로 본문만 다시 조회한다. 접수 명령을 다시 확인해야 할 때는 같은 요청 식별자를 보내 중복 배달을 피한다. BFCache 검사는 앱의 이탈 핸들러가 설치된 뒤 실제 구독 요청의 중단 신호를 기다린다. 페이지를 떠날 때 Chromium이 네트워크 실패 이벤트를 항상 내지는 않기 때문이다.

[조직 초대](../../frontend/e2e/helpers/member-session.ts) · [복제본 프록시](../../scripts/ag_ui_acceptance/replica_proxy.py) · [DB 증거 조회](../../scripts/conversation_gate_verify/db-proof.mjs) · [링크 도착지](../../scripts/rooms_verify/office_collaboration_versions.mjs) · [접수 재확인](../../scripts/rooms_verify/office_reception.mjs) · [페이지 이탈](../../scripts/rooms_verify/office_live_perf.mjs)
