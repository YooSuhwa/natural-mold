# 웹 대화 PII 브라우저 검증

저장소 루트에서 Node 26.15.0, `backend/.venv`, 설치된 프런트엔드 의존성, PostgreSQL 16의 `initdb`와 `pg_ctl`, verify-moldy 스킬이 필요하다. 스킬이 현재 체크아웃에 없으면 `VERIFY_MOLDY_SKILL_DIR`에 스킬 디렉터리의 절대 경로를 지정한다. PostgreSQL 도구 경로는 `VERIFY_PG_BIN`으로 지정할 수 있다.

각 실행은 자체 데이터베이스·API·프런트엔드·Chromium 세션을 사용한다. 기본 실행은 별도 프로세스로 대화 워커 두 개를 띄운다. 서버와 워커는 시작 시 복사한 동일한 백엔드 코드를 사용한다. 설정과 모델은 verify-moldy의 로컬 테스트 계정과 결정적 스트리밍 모델을 사용한다. `up`을 다시 실행할 때는 새 실행 ID를 지정한다.

`up <id> --rls`는 다중 회사 모드와 개인 회사 가입을 켠다. 마이그레이션 역할로 RLS를 강제한 뒤 API·워커·체크포인터에는 테이블을 소유하지 않는 일반 DB 역할을 사용한다. 같은 조건에서 API 로컬 실행을 확인할 때는 `up <id> --rls --local`을 사용한다. 시작 시 일반 역할로 확인한 RLS 상태는 실행 증거의 `role.json`에 남는다. 보호된 한 턴을 완료하고 다른 회사가 있는 상태에서 `python3 scripts/conversation_gate_verify/stack.py rls-proof <id>`를 실행하면 소유 회사와 다른 회사에서 조회한 대화·입력·실행·영수증 건수를 `rls-visibility.json`에 기록한다.

```sh
python3 scripts/conversation_gate_verify/stack.py up gate-turn
python3 scripts/conversation_gate_verify/stack.py drive gate-turn scripts/conversation_gate_verify/web-turn.mjs
python3 scripts/conversation_gate_verify/stack.py down gate-turn

python3 scripts/conversation_gate_verify/stack.py up gate-retry
python3 scripts/conversation_gate_verify/stack.py drive gate-retry scripts/conversation_gate_verify/faults.mjs
python3 scripts/conversation_gate_verify/stack.py down gate-retry

python3 scripts/conversation_gate_verify/stack.py up gate-reader
python3 scripts/conversation_gate_verify/stack.py drive gate-reader scripts/conversation_gate_verify/reader.mjs
python3 scripts/conversation_gate_verify/stack.py down gate-reader
```

- `web-turn.mjs`는 실제 전송 버튼으로 정책이 꺼진 대화와 켜진 대화를 각각 실행한다. 같은 입력과 모델에서 PostgreSQL 큐·제목·이벤트·체크포인트, SSE 델타, 커서 재개, 브라우저 새로고침, 입력·출력 토큰을 대조한다. 브라우저의 첫 본문 표시와 완료 시점은 전송 클릭부터 측정한다. 서버의 첫 콘텐츠 토큰 시간은 사용량 이벤트에서 읽는다.
- `faults.mjs`는 입력이 커밋된 뒤 응답을 유실시키고 동일 요청 재시도 및 다른 원문 충돌을 확인한다. 필수 검사기를 이용할 수 없는 경우 응답 코드와 신규 저장·모델 호출 횟수도 검사한다.
- `refusal-recovery.mjs`는 개인정보 정책이 입력이나 출력을 차단했을 때와 모델이 안전 거절을 응답했을 때의 안내를 화면에서 확인한다. 세 경우 모두 같은 대화에 ‘안녕’을 보내 정상 응답을 확인하며, 모델의 거절 안내는 새로고침 후에도 확인한다.
- `reader.mjs`는 두 브라우저 세션을 사용한다. 느린 독자가 연결된 동안 회사 정책을 강화하거나 사용자 권한을 회수해 이전 커서, 새 스냅숏과 모델 호출 횟수를 확인한다.
- `midstream.mjs`는 답변의 첫 부분이 보이면 브라우저를 새로고침한다. 워커가 실행 중일 때 맺은 새 SSE 연결과 채팅 화면에서 본문 순서·메시지 ID·토큰·모델 호출 횟수를 대조한다.
- `stale-tab.mjs`는 회사가 보호를 켜기 전에 연 채팅 탭에서 합성 이메일을 전송한다. 서버가 수신하기 전 화면 프레임과 응답 이후 말풍선, 새로고침 결과, 데이터베이스 기록을 확인한다.
- `history.mjs`는 기억 파일이 있는 에이전트와 과거 도구 사용 이력이 있는 대화에서 보호를 켜고 평문으로 후속 질문을 전송한다.
- `GATE_VERIFY_FORMAT=markdown`으로 `web-turn.mjs`를 실행하면 마크다운 제목과 구두점이 포함된 긴 답변을 검증한다. 완료 전 화면에 본문이 추가되는지와 검사 후 최종 답변을 확인한다.
- `admin-observation.mjs`는 회사 설정 화면의 검사기 상태, 유형별 규칙의 변경 전후 미리보기, 관찰 기록과 조회 권한을 검증한다. `GATE_VERIFY_DETECTOR_URL`에 로컬 Schift 검사기의 루프백 주소를 지정하면 같은 정책을 유지한 채 정상·장애·복구 시점의 표시도 대조한다.
- `admin-role-audit.mjs`는 서로 다른 두 회사에서 역할 부여·회수를 수행하고 회사 감사자가 필터로 해당 기록을 찾는지, 조직 관리자와 타 회사 사용자가 조회할 수 있는 범위를 확인한다. 개인 회사 등록이 가능한 멀티테넌트 구성에서 실행한다.
- `korean-prose.mjs`는 공통 검사기로 실제 구성원의 1366px·390px 채팅을 검사한다. “일상을 도와드리는 비서예요”가 보존되고 바로 옆의 합성 이름은 가려지는지 큐, 화면, 이벤트 재생, 새로고침에서 확인한다.
- `strict-member.mjs`는 실제 Schift가 필수인 회사에서 일반 구성원이 이름·전화번호·이메일을 포함한 한 턴을 보낸다. 화면의 제목과 본문, PostgreSQL 기록, 재접속과 새로고침 결과, 실행 프로세스와 모델 호출 횟수를 대조한다. `GATE_VERIFY_ENTRY=fresh`는 회사가 보호를 켠 뒤 탭을 열고, `mounted`는 열린 탭에서 보호 적용 뒤 전송한다. `GATE_VERIFY_REPEAT`로 반복 횟수를 정한다.
- `strict-retry.mjs`는 입력 접수 뒤 워커에서 필수 검사를 실패시킨다. 같은 채팅과 정책에서 검사기를 복구한 뒤 구성원이 ‘다시 시도’를 누르면 새 입력이 한 번 실행되고 기존 영수증의 보호된 본문으로 완료되는지 확인한다.
- `history-read-recovery.mjs`는 열린 탭에서 조회가 일시적으로 503을 받은 뒤 보호된 이력을 복원하는지 확인한다. 권한을 회수한 경우에는 건강한 검사기로 돌아와도 같은 조회와 추가 읽기가 거절되는지 검사한다.
- `doctor`로 실행 환경을 다시 확인할 수 있다. 테스트 실패 시에도 해당 ID의 `down`을 실행한다. API 로컬 실행 경로를 확인할 때는 새 ID로 `up <id> --local`을 사용하고, `drive` 앞에 `GATE_VERIFY_SITE=api`를 지정한다.

실제 한국어 모델을 사용하는 검증에는 `GATE_VERIFY_DETECTOR_URL`을 loopback HTTP 주소로 지정한다. 배포 기본값인 추론 슬롯 2개로 띄운 Schift에 대해 회사 설정을 바꾸는 시나리오를 한 번에 하나씩 실행한다. 예를 들어 워커 스택에서 다음 두 명령을 실행하면 새 탭 세 번, 열린 탭 두 번의 전송을 확인한다.

```sh
GATE_VERIFY_ENTRY=fresh GATE_VERIFY_REPEAT=3 python3 scripts/conversation_gate_verify/stack.py drive gate-turn scripts/conversation_gate_verify/strict-member.mjs
GATE_VERIFY_ENTRY=mounted GATE_VERIFY_REPEAT=2 python3 scripts/conversation_gate_verify/stack.py drive gate-turn scripts/conversation_gate_verify/strict-member.mjs
```

각 실행의 로그와 브라우저 증거, 실행 설정은 `output/e2e-captures/20261202-conversation-gate-phase2/run-state/runs/<id>/`에 있다. 실행 소스 해시 목록은 같은 캡처 루트의 `harness/<id>/backend-source.json`과 `frontend-source.json`에 있다. `down`은 일회용 DB와 프로세스를 정리하고 증거를 남긴다. PostgreSQL 검증기는 지정한 실행에 속한 데이터 디렉터리를 확인하고 읽기 전용 트랜잭션으로 검사한다.
