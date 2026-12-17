# D 스킬 반입과 평가

S0-1 기준 커밋은 `d7471e6d4de409a0e4ba7143ef67b38e5bd205ea`이며 착수 당시 FETCH_HEAD와 일치했다. 전용 워크트리 0749의 `codex/d-skill-intake-app`에서 공유 환경 파일을 읽지 않고 별도 데이터 경로와 임시 DB로 검증했다.

## 최종 판정 · 2026-12-17

**D의 로컬 구현과 검증을 마쳤다. 회사별 강제 적용, 채팅·룸 공개와 실과금은 승인 전이다.** 기획서 「몰디 스킬 반입 검사와 평가」 v2.3의 §20에 있는 34개 항목을 §04 단계 및 §19 출시 조건과 대조했다. 적용 기준은 기획서 #s0와 ADR-024다. 이번 반복 검수는 `78bfbf216`에서 시작했다. 이전 제품 코드 기준은 `5b9779e0b`, 확대 회귀 기준은 `c80ed6985`다. 이후 `fab39e316`에서 SQLite 평가 중단을 조사해 `d4d009e46`에서 동시 조회 회귀 시험을 추가했다. 이어 `213af56bc`에서 PostgreSQL 다중 워커의 실행·취소·복구 경합과 재시작 시 대기 건 누락을 수정했다. 이번에는 `34d957ca9`에서 리더 장애 시 자동 승격과 연결 부족으로 인한 조회·취소 지연을 수정했다. 원본 HTML과 아래 34행의 번호·명칭·단계를 다시 대조했다.

- **32개 항목**은 D가 담당한 기능 또는 연동 지점을 구현했다. 아래 표는 각 항목의 핵심 검증을 기준으로 로컬 확인 19개, 외부 서비스나 자료를 대역으로 검증한 8개, 다른 팀 또는 운영 환경과의 통합이 핵심인 5개로 나눴다. 이 분류는 인계용이다. 로컬 확인 항목도 일부 시험에 대역을 썼거나 운영 검증이 남을 수 있다. 각 행의 제한과 공통 통합 조건을 함께 적용한다.
- **2개 항목은 미개방**이다. 16번 L3 사내 모델 검토와 34번 E7 실제 명령 평가는 차단 동작만 확인했다. 각각 별도 설계와 승인 후 구현·검증해야 한다.
- **기본값**은 S0 일반 UI 채팅 `enforce`, D 회사 반입 정책 `off`, 채팅 반입 도구와 유료 평가 비활성이다. 설치 승인만으로 명령 실행 권한을 부여하지 않는다. 파일·설치 리비전·검사 증거가 맞지 않으면 읽기·평가·실행을 막는다.
- 아래 [항목별 인수 기록](#요구사항별-인수-기록), [통합 조건](#팀별-인계와-공통-검증표), [중단과 재개](#중단과-재개), [남은 위험](#공개-전-남은-위험과-확인-책임)을 우선한다. 뒤의 단계별 기록은 당시의 실패와 수정 과정을 보존한다.

### 최종 검증 근거

|범위|확인한 결과|해석할 때 주의할 점|
|---|---|---|
|백엔드|이전 확대 회귀 1,928건 통과, 기본 필터로 통합 시험 6건 미선택. 실행 준비 33건을 정순·역순으로 각각 통과|묶음은 겹치므로 합산하지 않는다. 확대 회귀의 경고 2건은 아래 LangGraph 조사 참조|
|[리더 자동 승격과 연결 풀 검증](#리더-자동-승격과-연결-풀-검증)|전용 PostgreSQL·권한 132건, 신규 장애·용량 시험 12건, 관련 회귀 426건 통과|132건에는 신규 11건이 포함된다. 12건은 후속 복구 1건을 추가해 다시 실행한 결과다. 관련 회귀에 기존 LangGraph 베타 안내 2건이 있었다|
|[다중 워커 후속 검증](#postgresql-다중-워커와-복구-검증)|관련 회귀 426건, 전용 PostgreSQL·권한 시험 121건, 별도 프로세스 강제 종료 시험 2건 통과|121건에 신규 8건 포함. 묶음은 합산하지 않는다. 관련 회귀에서 기존 LangGraph 베타 안내 2건만 발생했다|
|DB·권한|이전 검증에서 전용 PostgreSQL 16에서 S0·D 9건과 개인 스킬·RLS·권한 97건, 총 106건 통과|기본 필터로 제외된 통합 6건을 포함한다. 97건에는 단위 시험도 포함된다. 공용 DB는 사용하지 않았다|
|검사기|네트워크를 끈 Linux에서 SkillSpector 2.14.0으로 내장 사본 12개 검사. 허용 4, 확인 필요 5, 재검사 2, 차단 1|실제 CLI를 사용했다. 운영 OSV와 실제 사용자 파일은 사용하지 않았다|
|평가·비용|과금 및 외부 전송 동의 중 하나라도 빠지면 실행 차단. 12회 예약·10회 사용·2회 해제, 선택 전용 6회, 응답 유실 후 재전송 0회|워커와 S0 예약·정산 로직을 실행했다. 모델 응답과 단가는 대역이며 실제 청구나 외부 전송은 없었다|
|화면|Vitest 32개 파일 254건 통과. 기존 한·영 반입, 재개, 설치, 정책, 동의·이력 확인에 이어 이번에는 평가 상세 화면을 다섯 폭에서 검증|Next.js·FastAPI·SQLite와 로컬 검사기를 사용했다. 로그인 세션·CSRF·모델은 대역이며 전체 제품 E2E는 미수행|
|정적 검사|Pyright, Ruff, TypeScript, ESLint, 다국어·디자인·접근성·타입 안전성, 권한 조건과 문서 검사 통과|프런트 구조 검사에는 기존 지적 40건이 남았다. 신규 차단은 0건이다. 원격 CI·병합·배포는 미수행|

### 경고 조사 결론

- **DB 연결 취소**는 S0-1과 D에서 각각 세 번 재현한 테스트 세션 격리 문제였다. `34c3f448b`에서 5개 시험의 감사·사용량·한도 조회 세션을 분리했다. 확대 회귀에서 해당 경고가 3건에서 0건으로 줄었다. 이후 실행 준비 시험에서 별도로 재현한 2건도 아래와 같이 수정했다. [원인과 재검증](#db-연결-취소-경고-원인과-재검증)에 실패 재현과 검증 방법을 기록했다.
- **LangGraph 베타 안내 2건**은 D 이전에도 발생했다. S0-1과 D에서 각각 새 프로세스로 `tests/execution_contract/test_agui.py`를 실행해 양쪽 모두 5건 통과, 동일 경고 2건을 확인했다. D에서 순서를 enforce → observe → off로 바꾸자 3건 모두 통과했고 두 경고가 첫 실행인 enforce에 표시됐다. 특정 모드의 실패로 해석하지 않는다.
- 앱을 불러오지 않은 단일 노드 `StateGraph`에서도 `-W always`로 `astream_events(version="v3")`를 두 번 호출하자 첫 실행에서만 두 건이 나왔다. LangGraph 1.2.24의 `_apregel_stream_v3`와 `AsyncGraphRunStream`에 각각 붙은 베타 표시가 원인이다. 경고 표시 위치는 `langgraph_stream_ingestion.py:45`와 설치 패키지 `langgraph/pregel/main.py:3725`다. S0-1과 D의 스트리밍 코드·의존성 잠금 파일은 동일하다. 경고 필터와 런타임은 그대로 유지했다. 공통 런타임 팀이 SDK를 변경할 때 이벤트 저장·재생과 기존 작업 재개를 함께 검증해야 한다.

### 반복 검수에서 고친 내용

|차수·커밋|다시 확인한 문제와 수정|검증 근거|
|---|---|---|
|1 · `df7fe9904`|정책이 달라진 대기·승인 건에 재검사 경로가 없었다. 만료 시각은 유지하고 오래된 대기 요청만 닫는다. 목표 없이 검증 항목만 있는 사례의 채점 비용도 제외했다.|실패 4건 재현 후 23건 통과. 검증 전용 비교는 기본·최대 각 2회, 혼합 사례는 기본 12회·최대 14회다.|
|2 · `d7acad9ff`|목록이 저장 당시 상태로 필터링되던 문제와 평가 가능 표시가 워커·정책과 어긋나던 문제를 수정했다. 한 시간 뒤 자동 정리된 첨부는 원본 해시가 확인된 기존 검사 사본만 이어 간다. 직접 취소하거나 원본이 달라지면 차단한다.|실패 5건 재현 후 33건 통과. 한도 잔여량이 0인 GitHub의 마지막 성공 응답도 확인했다.|
|3 · `96c28805b`|중첩된 별칭의 0과 false 충돌, 버전 통계에서 빠진 Lift와 화면에서 누락된 구간·검증 결과를 고쳤다. 종료한 v2 실행에서 30일 지난 생성안·후보 설명·선택 내역을 한 번에 최대 100건씩 정리한다.|백엔드 30건, 화면 상세 5건 통과. 전용 PostgreSQL에서 정리를 두 번 실행하고 저장한 셋, 수치와 비용, v1·진행 중 자료가 유지되는지 확인했다.|
|4 · `1b86565b4`|승인 뒤 검토 의무를 해제하면 새 판정값으로 설치가 가능했다. 조회와 확정 모두 회사·조직·사용자·요청·승인 상태와 판정값을 대조한다. 중지 시 재시도·선택은 숨기고 취소는 유지한다.|수정 전 설치 201을 재현했다. 수정 후 409, 설치본 0건, 재검사 뒤 새 요청 ID와 기존 승인 이력을 확인했다. 관련 회귀 791건 통과.|
|5 · `5b9779e0b`|GitHub 메타데이터 해석 실패, 캐시 유실 뒤 커밋 소실, 후보 선택 후 압축 파일 잔존을 수정했다. 같은 선택을 다시 보내면 기존 결과를 돌려준다.|합성 응답으로 실패 5건 재현. 반입 출처·도구 승인 17건 통과. 실제 외부 요청은 없었다.|
|6 · `b6d94f206`|확대한 회귀에서 가짜 ID가 회사별 스킬 제외 시험을 먼저 중단했다. 실제 조직·사용자·스킬을 별도 DB에 저장하고 실행 준비를 거치게 했다.|회사 설정에 따라 1개 또는 2개가 전달된다. 잘못된 ID와 존재하지 않는 UUID는 모두 의존성 준비 전에 거절한다. 제품의 검사 조건은 그대로다.|
|7 · `8ff4a7c62`, `c80ed6985`|실행 준비 시험 33건은 통과 문구가 나온 뒤 프로세스 종료 시 실패했다. S0-1과 D 모두 한도 조회와 공유 메모가 닫힌 이벤트 루프의 연결을 재사용해 두 번 취소에 실패했다. 역순 추적으로 발견한 파사드 시험의 한도 조회까지 세 파일의 세션을 분리했다.|전용 PostgreSQL에서 연결 생성·재사용·취소와 호출 경로를 추적했다. 수정 후 정순·역순 각각 33건 통과, 프로세스 종료 코드 0, 앱 DB 연결 0건. RuntimeWarning과 PytestUnraisableExceptionWarning을 오류로 처리했다.|

**최종 재검증**

전용 데이터 경로에서 pytest 단일 프로세스로 스킬·마켓·승인·S0·권한·비용·도구 연결·실행 준비·대화 복구·스케줄러를 함께 실행했다. 최종 1,928건이 통과했다. DB 연결 취소 경고는 0건이고 기존 LangGraph 안내만 2건 남았다. 별도 PostgreSQL 묶음은 기본 필터를 해제하고 빈 DB에서 i120d까지 올린 뒤 검증했다. 이전 단계의 1,532건과 791건은 최종 묶음과 겹친다. 추가로 재현된 수정 대상은 없었다.

**화면과 대역의 범위**

전용 Next.js 3314와 FastAPI 8314에서 텍스트 반입, 설치, 사례 5건 저장, 견적·동의, 워커 실행을 거쳐 Playwright로 `/skills/{id}/evaluation`을 확인했다. 로컬 모델 대역이 답변과 채점 20회를 처리했다. 5쌍 모두 유효해도 표본 부족으로 표시됐고, 첫 회 양쪽 구간은 각각 56.6–100%, Lift는 0%p였다. 실행해야 알 수 있는 파일 존재 여부는 미측정으로 남았다. 한국어 라이트와 영어 다크에서 320·390·768·1024·1440px의 본문과 새 결과 문구에 가로 넘침이 없었다. 개발용 CSS 사전 로드 안내가 있었고 브라우저 오류는 없었다.

### SQLite 단일 연결에서 평가가 중단된 원인

**27번 평가 워커와 4C 비용 처리에 대한 추가 검증** · 2026-12-17

단일 연결을 공유한 시험 환경에서 조회 요청의 세션 정리가 워커의 미확정 쓰기까지 되돌렸다. S0-1과 D에서 같은 원인으로 실패했다. D가 추가한 v2 워커는 이 실패를 `evaluation_interrupted`로 표시한다. 최초 화면 시험에는 내부 예외 추적이 없어 그때 중단된 정확한 문장까지 소급해서 확인할 수는 없다.

1. `execution_contract/evaluation.py`의 `bind_evaluation`이 요청과 참여자를 저장하고 아직 커밋하지 않은 시점에 별도 작업으로 실행 목록을 조회했다. D의 실제 FastAPI `GET …/runs` 응답은 200과 `grading`이었다.
2. `tests/sqlite_test_engine.py`의 기본 `StaticPool`에서는 두 세션이 같은 물리 연결을 썼다. 조회 세션이 닫힐 때 발생한 rollback의 연결 ID가 워커와 일치했고 워커가 조회한 해당 참여자는 1건에서 0건으로 줄었다.
3. `execution_contract/budget.py`의 `_windows`가 참여자를 찾지 못해 `scope_mismatch`를 반환했다. `skills/intake/paid.py`의 `execute`에서 예약이 실패하고 모델 호출 0회로 끝났다. 권한 확인을 생략하거나 중간에 커밋하면 예약의 원자성이 깨질 수 있어 제품 코드는 유지했다.

|대조 실험|단일 연결·조회 없음|단일 연결·조회 겹침|SQLite WAL·독립 연결|
|---|---|---|---|
|S0-1 `d7471e6d4`의 공통 평가 계약|통과|참여자 1→0, 예약 거절|참여자 유지, 통과|
|D `fab39e316`의 같은 계약|통과|참여자 1→0, 예약 거절|참여자 유지, 통과|
|D v2 워커와 실행 목록 API|통과|조회 200, 평가 중단|조회 200, 평가 완료|

S0-1은 읽기 전용 Git 아카이브를 전용 임시 경로에 풀어 비교했다. 두 버전의 `tests/execution_contract/test_evaluation.py::test_evaluation_single_charge_without_a_chat`에 같은 시점의 별도 세션 SELECT를 추가해 비교했다. 공통 계약과 SQLite 시험 엔진은 두 버전에서 동일하다. v2 API는 D에서만 시험했다.

**회귀 방지와 결과**

- `backend/tests/skill_intake/test_evaluation.py::test_polling_during_evaluation_preserves_charges`는 기존 `concurrent_sqlite_sessions`를 사용한다. 타이머 대신 실제 참여자 저장 직후부터 각 호출 준비 시점에 조회를 끝낸다. 최종 시험도 연결만 하나로 되돌리면 중단되고 독립 연결 두 개를 쓰면 통과했다. 동시 HTTP·워커 검증에는 이 구성을 사용한다.
- 전용 PostgreSQL 16에서 i120d까지 마이그레이션한 임시 복제 DB에 같은 시험을 연결했다. 빈 기본 모델 설정을 시험용 설정으로 교체하고 별도 DB 연결 두 개를 확인했다. 실행 중 21회와 완료 후 1회 모두 조회에 성공했다. SQLite WAL과 PostgreSQL 모두 5쌍이 유효했고 로컬 대역 답변 10회와 채점 10회, 실행 시도와 비용 기록 각 20건이 일대일로 일치했다. 30건 중 20건 정산, 미사용 10건 해제를 확인했다.
- 반입·평가·권한·S0 예산·지출 회귀 312건과 PostgreSQL·RLS 관련 별도 묶음 106건이 경고 없이 통과했다. 후자에는 단위 시험도 포함된다. RuntimeWarning과 PytestUnraisableExceptionWarning은 오류로 처리했다. Ruff 검사·포맷, Pyright, 문서·권한 검사와 전체 diff 공백 검사도 통과했다.
- 이번 검증은 단일 워커와 실제 API 조회를 겹쳐 실행했다. 검사기·모델·인증은 로컬 대역이며 과금과 외부 전송은 없었다. PostgreSQL 동시 조회는 전용 DB 소유자 연결로, 권한 검증은 별도 제한 역할로 수행했다. 이후 [다중 워커 후속 검증](#postgresql-다중-워커와-복구-검증)에서 제한 역할로 API와 워커를 함께 검사했다. 운영 규모의 장시간 부하 시험은 남아 있다.

### PostgreSQL 다중 워커와 복구 검증

**27번·4C 추가 검수** · 2026-12-17 · `e8fcaadd9`에서 재현 후 `213af56bc`에서 수정

전용 PostgreSQL 16과 i120d까지 마이그레이션한 복제 DB에서 검사했다. 회사·조직·사용자와 스킬 설치, 시험 모델 설정은 소유자 연결로 준비했다. 평가 접수·조회·취소 API와 워커·복구·정산은 RLS를 적용한 제한 역할로 실행했다. 로그인·CSRF·검사기·모델은 로컬 대역이고 실과금과 외부 전송은 없었다.

|경합 조건|수정 전 관찰|수정 후 확인|
|---|---|---|
|동일 견적 3회 접수, 워커 2개|접수 ID는 하나였으나 뒤늦게 준비를 마친 워커가 시작 시각을 바꿨다. S0가 `request_conflict`로 거절하면서 완료 결과가 실패로 바뀌었다.|실행 ID 하나와 완료 결과를 유지했다. 답변·채점 각 1회에 비용 기록 2건, 미사용 예약 해제 1건이다. 중복 청구는 수정 전에도 관찰되지 않았다.|
|다른 평가 2개 동시 실행·조회, 한 건 취소|기존에도 독립 실행·취소가 가능했다.|둘 다 채점 중인 상태에서 한 건만 취소했다. 이미 보낸 호출을 포함해 3건 정산, 3건 해제했다. 다른 평가는 완료됐다.|
|실행 중 복구 시도|살아 있는 워커의 평가 1건을 중단 처리했다.|복구 0건, 원래 워커가 정상 완료했다.|
|응답 유실 후 두 워커가 동시에 복구|동일한 중단 건을 두 번 처리했다. 취소 직후 중단된 건은 두 워커 모두 놓쳤다.|두 경우 모두 한 워커만 처리하고 다음 복구는 0건이었다. 미전송 2건은 해제하고 응답이 유실된 1건은 `unknown`으로 유지했다. 같은 영수증을 동시에 두 번 제출해도 지출은 한 건이었다. 모델 재전송은 0회였다.|
|준비 도중 취소, 시간 초과와 취소 경합|오류 저장 직전 성공한 취소가 실패로 덮였다.|준비 중 취소는 호출·예약 0건이다. 시간 초과와 겹친 취소는 취소 상태와 미확정 1건을 보존한다.|
|프로세스 재시작과 다른 API 프로세스의 접수|접수 커밋 후 메모리 대기열을 잃으면 워커가 작업을 찾지 못했다.|리더가 시작 전 대기 건과 비리더가 접수한 v2 대기 건을 각각 한 번 처리했다. 4건 정산, 2건 해제했다.|

**구현과 검증 경계**

- `skill_evaluation_worker_leader.py`에서 실행 ID별 PostgreSQL advisory lock을 잡는다. 모델 응답을 기다릴 때 트랜잭션을 열어 두지 않는다. `skill_evaluation_worker_state.py`에서 준비 직후 행 잠금으로 대기 상태를 다시 확인한다. 실패·완료 갱신은 기존 종료 상태를 보존한다.
- `skill_evaluation_worker_tenants.py`는 복구 시 같은 실행의 잠금을 확인하고, 취소된 평가라도 열린 S0 요청이 있으면 원 소유자·조직·회사 범위에서 정리한다. `skill_evaluation_worker.py`의 리더는 빈자리가 있을 때 2초 간격으로 시작 전 v2 대기의 ID만 조회한다. 실제 인수 시 권한·검사 증거·동의·견적을 다시 확인한다. 중단된 호출은 자동 재개하지 않는다.
- 세션 검사 중 D의 정기 재검사가 원시 세션 팩토리를 넘기던 문제도 발견했다. `scheduler.py`는 회사 범위가 지정된 세션만 열도록 변경했다. 실행 대기 조회의 플랫폼 권한은 실행·회사·사용자 ID 조회 용도로 등록했다.
- 재실행 가능한 시험은 `backend/tests/integration/test_skill_evaluation_workers_pg.py` 8건이다. 별도 로컬 실험에서는 두 Python 프로세스를 띄워 첫 워커가 응답 대기 중일 때 강제 종료했다. 취소 유무 각각 두 번째 워커의 복구 건수는 종료 전 0건, 종료 후 1건, 재확인 0건이었다. 두 프로세스 실험은 임시 실행기로 수행했다.
- 리더 선점과 종료 시 잠금 인계는 별도로 검사했다. 실행별 잠금은 동시 평가당 연결 하나를 추가로 쓴다. 이후 [리더 자동 승격과 연결 풀 검증](#리더-자동-승격과-연결-풀-검증)에서 재시작 없는 승격과 연결 사용량을 확인했다.

### 리더 자동 승격과 연결 풀 검증

**27번·4C 후속 검수** · 2026-12-17 · 기준 `a50ae4333` · 수정 `34d957ca9`

전용 PostgreSQL 16에서 i120d까지 반영한 임시 DB를 사용했다. 평가와 API는 행 수준 보안(RLS)을 우회할 수 없는 임시 역할로 실행했다. 로그인·CSRF·검사기·모델은 로컬 대역으로 대체했다. 모델 호출 횟수는 대역에서, 예약·정산·미확정 비용은 실제 S0 테이블에서 확인했다. 실과금과 외부 전송은 없었다.

|재현 조건|수정 전 원인과 결과|수정 후 검증|
|---|---|---|
|리더 정상 종료, 리더 연결 강제 종료|첫 선출 실패 뒤 재시도가 없어 7초 안에 승격하지 못했다. 기존 리더는 잠금 상실을 감지하지 못했다.|대기 워커가 재시작 없이 선출됐다. 새 평가 한 건의 답변과 채점을 한 번씩 처리했다.|
|평가 중 리더 연결만 상실|실행 슬롯이 가득 차면 작업이 끝날 때까지 리더 상태를 확인하지 않았다.|기존 워커는 새 작업을 받지 않았다. 실행별 잠금이 남은 건은 기존 워커가 마쳤고 새 리더가 다음 건을 처리했다. 두 건 합계 정산 4건, 해제 2건이다.|
|프로세스는 유지하고 워커 루프만 취소|앱 종료 전까지 잠금이 남았다.|실행 중인 작업을 정리하고 잠금을 반납했다. 앱 종료를 기다리지 않고 대기 워커가 다음 평가를 처리했다.|
|응답 대기 중 리더 프로세스를 강제 종료|기존 수동 복구 시험에서는 다른 워커를 명시적으로 호출해야 했다.|취소 유무 각각 두 프로세스로 확인했다. 새 리더가 중단 건을 실패 또는 취소로 마감하고 대기 건만 실행했다. 각 시험에서 정산 2건, 해제 3건, 미확정 1건, 재전송과 추가 복구는 0건이었다.|
|동시 평가 2건, 풀 1·2·3개, 추가 대여 0개|리더와 평가별 잠금이 풀을 차지했다. 세 조건 모두 연결 대기 시간이 초과됐다.|역할별 PostgreSQL 연결 상한을 각각 4·5·6개로 제한했다. 두 평가의 응답을 기다리는 동안 잠금 3개, 해당 세션의 열린 트랜잭션 0개를 확인했다. 한 건 취소 후 정산 3건, 해제 3건, 종료 후 남은 잠금과 대여 연결은 0개였다.|
|풀 한 칸을 먼저 사용하거나 취소 API가 대기|선출이 실패하거나 커밋 직후 워커가 같은 연결을 다시 가져가 조회·취소가 간헐적으로 0.6초 한도를 넘었다.|빈자리가 생긴 뒤 선출과 평가를 마쳤다. 채점 전환 시 이미 기다리던 취소가 처리되면 예약·호출은 0건이다. 시험의 대기 한도는 그대로 유지했다.|

- 선출 때 살아 있던 워커가 뒤늦게 중단되는 경우도 확인했다. 후속 복구 시험에서는 재검사 주기를 1초로 줄였다. 최초 검사에서 정상 실행을 유지한 뒤 중단을 감지해 미확정 1건, 해제 2건으로 마감했다. 추가 복구와 재전송은 없었다.
- 재현 명령은 전용 DB와 전용 데이터 경로를 지정한 뒤 backend에서 실행한 `pytest -o addopts="" -q -W error::RuntimeWarning -W error::pytest.PytestUnraisableExceptionWarning tests/integration/test_skill_evaluation_failover_pg.py`다. 런타임 경고와 정리 중 발생한 예외 경고는 오류로 처리했다. 첫 5건은 모두 실패했고, 워커 루프 종료와 취소 요청 대기도 별도로 실패를 확인한 뒤 수정했다. 최종 시험 종료 후 전용 서버에 남은 advisory lock과 RLS 시험용 복제 DB는 각각 0개였다.

**구현과 운영 조건**

- `skill_evaluation_worker.py`와 `skill_evaluation_worker_leader.py`에서 대기 워커가 2초 간격으로 재선출을 시도한다. 리더는 실행 슬롯이 찼을 때도 주기적으로, 새 작업을 꺼내기 전에도 PostgreSQL 잠금을 확인한다. 2초는 확인 주기이며 장애 감지부터 복구 완료까지의 보장 시간이 아니다.
- 앱 기동 시 복구를 켠 PostgreSQL 리더는 승격 직후와 이후 30초 간격으로 중단 건을 확인한다. `skill_evaluation_worker_tenants.py`는 회사별 후보 조회 연결을 내놓은 뒤 소유자 세션을 연다. `paid.py`와 워커는 커밋 후 대기 중인 API가 연결을 얻을 기회를 준다. 동의·권한·예산 재검사와 전송 허가 절차는 유지했다.
- 잠금을 얻은 연결은 SQLAlchemy 풀에서 분리하고 잠금이 끝나면 물리적으로 닫는다. **서버 연결 예산은 별도**다. 리더 프로세스의 업무 풀 상한에 리더 1개와 동시 평가 수만큼 더 잡는다. 기본값은 업무 풀 10개와 추가 대여 20개에 잠금용 2개를 더한 최대 32개다. 다른 앱 인스턴스, 리더 교체 중 기존 실행, 스케줄러·체크포인터 등은 따로 합산해야 한다.
- 전용 시험은 `backend/tests/integration/test_skill_evaluation_failover_pg.py`와 자식 프로세스 `skill_evaluation_process.py`에 남겼다. 상시 대기 워커가 적어도 하나 필요하며, 서버 전체의 연결 한도와 장시간 다중 호스트 부하, 네트워크 단절 감지 시간, 구형 워커 혼재, 실제 공급자 청구 대조는 운영 환경에서 확인해야 한다.

## 요구사항별 인수 기록

경로는 별도 표시가 없으면 backend/app 아래다. D는 skills/intake, UI는 frontend/src, 시험 이름은 backend/tests 아래 test_ 파일의 뒷부분이다. M·W·L·S·E는 각각 skill_intake/test_manifest.py, test_workflow.py, test_lifecycle.py, test_sources.py, test_evaluation.py다. 적용은 로컬 코드 기준이다. 실서비스 공개 판단은 아래 전환 조건을 따른다.

|기획서 항목|단계|검증 상태|적용 파일|인수 기준|검증 및 제한|
|---|---|---|---|---|---|
|01 기존 구조 방어|0B|로컬 확인|skills/packager.py, package_hash.py|상위 경로·중복·링크 거절|M, skill_packager_limits, skill_package_hash 계열|
|02 H1 임시 저장|0B|로컬 확인|skills/staging.py, file_service.py, service.py, services/skill_builder_package_storage.py|실패 시 기존 위치 보존, 성공 시 새 경로|M, skill_revision_hardening, skill_builder_confirmation|
|03 H2 본문 상한|0B|로컬 확인|D/body_limit.py, main.py|수신 누적 한도, 해제 크기·파일 개수와 편집 상한|M, skill_upload, packager 계열. 운영 프록시 별도|
|04 H3 비밀정보와 스크립트|0B|로컬 확인|skills/staging.py, D/scanner.py|후반부 바이너리 인증 정보 거부, 삭제 후 스크립트 재산정|M late_binary_secret와 script_and_removal|
|05 H4 실행 선언|0B|로컬 확인|skills/staging.py, package_metadata.py, D/workflow.py|실행 선언·도메인 검증, 외부 선언과 충돌 시 거절|M, 스킬 메타데이터·리비전 회귀|
|06 H5 평가 권한|0C|로컬 확인|agent_runtime/skill_builder/eval_runner.py, services/skill_evaluation_worker_state.py|평가에서 실제 연결·명령·실행형 점검 금지|skill_evaluation_runtime_context, E|
|07 H6 격리와 D6|0C|통합 대기|config.py, agent_runtime/skill_executor.py, skill_sandbox.py|운영 중 격리 불가 시 호스트 대체 금지|skill_executor_sandbox_denials, skill_sandbox. 운영 OpenSandbox 미검증|
|08 H7 평가 준비|0C|대역 중심|marketplace/evaluation_preparation.py, routers/skill_uploads.py, D/paid.py|설치 중 모델 0회, 생성 시 별도 견적 1회|M, E generate, marketplace_install_evaluation_preparation. 셋이 없으면 무료 예시를 검토해 저장한 뒤 유료 생성을 요청|
|09 기존 등록과 도구 승인|0A|로컬 확인|authz/skill_access.py, D/workflow.py, tools.py|기존 can_edit와 생성 권한 및 등록 정책 유지|authz/test_skill_routes_authz, tool_approval_modes. 도구 승인은 모델 대역. 실행 준비 시 실제 DB 스킬의 회사 설정을 반영하고 잘못된 ID와 없는 ID를 차단|
|10 반입과 검사 저장|1B|로컬 확인|models/skill_intake.py, alembic/versions의 i119d·i120d, D/evidence.py|소유자·조직·회사·해시·지문·설치 리비전 일치|W, test_contract, integration/test_skill_intake_pg. S0 실제 참여자로 변경·철회 검사, A·B 실연동 전|
|11 검사 작업과 GC|1B|로컬 확인|jobs/builtin.py, scheduler.py, D/worker.py, maintenance.py, workflow.py|시도·임대·기한·세대 확인, 취소와 정리|W, L. 큐는 기존 jobs 사용. 겹친 검사 1회·개별 취소와 고아 경로 회수 검증. 공유 볼륨의 다중 호스트 잠금 미검증. 자동 만료 첨부의 해시 확인 및 v2 평가 임시 자료 정리 확인|
|12 L0 구조와 비밀정보|1A|로컬 확인|skills/staging.py, package_hash.py|검사·실행 파일 집합 일치, 비밀정보 차단|M T05, W, test_diff_audit. 게시와 내보내기도 검사 파일만 포함|
|13 L1 정적 검사와 D1|1A|로컬 확인|docker/skill-inspector, D/scanner.py|고정 이미지, 무통신, 읽기 전용 검사와 불완전 상태 차단|W, 시드 12건 실제 CLI. 배포 라이선스 검토 전|
|14 D2 OSV|1A|대역 중심|D/osv.py, scanner.py|체크섬·기한·원자적 교체, 손상 시 대체 조회 금지|L 합성 압축본. 실자료 수집·운영 갱신 별도|
|15 L2 몰디 규칙|1A|로컬 확인|D/scanner.py|MK1·MP1·MN1·ME1·MR1, HIGH 주의 하한|시드의 ME1·MN1과 W. 운영 오탐 판정 전|
|16 L3 AI 검토|5B|미개방|D/scanner.py|모델 검토 비활성, 원권고 보존|CLI --no-llm, 5B 별도 동의·보관 설계 전 개방 금지|
|17 판정과 D3|2A|로컬 확인|D/policy.py, evidence.py|필수 차단 우선, 전체 근거 검사, 지문과 승인 결합|W 201번째 TT3, 31점 확인 UI. 원점수 하향 재계산 미허용|
|18 반입 API와 D4|2C|로컬 확인|routers/skill_intakes.py, D/requests.py, workflow.py|동일 키 재조회, 변경 409, digest 검증 후 확정|W, L, OpenAPI와 익명·CSRF 점검. 강제 전환한 구형 호출자는 결과 화면 재개 필요. 정책 변경 뒤 목록·상세·확정 결과와 재시도 기한을 대조|
|19 관리자 결정 API|2A|로컬 확인|approvals/inbox.py, service.py, D/review.py|관리자만 결정, 본인·오래된 판정·중복 거부|L 실제 역할. 검토자 변경 시 신규 수신자 한 번만 통지. 운영 동시 부하 미검증. 정책이 완화돼도 과거 승인으로 바로 설치할 수 없음을 확인|
|20 정책과 예외 관리|2A|로컬 확인|routers/tenant_guardrails.py, D/policy.py, UI/features/guardrails|회사 정책과 예외, If-Match와 필수 규칙|실제 정책 변경·복원, 모바일 예외 등록·해제, 손상 정책 중지 복구. 실시간 만료 경과는 대역. 중지·복구 시 재시도와 평가 가능 여부 확인|
|21 검토와 알림|2A|로컬 확인|D/review.py, approvals/inbox.py, UI/components/approvals|검토와 설치 분리, 알림 및 승인 후 재검증|L, test_remaining, 승인함 회귀. 보류·복구·담당자 변경은 앱 내 알림|
|22 편집과 재검사|2B|통합 대기|services/skill_revision_service.py, D/maintenance.py, evidence.py, agent_runtime/skill_evidence_guard.py|편집·복원 시 새 검사, 사용 경계에서 본문·마운트 대조|W, L, 실제 재검사. test_remaining, test_diff_audit. 조직 소유 활성 설치본과 시스템 사본 대상. A·B·C 위임·룸·자식 실행 통합 전. D/catalog.py에서 원본과 공개 요약 분리, 보류 시 영향받는 회사에 알림. 보관 파일 대조, 버전이 없는 과거 대화는 미확인 집계|
|23 GitHub 반입|3A|대역 중심|D/github.py|공개 범위·동의·SHA·선택 경로·용량 확인|S 합성 응답. 동일 저장소·커밋의 허용된 경로로 최대 3회 이동. 실저장소와 다중 인스턴스 한도 미검증. 잘못된 응답 502, 사라진 고정 커밋 409, 선택 직후 캐시 정리와 재전송 확인|
|24 첨부 반입|3A|통합 대기|D/attachments.py, UI/components/skill/skill-intake-panel.tsx|스킬 전용 자료와 대화 소유권 확인, 독립 초안|S, 첨부 설치 모바일·데스크톱. 일반 채팅 입력창 및 룸은 C 연동 전. 자동 만료와 직접 취소 구분, 검사한 사본·소유권 재확인|
|25 어시스턴트와 빌더|3B|통합 대기|D/tools.py, agent_runtime/assistant/assistant_agent.py, skill_builder/tools.py|사용자가 승인한 건만 쓰기, 초안 교체 방지|L, builder 계열. 기본 꺼짐. B·C 통합 전|
|26 결과 카드와 승인함|3B|통합 대기|UI/components/skill/skill-intake-panel.tsx, marketplace의 install-wizard·update-strategy-dialog, UI/lib/hooks/use-skill-intakes.ts|상태 재개와 확인, 설치 후 재조회|Vitest, Playwright. 모든 마켓 전략과 채팅 카드를 브라우저로 통합한 시험은 남음|
|27 기존 평가 실행|0C|대역 중심|services/skill_evaluation_worker*.py|소유권 확인, 중도 취소·재시작, 과거 결과 조회|E, skill_evaluation_worker 계열, authz/test_h07_skill_evaluation_tenants. 4C 별도 동의·예약·정산은 모델 대역으로 확인. 채점 목표 없는 사례는 답변만 예약하고 채점·재시도 비용 제외. [동시 조회와 정산](#sqlite-단일-연결에서-평가가-중단된-원인), [다중 워커 후속 검증](#postgresql-다중-워커와-복구-검증), [리더 자동 승격과 연결 풀 검증](#리더-자동-승격과-연결-풀-검증) 확인|
|28 E1 형식과 D5|4A|로컬 확인|services/skill_evaluation_file_adapter.py, D/evaluation.py|별칭 충돌과 경로 거절, 원 필드 보존, 명령 제거|E, test_diff_audit. 과거 객체형 질문은 파일에 보존하고 유료 요청은 문자열만 허용. 중첩 값의 숫자와 불리언 충돌도 거절|
|29 E2 트리거|4B|대역 중심|D/paid.py|최대 10개 후보, 선택 3회, 순서와 부정 오류 보존|E, test_diff_audit. 유효 후보만 저장. 모델 대역의 선택 전용 6회와 무료 키워드 예시 8개. 실모델 선택 품질 미평가|
|30 E3 채점과 D7|4B|대역 중심|D/paid.py, evaluation.py|정답·상대 응답 분리, 도구 없는 개별 채점 및 JSON 검증|E, test_diff_audit. 채점 모델 대역. 기본 엔드포인트와 가격이 확정된 지원 모델로 제한. 실제 명령 없이 검증한 항목과 미측정 항목을 갈래·반복별로 표시|
|31 E4 반복과 통계|4B|대역 중심|D/evaluation.py, paid.py|1–5회, 완전한 쌍, Wilson과 쌍별 재표집, 통계 표시 제한|E, test_diff_audit, skill_evaluation_version_stats. 평가 조건별 그룹화. 한국어 실모델 기준 자료 승인 전. 차이 0과 미측정 구분, 첫 회 Wilson 구간과 Lift 구간을 따로 표시|
|32 E5 정적 품질|4A|로컬 확인|services/skill_revision_service.py, D/evaluation.py, requests.py|리비전별 정적 품질 기록, 비교 점수와 분리|E, 실제 모바일 73점 C 확인. 자체 감점 규칙 사용|
|33 E6 케이스 편집|4A|대역 중심|routers/skill_evaluations.py, UI/components/skill/skill-case-editor.tsx|버전 충돌 412, 이전 결과 보존, 생성안 검토 뒤 별도 저장|E, Playwright 생성안 검토·저장 및 이전 실행 질문 순서·점수 대조. 합성 모델만 사용. 기한이 지난 생성안 정리 후에도 저장한 셋과 비용 기록 유지|
|34 E7 실제 실행|5A|미개방|agent_runtime/skill_builder/eval_runner.py, D/evaluation.py|실제 시험 명령은 B의 제한 승인 전 차단|E, 평가 런타임 회귀. 5A 실제 실행 미개방|

## 팀별 인계와 공통 검증표

기준은 원본 기획서 #s0, S0-1, ADR-024 v1이다. 새로운 실행 원장이나 예산 테이블을 두지 않았다. 검사와 실제 실행 승인을 분리한다.

1. A는 S0 request_id와 의존성별 plan_id, plan_digest, 경로·logical_key, intake_id를 연결하고 확정 직전에 두 계획을 대조한다. 설치 확정 응답의 skill_id와 revision_id를 함께 보관한다. installation_id는 D의 리비전별 설치 ID다. marketplace_installation_id는 별도 마켓 설치 ID다. 필수 항목의 보류, 미검사, 근거 불일치 때 연결을 시작하지 않는다. 선택 항목을 제외하면 계획을 갱신하고 다시 동의를 받는다. 보류된 의존성의 검색·문맥·도구만 제외하고 별도로 승인된 도구는 유지한다.
2. A·B는 skills/intake/evidence.py의 verify(db, ctx, skill, required=True) 결과를 사용한다. Evidence.plan()의 installation은 순서대로 설치 UUID, 출처 버전(없을 수 있음), 실제 실행 트리 해시다. inspection에는 skill_revision_id, inspection_id, scanner_fingerprint, profile_digest, report_digest, decision_digest가 들어간다. 이 값 전체를 실행 계획에 고정한다. 파일을 마운트한 뒤 동일한 manifest로 별도 해시를 계산한다.
3. B는 호출자·대리 주체·자격증명 주체를 구분하고 도구 구성 전과 읽기·연결·모델 전송·도구 전송·재개 직전 check_skill_access(db, participant_id, action, pins, skill_id, expected, execution_tree_hash)를 호출한다. expected에는 최초 Evidence를 넣는다. 선행 권한과 D의 현재 결과, S0의 참여자·정책·승인·연결·파일 쌍이 모두 맞을 때만 allow다. 이 인터페이스는 현재 직접 소유자만 허용한다. 위임·공유의 새 실행은 권한 계약을 결합하기 전까지 거절한다. held, stale, denied, unsupported는 실행·우회·자동 재시도 대상이 아니다.
4. C는 비공개 대화의 첨부 ID와 원 사용자를 검증한다. 스킬 전용 자료를 일반 문서 추출이나 모델 입력에 넣지 않는다. 현재 룸 자료는 거절한다. C와 발신자·실행 계정·응답 대상·대화·자식 작업을 고정하고 중복 키로 기존 작업을 조회한다. 퇴장 후 읽기·결정·전송은 거부해야 한다. 봇과 실제 룸에서의 승인·요약 반환은 C와 함께 검증하기 전까지 열지 않는다.

|공통 항목|이번 실행 근거|통합 전 남은 사항|
|---|---|---|
|G01·02, T01|W 키·본문 충돌, L 승인, execution_contract 재개 계보, PG 재개 경쟁|A·B·C 공통 요청 ID 연결|
|G03·04, T02·04|제한 PG 역할 교차 읽기·쓰기 거부, test_contract.py에서 일반·준비 실행의 실제 S0 참여자와 D 증거 대조, 철회 후 5개 동작 거부|기존 준비 경로와 B 새 실행기의 전 구간 동시 검증|
|G05·06, T03·05|부모·자식 효과 및 임대 회귀, W 중복 확정·마운트, M 제외 파일, E 변경 후 전송 0회|A의 필수·선택 의존성 일괄 활성화, B 명령 승인|
|T07|전용 자료의 사용자·대화 확인, 룸 입력 거절|C 퇴장과 A 위임 철회 후 실제 룸 재개|
|G07–09, T08·09|PG 두 조직 예약 경쟁과 정산, E 응답 유실·단가 변경·취소·재시작. 리더 강제 종료 후 미확정 비용 보존과 재전송 차단. 모델은 로컬 대역|회사별 실제 공급자 사용량과 네 기능 동시 실행|
|G10·11, T11|기존 S0 인터페이스 대역, D 기본 OFF·관찰·강제·중단·복원·구형 API, 빈 DB 왕복·기록 보존|구·신 워커 실제 혼재와 배포 환경 전환|
|G12|로컬 변경 범위 회귀와 단일 head 확인|원격 CI와 병합 뒤 검증은 이번 범위 밖|
|T06·10·12|D 미참여|각 담당 세션에서 수행|

## 중단과 재개

- 회사 반입 정책 기본값은 off다. 스킬 채팅 도구와 유료 평가도 기본적으로 꺼져 있다. 신규 접수·확정을 멈추려면 stopped를 켜고 evaluation_enabled를 끈다. 사용 중단까지 필요하면 execution_stopped를 켠다. 미확정 지출은 S0 대조 전까지 유지한다. 실행을 거부한 명령은 복구 후에도 다시 보내지 않는다.
- 전환 전에 워커와 API의 종류·버전을 맞춘다. 형식을 모르는 구버전으로 새 작업을 보내지 않는다. DB에 검사 기록이 있으면 스키마를 유지하고 기능을 중지한다. off로 되돌려도 이미 검사에 묶인 설치본은 무검사 실행으로 풀리지 않는다. 정책·지문 변경 후 현재 판정과 파일을 다시 확인한다.
- 과거 버전을 확인할 자료가 없는 대화는 미확인으로 유지한다. 기본 제공 스킬의 보류는 해당 버전을 쓰는 회사와 조직에 알린다. 정기 재검사의 선택적 유예는 이전 근거와 새 근거를 함께 확인한다. E7은 B의 제한 승인과 격리, L3는 별도 전송 동의와 보관 기준을 확인하기 전까지 닫아 둔다.

## 공개 전 남은 위험과 확인 책임

|시점·담당|남은 위험과 공개 조건|
|---|---|
|1A–1C · D와 운영, D1·D2|검사기 재배포 라이선스와 고지, 운영 OSV 갱신·복구, 한국어 기준 자료의 오탐·누락과 처리량을 확인한다. TT3로 차단된 image-generation과 부분 분석된 docx-document·pptx-presentation은 원인 분류와 재검사 전까지 공개 대상에서 제외한다.|
|2A–2C · 제품·관리자·API·운영, D3·D4·D6|검토 인력·예외·보존 기한과 구형 호출자 전환 기준을 확정한다. 운영 프록시 한도, OpenSandbox, 공유 볼륨의 다중 호스트 잠금, 동시 결정과 구·신 워커 혼재를 검증한다. 기존 설치본의 미확인 건을 대조하고 모든 쓰기 경로가 같은 판정 또는 명시적 거절을 적용하는 회사부터 전환한다.|
|2B·3B · A·B·C와 D|위 인계 계약에 따라 위임·공유·룸·예약·API·자식 작업의 권한 철회와 재개를 연결한다. 실제 허용된 GitHub 저장소, 마켓 업데이트 전략별 화면과 채팅 승인 카드까지 확인한 뒤 출처별로 연다. 그전에는 미지원 실행을 거절한다.|
|4A–4C · D·B와 비용 담당, D5·D7|한국어 채점 기준, 지원 모델·단가·전송 자료를 합의한다. 별도 동의 후 실모델 비교, 승인 철회·취소, 공급자 사용량과 S0 정산을 대조한다. 다른 기능과 동시 사용 시 회사별 예산도 검증한다. 업무 풀 외 잠금용 세션 수를 반영해 다중 호스트의 장애 전환과 장시간 부하를 검증한다. 3B와 별개로 공개를 결정한다.|
|5A·5B · D·B와 운영|5A는 명령별 제한 승인·격리·실행 증거·비용·폐기, 5B는 전송 파일·수신 모델·보존 기한·비용 동의와 허용 외 전송 차단이 필요하다. 두 기능을 독립적으로 중지할 수 있어야 한다.|

- **평가 실행 시간**은 기본 호출당 60초, 실행당 최대 1,800초다. 현재 견적은 최대 30회까지만 수용한다. 공개 판정에 필요한 최소 긍정 10쌍의 채점과 부정 1건의 선택만으로도 재시도 포함 최대 63회가 필요하다. 기본값에서는 견적이 422 `run_too_long`으로 거절된다. 셋을 나누면 단일 실행의 표본 기준을 충족하지 못한다. 공개 전에 비용과 단계별 시간 한도를 함께 확정해야 한다. 이번에 기본값은 늘리지 않았다.
- **평가 보존 기한**은 기본 30일이다. 현재 공통 조직 설정에는 평가 전용 단축 기한이 없고 대화 기한의 최솟값도 30일이다. 더 짧은 기한을 쓰는 조직은 설정 계약과 정리 검증을 먼저 마쳐야 한다.

DB 변경은 `i118_execution_contract → i119d_skill_intake → i120d_intake_lifecycle` 순서다. 다른 팀의 마이그레이션은 합치지 않았다. 통합 시 Alembic head와 공용 권한·알림·라우트·워커 등록을 다시 확인한다. 검사 규칙과 YAML 지문이 달라진 설치본은 재검사하고, 평가 규격 변경 전의 미사용 견적은 다시 발급한다. 원래 리비전이 기록되지 않은 과거 사용은 미확인으로 남긴다.

## 단계별 작업 이력

아래는 구현 시점별 기록이다. 초기 미완료 표시와 경고 수는 해당 시점의 결과다.

### 0A·1A 및 0B·0C 1차
- H1–4, T05. skills/{staging,packager,package_hash,file_service,service}, skill_revision_service, skill_sandbox에 임시 경로와 리비전별 저장, 공통 파일 목록, 전체 바이트 검사, 선언 검증을 적용. ASGI 요청 한도는 skills/intake/body_limit. H6 운영 기본 격리. H7 업로드와 마켓 자동 생성 제거.
- tests/skill_intake/test_manifest 최초 7건 실패. 1차 회귀 95 통과 4 실패. 복원 오류 변환, 변경된 경로 새로 읽기, 등록된 Naver 필드 사용, 내장 셋 오류 주입과 생성 0회 검증 후 101 통과 (sandbox, package_hash*, packager_limits, revision*, upload*, skills_api_regression, skill_intake).
- SkillSpector 2.14.0 wheel SHA256 c3e5b68d1094562676cfaf2b12c15935cac06f7b9e9916498cec6b61419109af. 로컬 Linux Docker CPU 2, RAM 2 GiB, 네트워크 없음. 합성 메모 SAFE 0 complete, 의존성 + 빈 OSV CAUTION incomplete. Apache-2.0, webshells.yar 내 DRL-1.1 참조 별도 배포 검토 필요. 배포하지 않음.
- 이 단계의 범위는 파일 처리와 격리 검사다. 이후 변경과 최종 판정은 아래에 기록했다.

### 0A·1A–2C 저장과 권한
- i119d_skill_intake 단일 head. 신규 DB → i118 → i119d → i118 → i119d 성공. 별도 s0_abcd_d, PostgreSQL 16.15 DML 역할 S0 통합 6 통과. S0 실행 계약 포함 단위 77 통과.
- skills/intake/{workflow,evidence,scanner,policy,worker,review,sources}. 작업 종류 skill_inspect.v1, 대기·검토·확정·취소와 재검사. A는 내부 installation_id와 marketplace_installation_id를 구별하고, B는 Evidence.plan()을 고정한 뒤 check_skill_access로 S0 검증. 이 결과만으로 명령을 허가하지 않는다.
- 네트워크 차단 Linux CLI + 실제 로컬 작업 큐/SQLite로 재전송·충돌·중단·취소·확정·변조 3 통과. 1차 넓은 회귀 1113 통과 4 실패. 빌더 경로 불변성, 마켓 준비 시 모델 호출 0회 및 내장 자료 오류 보존으로 수정. 마켓 D API와 해당 회귀 24 통과 (검사기 대역). 재검증 진행 중.
- 관련 공용 경로는 authz, approvals, models, router_registry, jobs/builtin, scheduler, runtime_preparation, authorized_runtime, marketplace, tenant_guardrails 및 실행 파일 검사. 공통 서비스/테이블 복제 없음. 검사 정책 기본 off, S0-1 설정 유지. 중앙 정책과 신규 설치를 별도로 전환. 운영 배포와 A/B/C 실제 통합 전.

### 0C·4A–4C 평가 백엔드
- H5 수정 전 시험 스크립트 생성, 실제 연결 주입과 명령 허용을 잡는 3건 실패 확인. 평가 워커에서 연결 해석·실행형 점검을 제거하고 B의 제한 승인 없는 명령 차단. 큐 시험의 임의 회사·사용자를 실제 소유자로 수정. 직접 명령과 자동 생성 모델 호출은 승인 구현 전까지 중단.
- app/skills/intake/{evaluation,paid}, skill_evaluation_*와 skill_revision_service. 견적은 유효한 설치·검사, 사례·후보·가격·연결 버전과 만료를 묶음. 서로 다른 과금과 전송 동의, S0 reserve_bundle, 단일 전송과 정산, 누락 시 중단. v1 저장 결과 읽기 보존, 새 유료 요청은 v2만 허용.
- tests/skill_intake tests/test_skill_evaluation*.py tests/test_skill_builder*.py tests/authz/test_f13_skill_evaluation.py 300 통과. 실제 SQLite 워커, 로컬 검사기 및 모델 대역. 12회 예약/10회 실측/2회 해제, 응답 유실 시 재전송 없음, 변조 0회, PUT·DELETE와 이전 자료 유지. macOS 정규식 실행은 별도 프로세스 CPU·벽시계 제한, Linux에서는 주소 공간도 제한. 운영 모델·약관·청구 검증 미수행.

### 2B–3B 출처와 운영 검증

- app/skills/intake/{attachments,github,maintenance,osv,tools}. 검사기 Docker 이미지는 사전 수집 wheel의 SHA256SUMS 검증과 --network none으로 빌드. OSV 저장소 교체와 손상 시험은 합성 자료만 사용했다. 실제 GitHub 통신·외부 취약점 피드와 LLM 전송은 하지 않았다.
- tests/skill_intake/test_lifecycle.py 및 test_workflow.py 10 통과. 관찰 모드 201 유지, 강제 모드 레거시 409 재개, 승인 후 별도 설치, 빌더 버전, 주기 작업, 만료 정리. 테스트용 검토 권한 대역 사용. tests/skill_intake/test_sources.py 합성 GitHub·첨부 검증.
- 전용 PostgreSQL s0_abcd_d 제한 역할에서 tests/integration/test_execution_contract.py 및 test_skill_intake_pg.py 7 통과. tests/authz/test_private_skill*integration* 별도 PostgreSQL 복제 DB 6 통과. 초기 드라이버 psycopg2 누락은 URL을 설치된 psycopg로 지정해 해결.
- 평가 단가와 중지 회귀 재현 후 제공자와 모델을 함께 조회하고 예약 직전 재검증. 중도 취소 시험의 잘못된 대역도 교정. 재시작 시 조직·사용자가 같은 S0 요청만 정리. test_evaluation 및 test_h07_skill_evaluation_tenants 합계 14 통과. 권한 검사 규칙에 맞춰 부모 조건은 authz/skill_binding_scope.py로 통합.
- 문서 등록 docs/document-inventory.yaml 갱신. docs consistency 286건, ADR 36건 통과. 프런트엔드와 후속 회귀 결과는 아래 항목을 참조한다.

### 1C·2C·3B·4C 화면 검증

- 전용 3314/8314 및 일치하는 CORS, 별도 DATA_ROOT. Next 실제 화면과 FastAPI 라우터, SQLite, 테스트용 사용자와 CSRF 대역. 영문과 한국어, 1280·390·320px. upload 탭 → 검사 → 새로고침 → 설치, 첨부 전용 업로드 201 → 접수 202 → Linux 격리 검사 → 설치 → 재검사 대기 → 완료 확인. 관리자로 검토 정책 저장·원복 각각 200. 평가 항목 생성 → 합성 단가 견적 → 한쪽만 동의 시 버튼 비활성, 실행 요청 0건. 로그인, 실모델과 외부 사이트는 사용하지 않았다.
- 로컬 화면은 output/playwright/d의 intake.png, mobile.png, attachment.png, admin.png, consent.png, eval-en.png. 제품에 포함하지 않는다. 명령 기록은 /tmp/d0749 한시 보관. 전체 제품 E2E를 통과했다는 의미는 아니다.
- 변경 경로 Vitest 18개 파일 113 통과. tsc, 변경 파일 ESLint, lint:design-system, lint:i18n, lint:a11y, lint:type-safety, lint:frontend-architecture:strict 통과. 기존 구조 경고는 남아 있다. 신규 두 시험에서 주의 31점 판정 교체 시 확인 초기화, 견적 교체 시 동의 초기화 확인.

### 독립 검수와 수정

- 최초 검사기 대조에서 탐지 결과가 있는 8개 시드가 scanner_failed였다. 2.14.0 출력의 id와 location.file을 사용하도록 교정했다. 수정 전 KeyError 재현, 교정 후 실제 고정 이미지로 12개 모두 파싱했다. 기밀 원문을 남기지 않고 규칙과 상대 경로, 시작·끝 줄을 저장한다. 분석이 부분 완료된 두 건은 자동 허용하지 않는다.
- 변조한 텍스트의 소유자 조회 200을 재현했다. 파일 및 본문 GET에서 응답에 담는 바이트의 검사 해시를 대조하고, 도구와 모델 호출 직전에도 마운트를 확인한다. 재현 시험 409. 기존 조회·실행 권한과 별도로 확인한다.
- 견적 ID 재전송 시 평가 셋을 잠그고 같은 실행 ID를 반환한다. 기존 셋에서 항목 생성을 별도 1회 견적으로 요청할 수 있다. 생성안은 검토 후 새 셋으로 저장한다. 제안이 통과율과 버전 통계에 섞이던 오류, 종료 후 목록에 대기 상태가 남던 오류를 수정했다. 설치를 다시 실행하지 않는다. 준비 API의 구형 모델 생성은 409로 제한했다.
- 신규 엔드포인트 27개를 반영한 권한 수 검증, 70개 스킬 라우트의 정책별 수, CSRF 및 익명 접근 검사. 기존 의존성 기준표는 그대로 두고 DB 조회를 intake/requests로 옮겼다. 테스트 DB가 없는 런타임 픽스처에는 실제 소유 스킬과 회사·조직을 등록했다. 기본 경로 검증은 DATA_ROOT 직접 설정 대신 MOLDY_TEST_RUN_ROOT=/tmp/d0749로 격리했다. 네 가지 실패가 포함된 묶음 재실행 176 통과.
- 실제 권한을 부여하지 않은 사용자 거부, 회사 관리자 역할 부여, 잘못된 digest 거부, 승인 후 중복 거부까지 재검증. 기존 관리자 대역 제거. 생성·통계·사용성 후속 회귀 22건 및 변경 후 17건 통과. 브라우저의 후속 생성 실행은 로컬 대역만 사용했고 최초 견적 검증과 별도다.

#### 내장 시드 12개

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

### 최종 검수에서 추가한 보호 조치

- 77f310a83. 회사·조직·소유자가 있는 시스템 사본이 정기 점검에서 빠지던 시험이 0/1로 실패했다. 출처와 소유권을 분리하고, 원본이 불분명한 경우 검사는 진행하되 실제 사용은 막았다. GitHub ref 조회 422와 이동 횟수 오류를 재현했다. 출처가 다른 이동과 네 번째 이동은 네트워크 호출 전 거절한다. 별도 키로 겹친 두 요청은 검사기를 한 번 호출하고 각각의 판정, 취소와 기한을 보존한다. 한 건을 취소해도 다른 건은 ready다. 잠금은 공유 파일시스템의 flock을 사용한다. 매시간 작업에서 23시간이 지난 UUID 경로 중 유효한 요청이 없는 것만 회수한다.
- 200f036d6. 회사·조직·소유자가 없는 공개 시스템 원본을 scheduler 리더가 한 번에 한 버전씩 점검한다. 회사나 사용자 ID를 임의로 지정하지 않는다. 마스킹한 상세 보고서는 platform_skill_inspections, 회사가 읽을 수 있는 결과는 skill_catalog_verdicts에 분리했다. 원본 변경·판정 보류·출처 소실을 차단했다. 기존 이중 RLS 정책 목록에 요약 조회 전용 정책을 등록하고 배포 전 감사와 시작 시 역할 검사에 같은 목록을 쓴다. 이 단계에서는 원본 보류를 서버 로그로 남겼고 이후 bd1d9fb8f에서 영향받는 회사에 알림을 추가했다.
- 전용 PostgreSQL 16.15 s0_catalog_abcd_d에서 빈 DB를 최신 단일 head까지 적용하고 i118로 되돌린 뒤 재적용했다. 실제 검사 기록이 있을 때 downgrade는 keep referenced inspection evidence로 거절되고 head는 i119d_skill_intake를 유지했다. 제한 DML 역할로 원문 조회 0건, 공개 요약 조회 1건, 삭제 0건을 확인했다. 두 시험 모듈의 수집 순서에 따라 사라지던 fixture를 명시적으로 공유했다.
- 플랫폼 분리까지의 코드는 200f036d625e6dbe4c5b5a22d66c59175958ab51이다. 앞의 인수 기록에 나온 경로 외에 frontend/messages/{ko,en}.json, packages/room-client/src/api-client.ts, models/__init__.py, models/approval_request.py, app/main.py, migrations/org_authz_v1/{rls_manifest,rls_policies,rls_audit}.py, security/rls_role_check.py, authz/{sharing,skill_access,skill_binding_scope,attach_candidates}.py, agent_runtime/{lease_middleware_policy,runtime_preparation}.py, tests/authz/openapi_new_routes.json이 병렬 통합 시 확인할 공용 경로다. 다른 팀의 마이그레이션 head를 합치지 않았다.

### 추가 작업 전 로컬 검증 기록

추가 작업 전 구현 커밋은 a40520f7b9dd6d8028b936f470f2600df812d2e3이다. 재시도 키 재전송 시 두 번째 409를 재현한 후 접수 건별로 재시도 키를 기록했다. 같은 키는 사후에 다시 실패해도 새 세대를 만들지 않는다. 기한은 그대로 유지하며 검사기 지문이 바뀐 검토 건은 기존 결정을 만료하고 다시 신청한다.

|검사|결과와 실행 범위|
|---|---|
|backend 전체 변경 관련 회귀|최초 1,676 통과. 플랫폼과 동시 검사 수정 뒤 1,682 통과, 6개 기본 선택 제외, 경고 5건. tests/skill_intake, skill·marketplace·approval·scheduler·runtime 계열, tests/execution_contract, 관련 authz·도구·비용·복구·권한 시험. 검사기 지정, pytest 단일 프로세스. LangChain 사전 공개 API, Connection._cancel 미대기 경고가 남았다.|
|최종 변경 재검증|넓은 회귀 수집 후 추가한 test_contract 2건과 재시도 2건을 포함해 tests/skill_intake, 새 경로·정책·인증 바인딩·스킬 권한 및 승인 회귀 162 통과. 이전 묶음과 중복되므로 더하지 않는다.|
|PostgreSQL·역할|tests/integration/test_execution_contract.py 및 test_skill_intake_pg.py 8 통과. 기본 선택 제외 6건은 별도 PostgreSQL에서 통과. 해당 6건과 test_i06_rls_postgres_integration, test_i06_rls_manifest, test_i06_rls_roles를 함께 다시 실행해 97 통과. 97건에는 단위 시험도 포함된다.|
|정적 검사|변경한 Python 105개 파일 Ruff 검사·형식 통과. 변경 앱 소스 Pyright 오류·경고 0. check_authz_predicates 47개, 신규 위반 0. 문서 286건과 ADR 36건 확인.|
|화면|Vitest 18개 파일 113 통과. 위 화면 검증에 더해 생성 견적, 제안 검토와 별도 저장, 모바일에서 미평가 표시와 정적 품질 점수를 분리해 확인했다. 추가 로컬 화면은 output/playwright/d/generation.png와 proposal.png다.|
|시험 자료|임시 로그는 /tmp/d0749 아래 regfinal, retryall, catpg2, pgrole, guarded, pyright, vit에 있다. 임시 DB와 서버는 검증 후 종료한다. 공유 데이터와 환경 파일은 수정하지 않았다.|

원본 기획서의 34개 항목은 위 표에서 각각 구현과 검증 수준을 구분했다. 표에 미검증으로 적힌 운영·실연동 항목은 출시 승인에 포함하지 않는다. 원격 push, PR, 원격 CI, 병합과 배포는 수행하지 않았다.

### 34개 항목 재대조와 보강 1차

추가 작업 기준 e85aaa352061e7126b6cebd9de95f940cf23f6f4. 위의 1차 구현 기록에서 남긴 과제 중 현재 상태는 이 절 이후를 우선한다.

- 01·09·10·11·17·19–22. D/maintenance, workflow, worker, evidence, notices, review, requests, catalog, approvals/inbox, notification_queries, tenant_guardrails 및 i120d_intake_lifecycle. 동일한 파일과 선언의 정기 갱신에 한해 이전 SAFE 근거의 잔여 시간과 24시간 중 짧은 기간을 적용한다. 수동 재검사, 불완전 검사와 필수 차단은 즉시 중지한다. 알림의 수신 권한은 열람 시 다시 확인한다. 조직 관리자 변경 후 새 검토자 알림, 손상 정책 중지 복구, 현재 조직 실패 집계·재시도, 플랫폼 원본 보류 알림을 추가했다. test_remaining, test_lifecycle, test_h02_migration 21건 통과.
- 02–05·12–15·23–24. D/scanner, attachments, policy. 해석 불가능한 의존성은 미완료로 유지한다. 환경 변수명만 추출하고 GitHub 허용 목록은 매 판정 때 대조한다. 동일 조직·소유자·대화·목적·첨부 바이트에 유효한 원본만 재사용한다. 12개 내장 파일 복사본을 격리 CLI로 다시 검사했다. 허용 4, 확인 5, 미완료 2, 필수 차단 1로 유지됐다.
- 06–08·27–31. D/paid, evaluation, requests, skill_evaluation_service, skill_evaluation 스키마. 2건의 선택 전용 평가를 추가하기 전 422를 확인했다. 수정 후 로컬 모델 대역에서 6회만 예약·실행하고 일반 통계에서 제외한다. 동일한 허용 자료만 양쪽에 전달하며 비교 조건과 유효한 쌍을 분리한다. test_evaluation과 알림 마이그레이션 14건 통과.
- 과거 파일은 skill_revisions의 보관본을 원래 해시와 대조했다. 새 채팅 사용 기록에는 실행 당시 revision과 tree hash를 추가했다. 기존에 버전 정보가 없는 사용 기록은 미확인으로 집계한다. DB 원본에 해당 연결 정보가 없어 과거 사용 버전을 확정할 수 없다.
- 전용 PostgreSQL에서 i119d → i120d → i119d → i120d, S0·D 8건, RLS·권한 97건 통과. 사용 기록·유예·알림이 남아 있는 경우 i120d 하향은 거절한다. 넓은 회귀 1차 1721 통과, 6개 PostgreSQL 별도, 정책 버전 하한 변경과 겹친 OpenAPI 스냅숏 1건 실패 후 계약을 다시 생성하고 재검증했다. 결과는 다음 절에 기록했다.

### 34개 항목 재대조와 보강 2차

첫 보강 커밋은 bd1d9fb8f다. 기획서의 01–34 인수 기준과 추가 작업 기준의 변경 파일을 다시 대조했다. 다음 기록은 위 표의 해당 행을 보충한다.

- 01–15·17–24. 검사기로 직접 읽은 합성 파일과 시드, 원본 검사, 전용 DB, 권한·정책 및 기존 워커의 회귀를 구분했다. D/workflow와 policy는 재검사와 편집 후에도 반입 출처와 GitHub 저장소를 검사한다. 기존에 허용된 출처를 제외하고 재검사를 요청하면 차단된다. test_remaining의 disabled_origin은 수정 전 관리자 집계 0을 재현한 뒤 미확인 1건 및 실행 차단을 검증한다. 규칙 버전 변경은 maintenance의 재검사 대상에 포함된다.
- 18–26. UI의 skill-intake-panel, skill-intake-policy, notification-text에 현재 판정과 원권고, 요청·종료 내역, 관리자용 조직별 보류·장애, 재검사·메모·알림을 연결했다. 알림 조회와 재배정 권한은 authz/notification_queries와 skill_intake_scope가 검증한다. B와 C의 실제 명령 및 룸 전송은 이 경로에서 활성화하지 않는다.
- 27–33. skill_evaluation_service, skill_response_enrichment, skill-evaluation-tab, skill-evaluation-run-detail 및 skill-tab-page-client를 대조했다. 보관 버전은 동일 소유자 범위에서 archived=true로만 구분 조회한다. 수정 전 이전 셋 누락과 선택 전용 실행의 낮은 통과율 오표시를 각각 재현했다. 수정 후 원래 셋의 질문 순서와 실행 ID를 대조했으며 선택 전용 실행과 생성안은 일반 통과율에 반영하지 않는다. 그래프도 같은 평가 조건만 비교한다. 구버전의 비교 조건이 없으면 새 실행과 합치지 않는다.
- 16·34. 5B 모델 검토와 5A 실명령 경계는 계속 닫혀 있다. A·B·C에 넘길 계약과 남은 통합 항목은 위 인계 표에 유지했다. 회사 밖으로 자료를 전송하거나 유료 모델을 호출하지 않았다.

#### 최종 확인

|검증|결과와 범위|
|---|---|
|백엔드 넓은 회귀|스냅숏 재검증 후 1,722 통과. PostgreSQL 전용 6건은 별도 실행했다. 경고 5건은 스트리밍 베타와 연결 취소 코루틴 관련이다.|
|추가 수정 회귀|평가·권한 159, 스킬·승인·라우트 705, 출처와 스케줄러 112, 마지막 변경 후 검사·평가·라우트·스케줄러 251 통과. 이 묶음들은 중복되므로 합산하지 않는다.|
|PostgreSQL|전용 55743의 제한 역할 S0·D 8건 재통과. 별도 RLS·권한 97건 통과. 공용 DB에 연결하지 않았다.|
|실제 브라우저|3314·8314, 1280·1440·390px. 실제 Next 화면과 FastAPI, SQLite 및 로컬 검사 컨테이너를 사용했다. 사용자 세션과 CSRF, 모델은 테스트 대역이다. 텍스트 반입과 설치, 8개 예시에서 2문항 저장, 동의 0개·1개에서 제출 차단, 2개에서 선택 6회, 이전 버전의 질문 순서, 모바일 예외 등록 201과 해제 204, 관리자 확인 필요 0→1, 보류와 재검사 후 복귀를 확인했다. 가로 스크롤은 발생하지 않았다.|
|화면·정적 검사|Vitest 18개 파일 114 통과. TypeScript, 변경 파일 ESLint, 디자인 시스템, 번역, 접근성, 타입 안전성, 프론트엔드 구조 차단 항목 0건. 기존 카드 구조와 아키텍처 권고는 남는다. Ruff 35개 파일 및 Pyright 통과. 권한 조건 검사 additions=0.|
|정리|전용 브라우저, 3314·8314, 일회용 PostgreSQL 종료. 실제 과금·외부 자료 전송·원격 반영 없음.|

남은 검증은 운영 OSV 스냅숏 및 검사기 배포 검토, 운영 환경 격리와 다중 호스트, 실제 제공자 품질·과금, A·B·C 공통 흐름이다. 기록 자체에 리비전이 없는 과거 사용은 사후에 원본을 확정할 수 없다.

### 독립 재검수 1차 · 파일과 실행 증거

기준은 S0-1 d7471e6d4de409a0e4ba7143ef67b38e5bd205ea부터 c58f6cb6f4aaec4dab387ca7280fd9655de26167까지의 D 변경이다. 위 34행을 기준으로 반입 이외의 읽기와 배포 경로도 대조했다.

- 01·02·10·12·17·18·22·27. 설치 폴더의 본문을 직접 바꾼 뒤 재검사하면 이전 리비전에 새 내용이 연결됐다. 이제 skill_revision_storage와 skill_revision_service가 저장한 실제 실행 트리 해시를 evidence와 workflow에서 대조한다. 과거 리비전은 기존 해시로 증명할 수 있는 것만 인정한다. 보관본은 archive에서 위치와 해시를 확인한 동일 바이트로 목록·본문·복원을 처리한다. 실행 직전에는 이름·설명·종류·승인 설정도 검증한다.
- 09·12·22·26. 게시 사본에 검사 제외 파일이 들어갔다. publish_service와 package_exporter가 검증한 파일 집합으로만 배포한다.
- tests/skill_intake/test_diff_audit.py 최초 10건 중 수정 전 9건 실패, 수정 후 10건 통과. 내보내기 제외 파일 검사는 처음부터 통과한 회귀 기준이다. D와 기존 회귀 1,733건 통과, 기본 필터로 6건 미선택. 전용 PostgreSQL 16에서 별도 실행한 S0·D·RLS·개인 스킬 검사 105건 통과. Pyright 및 변경 파일 Ruff 통과.

### 독립 재검수 2차 · 34개 항목 대조

원본 기획 v2.3의 번호를 그대로 썼다. S0-1부터의 D 변경과 위 항목별 구현 파일·검사 표를 대조했다. 이번 재검수 기준은 c58f6cb6f, 첫 수정은 d602cc9b9다. 아래의 추가 회귀는 backend/tests/skill_intake/test_diff_audit.py에 있다. 기존의 인수 조건과 통합 제한은 위 표를 함께 참고한다.

|번호|대조한 경로와 이번 확인|
|---|---|
|01|package_hash, archive. 정규화된 파일 집합과 보관본 이름·바이트를 함께 대조한다. test_manifest와 보관본 교체 시험.|
|02|staging.promote. 저장점이 먼저 확정되고 바깥 트랜잭션이 취소되면 새 경로가 남았다. 상위 트랜잭션까지 추적해 회수한다.|
|03|body_limit, packager와 보관본 읽기. 업로드 상한 회귀와 재추출 검사. 운영 프록시 한도는 배포 환경에서 확인해야 한다.|
|04|staging.check_bytes, package_metadata. 후반부 인증 정보와 스크립트 삭제 회귀, 게시 사본과 내보내기의 제외 파일 대조.|
|05|moldy_metadata, staging, scanner, skill_revision_service. 중복 키·상충 선언·잘못된 타입과 경로를 거절한다. 도구 선언은 빌더·복원·실행에서 같은 프로필로 읽고 네트워크 판정에도 반영한다.|
|06|skill_evaluation_worker_state, eval_runner. 마운트 해시 오류를 처리하고 실제 연결과 명령이 없는지 확인했다.|
|07|skill_executor, skill_execution_policy. 격리 필수 스킬이 개발 환경에서 호스트 실행으로 넘어가는 문제를 호스트 대역으로 재현하고 차단했다.|
|08|자동 준비와 paid의 생성 분리. 설치 시 생성 0회 검사와 별도 견적을 받는 생성 대역을 대조했다.|
|09|registration, github, workflow. 접수·경로 선택·최종 확인에서 등록 허용을 먼저 확인한다. 거부 시 GitHub 대역 호출 0회.|
|10|evidence, workflow. 설치 소유자와 리비전·검사 해시를 재확인한다. test_contract 및 전용 PostgreSQL 조직 간 재사용 거부.|
|11|worker, workflow. 스테이징 링크가 잘못된 경우 재시도 상태로 보낸다. 접수 후 설치 파일이 사라진 경우 이전 요청을 만료시키고 보류한다.|
|12|package_exporter, publish_service, skill_revision_storage. 검사한 파일을 그대로 사용한다. 배포·복원 시 제외 파일과 변경 파일 시험.|
|13|격리된 실제 SkillSpector 2.14.0과 기본 패키지 사본 12개를 사용했다. 일부만 검사한 문서 패키지 두 개는 통과시키지 않았다.|
|14|osv와 test_lifecycle. 합성 자료로 손상·교체 시험. 운영 데이터 갱신은 실행하지 않았다.|
|15|scanner.local_rules. 검색 의존성이 있으면 네트워크 사용으로 판정한다. 검사 규칙과 YAML 파서 지문을 갱신했다.|
|16|L3 모델 검토는 비활성 상태다. 정적 검사 결과를 모델 검토 완료로 표시하지 않는다.|
|17|policy, evidence. 전체 근거, 검사기 지문, 확정 당시 판정과 변경된 실행 정보 대조. 주의·차단·유예 회귀.|
|18|skill_intakes, workflow. 재전송·취소·구형 호출의 재개 ID와 확정 직전 스테이징 손상 처리를 대조했다.|
|19|review와 test_lifecycle. 본인 결정·권한 없는 결정·변경된 판정·중복 결정을 거부하고 승인만으로 설치하지 않는다.|
|20|정책 화면의 장애·예외 시각을 현재 언어로 표시한다. 모바일 관리 화면 및 정책 중지·복구 회귀.|
|21|review, notices. 요청자 알림에 반입 ID를 넣고 승인함과 관리자 알림은 권한에 맞춰 분리한다. 저장된 승인 알림 링크도 검사했다.|
|22|evidence, archive, maintenance. 파일을 바꾼 뒤 같은 리비전으로 재검사해 사용할 수 없도록 했다. 읽기·복원·보류·실행 경로를 대조했다.|
|23|github와 test_sources. 합성 응답으로 저장소·커밋·경로 선택·동의·공개 범위를 검사했다. 실제 GitHub 조회 없음.|
|24|attachments. 전용 첨부 소유권 시험과 실제 브라우저 첨부·검사·설치. 일반 채팅 첨부는 C와 통합 전이다.|
|25|tools, builder. 승인한 초안과 현재 초안의 일치 및 도구 기본 비활성 상태 확인. 실제 채팅 명령은 미개방이다.|
|26|use-skill-intakes, skill-intake-panel. 조회를 2초부터 10초까지 늘리고 숨긴 탭은 중지한다. 알림 ID로 이전 건을 열고 커서로 추가 조회하며 중복을 제거한다. 페이지 시험은 기본 정책 응답을 명시했다.|
|27|평가 워커와 paid. 소유권·마운트·취소·재시작·동의·단가 변경·응답 유실을 로컬 모델 대역으로 대조했다.|
|28|skill_evaluation_file_adapter, evaluation. 중첩 검증과 자료 목록 유실, 별칭 타입 충돌과 정규화 뒤 ID 중복을 고쳤다. 기존 객체형 질문과 기대값은 파일에서 보존한다. 유료 평가의 질문은 문자열로 제한한다.|
|29|skill_evaluations, paid. 없는 대체 후보를 저장할 수 있던 문제를 수정했다. 회사·조직 내 사용 가능한 후보를 확인하고 견적에서 지정 후보를 우선 포함한다.|
|30|evaluation.grade. 중복 JSON 키를 형식 오류로 처리하고 0·false 목표와 빈 목표를 구분한다. 채점 버전을 갱신했다.|
|31|summarize와 paid. 완전한 반복 쌍·표본 하한·부정 사례 확인, 비교를 끈 경우 목표 없는 질문을 통과율 분모에서 제외한다.|
|32|skill_revision_service. 스냅숏 해시 저장 후에도 정적 품질과 비교 점수 분리를 유지한다.|
|33|평가 셋 생성·수정의 동일 검증, 버전 충돌과 이전 질문·결과 보존 회귀.|
|34|E7 실명령은 B의 시험 승인·격리 통합 전 차단한다. 검증 항목 자체가 명령 실행 권한을 주지 않는다.|

#### 재검증 결과

- 검사·실행 설정과 워커에 추가한 15건 중 14건, 평가 입력·채점 11건, 없는 대체 후보 저장 1건, 검사 대기 중 파일 삭제 1건에서 수정 전 실패를 확인했다. 파일 삭제 시 워커가 예외를 내고 요청이 검사 중으로 남았다. 수정 후 요청 만료와 본문 접근 거부를 확인했다.
- 백엔드 넓은 회귀 1,748건 통과. 기본 설정이 제외한 통합 6건은 전용 PostgreSQL 묶음에 포함했다. 평가·복원·워커·빌더·승인·권한의 추가 검증에서 객체형 질문을 받던 기존 반입 시험 한 건이 실패해 호환성을 복구했다. 마지막 변경 뒤 관련 565건 통과. 범위가 겹쳐 합산하지 않는다. 넓은 회귀에 스트리밍 베타와 DB 연결 취소 경고 5건, 마지막 묶음에 연결 취소 코루틴 경고 1건이 있었다.
- 127.0.0.1의 전용 PostgreSQL 16 moldy_abcd_d와 격리 복제본에서 S0·D·개인 스킬·RLS 105건 재통과. 이번 검수는 DB 구조를 수정하지 않았다.
- Vitest의 알림 재개·커서·조회 간격 시험은 수정 전 두 건 모두 실패했다. 페이지 회귀를 확장해 기본 정책 조회 대역이 누락된 8건도 확인했다. 실제 기본값 off 응답을 추가한 후 스킬·마켓·승인·정책 등 29개 파일 186건 통과. 100건을 넘는 목록은 합성 응답으로 검사했다.
- Playwright에서 로컬 3314·8314, 별도 SQLite와 ui8_abcd_d·ui9_abcd_d 자료 경로, 실제 검사 컨테이너를 사용했다. 테스트 계정과 CSRF는 대역이다. 데스크톱 한국어 1280px에서 첨부 후 ID로 재개하고 영어 다크 모드 390×844에서 키보드로 설치했다. 완료 카드 하나와 새로고침, 없는 요청 오류, 관리 화면 폭, 영문 접수·만료 시간과 단수 표기 수정 후 화면을 확인했다. 로컬 증거는 output/playwright/d/audit-desktop.png와 audit-mobile.png에 있다.
- Pyright 오류 0, Ruff 검사와 서식 119개 파일 통과. TypeScript·ESLint·다국어·디자인 시스템·접근성·타입 안전성 통과. 프런트 구조 검사에서 기존 40건 외 신규 차단 0건. 권한 조건 추가 위반 0건, 문서 286개와 ADR 36개 점검 통과.
- 검사 규칙과 YAML 지문이 바뀌므로 과거 지문을 가진 설치본은 재검사가 필요하다. 평가 규격 변경 전 발행된 미사용 견적은 다시 받아야 한다. 기존 기록은 유지한다. 검사와 실행을 되돌릴 때 이전 지문을 새 근거로 간주하지 않는다. S0의 예약·정산과 권한 테이블은 그대로 사용한다.
- 공유 변경 경로는 실행 정책과 실행기(B), 평가·리비전·게시 경로(A·B), 알림과 스킬 화면(C), 프런트 공통 테스트 응답이다. 통합 전 확인 사항은 위 인계 표와 같다. 실과금·자료 외부 전송·실서비스 배포는 수행하지 않았다.

### DB 연결 취소 경고 원인과 재검증

대상은 a63f550051d4b444d7992263347c1c0509c43f72에서 보고된 `Connection._cancel was never awaited`다. S0-1 d7471e6d4de409a0e4ba7143ef67b38e5bd205ea의 backend를 git archive로 임시 경로에 풀고, 같은 Python 3.12·asyncpg 0.31.0과 전용 PostgreSQL 16에서 비교했다. 기준판은 s0_cancel_abcd_d의 i118, D는 moldy_abcd_d의 i120d다. 앱용 접속 URL도 이 두 임시 DB로만 지정했다. 단위 시험은 프로세스별 SQLite를 사용한다.

#### 원인

기준판과 D에서 아래 다섯 시험을 순서대로 실행해 동일한 세 번의 취소 실패를 확인했다. D가 추가한 회귀로 볼 근거는 없었다. D에서는 익명 요청 대상이 654개에서 683개로 늘었고 파일시스템 시험의 메모리 조회는 테스트 DB로 옮겨졌다. 실행 한도 조회는 별도로 가져온 세션 팩토리를 계속 썼다.

일부 시험은 요청용 DB만 교체하고 감사·사용량·한도 조회가 여는 별도 세션을 교체하지 않았다. 다른 시험의 이벤트 루프에서 SQLAlchemy가 이전 연결을 다시 검사할 때 이미 종료된 루프의 Future를 사용했다. 연결 정리 중 asyncpg가 `_cancel(waiter)`를 만든 뒤 원래 루프의 `create_task`에서 `Event loop is closed`가 발생했다. 코루틴 회수 시점에 표시된 파일 조회 시험의 줄 번호는 생성 위치와 달랐다. 임시 추적기로 생성·풀 재사용·취소 시점의 연결과 루프 ID, 호출 스택을 대조했다.

|순서|시험 및 호출 경로|보강한 회귀 기준|
|---|---|---|
|1|test_skill_builder_consent의 인터프리터 거부 → skill_executor_audit|드래프트 실행 ID에 거부 사유가 한 건 남는다.|
|2|test_skill_executor_credential_audit의 정상 실행 → skill_usage_service|같은 테스트 DB에서 실제 스킬과 에이전트의 실행 1회와 기존 인증 감사·마스킹을 확인한다. 1·2를 반대로 실행해도 수정 전 경고를 재현했다.|
|3|test_marketplace_phase1_gates의 관리자 전용 호출 거부 → audit_service|403과 해당 경로의 거부 감사 한 건을 확인한다.|
|4|authz/test_route_auth_binding의 익명 요청 → audit_service|683개 경로 검사를 유지하고 스킬 반입 GET·POST 거부 기록을 확인한다. 3·4는 기존 _client_audit_session을 사용한다.|
|5|test_filesystem_permissions의 에이전트 준비 → runtime.usage_guard|실제 테스트 에이전트에 설정한 월 한도를 읽고 해당 에이전트의 한도 검사기와 선택한 스킬의 권한을 함께 검증한다.|

다섯 경로 모두 세션 교체를 빼고 새 검증이 실패하는 것을 확인했다. 1~4에서는 SQLite에 해당 기록이 없었고 5에서는 한도 검사기가 빠졌다. 운영 DB 세션·드라이버·이벤트 루프와 경고 필터는 변경하지 않았다.

#### 재검증 결과

수정 후 pytest에 `-W error::RuntimeWarning -W error::pytest.PytestUnraisableExceptionWarning`을 적용했다. 아래 시험은 범위가 겹치므로 합산하지 않는다.

- 기존 565건 모두 통과했고 경고는 없었다. 확대 회귀는 수정 전후 각각 1,765건 통과, 기본 설정으로 통합 6건 미선택이었다. 경고는 5건에서 2건으로 줄었다. 남은 두 건은 `test_agui_trial[off]`에서 발생한 LangGraph v3 스트리밍 베타 안내다. 수정 후 확대 회귀의 추적 기록에서 앱용 asyncpg 연결 생성·재사용 검사·취소는 모두 0건이었다.
- 한도 검사기 검증까지 반영한 최종 파일 5개의 시험 161건과 원인 시험 5건의 정순·역순 재실행이 경고 없이 통과했다. 기존 565건, 최종 파일 161건과 역순 시험에는 추적기를 사용하지 않았다.
- 기본 필터를 해제하고 전용 PostgreSQL 16에서 S0·D·개인 스킬·RLS 통합 묶음 105건을 실행했다. 모두 경고 없이 통과했다. 전용 DB 컨테이너를 종료했다.
- 변경한 테스트 파일 5개에 대해 Ruff 검사·서식과 Pyright를 통과했다. 운영 연결 풀의 설정이나 스키마가 바뀌지 않아 마이그레이션은 필요 없다.
