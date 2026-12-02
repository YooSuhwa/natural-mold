# 웹 대화 PII 브라우저 검증

저장소 루트에서 Node 22, `backend/.venv`, 설치된 프런트엔드 의존성, PostgreSQL 16의 `initdb`와 `pg_ctl`, verify-moldy 스킬이 필요하다. 스킬이 현재 체크아웃에 없으면 `VERIFY_MOLDY_SKILL_DIR`에 스킬 디렉터리의 절대 경로를 지정한다. PostgreSQL 도구 경로는 `VERIFY_PG_BIN`으로 지정할 수 있다.

각 실행은 자체 데이터베이스·API·프런트엔드·Chromium 세션을 사용한다. 기본 실행은 별도 프로세스로 대화 워커 두 개를 띄운다. 서버와 워커는 시작 시 복사한 동일한 백엔드 코드를 사용한다. 설정과 모델은 verify-moldy의 로컬 테스트 계정과 결정적 스트리밍 모델을 사용한다. `up`을 다시 실행할 때는 새 실행 ID를 지정한다.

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
- `reader.mjs`는 두 브라우저 세션을 사용한다. 느린 독자가 연결된 동안 회사 정책을 강화하거나 사용자 권한을 회수해 이전 커서, 새 스냅숏과 모델 호출 횟수를 확인한다.
- `midstream.mjs`는 답변의 첫 부분이 보이면 브라우저를 새로고침한다. 워커가 실행 중일 때 맺은 새 SSE 연결과 채팅 화면에서 본문 순서·메시지 ID·토큰·모델 호출 횟수를 대조한다.
- `stale-tab.mjs`는 회사가 보호를 켜기 전에 연 채팅 탭에서 합성 이메일을 전송한다. 서버가 수신하기 전 화면 프레임과 응답 이후 말풍선, 새로고침 결과, 데이터베이스 기록을 확인한다.
- `history.mjs`는 기억 파일이 있는 에이전트와 과거 도구 사용 이력이 있는 대화에서 보호를 켜고 평문으로 후속 질문을 전송한다.
- `GATE_VERIFY_FORMAT=markdown`으로 `web-turn.mjs`를 실행하면 마크다운 제목과 구두점이 포함된 긴 답변을 검증한다. 완료 전 화면에 본문이 추가되는지와 검사 후 최종 답변을 확인한다.
- `admin-observation.mjs`는 회사 설정 화면의 검사기 상태, 유형별 규칙의 변경 전후 미리보기, 관찰 기록과 조회 권한을 검증한다. `GATE_VERIFY_DETECTOR_URL`에 로컬 Schift 검사기의 루프백 주소를 지정하면 같은 정책을 유지한 채 정상·장애·복구 시점의 표시도 대조한다.
- `doctor`로 실행 환경을 다시 확인할 수 있다. 테스트 실패 시에도 해당 ID의 `down`을 실행한다. API 로컬 실행 경로를 확인할 때는 새 ID로 `up <id> --local`을 사용하고, `drive` 앞에 `GATE_VERIFY_SITE=api`를 지정한다.

각 실행의 로그와 브라우저 증거, 실행 설정은 `output/e2e-captures/20261202-conversation-gate-phase2/run-state/runs/<id>/`에 있다. 실행 소스 해시 목록은 같은 캡처 루트의 `harness/<id>/backend-source.json`과 `frontend-source.json`에 있다. `down`은 일회용 DB와 프로세스를 정리하고 증거를 남긴다. PostgreSQL 검증기는 지정한 실행에 속한 데이터 디렉터리를 확인하고 읽기 전용 트랜잭션으로 검사한다.
