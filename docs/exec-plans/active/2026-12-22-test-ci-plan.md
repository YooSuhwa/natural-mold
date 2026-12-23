# 테스트·CI 개선 계획

2026-12-22 · 기준 [main bdda208d7](https://github.com/YooSuhwa/natural-mold/tree/bdda208d7ee07124f3a0387bdc3921654b344ef6) · 진행 중

PR을 올렸을 때 첫 CI가 통과하는 비율은 35%이고, 통과한 PR도 22분을 기다립니다. 12월에 첫 CI가 실패한 실행 가운데 원인을 나눠 본 245번 중 160번은 제품 결함이 아니라 목록·형식 검사나 간헐 실패(같은 코드가 어떤 때는 통과하고 어떤 때는 실패하는 것) 때문이었습니다. GitHub 설정은 그대로 두고 저장소 코드만 고쳐 이런 실패와 기다리는 시간을 줄입니다. 작업은 28개로 나눠 번호를 붙였고, GitHub PR은 [14개로 묶어](#실행-순서) 올립니다. 이 문서의 "PR 3"은 GitHub 번호가 아니라 작업 번호입니다.

모든 PR이 지킬 원칙입니다.

- 확인하는 내용을 줄여서 빨라지게 하지 않습니다.
- 실패한 테스트를 자동으로 다시 돌려 통과시키지 않습니다.
- 제품 코드의 시간 제한 값을 테스트 때문에 바꾸지 않습니다. 테스트 안에서만 늘립니다.
- "확인 방법"을 마쳐야 완료입니다. 잰 값은 [측정 기록](#측정-기록)에 적습니다.

**묶음**은 CI가 테스트를 나눠 돌리는 단위, **작업자**는 한 잡 안에서 테스트를 동시에 돌리는 프로세스, **집계 잡**은 묶음의 결과를 모아 통과 여부를 정하는 잡입니다. **시험 코드**는 저장소 밖 복사본에서 고쳐 돌려 본 코드입니다. 횟수와 시간은 따로 적지 않으면 2026년 12월 1일부터 22일 오전 10시까지(한국 시간)의 CI 기록입니다.

## 왜 실패하나

첫 CI가 실패한 247번 가운데 실패한 묶음 없이 `backend`나 `backend-postgres`만 실패한 2번을 빼고, 245번을 실패한 잡과 테스트로 나눴습니다.

| 이유 | 횟수 | 비율 |
|---|---|---|
| 목록·형식·타입 검사만 | 103 | 42% |
| 간헐 실패만 | 48 | 20% |
| 위 두 가지가 섞임 | 9 | 4% |
| 제품 동작이 바뀌어 실패 | 32 | 13% |
| 로그에 이유가 없어 나누지 못함 | 53 | 22% |

- 목록 검사는 코드 위치나 API 경로를 적어 둔 목록과 실제 코드를 비교하는 테스트입니다. 단위 테스트에 섞여 있어 보통 10~15분 뒤에야 결과가 나옵니다.
- 실패한 PostgreSQL 잡 72개 전부와 스모크 잡 43개 중 41개는 로그에 이유가 없었습니다.
- 전체 E2E는 하루 한 번 돌고, 21번 중 18번 실패했습니다.
- 간헐 실패는 아래 다섯 가지 공통 원인으로 모입니다. 실패한 테스트만 예외로 처리하면 같은 원인이 다른 테스트에서 다시 나타납니다.

| 간헐 실패의 원인 | 무슨 일이 일어나나 | 고치는 PR |
|---|---|---|
| DB 연결 하나를 모든 세션이 함께 씀(`backend/tests/sqlite_test_engine.py`) | 읽기만 한 세션이 닫히면서 다른 작업이 아직 저장하지 않은 행까지 되돌립니다. 제품은 세션마다 연결을 따로 쓰므로 실제 서비스에서는 생기지 않습니다 | PR 5 |
| 짧은 시간 제한이 느린 CI에서도 그대로임 | 제한을 넘기면 제품은 설계대로 결과를 건너뛰고, 테스트는 결과가 없다고 실패합니다 | PR 6, 7 |
| 체크포인트 저장 순서가 제품과 다름 | 제품은 저장이 끝난 뒤 넘어가지만 일부 테스트는 기다리지 않습니다. 저장이 늦으면 다음 단계가 먼저 와서 거부합니다 | PR 5 |
| 무작위 ID가 우편번호나 전화번호처럼 보임 | 개인정보 보호 기능이 막습니다. UUID 4만 개 중 2.86%가 해당했습니다 | PR 6 |
| 메모리를 정리하느라 테스트가 멈춤 | 파이썬이 객체 수백만 개를 살피는 동안 모든 스레드가 멈추고, 그사이 0.3~3초짜리 제한을 넘깁니다. CI에서 재 보니 한 번에 최대 5초까지 걸렸고, 단위 테스트가 이 때문에 실패하는 순간도 잡았습니다 | PR 5 |

## 왜 오래 걸리나

PR 시간은 가장 늦게 끝나는 잡이 정합니다. "지금"은 12월 18일 이후 통과한 실행의 중앙값이고, "개선 뒤"는 로컬에서 줄어든 비율을 여기에 적용한 추정입니다.

| 잡 | 지금 | 개선 뒤 |
|---|---|---|
| PR 전체 | 21.9분 | 12~14분 |
| 단위 테스트(가장 느린 묶음) | 19.8분 | 8~11분 |
| PostgreSQL(가장 느린 묶음) | 19.2분 | 7~9분 |
| 프론트엔드 | 12.0분 | 3.5~4.6분 |
| PR 스모크 E2E | 6.8분 | 그대로 |

- 단위 테스트는 테스트가 끝날 때마다 테이블 242개를 한 문장씩 비우는 데 전체 시간의 22%를 씁니다. 묶음마다 전체 테스트를 불러온 뒤 자기 몫만 고릅니다.
- PostgreSQL 테스트는 묶음마다 200~245개를 한 줄로 돌려 러너의 CPU 4개 중 1개만 씁니다.
- 프론트엔드는 검사, 테스트, 빌드가 잡 하나에서 차례로 돕니다.

시험 코드로 잰 값입니다. GitHub 러너에서는 아직 돌려 보지 않았습니다.

| 대상 | 지금 | 고친 뒤 |
|---|---|---|
| 단위 1번 묶음 5,789개, macOS | 11분 44초 | 5분 21초 |
| 단위 1번 묶음 5,789개, 리눅스 컨테이너(CPU 4개) | 11분 48초 | 4분 59초 |
| PostgreSQL 3번 묶음 200개, macOS | 12분 52초 | 4분 36초 |
| 프론트엔드 파일 648개, macOS | 4분 42초 | 2분 58초 |

## 목표와 재는 방법

| 지표 | 지금 | 목표 | 재는 방법 |
|---|---|---|---|
| PR 첫 CI 통과율 | 35%(11월 30일부터 389번 중 137번) | 65%, 다음 75% | CI 워크플로의 PR 실행마다 첫 시도만 봅니다. 집계 잡이 아닌 잡이 하나라도 실패하면 실패입니다. 집계 잡만 실패했으면 취소된 잡이 없을 때만 실패로 셉니다. 실패한 잡 없이 취소된 실행은 뺍니다. 다시 돌려 통과한 것은 실패입니다 |
| 같은 코드를 main에서 다시 돌렸을 때 실패율 | 25%(11월 30일부터 59번 중 15번) | 5% 미만 | CI를 통과한 PR과 파일이 완전히 같은 main 실행만 위와 같은 방법으로 셉니다. PR의 CI가 main 실행보다 늦게 끝난 것도 넣습니다. 보고서에서는 최근 4주로 봅니다 |
| 통과한 PR의 CI 시간 | 21.9분(12월 18일부터 27번) | 14분 이하 | 첫 시도에 통과한 PR 실행이 만들어진 때부터 마지막 잡이 끝날 때까지의 중앙값 |
| 첫 실패가 보일 때까지 | 12.9분(12월 18일부터 31번). 12월 전체는 6.4분(246번) | 목록·형식 4분, 제품 테스트 8분 | 실행이 시작된 때부터 집계 잡을 뺀 첫 실패 잡이 끝날 때까지의 중앙값 |
| 이유를 로그에서 볼 수 있는 실패 | PostgreSQL 0%, 스모크 5% | 100% | 실패한 잡마다 테스트 이름과 오류 첫 줄이 로그에 있는지 셉니다. 테스트가 시작되기 전에 멈춘 실패는 오류 코드가 있으면 됩니다 |
| 전체 E2E | 21번 중 3번 통과 | 2주 연속 통과 | 야간 실행의 결과 |
| 백엔드 커버리지 하한 | 80.21%(CI 표시 86.73%, 제대로 재면 약 91%) | 실제 값에서 0.5%p 아래 | 측정 방식을 바꾼 뒤 다시 재고 자동으로 올립니다(PR 20) |

첫 통과율은 간헐 실패를 모두 없애면 48%, push 전 검사까지 넣으면 65~68%가 될 것으로 봅니다. 12월 이후의 실패 기록에 대입한 추정입니다.

## 정한 것

2026년 12월 22일까지 정한 내용입니다.

| 정한 것 | 내용 | PR |
|---|---|---|
| 끝난 계획의 증빙 도구를 지웁니다 | CI, 훅, `package.json`이 직접 부르지 않습니다. 남은 연결 9곳을 먼저 끊고 지웁니다. 기록은 git에 남습니다 | PR 27, 28 |
| 실제 모델에서 드러난 제품 문제를 고칩니다 | 잘린 도구 호출을 실행하지 않고, 도구 지정이 무시되면 다시 요청하고, 온도를 받지 않는 모델에서는 설정을 숨깁니다 | PR 26 |
| main의 CI나 전체 E2E가 실패하면 GitHub 이슈를 자동으로 엽니다 | 이슈 하나를 계속 갱신하고 다시 통과하면 닫습니다. 실패한 잡 이름과 주소만 적습니다 | PR 4 |
| 커버리지 하한을 자동으로 올립니다 | 올리기만 합니다. 새 값을 올린 브랜치로 사람이 PR을 엽니다 | PR 20 |

## 측정 기록

PR을 병합할 때 실제로 잰 값을 적습니다. 효과가 예상보다 작으면 다음 PR로 넘어가기 전에 원인을 적습니다.

| PR | GitHub | 잰 값 | 계획과 달라진 점 |
|---|---|---|---|
| 1 | [#643](https://github.com/YooSuhwa/natural-mold/pull/643) | 일부러 어긴 설정 55가지를 모두 잡고, 단계 이름을 모두 바꾸거나 단위 묶음을 5개로 늘려도 통과합니다. 고치기 전인 12월에는 취소된 실행 230번 중 227번에 빨간 집계 잡이 남았고, 그중 103번은 실패한 잡이 없었습니다. 고친 뒤 이 PR에서 push를 연달아 두 번 해 보니, 취소된 실행의 집계 잡 두 개는 빨간 실패가 아니라 취소로 끝났습니다 | 실제 모델 E2E(`live-e2e.yml`)도 검증을 통과한 폴더만 올리게 고쳤습니다. 이 PR의 CI에서 난 간헐 실패 두 건(`test_memory_recall_chat_outage.py`, `test_tool_connection_wait_cleanup_plan_pg.py`)은 뒤의 PR을 기다리지 않고 고쳤습니다 |
| 2 | [#646](https://github.com/YooSuhwa/natural-mold/pull/646) | 타입, 단위, PostgreSQL, 스모크를 일부러 한 번씩 실패시킨 CI에서 네 이유가 모두 로그와 실행 화면에 나왔습니다. 단위 묶음 두 개가 아직 돌고 있을 때 `scripts/ci-failures.sh`로도 볼 수 있었고, DB 접속 주소는 가려졌습니다. 그 뒤 CI에서 PostgreSQL 묶음 세 개를 재 보니 이벤트 루프가 200ms 넘게 멈춘 횟수는 묶음마다 99~141번이었습니다. 테스트 안에서는 69~105번이고 가장 긴 것은 7.2초였습니다. 메모리 정리로 멈춘 횟수는 67~81번이고, 테스트 안에서는 34~40번에 가장 긴 것이 3.6초였습니다. 테스트를 수집하는 데는 47~49초가 걸렸습니다 | `nightly-e2e.yml`은 같은 실행기를 써서 고치지 않아도 됐습니다. 글자를 가리고 첫 오류를 알리는 일은 `scripts/ci_failure_output.py` 한 곳에 모았습니다. 이벤트 루프는 타이머 대신 콜백 하나가 도는 시간으로 잽니다. 타이머를 두면 루프가 자꾸 깨어나 알림을 놓치는 결함을 가리기 때문입니다. 대신 루프가 쉬는 동안 다른 스레드 때문에 멈춘 시간은 재지 못합니다 |
| 3 | [#649](https://github.com/YooSuhwa/natural-mold/pull/649) | 이름에 `password`나 `cookie`가 들어간 테스트를 실제 PostgreSQL 컨테이너에서 돌렸습니다. 고치기 전에는 모두 통과하고도 검사 단계가 실패로 바꿨고, 고친 뒤에는 통과합니다. 이번 실행에서 만든 비밀번호가 테스트 이름에 들어가면 고치기 전에는 결과 파일에 그대로 남았고, 고친 뒤에는 파일을 만들지 않고 실패합니다. 검사에 걸리면 `secret_material: connection_address in ci-postgres.json`처럼 규칙과 파일 이름이 나옵니다. 되살린 결함 76가지 중 75가지를 테스트가 잡고, 나머지 하나는 이 작업이 약속한 동작이 아닙니다. 단위 테스트 전체를 pytest로 바로 돌린 뒤 `backend/data`에 남는 파일은 1,951개에서 0개가 됐습니다 | E2E에서는 결과 파일의 테스트 이름 항목만 단어 검사에서 뺐습니다. 함께 올리는 로그에는 그대로 적용하므로, 제목에 `password: 값`처럼 적은 브라우저 테스트는 여전히 막힙니다. 지금은 그런 제목이 없습니다. PostgreSQL 결과에서는 `postgres://` 주소도 새로 막습니다. 임시 폴더는 pytest가 돌 때만 만듭니다. 기억 평가 스크립트도 `conftest.py`를 불러오기 때문입니다. 없는 이미지를 실제로 내려받아 성공하는 경우는 가짜 Docker로만 확인했습니다 |
| 4 | [#652](https://github.com/YooSuhwa/natural-mold/pull/652) | 기획서에 적은 기간을 그대로 넣으면 첫 통과율 389번 중 137번, main 재실행 실패 59번 중 15번, 통과한 PR의 CI 시간 21.9분, 첫 실패까지 12.9분과 6.4분이 똑같이 나옵니다. 검토에서 따로 짠 코드로 원본 기록을 다시 세어도 같았습니다. 12월 17일부터 23일까지는 86번 중 42번(49%)이 첫 CI에 통과했고, 통과한 PR은 20.7분 걸렸습니다. 병합 스크립트는 실제 PR 세 개에서 확인했습니다. 이미 병합한 PR, 체크가 없는 PR, 아직 도는 PR에서 모두 멈추고 통과하지 않은 체크와 주소를 보여 줬습니다. 알림은 지난 main 실행을 100번씩 차례로 넣어 봤습니다. 실패가 이어지는 동안 이슈가 하나만 열려 있고, 통과하면 닫혔습니다. 세 스크립트의 결함 59가지를 하나씩 되살려 테스트가 모두 잡는 것도 확인했습니다 | 필수 체크 목록은 지금 체크아웃한 브랜치가 아니라 `main`에 있는 `required-ci.json`에서 읽습니다. 브랜치에서 목록을 줄여도 조건이 느슨해지지 않습니다. 병합은 사용자가 하고, 에이전트는 명령을 알려 주기만 한다고 `AGENTS.md`에 적었습니다. GitHub은 제한 시간을 넘긴 잡을 실패가 아니라 취소로 끝냅니다. 그러면 멈춰 버린 야간 실행에는 이슈가 생기지 않으므로, 야간 E2E 단계에 잡보다 10분 짧은 80분 제한을 따로 두고 이 간격을 규칙으로 확인합니다. 어디서 멈췄는지 남기는 일은 22번에 넣었습니다. 이슈를 만들고 닫는 동작과 실제 병합은 가짜 GitHub으로만 확인했습니다. 알림은 기본 브랜치에 들어간 뒤에만 돌기 때문입니다 |
| 5 | [#647](https://github.com/YooSuhwa/natural-mold/pull/647) | CI에서 단위 묶음 네 개를 두 번 돌려 고치기 전과 비교했습니다. 러너마다 다른 속도를 감안하면 테스트 시간이 묶음마다 15~30% 줄었고, 쓰기 잠금 경고는 한 건도 없었습니다. 로컬에서 테스트 434개를 돌리면 준비와 정리 시간이 테스트당 173ms에서 55ms로 줄었습니다. 간헐 실패가 있었던 파일 10개(테스트 96개)에서 파일별 예외 처리를 끄고 SQL마다 6ms를 더하면, 고치기 전에는 17개가 실패하고 고친 뒤에는 0~2개가 실패합니다. 남은 실패는 짧은 시간 제한 때문입니다. SQL마다 25ms를 더한 35개도 같은 이유로 고치기 전후 모두 17개가 실패합니다. 공통 코드의 결함 14가지를 하나씩 되살려 새 테스트가 모두 잡는 것도 확인했습니다. 메모리 정리를 테스트 사이로 옮기자, CI의 PostgreSQL 묶음에서 테스트 도중 200ms 넘게 걸린 정리가 묶음마다 31~40번(최대 4.1초)에서 0번이 됐습니다. 체크포인트 저장마다 50ms를 더하면 저장 순서가 제품과 다르던 테스트 83개 중 46개가 실패했는데, 고친 뒤에는 모두 통과합니다. 스레드와 SQL을 무작위로 늦추면 교대 테스트가 40번 중 6번 실패했는데, 쓰기 차례를 기다리는 시간을 늘린 뒤에는 40번 모두 통과합니다. 같은 방식으로 단위 테스트 전체를 되풀이해 돌리며 고쳤고, 마지막에 돌린 17,938개에서는 새로 실패한 테스트가 없었습니다 | 파일 하나를 비워 쓰지 않고 테스트마다 빈 파일을 복사합니다. 이 방법이 더 빠르고 코드도 적습니다. 이 PR의 CI에서 디자인 화면 검사가 1.5초 제한에 걸려 실패해 그 제한을 기본값으로 늘렸습니다. 단위 묶음 3은 개인정보 검사가 제품의 2초 제한을 넘겨 두 번 실패했습니다. 처음에는 실패한 테스트의 제한만 늘렸는데 다른 테스트가 같은 이유로 실패했습니다. CI에서 임시 측정을 열 번 돌려, 검사 도중 메모리 정리가 겹치면 2초를 넘긴다는 것을 확인했습니다. 고치기 전 엔진에서도 정리 한 번에 최대 5초가 걸렸으므로 이 PR에서 새로 생긴 문제는 아닙니다. PR 7에서 하려던 메모리 정리를 이 PR로 당기고, 검사 제한은 모든 테스트에서 함께 늘렸습니다. 묶음 1은 `test_team_takeover.py`가 스스로 건 12초 제한이 CI에서 모자라 한 번 실패했습니다. 단위 테스트 전체에서 시간 제한 382곳을 얼마나 쓰는지 재 보니, 계산이 오래 걸려 빠듯한 곳은 `test_team_takeover.py`와 `test_team_split.py`에 몰려 있어 두 파일의 제한을 함께 늘렸습니다. 그 뒤 묶음 1이 `test_room_clock_checkpoint.py`에서 한 번 더 실패했습니다. 이 테스트는 제품과 달리 체크포인트 저장이 끝나기를 기다리지 않아서, 개인정보 검사가 60ms만 늦어도 실패합니다. 이 PR 이전 코드도 똑같이 실패합니다. PR 6에서 하려던 일을 이 PR로 당겨, 같은 방식으로 실패할 수 있는 테스트 파일 17개를 모두 고쳤습니다. 단위 테스트 전체를 일부러 느리게 여러 번 돌려 보니 순서에 기대는 곳이 다섯 가지 더 나와 함께 고쳤습니다. 이미 끝난 실행을 찾는 곳, 두 작업이 같은 번호를 저장하려다 부딪히는 곳, 다음 메시지가 작업으로 바뀌기 전에 확인을 끝내는 곳, 답장을 10초까지만 기다리는 곳, 테스트가 부른 복구와 백그라운드 복구가 겹치는 곳입니다. 번호가 부딪히지 않게 넣은 잠금이 처음에는 5초만 기다려, 지연이 심하면 차례를 얻지 못하고 실패하는 것도 이때 드러나 60초로 늘렸습니다 |
| 6 | [#649](https://github.com/YooSuhwa/natural-mold/pull/649) | 간헐 실패가 있었던 테스트에 SQL마다 6ms를 더한 96개와 25ms를 더한 35개가 모두 통과합니다. PR 5까지만 들어간 코드에서는 6ms에서 최대 2개, 25ms에서 17개가 실패했습니다. 제품의 짧은 제한에 걸리던 테스트에 2.4초 멈춤을 넣어도 다섯 번 모두 통과합니다. 제품의 제한을 없애면 그 제한을 확인하는 테스트 11개가 실패합니다. 배율을 두 배로 더 올려 단위 테스트 전체 24,659개를 돌렸을 때, 이 Mac에서 원래 실패하던 34개를 빼면 두 개가 실패했습니다. 하나는 3초 제한이 60초가 되면서 테스트의 5초 지연보다 길어진 것이라 실제 배율에서는 통과하고, 다른 하나는 시험 환경이 `ps` 실행을 막은 탓입니다 | `real_deadlines` 표시는 9개가 아니라 6개에만 달았습니다. 표시를 달면 그 테스트의 DB 작업 제한까지 짧아져, 느린 환경에서 오히려 실패하기 때문입니다. 대신 `test_memory_recall_shadow.py`의 제한 확인 하나가 0.9초에서 8.2초로 느려졌습니다. 제한을 늘리면 결함을 놓치는 테스트 5개와 여유가 없어지는 테스트 3개를 검토에서 찾아 함께 고쳤습니다. 0.2초마다 저장하는 동작을 네 가지 방법으로 망가뜨리면 이 5개가 모두 실패합니다. 대화 전체 검사에 걸린 8초는 제품이 시계와 직접 비교하는 값이라 배율이 닿지 않아 그대로입니다 |
| 7 | [#649](https://github.com/YooSuhwa/natural-mold/pull/649) | 이벤트 루프를 2.4초 멈추면 고치기 전에는 CI에서 실패했던 테스트 5개가 모두 실패하고, 고친 뒤에는 모두 통과합니다. 실제 PostgreSQL에서 묶음 네 개(테스트 912개)도 모두 통과했습니다. 작업 임대 테스트는 잡 종류 10개 가운데 9개가 3초쯤에서 0.3초로 줄었고, 전에는 놓치던 결함(DB가 답하기 전에 임대를 연장하는 것)도 잡습니다. PR 5의 마지막 CI에서 테스트 도중 이벤트 루프가 200ms 넘게 멈춘 횟수는 묶음마다 58~92번, 가장 긴 것은 8.6초이고 메모리 정리 때문에 멈춘 것은 없었습니다. 로컬에서 테스트별로 재 보니 오래 멈춘 곳은 대부분 테스트 안에서 DB를 새로 만들어 마이그레이션하는 동안(최대 15.8초)이나 앱을 조립하는 동안(최대 1.3초)이었습니다 | 짧은 대기가 카드에 적은 곳 말고도 31개 파일에 더 있어 함께 늘렸습니다. `test_prepared_checkpoint_pg.py`는 원인이 이미 고쳐져 있어 그대로입니다. 남은 객체 대신 남은 메모리 블록을 셉니다. 객체를 세면 묶음마다 8~11초가 더 걸리는데, 블록은 0.03초면 되고 파일의 순위도 거의 같습니다. 병합한 뒤 독립 검토에서 2.4초와 8.6초 멈춤을 다른 순간에도 넣어 보니 아직 실패할 수 있는 테스트가 더 나와, 파일 14개를 [#652](https://github.com/YooSuhwa/natural-mold/pull/652)에서 함께 고쳤습니다. 예를 들어 연결이 끊기는 테스트는 90번 중 22번 실패하다가 93번 모두 통과합니다. 실제 시간이 지나야 끝나는 작업 임대는 10초가 아니라 15초로 늘렸고, 앱을 불러오는 자식 프로세스는 120초까지 기다립니다. 다른 프로세스의 연결 확인을 자기 것으로 착각하는 결함을 61번 중 25번 놓치던 테스트도 이제 모두 잡습니다 |
| 8 | [#652](https://github.com/YooSuhwa/natural-mold/pull/652) | 연결을 공유하는 엔진, `sleep(1)`, 1초 제한, `sync` 없는 그래프를 실제 테스트 파일에 하나씩 넣으면 모두 막히고, 파일과 줄 번호, 이유, 대신 쓸 방법이 나옵니다. 검사는 4초쯤 걸리고 push 훅과 `guards` 잡에서 돕니다. 격리 목록은 실제 PostgreSQL 묶음 하나와 단위 묶음에서 준비 단계 실패, 본문 실패, 통과, 인자 하나만 격리한 경우로 확인했습니다. 모두 실행을 막지 않고 이유와 주소가 로그에 나왔습니다. 만료된 항목과 건너뛴 테스트는 그대로 막습니다. 제품의 SQLite 분기 두 곳을 지운 뒤 PostgreSQL 테스트 912개가 모두 통과했습니다. 검토에서 그 자리의 작업자 확인을 통째로 빼 봐도 실패하는 테스트가 없어, 다섯 개가 실패하도록 테스트를 고쳤습니다 | 연결 공유, PostgreSQL 테스트의 10초보다 짧은 제한, `sync` 없는 그래프는 한 곳도 허용하지 않습니다. 그러려고 카드에 없던 테스트 파일 31개를 함께 고쳤습니다. 조건 없이 자는 `sleep` 83곳과 짧은 제한 2곳은 파일별 개수로 적어 두고 늘어나는 것만 막습니다. 제한을 함수의 기본값이나 인자로 넘기면 찾지 못합니다. `sync` 검사는 순서를 확인하는 저장기를 쓰는 파일만 봅니다. 모델 응답 녹화본을 쓰는 방법은 녹화본이 생기는 PR 25에서 `AGENTS.md`에 넣습니다 |
| 10 | [#648](https://github.com/YooSuhwa/natural-mold/pull/648) | 훅을 켠 임시 클론과 워크트리에서 실제로 push했습니다. 훅 경로가 `.husky/_`인 기존 클론, 절대 경로가 적힌 워크트리, 예전 브랜치에서 설치해 공용 설정이 `.husky/_`로 돌아간 클론에서 모두 검사에 걸리는 push와 잘못된 커밋 제목을 막았습니다. 패키지가 없는 워크트리에서는 안내를 내고 커밋을 멈췄고, 검사 파일이 없는 오래된 브랜치는 알리기만 하고 push했습니다. Git 저장소가 아닌 폴더에서 `bun install`을 하고 git이 없는 컨테이너에서 프론트엔드 이미지의 `base` 단계를 빌드해도 실패하지 않았습니다 | 훅이 돌지 않는 경우가 하나 남습니다. 예전 브랜치에서 `bun install`을 해 공용 설정이 `.husky/_`로 돌아간 뒤 새 워크트리를 만들면, 그 안에는 `.husky/_`가 없습니다. `scripts/worktree-setup.sh`를 한 번 실행하면 다시 돕니다 |
| 11 | [#648](https://github.com/YooSuhwa/natural-mold/pull/648) | `guards.txt`는 62줄, 테스트 3,280개입니다. CI의 `guards` 잡은 2분 15초 만에 끝났고, 로컬에서 작업자 4개로 돌리면 95초 걸립니다. 12월에 첫 시도가 실패한 실행 245번을 기록으로 다시 세어 보니, 목록과 정적 검사 때문에만 실패한 것이 92번이고 새 훅은 그중 81번(88%)을 push 전에 막습니다. 임시 클론에서 실제로 push했을 때는 문서만 고치면 2초 걸렸습니다. `main`을 합친 뒤에는 `main`에서 온 파일 70개를 빼고 그 브랜치가 바꾼 파일만 검사해 27초 걸렸습니다. 테스트 파일을 많이 고친 이 PR을 push할 때는 정적 검사 7가지와 관련 테스트 881개에 4분 걸렸습니다. `bun run check`는 18가지를 모두 돌려 2분 12초 걸렸습니다. 훅의 결함 14가지를 하나씩 되살려 새 테스트가 모두 잡는 것도 확인했습니다 | 빠져 있던 검사를 더하니 목록이 처음 생각한 47개 항목보다 커졌습니다. 접근성 검사는 약 40초가 걸려 push 훅에서는 빼고 CI와 `bun run check`에서 돌립니다. 주석과 문서 검사는 몇 초면 끝나므로 무엇이 바뀌든 돌립니다. 막지 못한 11번은 마이그레이션 순서나 새 경로 목록처럼 바뀐 파일의 이름으로는 찾을 수 없는 테스트와 접근성, 전체 타입 검사입니다. 전체 타입 검사 한 번을 빼면 모두 `bun run check`에서 잡힙니다 |
| 12 | [#652](https://github.com/YooSuhwa/natural-mold/pull/652) | 파일 하나를 돌리면 준비부터 검사까지 1분 남짓 걸립니다. CI에서 묶음 하나는 9~16분입니다. 파일 하나, 파일 두 개, 인자가 있는 테스트 하나, 파일과 테스트를 섞은 것을 실제 컨테이너에서 돌려 모두 통과하고 결과 검사도 통과했습니다. 통합 테스트 912개의 이름과 246개 파일을 모두 넣어도 빠짐없이 찾습니다. 없는 파일, 저장소 밖 경로, 폴더, 단위 테스트 파일, 이름이 틀린 테스트를 포함해 14가지는 Docker를 부르기 전에 이유를 한국어로 알리고 멈춥니다. 돌리는 중에 Ctrl+C를 누르면 5초쯤 뒤에 컨테이너까지 지우고 끝납니다. 되살린 결함도 모두 잡습니다 | `all`은 고치지 않았습니다. 묶음 네 개의 테스트 시간을 더하면 45분이라 제한 30분 안에 끝나지 않으므로, 전체는 네 묶음으로 돌리도록 안내를 바꿨습니다. 고른 테스트에는 격리 목록을 적용하지 않습니다. 격리한 테스트를 고치는 사람이 실패를 볼 수 있어야 하기 때문입니다. 한 컴퓨터에서 여러 개를 함께 돌리는 일이 늘 것이라, 그때 나던 실패 두 가지도 고쳤습니다. 다른 실행이나 그 실행이 잠깐 띄운 컨테이너가 같은 순간에 끝나면 테스트가 모두 통과하고도 정리 실패로 나오던 것과, 새 워크트리에서 함께 시작하면 결과 폴더를 만들다 멈추던 것입니다 |
| 13 | [#648](https://github.com/YooSuhwa/natural-mold/pull/648) | 결함 23가지를 하나씩 넣어 모두 실패하는 것을 확인했습니다. 경로 삭제, 권한 정책 없는 경로, 스킬 경로의 정책 종류 변경, 마이그레이션 없는 알림·승인 종류, 지운 열과 문서, 필수가 된 인자 등입니다. 열, 선택 인자, 문서를 새로 더하기만 한 세 가지는 통과합니다. 새 경로와 방 코드를 더하면 `check`가 실패하고, `update`가 새 항목을 코드에서 이웃한 줄 옆에 `REVIEW`로 넣으며, 판단을 적어야 통과합니다. 코드를 되돌리고 다시 갱신하면 처음과 바이트까지 같습니다. 바뀐 것이 없으면 `update`는 아무 파일도 고치지 않고 31초 만에 끝납니다. 권한 조건 기준 목록은 78줄에서 35줄로 줄었습니다 | `check`는 비교를 새로 만들지 않고 CI의 테스트 세 개를 그대로 돌리므로 로컬과 CI의 판정이 어긋나지 않습니다. 방 코드 위치 목록이 백엔드와 프론트엔드로 나뉘어 있어 `update`가 고치는 파일은 네 개입니다. 스킬 경로는 72줄을 모두 적지 않고 경로 모양 다섯 가지와 정책 종류를 적었습니다. API 키로 부르는 경로를 앱에 등록된 경로와 비교하게 바꾸자 시험에서 빠져 있던 `GET /v1/runs/{run_id}`가 드러나 함께 시험합니다. 캐시하면 안 되는 경로 목록(`PROTECTED_ROUTES`)에서 줄을 지우는 것은 개수 비교로만 알 수 있었으므로, 이제 PR의 차이에서 확인해야 합니다 |

## 실행 순서

1, 2, 5번은 GitHub PR을 하나씩 따로 올렸습니다. 요청을 받고 나서 마지막 CI가 통과할 때까지 평균 7시간이 걸렸고, 그중 약 80%는 PR을 연 뒤 CI를 기다리고 고친 시간이었습니다. 남은 25개도 하나씩 올리면 이 시간이 25번 듭니다. 그래서 고치는 파일과 목적이 가까운 것끼리 모아 GitHub PR 11개로 올립니다. 커밋은 번호별로 나눠, 되돌릴 때도 번호 단위로 할 수 있게 합니다.

| 차례 | GitHub PR 하나로 올릴 번호 | 하는 일 | 먼저 병합해야 하는 번호 |
|---|---|---|---|
| 1차 | 3, 6, 7 | 간헐 실패 마무리 | |
| 1차 | 10, 11, 13 | 목록·형식 검사를 push 전으로 당기기 | |
| 2차 | 4, 8, 12 | 간헐 실패가 다시 들어오지 않게 막고, 병합 조건을 스크립트로 확인하기 | 3, 6, 7 |
| 2차 | 18, 19 | 프론트엔드 테스트 시간 줄이기 | |
| 3차 | 14, 15 | 단위 테스트 시간 줄이기 | 3, 6, 7, 10, 11, 13 |
| 3차 | 16, 17 | PostgreSQL 테스트 시간 줄이기 | 3, 4, 6, 7, 8, 12 |
| 그다음 | 21, 22, 23 | E2E를 제때 돌리기 | 4, 8, 12 |
| 그다음 | 24, 25 | 실제 모델 테스트 | |
| 그다음 | 26 | 제품 보강 | 24, 25 |
| 그다음 | 9, 20 | 야간 실행과 커버리지 하한 | 4, 8, 12, 14, 15, 18, 19 |
| 마지막 | 27, 28 | 끝난 도구 정리 | 나머지 모두 |

- 러너를 기다리지 않도록 GitHub PR은 한 번에 두 개까지만 함께 진행합니다.
- CI가 통과하면 바로 병합합니다. 그 뒤에 더 찾은 문제는 다음 GitHub PR에 넣습니다.

여러 PR이 함께 고치는 파일은 이렇게 합칩니다.

- `.github/workflows/ci.yml`은 잡마다 구역이 나뉘어 있습니다. 나중에 병합하는 쪽이 main을 합칩니다.
- 새 잡은 필수 체크의 `needs`에 넣습니다. 넣지 않을 잡은 `backend/tests/test_quality_ci_governance.py`의 `OUTSIDE_REQUIRED_CHECKS`에 이름을 적습니다.
- `backend/tests/rooms/test_source_inventory.py`는 PR 13을 먼저 병합합니다.
- `scripts/run_coverage_gate.py`와 `backend/tests/test_coverage_gate_workers.py`는 PR 18을 먼저 병합하면 충돌이 적습니다.

## 새 테스트를 쓸 때

확인할 내용마다 가장 싸고 믿을 만한 곳을 고릅니다.

| 어디서 | 확인할 것 | 두지 않을 것 |
|---|---|---|
| 정적 검사와 목록 검사 | 타입, 형식, 권한과 코드 구조의 규칙 | 파일이나 경로의 개수 |
| 단위(SQLite, Vitest) | 업무 규칙, 입력 검사, 화면 상태 | 잠금, 동시 실행, 시간 간격 |
| 통합(PostgreSQL) | 잠금, 행 단위 보안, 마이그레이션, 프로세스가 죽은 뒤의 복구 | 단위 테스트가 이미 확인한 업무 규칙 |
| E2E(가짜 모델) | 사용자가 처음부터 끝까지 해내야 하는 흐름 | 화면 요소 하나하나의 상태 |
| 모델 응답 녹화본 | 스트리밍 조각, 도구 호출, 오류 응답의 형식 | 답변 문장 |
| 실제 모델 | 녹화로 확인할 수 없는 연결, 답변 품질의 성공률 | PR 통과 여부 |

- 시간이 아니라 조건을 기다립니다. `sleep`이나 1~3초짜리 제한을 새로 쓰지 않습니다.
- 단위 테스트에서는 `asyncio.timeout` 같은 제한이 저절로 길어집니다. 제품 코드의 제한은 10배, 테스트 코드의 제한은 5배이고 60초를 넘지 않습니다. 그래서 제한만으로 "곧 일어난다"를 확인할 수 없습니다. 늦게 일어나게 하는 쪽의 간격을 60초로 미뤄 두고 확인합니다. 제한을 실제 시간과 비교해야 하면 `real_deadlines` 표시를 답니다.
- LangGraph 그래프를 직접 돌릴 때는 제품처럼 `durability="sync"`로 실행합니다. 기본값은 체크포인트 저장이 끝나기 전에 다음 단계로 넘어갑니다.
- 동시에 도는 세션이 같은 행을 두고 다투는 단위 테스트는 `concurrent_sqlite_sessions`를 요청합니다. 요청하지 않으면 SQLite가 `FOR UPDATE`를 무시합니다.
- 필요한 데이터는 테스트가 직접 만듭니다. 다른 테스트의 순서나 남은 데이터에 기대지 않습니다.
- 사용자나 호출하는 쪽이 볼 수 있는 결과를 확인합니다. 파일 개수, 호출 횟수, 전체 목록을 그대로 비교하지 않습니다.
- 실패 메시지만 보고 고칠 수 있게 씁니다. 고치는 명령이 있으면 함께 적습니다.
- 막으려는 결함을 한 번 되살려 테스트가 실패하는지 확인합니다.

## PR별 작업

### 1단계. CI 결과를 읽을 수 있고 믿을 수 있게

가장 먼저 병합합니다. 이 단계가 끝나면 뒤의 PR이 실패했을 때 이유를 바로 볼 수 있습니다.

#### PR 1. CI 설정을 글자 그대로 비교하는 테스트를 규칙 검사로 바꾸기

크기 중간 · 이 문서와 함께 구현

예전 테스트는 워크플로의 단계 이름, 순서, 묶음 수까지 글자 그대로 비교했습니다. 뒤의 PR 대부분이 워크플로를 고치므로 먼저 바꿨습니다.

- `backend/tests/test_quality_ci_governance.py`가 모든 워크플로를 읽어 아래 약속을 확인합니다. 단계 이름과 위치, 묶음 수는 보지 않습니다.
  - 워크플로는 저장소를 읽기만 하고 `pull_request_target`을 쓰지 않습니다.
  - 실제 모델 E2E는 손으로만 시작하고, 비밀값은 쓰는 단계 하나에서만 읽습니다.
  - E2E 결과물은 비밀값 제거와 정리 검증을 통과한 뒤에만 올립니다. 올릴 파일이 없으면 실패합니다.
  - 검사의 실패를 `continue-on-error`, `|| true`, `|| echo`, `| tee`로 숨기지 않습니다.
  - `ci.yml`의 모든 잡은 필수 체크 7개 중 하나이거나 그 잡의 `needs`에 들어 있습니다. 집계 잡은 `needs`의 잡마다 결과가 `success`인지 확인합니다. `office`만 예외이고 PR 18에서 연결합니다.
  - 재시도해야 통과한 테스트는 실패로 칩니다.
  - 모든 잡에 시간 제한이 있습니다.
  - 커버리지 검사는 전체 git 기록에서 돌고, 묶음 결과는 합쳐서 확인합니다. 실패한 PostgreSQL 잡은 정리 확인을, 실패한 가짜 모델 E2E 잡은 정리 확인과 결과물을 남깁니다. 야간 E2E는 WebKit을 포함해 정해 둔 대상을 모두 돌립니다.
- 약속마다 일부러 어긴 설정을 `DEFECTS`에 모아 두었습니다. 검사가 그 설정을 놓치면 테스트가 실패합니다. 약속을 더하거나 고칠 때는 `DEFECTS`도 함께 고칩니다.
- 모든 잡에 `timeout-minutes`를, 워크플로에 `permissions: contents: read`를 넣었습니다.
- 집계 잡의 조건을 `always()`에서 `!cancelled()`로 바꿨습니다. 다음 push로 취소된 실행에 빨간 집계 잡이 남지 않습니다.
- 이미 끝난 PR #300용 예외를 지웠고, 곧 지울 `scripts/project-gates.json`은 더 읽지 않습니다.

**되돌리기** 파일 단위로 되돌릴 수 있습니다.

#### PR 2. 실패한 테스트 이름과 이유를 로그에 남기기

크기 큼 · PR 1 뒤

12월에 실패한 잡 113개의 로그에는 이유가 없었습니다. PostgreSQL은 72개 전부, 스모크는 43개 중 41개입니다. 단위 테스트는 요약에 실패 목록이 빠져 있습니다.

- 단위 테스트: 요약 옵션 `-rsxX`를 `-rfEsxX`로 바꾸고, 테스트가 실패하는 순간 `FAILED 테스트이름`을 출력합니다. 두 번 나오지 않게 xdist의 주 프로세스에서만 출력합니다.
- PostgreSQL: 지금 실행기가 버리는 pytest 출력에서 실패 부분을 남깁니다. 비밀번호, 접속 주소, 토큰 모양의 글자는 가립니다. 실행기 오류는 `RunnerError` 대신 정해 둔 오류 코드(예: `alembic_head_count`)로 남기고, 준비·마이그레이션·수집·실행 시간도 출력합니다. 72개 중 12개는 테스트 이름조차 없었으니 이 경우에도 이유가 나와야 합니다.
- E2E: 비밀값 검사를 통과한 결과에서 파일과 줄, 제목, 오류 첫 줄을 출력합니다. 일부만 실행하고 실패했을 때도 결과물을 올릴 수 있게 검증 규칙을 고칩니다. 이 규칙은 커밋을 따로 나눕니다.
- 타입·형식 검사: 개수만이 아니라 저장소 기준 경로와 줄 번호를 출력합니다. 경로를 출력하지 못하게 막아 둔 기존 테스트 두 파일도 함께 고칩니다.
- 모든 출력은 실패한 단계 안에서 합니다. 출력만 하는 단계를 따로 만들면 그 단계는 성공으로 끝나 `--log-failed`에 나오지 않습니다. 첫 오류는 `::error`와 `GITHUB_STEP_SUMMARY`에도 남겨 실행 화면에서 바로 보이게 합니다.
- 단위 묶음을 합치는 단계는 맞지 않을 때 빠진 이름과 겹친 이름을 출력합니다. 12월 14일에는 모든 테스트가 통과하고도 이 단계에서 실패했는데 이유를 알 수 없었습니다.
- PostgreSQL 실행에서 200ms를 넘는 메모리 정리와 이벤트 루프 지연을 결과 파일에 기록합니다. PR 5와 7이 효과가 있는지 판단할 기준입니다.
- `scripts/ci-failures.sh PR번호`를 만들어 끝난 잡의 오류를 바로 보여 줍니다. `gh run view --log-failed`는 실행 전체가 끝나야 되지만, `gh api`로 잡 하나의 로그를 받는 것은 실행 중에도 됩니다.

**확인 방법**

- 시험 PR에서 단위, PostgreSQL, 스모크, 타입을 하나씩 일부러 깨뜨리고, 실행이 끝나기 전에 `ci-failures.sh`로 네 이유가 모두 보이는지 확인합니다.
- 비밀번호, 쿠키, 접속 주소 모양의 글자가 로그에 나오지 않는지 확인하는 기존 테스트를 유지하고 PostgreSQL 출력에도 추가합니다.

**효과** 실패 원인을 추측하지 않고 고칠 수 있습니다. 브라우저의 실행 화면에서는 실패한 순간 이름이 보이고, 명령줄에서는 그 잡이 끝나면 바로 볼 수 있습니다.

**되돌리기** 출력만 바꾸므로 되돌려도 판정에는 영향이 없습니다. E2E 검증 규칙은 따로 되돌립니다.

**고칠 파일** `scripts/run_coverage_gate.py`, `backend/tests/unit_shard_plugin.py`, `scripts/combine_backend_coverage.py`, `scripts/postgres_test_runner.py`, `scripts/postgres_runner_runtime.py`, `scripts/postgres_failure_diagnostics.py`, `scripts/postgres_progress_receipt.py`, `backend/tests/postgres_execution_plugin.py`, `scripts/check-isolation-cleanup.py`, `scripts/e2e_cleanup_outcome.py`, `scripts/print_e2e_failures.py` (새 파일), `scripts/ci-failures.sh` (새 파일), `backend/scripts/check_changed_python_types.py`, `backend/scripts/check_changed_python_format.py`, `.github/workflows/ci.yml`, `.github/workflows/nightly-e2e.yml`, `backend/tests/test_changed_python_quality.py`, `backend/tests/test_changed_python_files.py`, `backend/tests/test_postgres_failure_diagnostics.py`, `backend/tests/test_postgres_timeout_progress.py`, `backend/tests/test_postgres_runner_lifecycle.py`, `backend/tests/test_isolation_cleanup.py`, `backend/tests/test_e2e_cleanup_checker.py`

#### PR 3. 테스트가 다 통과했는데 실패로 바꾸는 검사 고치기

크기 중간 · PR 2 뒤

테스트가 전부 통과했는데 결과 파일을 검사하는 뒤 단계가 잡을 실패로 바꾼 일이 12월에 6번 있었습니다. 여섯 번 모두 다른 잡도 함께 실패했으므로 이 PR만으로 초록이 되지는 않지만, 엉뚱한 곳을 보게 만드는 실패입니다.

- `PASSWORD`, `authorization` 같은 단어 검사는 테스트 이름이 들어가는 항목에 적용하지 않습니다. 선택한 테스트, 실행한 테스트, 끝난 테스트, 돌고 있던 테스트, 시간 기록, 실패 기록이 모두 해당합니다.
- 이번 실행에서 만든 비밀번호는 그 값을 아는 실행기가 파일을 쓰기 직전에 찾습니다. 나중에 따로 도는 검사기는 값을 모르므로 접속 주소 모양만 찾습니다.
- 검사기에 따로 적어 둔 스모크 파일 목록을 지웁니다. Playwright 설정이 이미 같은 목록을 정합니다.
- 비밀값 검사에 걸리면 파일 이름과 걸린 규칙 이름을 출력합니다. 내용은 출력하지 않습니다.
- 테스트가 만드는 파일을 모두 임시 폴더로 보냅니다. CI의 실행기는 `MOLDY_TEST_RUN_ROOT`를 정해 주지만, 로컬에서 pytest를 바로 부르면 개발용 폴더인 `backend/data`에 쌓입니다. push 전 검사도 이렇게 부릅니다. 이 값이 없으면 `conftest.py`가 앱을 불러오기 전에 임시 폴더를 만들어 넣고, 끝날 때 지웁니다. 폴더 이름은 실행기와 똑같이 `.moldy-test-run.`으로 시작해야 합니다. 커버리지 실행기가 이름을 확인하기 때문입니다. 지금은 `test_private_skill_scope.py`의 폴더 설정이 전체 실행에서 그 뒤의 테스트 21,686개에까지 번져 일부가 가려져 있으므로, 이 설정은 필요한 테스트에만 적용되게 좁힙니다.
- DB 이미지가 없으면 `docker run` 전에 `docker pull`로 따로 받고, 실패하면 세 번까지 시도합니다. 지금은 이미지를 내려받는 시간까지 60초 제한에 포함됩니다.

**확인 방법**

- 이름에 `password`가 들어간 테스트를 모든 항목에 넣어 통과하고, `postgresql://` 주소나 실제 비밀번호가 들어간 결과는 거부되는지 확인합니다.
- 내려받기가 두 번 실패하고 세 번째에 성공하는 경우를 흉내 내 확인합니다.
- 단위 테스트 전체를 pytest로 바로 돌린 뒤 `backend/data`에 새 파일이 없는지 봅니다. 시험 코드에서는 하나도 생기지 않았습니다.

**효과** 6번 중 4번의 원인이 사라지고, 나머지 2번은 다음에 이유가 보입니다. 이미지를 내려받지 못한 것이 원인인지는 아직 확인하지 못했습니다.

**되돌리기** 검사 규칙만 되돌리면 됩니다.

**고칠 파일** `backend/tests/conftest.py`, `backend/tests/authz/test_private_skill_scope.py`, `scripts/postgres_cleanup_checker.py`, `scripts/postgres_manifest_io.py`, `scripts/postgres_runner_runtime.py`, `scripts/postgres_test_runner.py`, `scripts/check-isolation-cleanup.py`, `scripts/e2e_cleanup_checker.py`, `scripts/e2e_cleanup_contract.py`, `scripts/e2e_cleanup_export.py`, `scripts/e2e_cleanup_outcome.py`, `scripts/e2e_runner_runtime.py`, `scripts/e2e_test_runner.py`, `scripts/print_e2e_failures.py`, 이 스크립트들의 테스트 10개

#### PR 4. 주간 보고서와 병합 확인 스크립트 만들기

크기 중간 · PR 1 뒤

필수 체크를 GitHub에서 강제하기 전까지는 병합 조건을 스크립트로 확인하고, main의 실패를 이슈로 알립니다. 나아지고 있는지도 같은 기준의 숫자로 봅니다.

- `ci_flake_report.py`가 네 숫자를 계산합니다. PR 첫 실행 통과율, 통과한 PR이 걸린 시간, 첫 실패가 보일 때까지 걸린 시간, main에서 같은 코드를 다시 돌렸을 때의 실패율입니다. 계산 규칙은 [목표와 재는 방법](#목표와-재는-방법)에 적은 그대로 씁니다. 묶음 잡이 없던 예전 실행에서는 `backend`와 `backend-postgres`를 보통 잡으로 셉니다. 브랜치별 통과율과 잡이 시작을 기다린 시간도 함께 냅니다.
- `merge-when-green.sh PR번호`는 `main`에 있는 `.github/rulesets/required-ci.json`의 7개 체크가 PR의 마지막 커밋에서 모두 통과했을 때만 `gh pr merge`를 실행합니다. main보다 뒤처져 있으면 알려 줍니다. 사용자가 이 명령으로 병합하도록 `AGENTS.md`와 `CONTRIBUTING.md`에 적습니다. 에이전트는 병합하지 않고 이 명령을 알려 줍니다.
- `ci-watch.yml`은 main의 CI나 야간 E2E가 실패하면 이슈 하나에 실패한 잡과 주소를 모아 적고, 다시 통과하면 닫습니다. main 실행만 대상으로 하고, 이 워크플로에만 `issues: write`를 줍니다. `test_quality_ci_governance.py`의 권한 규칙(`workflows_only_read_the_repository`)에 예외로 적습니다. 멈춰 버린 야간 실행도 알릴 수 있게, 야간 E2E 단계의 제한을 잡의 제한보다 짧게 둡니다.

**확인 방법**

- [목표와 재는 방법](#목표와-재는-방법)의 "지금" 칸에 적은 기간으로 각각 돌려 그 숫자가 그대로 나오는지 맞춰 봅니다. 첫 통과율은 389번 중 137번, main 재실행은 59번 중 15번 실패, 첫 실패까지는 12.9분과 6.4분입니다.
- 실패한 PR과 아직 도는 PR에서 병합 스크립트가 멈추는지 확인합니다.
- 실패한 실행으로 이슈가 하나만 생기고, 통과하면 닫히는지 확인합니다.

**효과** 빨간 PR이 모르게 병합되는 일이 줄고, 뒤 PR의 효과를 같은 기준으로 비교할 수 있습니다.

**되돌리기** 커밋을 되돌리면 됩니다. 다른 검사에는 영향이 없습니다.

**고칠 파일** `scripts/ci_flake_report.py` (새 파일), `scripts/merge-when-green.sh` (새 파일), `scripts/ci_watch.py` (새 파일), `.github/workflows/ci-watch.yml` (새 파일), `.github/workflows/nightly-e2e.yml`, `backend/tests/test_ci_flake_report.py` (새 파일), `backend/tests/test_merge_when_green.py` (새 파일), `backend/tests/test_ci_watch.py` (새 파일), `backend/tests/test_quality_ci_governance.py`, `AGENTS.md`, `CONTRIBUTING.md`

### 2단계. 간헐 실패 없애기

main이 이유 없이 빨개지는 일을 멈추는 단계입니다. 여기까지만 해도 효과가 가장 큽니다.

#### PR 5. 단위 테스트의 DB 연결을 세션마다 나누기

크기 큼 · 바로 시작 가능

간헐 실패의 가장 큰 원인입니다. 모든 세션이 연결 하나를 같이 써서, 한 세션이 되돌리면 다른 세션이 쓴 내용까지 사라집니다. 아직 예외 처리를 하지 않은 테스트가 적어도 300개(파일 83개) 남아 있습니다.

- 테스트마다 빈 DB 파일을 새로 복사해 쓰고, 세션마다 연결을 따로 맺습니다. 복사할 원본은 작업자마다 한 번만 만듭니다. WAL 방식이라 한 세션이 쓰는 동안에도 다른 세션이 읽을 수 있고, 쓰기 잠금은 5초까지 기다립니다. 연결을 닫을 때는 저장하지 않은 쓰기를 먼저 되돌립니다. 그러지 않으면 도중에 취소된 세션이 잠금을 계속 쥐고 있어 다음 쓰기가 막힙니다.
- 파일 하나를 계속 비워 쓰는 방법보다 새로 복사하는 쪽이 빠르고 단순합니다. 테이블 242개를 비우는 코드와 변경 여부를 확인하는 코드가 필요 없고, 테스트가 만든 트리거도 파일과 함께 사라집니다. 늦게 끝난 작업은 자기 테스트의 파일에 쓰므로 다음 테스트로 넘어오지 않습니다.
- 파일은 테스트가 끝날 때가 아니라 다음 테스트가 시작할 때 바꿉니다. 응답만 확인하고 끝나는 테스트에서는 백그라운드 실행이 쓰기 도중인 채로 남기도 합니다. 다음 테스트가 시작할 때는 앞 테스트의 이벤트 루프가 이미 닫혀 있어, 늦게 맺은 연결까지 모두 버릴 수 있습니다.
- 다른 세션이 볼 수 있게 커밋해야 하는데 빠뜨린 테스트 13개 파일을 고칩니다. 대부분 `await db.commit()` 한 줄입니다.
- 사용 한도 알림을 다른 세션으로 보내는 테스트 3개는 SQLite가 쓰기를 하나씩만 받기 때문에 5초를 기다리다 알림을 포기합니다. 이 3개에서는 알림 보내기를 가짜 함수로 바꿉니다. 알림 내용은 `test_h06_alerts.py`와 PostgreSQL 테스트가 확인합니다.
- 취소된 연결은 한 번만 닫습니다. SQLAlchemy가 같은 연결을 두 번 닫을 때가 있는데, aiosqlite는 두 번째 요청에 답하지 않아 테스트가 끝나지 않습니다([aiosqlite#403](https://github.com/omnilib/aiosqlite/issues/403)). 지금 이 문제에 걸리는 테스트는 없습니다. 쓰기 잠금을 기다리다 취소되는 테스트가 새로 생기면 걸릴 수 있어 미리 막습니다.
- 세이브포인트를 열 때는 트랜잭션을 먼저 시작합니다. 그러지 않으면 SQLite는 세이브포인트를 끝낼 때 커밋까지 해 버려, 바깥 트랜잭션을 되돌려도 행이 남습니다. PostgreSQL에서는 남지 않습니다.
- 채팅 실행이 다른 곳에서 멈춘 것을 알아채는지 보는 테스트(`test_stream_retry_authority.py`)는 0.25초마다 도는 취소 확인이 먼저 끼어들면 실패합니다. 연결을 나누면 커밋이 느릴 때 더 잘 끼어들므로, 이 파일에서는 그 간격을 60초로 늘립니다.
- 메모리 정리는 테스트 사이에만 합니다. 파이썬이 객체 전체를 살피는 정리는 CI에서 최대 5초가 걸리고, 그동안 모든 스레드가 멈춥니다. 저절로 시작되지 않게 기준값을 높이고, 새 테스트를 시작할 때 쌓인 양을 보고 정리합니다. 한 번 살아남은 객체는 다음부터 살피지 않습니다(`gc.freeze`). `conftest.py`에서 불러오므로 PostgreSQL 테스트에도 함께 적용됩니다.
- 개인정보 검사의 2초 제한은 그 제한을 확인하는 테스트에서만 그대로 씁니다. 나머지 테스트에서는 60초로 늘립니다. 메모리 정리 말고도 러너가 잠깐 느려지면 제한을 넘길 수 있기 때문입니다. 탐지기 설정을 읽는 곳은 제품에 15초 제한이 따로 있어 그보다 길어지지 않습니다.
- 팀 작업 테스트 두 파일(`test_team_takeover.py`, `test_team_split.py`)이 스스로 건 제한 12~30초를 60~120초로 늘립니다. 멈춘 테스트를 끊으려고 둔 제한인데, 로컬에서도 12초 중 5초, 30초 중 13초를 써서 CI에서는 모자랄 수 있습니다. 답장이 저장되기를 0.02초마다 500번까지만 확인하던 반복문(`test_team_reply_barrier.py`)도 5,000번으로 늘립니다. 다른 테스트의 제한은 PR 6에서 다룹니다.
- 체크포인트 저장을 기다리지 않던 테스트를 제품과 같은 순서로 돌립니다. 제품은 저장 순서를 확인하는 저장기를 쓸 때 늘 `durability="sync"`로 실행해, 저장이 끝난 뒤에 다음 단계로 넘어갑니다. 테스트 17개 파일은 LangGraph의 기본값을 그대로 썼습니다. 그래서 저장이 늦으면 저장기가 다음 쓰기를 거부하거나, 아직 저장되지 않은 내용을 읽었습니다. 그래프를 만들거나 실행하는 곳에 `sync`를 지정합니다. 제품 코드는 고치지 않습니다.
- 시작하자마자 거부되는 실행은 `start_conversation_run`이 돌아오기 전에 끝날 수 있습니다. 세션마다 연결을 나누면 서로 기다리지 않기 때문입니다. 실행이 아직 돌고 있어야만 통과하던 세 곳은 이미 끝난 실행도 받아들이게 고칩니다.
- 대기 중인 다음 메시지를 워커가 이어받는지 보는 테스트(`test_conversation_run_jobs.py`)는 두 번째 작업이 돌 때까지 기다립니다. 제품은 앞 실행을 끝낸 뒤에 다음 메시지를 작업으로 만들므로, 그 사이에 확인을 끝내면 작업이 하나뿐입니다.
- 방 작업의 진행 상황 테스트(`test_room_progress_projection.py`)에서는 백그라운드 복구를 멈춥니다. 실행 내용이 저장될 때마다 백그라운드에서도 같은 복구를 하므로, 테스트가 직접 부른 복구와 같은 위치를 저장하려다 부딪힐 수 있습니다. 제품은 이 충돌을 로그에 남기고 넘어갑니다. 같은 도우미를 쓰는 옆 테스트 파일은 이미 멈춰 두었는데 이 파일에는 빠져 있었습니다.
- 여러 세션이 같은 행을 두고 다투는 테스트에서는 `FOR UPDATE`가 쓰기 잠금을 잡게 합니다. SQLite는 `FOR UPDATE`를 무시하므로, 두 작업이 동시에 가장 큰 번호를 읽고 같은 번호를 저장하려다 한쪽이 실패할 수 있습니다. PostgreSQL에서는 행 잠금이 막아 줍니다. 모든 테스트에 적용하면 서로 다른 행을 쓰는 세션까지 막혀 28개가 실패합니다. 그래서 동시에 도는 세션이 필요하다고 표시한(`concurrent_sqlite_sessions`) 테스트에만 적용합니다. 이 테스트에서는 차례를 5초가 아니라 60초까지 기다립니다. SQLite는 기다린 순서대로 차례를 주지 않아서, 다른 세션이 번갈아 쓰면 5초 안에 차례가 오지 않을 수 있습니다.
- 잠금을 끝내 얻지 못한 SQL은 테스트 이름과 함께 경고로 남깁니다. 제품이 먼저 포기해 오류를 받지 못한 때에도 남도록 연결의 스레드에서 알립니다. PostgreSQL에서는 기다릴 일이 없는 제품 코드도 SQLite에서는 기다릴 수 있고, 제품이 다시 시도해 정상으로 끝나기도 하므로 실패로 처리하지는 않습니다.
- 평가 스크립트 3개도 같은 DB를 쓰므로 `_clear_database`의 이름과 호출 방식은 그대로 둡니다. 스키마를 미리 만들던 `_ensure_schema`는 필요 없어져 지웁니다.

**확인 방법**

- 네 묶음을 바꾸기 전과 후로 돌려 결과와 걸린 시간을 비교합니다. 잠금을 5초씩 기다리는 테스트는 통과하기 때문에 결과만 봐서는 드러나지 않습니다. `conftest.py`의 준비 코드는 PostgreSQL 테스트에도 적용되므로 PostgreSQL 네 묶음도 함께 비교합니다. 시험 코드에서는 910개가 모두 통과했습니다.
- 공통 코드의 테스트를 함께 넣습니다. 세션 분리, 도중에 취소된 세션, 잠금을 기다리다 취소된 세션, 세이브포인트, 행 잠금, 잠금을 얻지 못했을 때의 경고, 앞 테스트가 남긴 행과 끝나지 않은 쓰기를 확인합니다. 결함을 하나씩 되살려 이 테스트가 모두 잡는지 봅니다. 메모리 정리가 테스트 도중에 시작되지 않는지도 따로 확인합니다.
- SQL마다 6ms를 더해 간헐 실패가 있었던 파일 10개(테스트 96개)를 돌립니다. 짧은 시간 제한 때문에 남는 1~2개는 PR 6에서 없앱니다.
- 개인정보 검사 하나를 일부러 2.3초 멈춰, CI에서 실패한 테스트를 돌립니다. 고치기 전에는 모두 실패하고 고친 뒤에는 모두 통과합니다.
- 체크포인트 저장마다 50ms를 더해 저장 순서를 고친 17개 파일의 테스트 83개를 돌립니다. 고치기 전에는 46개가 실패하고 고친 뒤에는 모두 통과합니다. 같은 조건으로 단위 테스트 전체를 돌려, 저장 순서 때문에 실패하는 테스트가 더 없는지도 봅니다.
- 스레드와 SQL을 무작위로 늦춘 채 단위 테스트 전체를 돌리고, 무작위 값을 바꿔 되풀이합니다. 평소에 통과하던 테스트가 실패하면 순서에 기대는 곳이므로 고칩니다.

**효과** 다른 세션 때문에 생기는 실패가 대부분 없어집니다. 파일별 예외 처리를 끄고 SQL마다 6ms를 더한 실험에서는 96개 중 18개였던 실패가 1개로 줄었습니다. 비우는 시간도 함께 줄어듭니다.

**되돌리기** 엔진 파일과 `conftest.py`를 되돌리면 됩니다. 추가한 커밋 줄은 남겨도 문제없습니다.

**고칠 파일** `backend/tests/sqlite_test_engine.py`, `backend/tests/conftest.py`, `backend/tests/authz/test_h04_reconcile_runs.py`, `backend/tests/authz/test_prepared_child_controls.py`, `backend/tests/authz/test_private_metadata_actor.py`, `backend/tests/rooms/test_room_resource_connections.py`, `backend/tests/test_ag_ui_mixed_root_approval_decisions_http.py`, `backend/tests/test_ag_ui_native_prompt_recovery.py`, `backend/tests/test_agent_memory_settings.py`, `backend/tests/test_audit_integration.py`, `backend/tests/test_guardrail_events.py`, `backend/tests/test_marketplace_publish.py`, `backend/tests/test_memory_vectors.py`, `backend/tests/test_moldy_history.py`, `backend/tests/test_workflow_runs.py`, `backend/tests/authz/test_h06_trigger_quota.py`, `backend/tests/authz/test_h06_run_gate.py`, `backend/tests/authz/test_stream_retry_authority.py`, `backend/tests/test_moldy_main_prompt.py`, `backend/tests/test_conversation_gate_contract.py`, `backend/tests/rooms/test_room_question_checkpoints.py`, `backend/tests/test_team_takeover.py`, `backend/tests/test_team_split.py`, `backend/tests/test_team_reply_barrier.py`, `backend/tests/test_conversation_run_jobs.py`, `backend/tests/test_cancel_deferred.py`, `backend/tests/rooms/test_room_clock_checkpoint.py`, `backend/tests/rooms/test_room_native_connection_support.py`, `backend/tests/rooms/test_room_control_provider.py`, `backend/tests/rooms/test_room_model_choices.py`, `backend/tests/rooms/test_room_model_questions.py`, `backend/tests/rooms/test_room_progress_projection.py`, `backend/tests/agent_runtime/test_delegated_child_checkpoint.py`, `backend/tests/authz/test_child_parent_instruction_isolation.py`, `backend/tests/authz/test_lease_checkpoint_installed_graph.py`, `backend/tests/authz/test_lease_checkpoint_resume.py`, `backend/tests/test_chat_steer_runtime.py`, `backend/tests/test_conversation_queue_checkpoint_handoff.py`, `backend/tests/authz/prepared_entry_testkit.py`, `backend/tests/test_conversation_gate_worker_errors.py`, `backend/tests/test_conversation_run_output_fence.py`, `backend/tests/test_moldy_recipient.py`, `backend/tests/authz/h06_support.py`, `backend/tests/authz/test_organization_archive_concurrency.py`, `backend/tests/job_wait_helpers.py`, `backend/tests/test_agent_api_stream_jobs.py`, `backend/tests/test_committed_follow.py`, `backend/tests/test_conversations_router.py`, `backend/tests/test_memory_recall_prepared_shadow.py`, `backend/tests/test_migration_m20.py`, `backend/tests/test_skill_bindings.py`, `backend/tests/test_skills_api_regression.py`, `backend/tests/test_spend_writer.py`, `backend/tests/test_sqlite_test_engine.py` (새 파일), `backend/tests/garbage_collection.py` (새 파일), `backend/tests/test_garbage_collection.py` (새 파일), `backend/evals/memory_recall/run.py`, `backend/evals/memory_recall/independent.py`, `backend/evals/memory_writes/run.py`, `backend/app/services/agent_execution_lifecycle.py` (설명만), `frontend/e2e/helpers/design-baseline.ts`, `README.md`, `README_KO.md`, `docs/design-docs/adr-032-verification-isolation.md`

#### PR 6. 시간 제한과 무작위 ID를 테스트 환경에 맞추기

크기 중간 · PR 3, 5 뒤

DB 연결만 나누면 느린 환경에서 35개 중 17개가 여전히 실패했습니다. 이 PR까지 들어가야 0개가 됩니다.

- `asyncio.timeout`, `timeout_at`, `wait_for`와 `anyio.fail_after`, `move_on_after`를 감싸 제품 코드가 건 제한은 10배, 테스트 코드가 건 제한은 5배로 늘립니다. 도중에 제한을 다시 잡는 코드(`reschedule`)에도 같은 배율을 씁니다. 앱을 불러오기 전에 바꿔야 함수를 이름으로 가져다 쓰는 코드에도 적용됩니다.
- 제품의 `asyncio.wait`와 `Event.wait`는 늘리지 않습니다. 주기적으로 확인하는 데 쓰는 코드라 늘리면 오히려 8개가 더 실패했습니다. 같은 `conftest.py`를 쓰는 PostgreSQL 실행에서는 이 파일을 불러오지 않습니다.
- 테스트 코드가 `asyncio.wait`에 직접 건 제한도 같은 배율로 늘립니다. PR 5의 CI에서 이런 12초 제한 하나가 모자라 실패했습니다. 늘린 제한은 60초를 넘지 않게 합니다. 더 길어지면 멈춘 테스트를 300초에 끊는 제한에 가까워집니다. 처음부터 60초가 넘는 제한은 그대로 둡니다.
- 스레드나 프로세스를 기다리는 `threading.Event.wait` 같은 제한에는 배율이 닿지 않습니다. 성공을 기다리면서 5초 이하로 건 곳만 30초로 직접 늘립니다.
- PR 5가 `conftest.py`에 넣은 개인정보 검사 60초와 그 전부터 있던 권한 알림 60초는 배율이 들어가면 필요 없으므로 지웁니다.
- 제한을 다른 실제 시간과 비교하는 테스트에는 `real_deadlines` 표시를 달아 배율을 끕니다. 표시를 달면 그 테스트가 쓰는 DB 작업의 제한까지 짧아지므로 꼭 필요한 6개에만 답니다. 나머지는 확인할 제한의 값만 작게 두고 표시 없이 돌립니다.
- "곧 일어난다"를 짧은 제한으로 확인하던 테스트 5개는 제한이 늘어나면 결함을 놓칩니다. 0.2초마다 저장하는지 보는 테스트가 5초를 기다리면, 평소의 2초 저장만으로도 통과하기 때문입니다. 이런 테스트에서는 평소의 저장 간격을 60초로 미룹니다.
- 단위 테스트에서만 `uuid4`를 테스트 이름으로 시드해 같은 테스트는 늘 같은 ID를 씁니다. 숫자가 다섯 자리 이상 이어지는 ID는 건너뜁니다. 개인정보 검사가 우편번호나 전화번호로 착각하기 때문입니다. 알려진 실패는 이미 고쳤고, 이것은 새 테스트에서 다시 생기지 않게 하는 장치입니다. 그런 ID가 제품에서 문제가 되는지는 PR 9의 야간 실행이 따로 확인합니다. ID가 늘 같으면 앞선 실행이 남긴 파일과 이름이 겹치므로, 파일을 임시 폴더로 보내는 PR 3이 먼저 들어가야 합니다. 시험 코드에서 이 순서를 지키지 않자 두 번째 실행부터 테스트 1개가 실패했습니다.
- 기억 검색 전체에 걸린 제한은 사라져도 실패하는 단위 테스트가 없습니다. 지금 테스트는 시간 초과 예외를 직접 던지기만 합니다. 실제로 끝나지 않는 검색으로 바꿔 제한이 끊는지 확인합니다.
- `pytest-timeout`으로 300초 넘게 멈춘 테스트를 끊습니다. 늘린 제한보다 길어야 합니다. 스레드가 멈춘 경우는 끊지 못하므로, 900초 뒤에 스택을 출력하는 지금 설정도 그대로 둡니다.

**확인 방법**

- 단위 테스트 전체의 결과를 바꾸기 전과 비교합니다. 배율을 두 배로 더 올려서도 돌려, 제한이 길어지면 실패하는 테스트가 있는지 봅니다.
- SQL마다 25ms를 더한 35개와 6ms를 더한 96개에서 실패가 없는지 확인합니다.
- 제품의 제한을 하나씩 없애고, 제한을 확인하는 테스트가 실패하는지 봅니다.
- 0.2초마다 저장하는 동작을 일부러 2초로 늦추고, "곧 일어난다"를 확인하는 테스트가 실패하는지 봅니다.

**효과** CI가 느려질 때마다 나타나던 시간 초과가 거의 나타나지 않게 됩니다.

**되돌리기** 픽스처를 지우면 됩니다. 제품의 제한 값은 건드리지 않습니다.

**고칠 파일** `backend/tests/time_limits.py` (새 파일), `backend/tests/test_time_limits.py` (새 파일), `backend/tests/conftest.py`, `backend/tests/test_model_test.py`, `backend/tests/test_conversation_gate_contract.py`, `backend/tests/test_conversation_gate_history_budget.py`, `backend/tests/test_conversation_gate_korean_detector.py`, `backend/tests/test_conversions.py`, `backend/tests/test_goal_sandbox_runner.py`, `backend/tests/test_legacy_stream_journal_gap.py`, `backend/tests/test_scheduler_dispatch.py`, `backend/tests/test_sqlite_test_engine.py`, `backend/tests/test_agent_lifecycle_run_cancellation.py`, `backend/tests/test_moldy_main_prompt.py`, `backend/tests/test_memory_recall.py`, `backend/tests/agent_runtime/test_ag_ui_journal_scope.py`, `backend/tests/agent_runtime/test_mcp_runtime_cache.py`, `backend/tests/agent_runtime/test_protocol_journal_flush_interval.py`, `backend/tests/external/test_object_store_s3.py`, `backend/tests/rooms/test_room_timeline_stream.py`, `backend/pyproject.toml`, `backend/uv.lock`

#### PR 7. PostgreSQL 테스트의 짧은 제한 고치기

크기 중간 · PR 2 뒤

12월의 PostgreSQL 간헐 실패는 대부분 0.3~3초짜리 제한을 넘긴 것이었습니다. 원인으로 본 메모리 정리는 PR 5에서 테스트 사이로 옮겼습니다. 그 뒤에도 CI에서는 테스트 도중에 이벤트 루프가 묶음마다 58~92번, 최대 8.6초씩 멈춥니다. 대부분 테스트 안에서 DB를 새로 만들거나 앱을 조립하는 시간입니다. 그래서 이 PR에서는 제한을 그보다 길게 고칩니다.

- 제품 제한 두 개를 PostgreSQL 실행 전체에서 길게 잡습니다. 한도 알림은 2초에서 30초로, 기억 검색은 0.3초에서 10초로 바꿉니다. 한도 알림이 제한을 넘기는 경우를 확인하는 테스트가 없어 새로 만듭니다. PR 6이 `conftest.py`에서 지우는 권한 알림 60초와 개인정보 검사 60초도 여기로 옮깁니다. PR 6의 배율은 단위 테스트에만 들어가기 때문입니다.
- 테스트가 직접 건 제한도 두 곳 고칩니다. 방 공유 확인은 1초에서 30초로 늘립니다. 작업 임대(3초)는 잡 종류 하나만 실제 시간(임대와 대기 모두 15초)으로 확인하고, 나머지 아홉은 이벤트 루프의 시계를 앞으로 돌려 기다리지 않고 확인합니다.
- 그 밖에 0.5~8초로 건 대기는 대부분 30초로 늘립니다. 알림이 와서 깨어나는지 보는 대기는 15초로 합니다. 30초마다 하는 연결 확인이 대신 깨우면 알림이 사라져도 통과하기 때문입니다.
- 작업자가 쓰는 연결 풀로 상태를 확인하던 테스트는 소유자 연결로 확인합니다.
- 테스트 파일이 끝날 때마다 쓰고 있는 메모리가 얼마나 늘었는지 재서, 가장 많이 늘린 파일 다섯 개를 로그에 출력합니다. 메모리가 계속 쌓이는 원인을 찾는 데 씁니다. 가장 오래 멈춘 테스트 다섯 개의 이름도 함께 출력합니다.

**확인 방법**

- PR 2의 기록에서 이벤트 루프가 오래 멈춘 테스트를 찾아 제한이 충분한지 봅니다.
- CI에서 실패했던 테스트 6개를 2.4초 멈춤을 넣고 다시 돌립니다. 지금 코드에서는 CI에서 실패한 5개가 모두 실패했습니다.

**효과** PR 5와 합쳐 12월에 반복된 PostgreSQL 간헐 실패 대부분이 없어질 것으로 봅니다.

**되돌리기** 늘린 제한은 파일마다 따로 되돌릴 수 있습니다.

**고칠 파일** `backend/tests/postgres_execution_plugin.py`, `backend/tests/test_postgres_execution_progress.py`, `backend/tests/test_postgres_failure_diagnostics.py`, `scripts/postgres_test_runner.py`, `backend/tests/integration/`의 테스트 28개, `backend/tests/authz/`의 PostgreSQL 테스트 8개

#### PR 8. 간헐 실패가 다시 들어오지 않게 막기

크기 중간 · PR 6, 7 뒤

간헐 실패의 78%는 테스트를 처음 쓸 때 이미 들어 있었다는 연구가 있습니다. 병합하기 전에 막아야 합니다.

- 옛 방식이 돌아오면 실패하는 테스트를 하나 둡니다. 공유 연결 엔진, 새 `sleep`, 손으로 적은 짧은 제한, 저장 순서를 확인하는 저장기를 `sync` 없이 쓰는 그래프가 지금보다 늘어나면 실패합니다.
- 연결 하나를 함께 쓰던 때의 우회 코드를 지웁니다. 단위 테스트에서만 제품과 다른 길로 가는 `conversation_continuation_gate.py`와 `web_changes.py`의 SQLite 분기, 세션을 연결 하나에 묶는 `test_f08_trigger_blocked.py`의 `_fire`와 `test_child_followup_runtime.py`의 `scoped_session`입니다. PR 5의 엔진에서 모두 지워 보니 관련 테스트가 그대로 통과했습니다.
- 당장 고치기 어려운 테스트는 격리 목록에 이유, 이슈나 PR 주소, 만료일(최대 14일)을 적습니다. 최대 10개이고 격리한 테스트도 계속 돌려 결과를 남깁니다. 만료 3일 전부터 경고하고, 만료되면 그 테스트가 다시 병합을 막습니다. 이 목록을 고치지 않은 PR은 만료 때문에 실패하지 않습니다.
- [새 테스트를 쓸 때](#새-테스트를-쓸-때)의 규칙을 `AGENTS.md`에 옮겨 적습니다. 에이전트가 새 테스트를 쓸 때 가장 먼저 읽는 파일입니다.

**확인 방법**

- 연결을 공유하는 테스트와 `sleep(1)`을 일부러 추가해 막히는지 봅니다.
- 만료된 항목과 11번째 항목을 넣어 정한 대로 동작하는지 테스트합니다.

**효과** 같은 원인의 실패가 새 테스트에 다시 들어오지 않습니다.

**되돌리기** 막는 검사와 격리 목록은 커밋이 따로라 하나씩 되돌릴 수 있습니다.

**고칠 파일** `backend/tests/test_flaky_patterns.py` (새 파일), `backend/tests/quarantine.toml` (새 파일), `backend/tests/quarantine.py` (새 파일), `backend/tests/test_quarantine.py` (새 파일), `backend/tests/guards.txt`, `backend/tests/conftest.py`, `backend/tests/unit_shard_plugin.py`, `backend/tests/postgres_execution_plugin.py`, `scripts/postgres_test_runner.py`, `backend/app/services/conversation_continuation_gate.py`, `backend/app/conversation_gate/web_changes.py`, `backend/tests/authz/test_f08_trigger_blocked.py`, `backend/tests/authz/test_child_followup_runtime.py`, 새 검사에 걸린 테스트 파일 31개, `AGENTS.md`

#### PR 9. 야간에 일부러 느린 환경에서 돌리고, 새 테스트는 반복해 보기

크기 중간 · PR 1, 8 뒤

지금의 간헐 실패는 CI가 느릴 때만 나타났습니다. 느린 환경을 일부러 만들면 병합하기 전에 볼 수 있습니다.

- 야간에 단위 테스트의 `authz`, `rooms`, `agent_runtime` 폴더를 느린 환경으로 돌립니다. SQL 6~25ms, 체크포인트 저장 150ms, 개인정보 검사 0.2초를 더하고, 우편번호나 전화번호처럼 보이는 ID를 일부러 섞습니다. 시간 제한은 60분으로 둡니다. 일정에 넣기 전에 한 번 돌려 걸리는 시간을 재고 범위를 정합니다.
- 한 곳에서 3초 멈추는 방식도 함께 돌립니다. PR 1의 CI에서 난 간헐 실패는 SQL을 고르게 늦춰서는 같은 증상이 나오지 않았고, 기억 검색을 한 번 멈추자 그대로 나왔습니다.
- 같은 야간 실행에서 Vitest는 파일 순서를 섞어 돌리고 시드를 출력합니다.
- PR에서 새로 만들거나 고친 테스트를 함수 단위로 10번 반복합니다. ID를 만드는 시드는 회차마다 바꿉니다. 단위 테스트와 Vitest만 대상이고, 전체 3분을 넘으면 멈추고 못 돌린 이름을 출력합니다. PostgreSQL 테스트는 한 번이 길어 3번만 반복합니다.

**확인 방법**

- PR 5 이전 코드에서 느린 환경 실행이 실제로 실패를 잡는지 확인합니다.
- 열 번 중 한 번꼴로 실패하는 가짜 테스트를 넣어 봅니다. 10번 반복하면 약 65%의 확률로 걸립니다.

**효과** 새 간헐 실패를 병합 전에 일부 잡고, 나머지는 다음 날 아침에 압니다. 10번 반복해도 100번에 한 번 실패하는 테스트는 10%만 잡히므로 야간 실행과 함께 써야 합니다.

**되돌리기** 야간 실행은 병합을 막지 않습니다. 반복 잡은 워크플로에서 빼면 됩니다.

**고칠 파일** `backend/tests/slow_mode.py` (새 파일), `.github/workflows/nightly-tests.yml` (새 파일), `.github/workflows/ci.yml`, `scripts/repeat_new_tests.py` (새 파일), `backend/tests/test_quality_ci_governance.py`

### 3단계. 목록·형식 검사를 앞으로 당기기

push하기 전이나 CI가 시작한 지 4분 안에 알려 주고, 로컬에서 필요한 테스트만 돌릴 수 있게 합니다.

#### PR 10. Git 훅이 모든 워크트리에서 돌게 하기

크기 중간 · 바로 시작 가능

훅은 있지만 워크트리마다 설치 여부가 달라, 확인한 워크트리의 절반 이상에서 push 전 검사가 돌지 않았습니다.

- `prepare`를 `git config core.hooksPath .husky || true`로 바꾸고 husky 패키지를 뺍니다. `bun.lock`도 함께 갱신해야 CI의 `bun install --frozen-lockfile`이 통과합니다.
- push 훅은 지금처럼 push하는 워크트리의 `scripts/pre_push_checks.py`를 부릅니다. 훅 경로가 다른 폴더를 가리켜도 그 브랜치의 검사가 돕니다. 이 파일이 없는 오래된 브랜치에서는 알리기만 하고 통과시킵니다.
- `.husky/pre-commit`에 실행 권한과 실행 줄(shebang)을 넣습니다. 지금은 husky를 설치한 곳(`.husky/_`)에서만 husky가 대신 실행해 줍니다. 훅 경로가 `.husky`를 바로 가리키면 실행 권한이 없어 Git이 건너뜁니다. 패키지를 설치하지 않은 워크트리에서는 `bun install을 먼저 실행하세요`라고 알리고 멈춥니다.
- `scripts/worktree-setup.sh`가 그 워크트리의 훅 경로를 `.husky`로 정합니다. 워크트리를 만드는 도구가 원래 폴더의 절대 경로를 적어 두기도 하고, 예전 브랜치에서 `bun install`을 하면 공용 설정이 `.husky/_`로 돌아가기 때문입니다.

**확인 방법**

- 훅 경로가 `.husky/_`인 기존 클론, 절대 경로가 적힌 워크트리, 예전 브랜치에서 설치한 뒤의 상태에서 각각 로컬 저장소로 push해 훅이 도는지 확인합니다.
- `.git`이 없는 컨테이너 빌드에서 `bun install`이 실패하지 않는지 확인합니다.

**효과** 훅이 돌지 않던 워크트리에서도 push 전 검사와 커밋 제목 검사가 돕니다.

**되돌리기** `package.json`과 `bun.lock`을 되돌리고 `bun install`을 다시 실행합니다.

**고칠 파일** `package.json`, `bun.lock`, `.husky/pre-commit`, `.husky/pre-push`, `scripts/worktree-setup.sh`, `backend/tests/test_worktree_setup.py`, `backend/tests/test_pre_push_hook.py`, `README.md`, `README_KO.md`

#### PR 11. 목록 검사 잡과 push 전 검사 만들기

크기 중간 · PR 1, 10 뒤

단위 테스트 묶음에 섞여 보통 10~15분 뒤에 나오던 목록 검사를 따로 떼어 먼저 돌리고, push 전에도 확인합니다.

- `guards` 잡을 추가해 소스 파일이나 API 경로 전체를 훑는 테스트를 작업자 4개로 돌리고 `backend` 집계 잡에 연결합니다. 12월에 한 번이라도 실패한 47개 항목(테스트 1,349개)에서 시작하고, 아직 빠져 있는 CSRF, 경로 정책, DB 세션 범위, 비밀값 검사도 넣습니다.
- 목록에 적은 이름이 모두 실제로 있는지 `pytest --collect-only`로 확인하는 테스트를 둡니다. 이름 하나가 틀리면 잡 전체가 실행되지 않기 때문입니다.
- push 전 검사를 표 하나로 관리합니다. 바뀐 경로, 검사 명령, 고치는 명령을 한 줄에 적습니다. 지운 파일도 대상에 넣습니다. 파이썬이 바뀌면 권한 조건, 형식, 타입 기준선, 방 코드 위치, 런타임 의존성을, 프론트엔드가 바뀌면 빠른 검사 6개를 돌립니다. 주석과 문서 검사는 무엇이 바뀌든 돌립니다.
- 관련 테스트가 60개 파일을 넘으면 테스트는 CI에 맡긴다고 알리고 정적 검사만 합니다.
- 브랜치에 `main`을 합친 뒤 push할 때는 `main`에 이미 있는 변경을 다시 검사하지 않습니다. 지금은 그 변경까지 테스트해 8~10분이 걸립니다. 그사이 GitHub이 기다리던 SSH 연결을 6분 20초쯤에 끊어, 검사를 모두 통과하고도 push되지 않습니다. SSH에 `ServerAliveInterval=30`을 주면 9분을 기다려도 끊기지 않았습니다.
- `bun run check`는 정적 검사와 목록 검사만, `bun run check:full`은 전체를 병렬로 돌립니다. 두 명령은 `PYTHONDONTWRITEBYTECODE`를 빼고 실행합니다.
- CI의 정적 검사는 앞 단계가 실패해도 나머지를 계속 돌려 한 번에 모두 보여 줍니다. 실패하면 고치는 명령을 요약에 적습니다.
- 두 주 동안 문제가 없으면 같은 항목을 단위 묶음에서 뺍니다. 처음에는 양쪽에서 모두 돌려 빠지는 것이 없게 합니다.

**확인 방법**

- 12월에 이 검사들로만 실패한 92번에 새 훅을 대입해 몇 번이 push 전에 막히는지 셉니다. 기록으로 계산하면 81번(88%)입니다.
- 목록에 없는 이름을 하나 넣어 실패하는지 확인합니다.
- `main`을 합친 브랜치를 push해 그 브랜치가 바꾼 파일만 검사하는지 확인합니다.

**효과(추정)** 목록·형식 실패를 push하기 전이나 4분 안에 압니다. 로컬에서 파이썬 76개 파일이 바뀐 상태로 재 보니 백엔드 검사는 약 28초, 프론트엔드 검사는 약 10초였습니다.

**되돌리기** 잡과 훅 항목을 빼면 됩니다. 단위 묶음이 같은 검사를 계속 합니다.

**고칠 파일** `.github/workflows/ci.yml`, `backend/tests/guards.txt` (새 파일), `backend/tests/test_guard_list.py` (새 파일), `scripts/pre_push_checks.py`, `backend/tests/test_pre_push_hook.py`, `backend/tests/test_quality_ci_governance.py`, `package.json`, `AGENTS.md`, `CONTRIBUTING.md`, `README.md`, `README_KO.md`

#### PR 12. PostgreSQL 테스트를 파일만 골라 돌리기

크기 작음 · PR 2, 3 뒤

실패한 PostgreSQL 테스트 하나를 고치려면 지금은 정해진 이름의 묶음만 돌릴 수 있습니다. 전체를 돌리는 `all`은 테스트가 늘어 제한 시간 1,800초 안에 끝나지 않을 것으로 보입니다.

- `bash scripts/run-isolated-postgres-tests.sh paths 파일...`로 원하는 파일만 돌립니다. CI 로그에 나온 테스트 이름을 그대로 적어도 됩니다. 새 DB를 띄우고, 끝나면 지우고, 결과를 검증하는 과정은 지금과 같습니다.
- 저장소 밖 경로와 통합 테스트가 아닌 파일은 거부합니다.
- 문서에 약 6분이라고 적힌 `all`의 설명을 고칩니다.
- 여러 개를 함께 돌려도 서로를 실패시키지 않게 합니다.

**확인 방법**

- 파일 하나와 파일 두 개를 돌려 결과 파일이 검증을 통과하는지 확인합니다.
- 없는 파일과 저장소 밖 경로가 거부되는지 확인합니다.

**효과** 실패한 테스트만 로컬에서 바로 확인할 수 있어, 고친 뒤 CI를 다시 기다리는 일이 줄어듭니다.

**되돌리기** 명령 하나를 빼면 됩니다.

**고칠 파일** `scripts/run-isolated-postgres-tests.sh`, `scripts/postgres_test_runner.py`, `scripts/postgres_runner_runtime.py`, `scripts/postgres_runner_contract.py`, `scripts/postgres_manifest_io.py`, `scripts/postgres_cleanup_checker.py`, `scripts/check-isolation-cleanup.py`, `backend/tests/test_postgres_runner_lifecycle.py`, `backend/tests/test_postgres_runner_cleanup.py`, `backend/tests/test_postgres_manifest_io.py`, `backend/tests/test_postgres_failure_diagnostics.py`, `backend/tests/test_postgres_timeout_progress.py`, `backend/README.md`, `README.md`, `README_KO.md`

#### PR 13. 목록 갱신 명령을 하나로, 쓸모없는 고정값은 삭제

크기 중간 · PR 11 뒤

12월 커밋 1,774개 중 318개가 검토 목록을 고쳤고, 병합 125번 중 15번은 이 목록에서 충돌이 났습니다.

- `uv run python ../scripts/contracts.py check|update`로 세 목록(파일은 네 개)을 확인하고 갱신합니다. API 경로 목록은 명령이 다시 만들고 사람은 PR의 차이를 봅니다. 방 코드 위치와 입력 경로 목록은 순서와 설명 줄을 지키면서 새 항목만 `REVIEW`로 넣고, 사람이 판단을 적기 전에는 통과하지 않습니다. 실패 메시지에는 이 명령을 적습니다.
- 경로 개수를 숫자로 고정한 비교만 지웁니다(9개 파일의 테스트 76개 중 10개). 파일과 접근 권한 확인은 남깁니다. 스킬 경로의 정책 종류별 개수는 종류가 바뀐 것을 알아채는 유일한 검사라 경로 모양과 종류를 적은 표로 바꿉니다.
- 열, 선택 인자, 문서를 새로 더하기만 해도 실패하던 검사는 기존 항목이 바뀔 때만 실패하게 합니다. 알림과 승인 종류는 계속 정확히 비교하되, 손으로 적은 목록 대신 최신 마이그레이션에서 읽습니다. DB에 없는 종류를 쓰면 저장이 거부되기 때문입니다.
- PostgreSQL 수동 실행용 등록 검사를 지웁니다. CI는 등록 목록이 아니라 `integration` 표시로 고릅니다. 같은 파일에 있는 표시 검사기의 테스트(`test_marker_scan_detects_integration_modules`)는 남깁니다.
- 권한 조건 기준 목록에서 이미 사라진 43개를 지우고, 앞으로 필요 없어진 줄이 남으면 실패하게 합니다.
- 자격 증명을 사용할 수만 있고 관리 권한은 없는 사용자가 감사 기록을 요청하면 403이 나오는지 확인하는 테스트를 추가합니다. 지금 제품은 올바르게 동작하지만 확인하는 테스트가 없습니다.

**확인 방법**

- 경로를 하나 지우고, 권한 정책 없는 경로를 추가하고, 스킬 경로의 정책 종류를 바꾸고, 마이그레이션 없이 알림 종류를 추가해 각각 실패하는지 확인합니다.
- 바뀐 것이 없을 때 `update`를 돌려도 차이가 생기지 않아야 합니다.

**효과** 목록을 고치는 일이 명령 한 번과 검토로 줄고, 소유권 조건 목록은 지금보다 엄격해집니다.

**되돌리기** 지운 숫자 비교는 git에서 되살릴 수 있습니다.

**고칠 파일** `scripts/contracts.py` (새 파일), `backend/tests/test_contracts.py` (새 파일), `scripts/pre_push_checks.py`, `scripts/rooms_contract/source_inventory.py`, `scripts/rooms_contract/source_inventory.tsv`, `scripts/rooms_contract/source_inventory_frontend.py`, `scripts/rooms_contract/source_inventory_frontend.json`, `scripts/rooms_contract/entry_http.md`, `backend/tests/authz/new_route_contract.py`, `backend/tests/authz/test_new_route_contract.py`, `backend/tests/rooms/test_entry_inventory.py`, `backend/tests/authz/test_d07_route_authz.py`, `backend/tests/authz/test_conversation_route_authz.py`, `backend/tests/authz/test_route_auth_binding.py`, `backend/tests/authz/test_d04_tool_mcp_routes.py`, `backend/tests/authz/test_d06_agent_api_authz.py`, `backend/tests/authz/test_d06_runtime_key_routes.py`, `backend/tests/authz/test_skill_routes_authz.py`, `backend/tests/authz/test_company_administration_routes.py`, `backend/tests/test_protected_response_cache.py`, `backend/tests/test_postgres_company_administration_catalog.py`, `backend/tests/postgres_integration_baseline.txt` (삭제), `backend/tests/authz/test_private_scope_models.py`, `backend/tests/authz/migration_checks.py` (새 파일), `backend/tests/authz/test_h02_migration.py`, `backend/tests/authz/test_i29_migration.py`, `backend/tests/agent_runtime/test_runtime_facade_contract.py`, `scripts/authz-predicate-baseline.json`, `scripts/check_authz_predicates.py`, `backend/tests/authz/test_predicate_ratchet.py`, `scripts/check_docs_consistency.py`, `backend/tests/test_docs_consistency.py`, `backend/tests/authz/test_d04_credential_model_routes.py`, `backend/tests/guards.txt`

### 4단계. 오래 걸리는 잡 줄이기

검증하는 내용은 그대로 두고 기다리는 시간만 줄입니다.

#### PR 14. 단위 테스트의 측정·수집·분배 방식 바꾸기

크기 중간 · PR 2, 6 뒤

테스트 내용은 그대로 두고 주변에서 쓰는 시간을 줄입니다. 틀리게 나오던 커버리지 숫자도 바로잡습니다.

- 커버리지 설정에 `core = sysmon`을 넣습니다. 더 빠르고, 틀리게 기록되던 숫자도 바로잡힙니다. 지금 방식은 SQLAlchemy의 비동기 연결이 쓰는 greenlet을 구분하지 못합니다. main의 최근 실행에서는 묶음마다 파일 약 2,290개 중 860~900개에 파일 길이를 넘는 줄 번호가 적혀 있었습니다. coverage.py 문서도 greenlet을 쓴다고 설정에 적지 않으면 결과가 크게 틀린다고 안내합니다. ([문서](https://coverage.readthedocs.io/en/latest/config.html#config-run-concurrency)) `concurrency = greenlet`은 sysmon과 함께 쓸 수 없으므로 적지 않습니다. 분기 커버리지와 테스트별 기록은 지금 쓰지 않으므로 잃는 것이 없습니다. 이 한 줄은 다른 변경에 기대지 않으므로, 아래의 파일 시각 테스트 2개와 묶어 먼저 병합해도 됩니다.
- 묶음을 합치는 단계는 파일 길이를 넘는 줄 번호가 하나라도 있으면 실패하게 합니다. 측정 방식이 예전으로 돌아가면 바로 알 수 있습니다. 시험 코드에 넣어 보니 main의 지금 CI 기록은 거부하고 새 방식의 기록은 통과시켰습니다.
- 묶음에 속한 파일만 골라 불러옵니다. 그러면 어느 묶음도 전체 목록을 모르므로, 네 묶음을 합치면 전체와 같은지 확인하는 방식도 바꿉니다. 묶음마다 불러온 파일과 실행한 테스트를 적고, 합치는 단계가 저장소의 테스트 파일 목록과 비교합니다.
- `--dist worksteal`로 먼저 끝난 작업자가 남은 테스트를 가져가게 합니다.
- 읽기 SQL은 다른 스레드로 넘기지 않고 바로 실행합니다. 그 연결에 실행 중이거나 기다리는 작업이 없을 때만 그렇게 하고, 쓰기·커밋·연결 닫기는 지금처럼 별도 스레드에서 합니다. 첫 시험 코드는 닫기까지 바로 실행해, 쓰는 도중 취소하면 파이썬이 통째로 죽었습니다(8번 중 2번). 고친 뒤에는 취소를 6,000번 되풀이해도 죽지 않았습니다. 이 결함은 PR 5에서 넣는 테스트가 잡습니다. aiosqlite의 비공개 메서드가 달라지면 바로 실패하는 테스트도 둡니다.
- 파일 수정 시각으로 변경을 알아채는지 확인하는 테스트 2개를 고칩니다. 리눅스는 파일 시각을 몇 ms 간격으로만 기록하는데, 측정이 빨라지자 두 번의 쓰기가 같은 시각으로 남아 실패했습니다. 두 번째 쓰기 전에 시각이 바뀔 때까지 기다리게 합니다.

**확인 방법**

- 시험 브랜치에서 GitHub 러너로 5번 이상 돌려 묶음별 시간, 테스트 목록, 결과가 바꾸기 전과 같은지 비교합니다.
- 묶음 하나의 결과를 빼거나 두 번 넣었을 때, 어느 묶음도 불러오지 않은 파일이 있을 때 집계 잡이 거부하는지 확인합니다.

**효과** PR 5, PR 15와 합쳐 가장 느린 묶음이 19.8분에서 8~11분으로 줄어듭니다(추정). 1번 묶음은 macOS에서 11분 44초가 5분 21초로, CPU 4개짜리 리눅스 컨테이너에서 11분 48초가 4분 59초로 줄었습니다.

**되돌리기** 항목마다 설정 한 줄이나 파일 하나라 따로 되돌릴 수 있습니다.

**고칠 파일** `backend/quality/shard.coveragerc`, `backend/tests/unit_shard_plugin.py`, `scripts/run_coverage_gate.py`, `scripts/combine_backend_coverage.py`, `backend/tests/sqlite_test_engine.py`, `backend/tests/test_coverage_gate_workers.py`, `backend/tests/test_cleanup_discovery.py`, `backend/tests/test_e2e_cleanup_checker.py`, `.github/workflows/ci.yml`

#### PR 15. 유난히 느린 단위 테스트 파일 고치기

크기 중간 · PR 13, 14 뒤

같은 준비를 테스트마다 되풀이하는 파일이 많습니다.

- FastAPI 앱을 작업자마다 하나만 만들어 같이 씁니다. 테스트가 바꾼 의존성은 테스트별로 따로 보관합니다. 앱 설정이나 경로 등록 자체를 확인하는 테스트는 지금처럼 새로 만듭니다.
- 소스 전체를 훑는 검사는 파일을 한 번만 읽고, 찾는 단어가 들어 있는 파일만 해석합니다. 해석한 결과를 모두 들고 있으면 메모리가 600MB쯤 늘어납니다. 방 코드 위치 검사는 한 곳을 바꿀 때마다 전체를 다시 훑어 2,752번 돌던 것을, 서로 영향이 없는 변경끼리 묶어 501번으로 줄입니다.
- 마이그레이션을 거친 SQLite DB는 작업자당 한 번만 만들고 복사합니다.
- 통합 테스트 표시를 확인하는 `test_integration_marker_hook.py`는 전체 수집을 세 번 하는데, 한 번으로 같은 내용을 확인할 수 있습니다. CI에서 68초가 걸립니다.

**확인 방법**

- 검사마다 위반을 하나씩 일부러 넣어 여전히 잡는지 확인합니다.
- 앱을 같이 쓰는 권한 테스트는 순서를 뒤집어 한 번 더 돌리고, 두 테스트가 서로 바꾼 의존성을 보지 못하는지 확인합니다.

**효과** 앱을 함께 쓰는 파일 8개는 113초에서 35초로, 세션 범위 검사 파일은 51초에서 15초로 줄었습니다.

**되돌리기** 파일마다 독립적이라 하나씩 되돌릴 수 있습니다.

**고칠 파일** `backend/tests/conftest.py`, `backend/tests/authz/tenant_organizations_fixture.py`, `backend/tests/authz/tenant_members_fixture.py`, `backend/tests/authz/tenant_invitation_fixture.py`, `backend/tests/test_marketplace_listing.py`, `backend/tests/test_marketplace_e2e.py`, `backend/tests/test_marketplace_access.py`, `backend/tests/test_db_session_scope_ratchet.py`, `backend/tests/rooms/test_source_inventory.py`, `backend/tests/authz/org_authz_b02_fixture.py`, `backend/tests/authz/test_default_backfill_rollback.py`, `backend/tests/authz/tenant_organization_lifecycle_app.py`, `backend/tests/authz/platform_tenant_creation_fixture.py`, `backend/tests/authz/platform_tenant_lifecycle_app.py`, `backend/tests/authz/test_tenant_invitation_denial_api.py`, `backend/tests/architecture/test_task10_native_source_contract.py`, `backend/tests/test_integration_marker_hook.py`

#### PR 16. PostgreSQL 테스트의 준비 시간 줄이기

크기 중간 · PR 7, 12 뒤

프로세스를 강제로 끝내는 테스트가 매번 앱 전체를 10초씩 다시 불러옵니다.

- 앱을 미리 불러온 프로세스(`forkserver`)에서 자식 프로세스를 시작합니다. 자식은 앱이 정말 미리 불려 있는지 확인하고, DB 주소는 환경 변수가 아니라 인자로 받습니다. 완전히 새로 시작하는 경우를 확인하도록 한 건은 지금 방식으로 남깁니다.
- 통합 테스트가 들어 있는 파일만 불러옵니다. 빠지는 파일이 없도록, 단위 테스트 쪽에서 표시 검사기의 결과와 실제로 수집된 통합 테스트를 비교하는 테스트를 둡니다.
- 이벤트 루프를 가장 오래 멈추는 테스트 네 개는 비동기 테스트 안에서 DB를 새로 만듭니다. 준비 단계로 옮기거나 다른 스레드에서 만듭니다. `test_journal_advances_only_on_committed_contiguous_events`, `test_polls_use_captured_scope_and_observe_committed_revocation`, `test_worker_waits_for_room_command_and_freshly_checks_closed_member_period`, `test_two_drains_skip_locked_rooms_and_respect_the_session_tenant`입니다.
- 다음 PR의 병렬 실행에 필요한 여유를 만듭니다. 연결 수는 300개, 메모리 디스크는 512MB에서 2GB로 늘립니다. 같은 함수를 쓰는 E2E에는 적용되지 않게 PostgreSQL 실행기에서만 값을 넘깁니다.

**확인 방법**

- 910개의 테스트 목록이 main과 같은지 비교합니다.
- 복구 코드를 일부러 망가뜨려 같은 테스트가 실패하는지 확인합니다.
- 지금까지는 macOS에서만 돌려 봤으므로 시험 브랜치에서 GitHub 러너로 먼저 돌립니다.

**효과** 강제 종료 테스트가 많은 세 파일이 로컬에서 1,174초에서 394초로 줄었습니다. CI에서는 네 묶음을 합쳐 약 340초가 줄 것으로 봅니다(추정).

**되돌리기** 파일별로 `spawn`으로 되돌릴 수 있습니다.

**고칠 파일** `backend/tests/integration/app_process.py` (새 파일), `backend/tests/integration/test_team_split_pg.py`, `backend/tests/integration/test_team_recovery.py`, `backend/tests/integration/test_spend_delivery.py`, `backend/tests/integration/test_chat_recovery_stream_retry.py`, `backend/tests/postgres_execution_plugin.py`, `backend/tests/integration_marker_scan.py`, `backend/tests/test_integration_marker_hook.py`, `scripts/postgres_runner_runtime.py`, `scripts/postgres_test_runner.py`

#### PR 17. PostgreSQL 테스트를 묶음 안에서 병렬로

크기 큼 · PR 3, 16 뒤

PR 시간을 가장 자주 결정하는 잡이 CPU 4개 중 1개만 씁니다.

- 작업자마다 고른 테스트, 실행한 테스트, 시간, 남은 연결을 주 프로세스로 보내고(`workeroutput`), 주 프로세스가 한 파일로 합칩니다. 이것이 없으면 결과 파일에 고른 테스트가 0개로 적혀 모든 묶음이 거부됩니다. 작은 복사본에서 실제로 그렇게 됐습니다.
- 마이그레이션을 마친 DB를 틀로 삼아 작업자마다 하나씩 복사합니다. 틀은 공용 `postgres` DB에 잠금(`pg_advisory_lock`)을 걸고 한 작업자만 만듭니다. 틀에는 접속하지 못하게 두고, 복사에 실패하면 DB 로그를 출력합니다.
- 묶음 이름은 한곳에서 정하고 실행기, 검사기, 워크플로가 그 목록을 읽게 합니다. 지금은 10개 파일에 나뉘어 있습니다.
- `--dist worksteal --max-worker-restart=0`으로 돌리고, 작업자가 죽거나 연결이 남으면 묶음 전체를 실패로 처리합니다. 결과 폴더는 작업자별로 나누고 합친 파일만 맨 위에 둡니다.
- 시간에 민감한 파일은 한 줄로 실행하는 묶음에 모읍니다. 3초 이하의 제한을 직접 적었거나 간헐 실패가 있었던 파일이며 약 20개입니다. 목록은 파일 하나에 두고, 규칙에 맞는데 빠진 파일이 있으면 실패하는 테스트를 둡니다. 해당 파일은 `test_ag_ui_read_disconnect`, `test_agent_purge_retention`, `test_conversation_gate_detector_setting`, `test_conversation_worker_ownership`, `test_member_limit_settlement`, `test_room_grant_period_concurrency`, `test_room_timeline_shared_reader`, `test_run_wake_postgres`, `test_skill_evaluation_failover_pg`, `test_skill_intake_pg`, `test_member_limit_concurrency`, `test_prepared_checkpoint_pg`입니다.
- 파일은 이름의 해시가 아니라 기록해 둔 시간으로 나눕니다. 해시로 나누면 병렬 묶음 셋이 904초, 786초, 461초로 벌어집니다. 병렬 3개와 직렬 1개로 잡 수는 지금과 같습니다.
- 먼저 한 묶음만 켜서 20번 돌려 보고 나머지를 바꿉니다.

**확인 방법**

- 실제 실행기와 검사기를 모두 거쳐 한 묶음을 돌리고, 집계 잡이 910개를 겹치거나 빠짐없이 확인하는지 봅니다. 지금까지의 시험은 이 과정을 거치지 않았습니다.
- 연결을 일부러 남기고 작업자를 일부러 죽여 묶음이 실패하는지 봅니다.
- 행 단위 보안 정책(RLS)을 하나 지워 지금과 같은 테스트가 실패하는지 확인합니다.

**효과** 가장 느린 묶음이 19.2분에서 7~9분으로 줄어듭니다(추정). macOS에서는 910개가 작업자 4개로 12분 57초에 모두 통과했고, 3번 묶음 200개는 12분 52초에서 4분 36초가 됐습니다.

**되돌리기** 실행기가 읽는 환경 변수 하나로 묶음마다 한 줄 실행으로 돌릴 수 있게 둡니다.

**고칠 파일** `scripts/postgres_runner_runtime.py`, `scripts/postgres_test_runner.py`, `scripts/postgres_cleanup_checker.py`, `scripts/postgres_manifest_io.py`, `scripts/postgres_progress_receipt.py`, `scripts/cleanup_discovery_claims.py`, `scripts/check-isolation-cleanup.py`, `scripts/run-isolated-postgres-tests.sh`, `backend/tests/postgres_execution_plugin.py`, `backend/tests/integration/time_sensitive.txt` (새 파일), `backend/tests/authz/head_template_database.py`, `backend/tests/authz/b04_write_native_fixture.py`, `backend/tests/test_postgres_runner_lifecycle.py`, `.github/workflows/ci.yml`

#### PR 18. 프론트엔드 잡 나누기와 취소 규칙 정리

크기 중간 · PR 1 뒤

검사, 테스트, 빌드가 한 줄로 돌아 테스트 실패를 중앙값 10.2분 뒤에 알게 됩니다.

- `frontend-static`, `frontend-build`, `frontend-unit`(3묶음)로 나누고, 이름이 그대로인 `frontend` 집계 잡이 모두 성공했는지 확인합니다. 어디에도 연결되지 않은 `office`도 여기에 넣습니다.
- 집계 잡은 합친 파일 목록이 저장소의 테스트 파일 전체와 같은지 확인합니다. Vitest는 묶음 하나가 빠져도 성공으로 끝나기 때문입니다. 시간 기록도 이 잡에서 한 번만 올립니다.
- ESLint를 두 번 돌리던 것을 한 번으로 합칩니다. 접근성 기준 목록이 비어 있으므로 규칙 15개를 `eslint.config.mjs`에 오류로 넣고 `check-jsx-a11y.mjs`와 기준 파일을 지웁니다. `--concurrency 4`로 돌립니다.
- main에서는 커밋마다 끝까지 돌리고 PR에서만 이전 실행을 취소합니다. 묶는 이름을 PR은 브랜치, main은 커밋으로 정해야 합니다. 취소만 꺼서는 세 번째 커밋이 기다리던 실행을 밀어냅니다.

**확인 방법**

- 같은 커밋을 나누기 전과 후로 돌려 파일 648개, 테스트 수, 커버리지가 같은지 비교합니다.
- 묶음 결과를 하나 빼거나 두 번 넣으면 집계 잡이 실패하는지 확인합니다.
- main에 커밋 두 개를 잇달아 올려 둘 다 끝까지 도는지 봅니다.
- 잡이 PR당 17개에서 24개쯤으로 늘어나므로, 잡이 시작을 기다린 시간을 병합 전후로 비교합니다.

**효과(추정)** 프론트엔드 결과가 12분에서 3.5~4.6분으로 당겨집니다. 검사와 빌드 오류는 2~2.5분에 나옵니다.

**되돌리기** 워크플로를 되돌리면 됩니다. ESLint 통합은 커밋을 나눕니다.

**고칠 파일** `.github/workflows/ci.yml`, `scripts/run_coverage_gate.py`, `scripts/combine_frontend_coverage.py` (새 파일), `frontend/scripts/check-jsx-a11y.mjs`, `frontend/scripts/jsx-a11y-baseline.json`, `frontend/eslint.a11y.config.mjs`, `frontend/eslint.config.mjs`, `frontend/package.json`, `backend/tests/test_quality_ci_governance.py`, `backend/tests/test_coverage_gate_workers.py`

#### PR 19. 프론트엔드 테스트의 시작 비용과 간헐 실패 줄이기

크기 중간 · PR 18 뒤

파일마다 새 프로세스를 띄우고 같은 모듈을 다시 불러오는 시간이 테스트를 실행하는 시간보다 깁니다. 작업자 4개를 합쳐 1,110초와 666초입니다.

- 실행 방식을 `vmForks`로 바꿉니다. 파일마다 격리된 환경은 유지하면서 프로세스는 다시 씁니다. 빠진 전역을 채우는 `frontend/tests/vm-globals.ts`를 가장 먼저 불러오고, 작업자 하나의 메모리를 1GB로 제한합니다. 이 두 가지가 없으면 파일이 모두 실패하거나 메모리가 계속 늘어납니다.
- `window.location`을 바꾸는 등 `vmForks`에서 실패하는 10개 파일은 지금 방식(`forks`)으로 둡니다. 해당 파일은 `frontend/scripts/ag-ui-complete-response-reader.test.ts`, `frontend/src/components/chat/artifacts/__tests__/artifact-preview.test.tsx`, `frontend/src/lib/ag-ui/__tests__/widget-ui-parity.test.tsx`, `frontend/src/lib/api/__tests__/document-session.test.ts`, `frontend/src/lib/api/__tests__/slide-preview.test.ts`, `frontend/src/lib/chat/__tests__/chat-route-replacement.test.ts`, `frontend/src/lib/chat/mcp-apps/__tests__/renderer-integration.test.tsx`, `frontend/tests/components/invite/invitation-accept.test.tsx`, `frontend/tests/components/layout/org-switch-reset.test.tsx`, `frontend/tests/unit/hooks/use-mobile.test.ts`입니다.
- `testTimeout`을 5초에서 15초로 늘립니다. 12월의 시간 초과 4건은 모두 5.3~5.9초였고, 정상 테스트도 4.4초까지 걸립니다.
- 먼저 `room-delete-work.test.tsx`의 포커스 확인을 `waitFor`로 감쌉니다. 시험에서 실제로 흔들린 유일한 곳입니다. 그다음 포커스가 옮겨 오는 다른 확인 41곳도 같은 방식으로 고칩니다. 포커스가 없어야 한다는 확인과 가짜 타이머를 쓰는 확인은 그대로 둡니다.
- 검사 단계와 똑같은 내용을 다시 확인하며 숫자까지 고정한 Vitest 두 건을 지웁니다.
- 테스트 이름에 무작위 ID가 들어간 2건의 이름을 고정합니다. 돌릴 때마다 이름이 달라 전후 결과와 시간을 비교할 수 없습니다.

**확인 방법**

- macOS에서 648개 파일 전체로 확인한 결과(5,084개 통과, 줄 커버리지 76.04%와 76.05%)가 시험 브랜치의 GitHub 러너에서도 나오는지 10번 이상 돌려 보고, 메모리가 얼마나 쓰이는지 봅니다.
- 권한 도우미를 일부러 망가뜨려 두 방식에서 같은 19개가 실패하는지 다시 확인합니다.

**효과** macOS에서 파일 648개를 작업자 4개로 돌려 4분 42초가 2분 58초로 줄었습니다. CPU 시간은 1,126초에서 659초가 됐고, 테스트 5,084개가 모두 통과했으며 커버리지도 같았습니다.

**되돌리기** 실행 방식 이름 한 단어를 되돌립니다.

**고칠 파일** `frontend/vitest.config.ts`, `frontend/tests/vm-globals.ts` (새 파일), `frontend/src/components/chat/room/__tests__/room-delete-work.test.tsx`, `frontend/scripts/check-frontend-architecture.test.mjs`, `frontend/scripts/e2e-skip-manifest.test.mjs`, `frontend/src/lib/chat/message-queue/__tests__/server-message-queue.test.ts`, `frontend/src/lib/api/__tests__/conversation-run-steers.test.ts`

#### PR 20. 커버리지 하한을 다시 재고 자동으로 올리기

크기 중간 · PR 14, 18 뒤

하한은 80.21%인데 CI가 표시하는 값은 86.73%이고, 제대로 재면 약 91%입니다. 커버리지가 크게 떨어져도 통과합니다.

- PR 14에서 측정 방식을 바꾸면 값이 약 4%p 오릅니다. 테스트가 늘어서가 아니라 빠뜨리던 줄을 세기 때문입니다. main에서 5번 이상 돈 값을 확인하고 하한을 한 번 새로 적습니다.
- 기준 파일에 `allowed_drop_points: 0.5`를 더합니다. 프론트엔드 값은 같은 코드에서도 실행마다 0.02%p쯤 달라지기 때문입니다.
- main의 CI가 끝나면 `coverage-ratchet` 잡이 새 값을 `ci/coverage-ratchet` 브랜치에 올리고 이슈 하나를 갱신합니다. PR은 사람이 엽니다. 이 잡에만 쓰기 권한을 주고, `test_quality_ci_governance.py`의 권한 규칙(`workflows_only_read_the_repository`)에 예외로 적습니다.

**확인 방법**

- 하한보다 0.5%p 넘게 떨어진 결과, 하한을 낮추려는 갱신, main에 없는 커밋의 값이 모두 거부되는지 테스트합니다.

**효과** 커버리지가 조금씩 떨어지는 것을 막습니다.

**되돌리기** 잡을 빼고 기준 파일을 되돌립니다.

**고칠 파일** `scripts/check_coverage_baseline.py`, `scripts/combine_backend_coverage.py`, `backend/quality/coverage-baseline.json`, `frontend/quality/coverage-baseline.json`, `backend/tests/test_coverage_governance.py`, `.github/workflows/ci.yml`, `backend/tests/test_quality_ci_governance.py`

### 5단계. E2E를 제때 돌리기

하루 한 번 돌던 전체 E2E를 병합할 때마다 돌립니다.

#### PR 21. E2E의 거짓 실패와 중복 없애기

크기 중간 · 바로 시작 가능

화면을 옮길 때 브라우저가 취소한 요청을 오류로 셉니다. 간헐적으로 실패한 E2E 테스트 30개 중 16개가 이 때문이었습니다.

- 경로마다 예외를 적던 목록을 규칙 하나로 바꿉니다. 우리 API의 GET 요청이 `net::ERR_ABORTED`로 끝나면 기록만 하고 실패로 세지 않습니다. HTTP 오류와 콘솔 오류는 지금처럼 실패이고, 쓰기 요청의 취소는 지금 허용하는 네 가지만 허용합니다.
- 취소된 GET의 수를 실행 요약에 출력합니다. 화면이 스스로 요청을 끊고 다시 부르지 않는 결함이 생기면 이 숫자가 늘어납니다.
- 가짜 모델은 조각마다 0.75초를 쉽니다. 응답이 끝나기만 기다리는 테스트 2개에서는 0.1초로 줄이는 표시를 하나 더 둡니다. 중간에 끼어들거나 멈추는 테스트는 그대로 둡니다.
- 대화 100턴을 만들어 204초가 걸리는 기록 테스트는 50턴으로 줄입니다. 한 번에 불러오는 개수를 넘기기에 충분한지 먼저 확인합니다.
- 실행 이미지가 없으면 아무것도 확인하지 않고 통과하던 문서 보기 테스트를 둘로 나눕니다. 거절 응답(503, 422) 확인은 남기고, 문서 엔진이 필요한 확인은 로컬 명령으로 옮겨 문서에 적습니다.
- E2E용 빌드에서는 타입 검사를 생략합니다. 같은 검사를 프론트엔드 잡이 이미 합니다.
- 시험용 서버의 로그인 유효 시간을 60분에서 240분으로 늘립니다. `ACCESS_TOKEN_EXPIRE_MINUTES`와 `CSRF_TOKEN_EXPIRE_MINUTES`를 함께 바꿔야 합니다. 야간 실행이 최대 55분까지 걸려, 더 늘면 뒤쪽 테스트가 한꺼번에 실패할 수 있습니다.

**확인 방법**

- 취소된 GET은 통과하고 403, 500, `ERR_FAILED`, 취소된 실행 요청은 실패하는지 단위 테스트로 확인합니다. 지금 규칙을 고정한 테스트 3개도 새 규칙에 맞춥니다.
- 저장된 야간 결과에 새 규칙을 적용해 HTTP 오류가 가려지지 않는지 봅니다.
- 로그인 유효 시간은 쿠키의 만료 시각을 읽어 확인합니다.

**효과(추정)** 12월 9일 이후 취소된 요청만으로 실패한 21건 중 14건이 통과로 바뀌고, 실행 시간은 약 250~290초 줄어듭니다.

**되돌리기** 규칙 함수와 대기 시간을 각각 되돌릴 수 있습니다.

**고칠 파일** `frontend/e2e/fixtures.ts`, `frontend/e2e/helpers/network-failure-diagnostic.ts`, `frontend/tests/e2e/marketplace-navigation-abort.test.ts`, `frontend/tests/e2e/ag-ui-navigation-abort.test.ts`, `frontend/scripts/network-failure-diagnostic.test.ts`, `frontend/e2e/draft-conversation-langgraph-v3.spec.ts`, `frontend/e2e/ag-ui-history-pagination.spec.ts`, `frontend/e2e/document-artifact-viewers.spec.ts`, `backend/app/agent_runtime/e2e_scripted_model.py`, `backend/tests/test_e2e_scripted_model.py`, `frontend/playwright.config.mts`, `frontend/next.config.ts`, `scripts/document-engines/README.md`

#### PR 22. 전체 E2E를 4개로 나누고 병합할 때마다 실행

크기 큼 · PR 2, 4, 21 뒤

하루 한 번 늦게 돌고 알림도 거의 닿지 않아, 실패한 커밋이 최대 20일 연속 다시 실패했습니다.

- 실행기의 `--list` 결과(파일 90개, 테스트 329개)를 기록해 둔 실행 시간으로 4묶음에 고르게 나눕니다. 처음 보는 파일은 기본값으로 배정합니다. 마지막 잡이 네 묶음을 합쳐 전체와 같은지 확인합니다. 나누기 전에 준비와 테스트가 각각 몇 분인지 재고 묶음 수를 정합니다.
- main에 병합될 때마다 이 4묶음만 돌립니다. 다른 브라우저, 알림, 접근성 잡 네 개는 지금처럼 하루 한 번 돕니다. 이미 결과가 나온 커밋이면 예약 실행을 건너뜁니다.
- `independent-chat-jobs.spec.ts`는 다른 파일과 함께 돌 수 없어 잡을 따로 둡니다. 검사용 빌드 단계는 이름이 `scripted-full`로 시작하는 잡 모두에 적용합니다.
- main과 수동 실행의 묶는 이름을 나눕니다. 지금은 하나로 묶여 있어 브랜치에서 수동으로 돌리면 main 실행이 밀립니다. main에서 실행이 겹치면 가장 최근 커밋만 기다리게 합니다.
- 실패 알림은 PR 4의 이슈로 보냅니다. 워크플로를 새로 만들면 `ci-watch.yml`에 이름을 더하고, 테스트 단계의 제한을 잡의 제한보다 10분 짧게 둡니다.
- 제한 시간을 넘긴 실행도 어디서 멈췄는지 남기게 합니다. 지금은 실행기가 결과를 맨 끝에 한 번만 적어, 도중에 끊기면 올릴 파일이 없습니다. 실행기 안에 더 짧은 제한을 두고, 평소처럼 정리하고 끝나게 합니다.
- `test_quality_ci_governance.py`의 야간 실행 규칙(`nightly_covers_every_target`)을 새 묶음과 실행 시점에 맞게 고칩니다.

**확인 방법**

- 수동 실행으로 세 번 돌려 합친 개수가 전체 목록과 같은지 확인합니다.
- 묶음에서 파일 하나를 빼면 마지막 잡이 실패하는지 확인합니다.
- 병합이 이어질 때 PR의 잡이 시작을 기다린 시간이 길어지지 않는지 봅니다.

**효과(추정)** 44분이 15~16분으로 줄고, 문제가 병합 직후에 보입니다.

**되돌리기** 병합 시 실행만 끄면 예전처럼 하루 한 번 돕니다.

**고칠 파일** `.github/workflows/nightly-e2e.yml`, `frontend/scripts/e2e-shard.mjs` (새 파일), `frontend/scripts/e2e-spec-seconds.json` (새 파일), `.github/workflows/ci-watch.yml`, `docs/e2e-coverage.md`, `backend/tests/test_quality_ci_governance.py`

#### PR 23. PR 스모크를 실제 사용 흐름으로 바꾸기

크기 중간 · PR 22 뒤

지금 스모크는 화면 상태 검사가 많아 채팅, 승인, 스킬이 깨져도 PR에서 알기 어렵습니다.

- 로그인, 에이전트 만들기, 채팅, 다시 연결, 하위 에이전트에 맡기기, 승인, 스킬 설치, 첨부, 공유, 조직 전환, 기억, 예약 만들기를 PR에서 돌립니다. 첫 화면은 영어로도 확인합니다. 테스트 54개 가운데 26개는 화면 확인이고, 테스트 시간은 약 162초입니다.
- 이 파일들은 `scripted-full` 설정에서만 돌 수 있습니다. PR 잡이 `--project=scripted-full`에 파일 목록을 적어 돌리고, 검사용 빌드 단계도 함께 하게 합니다.
- 화면 상태 검사 22개는 전체 E2E에 같은 내용이 있으므로 병합 뒤 실행으로 옮깁니다.
- 가입 메일을 확인하는 `account-mail.spec.ts`는 전체 E2E에 들어 있지 않습니다. 병합 뒤 실행에 잡을 하나 두어 계속 돌립니다.

**확인 방법**

- 12월 1~21일의 야간 실패 17번에 대입해 몇 번을 미리 잡는지 셉니다. 지금 구성은 2번, 새 구성은 4번입니다.
- 빠진 테스트가 모두 병합 뒤 실행에 있는지 목록으로 비교합니다.

**효과(추정)** 걸리는 시간은 약 7분으로 지금과 같고, 확인하는 범위가 실제 사용에 가까워집니다. 가입 메일은 병합한 뒤에야 확인하게 됩니다. 팀 대화는 가짜 모델로 도는 테스트가 아직 없어 넣지 못했습니다.

**되돌리기** 파일 목록을 되돌립니다.

**고칠 파일** `.github/workflows/ci.yml`, `.github/workflows/nightly-e2e.yml`, `frontend/playwright.config.mts`, `frontend/scripts/e2e-prepared-lane.test.mjs`, `scripts/e2e_cleanup_outcome.py`, `scripts/e2e_test_runner.py`, `backend/tests/test_e2e_cleanup_checker.py`, `backend/tests/test_quality_ci_governance.py`, `frontend/e2e/smoke.spec.ts`

### 6단계. 실제 모델 테스트와 제품 보강

사용하는 모델(`claude-sonnet-5-5`)에 맞춥니다. 2~5단계를 기다리지 않아도 됩니다.

#### PR 24. 로컬 LiteLLM 환경 변수로 실제 모델 E2E 돌리기

크기 작음 · 바로 시작 가능

실제 모델 E2E는 `E2E_LLM_*`만 읽습니다. `backend/evals`의 평가 스크립트가 쓰는 `LITELLM_BASE_URL`과 `LITELLM_API_KEY`를 설정해 두었더라도 E2E는 시작되지 않습니다.

- `E2E_LLM_BASE_URL`과 `E2E_LLM_API_KEY`가 둘 다 없고 `LITELLM_*`이 둘 다 있으면 한 쌍으로 가져다 씁니다. 하나만 있으면 지금처럼 거부합니다. 키가 다른 주소로 가는 일을 막기 위해서입니다.
- 모델을 정하지 않으면 `claude-sonnet-5-5`를 씁니다. 토큰당 단가(입력 0.000002달러, 출력 0.00001달러)를 넣고, 출력 한도를 1,024토큰에서 8,192토큰으로 올립니다. 단가표에 없는 모델이면 아무것도 띄우기 전에 실행기가 멈춥니다. 시드 코드에서 검사하면 오류가 로그에만 남고 실행이 이어집니다.
- 호출 한도는 250번입니다. 마지막 전체 실행이 194번을 썼습니다. 끝날 때 쓴 횟수를 출력하고, 한도에 걸리면 `호출 한도를 다 썼습니다`라고 알립니다. 응답 대기 한도는 30초에서 120초로 늘립니다.
- Node 버전이 다르면 26.15.0을 쓰는 방법을 오류 메시지에 적습니다.

**확인 방법**

- 환경 변수 조합 네 가지(둘 다 있음, 하나만 있음, 직접 지정, 없음)를 테스트로 고정합니다.
- Docker를 켜고 실제 모델 E2E 11개를 끝까지 돌립니다. 이번 조사에서는 돌리지 않았습니다. 팀 대기 사례(L04)가 모델이 대기 도구를 부르지 않아 실패하면 PR 26에서 고칠 문제로 기록하고 병합합니다.

**효과(추정)** `bun run --cwd frontend test:e2e:live` 한 줄로 돌릴 수 있습니다. 한 번에 약 3~5달러가 듭니다.

**되돌리기** 연결 함수, 기본 모델, 단가표, 한도를 되돌립니다.

**고칠 파일** `frontend/scripts/run-e2e-lane.mjs`, `frontend/scripts/e2e-lane-runtime.mjs`, `frontend/scripts/e2e-lane-contract.test.mjs`, `frontend/scripts/e2e-egress-guard-cli.mjs`, `backend/app/seed/e2e_llm.py`, `frontend/e2e/team-messaging-live.spec.ts`, `frontend/README.md`, `README_KO.md`, `backend/.env.example`, `docs/e2e-coverage.md`

#### PR 25. 모델 응답 녹화본으로 게이트웨이 응답 형식 확인하기

크기 중간 · 바로 시작 가능

SDK나 LangChain을 올릴 때 응답 형식이 달라지면 지금은 사람이 직접 써 봐야 압니다.

- `claude-sonnet-5-5`로 11가지를 녹화합니다. 일반 답변, 스트리밍, 도구 호출 하나와 둘, 도구 결과 뒤 답변, 잘린 답변, 잘린 도구 호출(스트리밍과 일반), 생각이 필요한 질문, 무시되는 설정, 한도를 넘긴 요청(400), 없는 모델입니다.
- 저장할 항목을 정해 두고 그것만 저장합니다. 응답 헤더는 저장하지 않고, ID와 시각은 고정값으로 바꾸며, 질문은 지어낸 문장만 씁니다. 저장하기 전에 실제 주소와 키가 들어 있는지 로컬에서 비교하고, 하나라도 있으면 저장하지 않습니다. 저장소가 공개되어 있기 때문입니다.
- 게이트웨이가 저장해 둔 답이나 다른 모델의 답을 돌려줄 수 있으므로, 녹화할 때는 `cache: {"no-cache": true}`와 `disable_fallbacks: true`를 보내고 응답 헤더로 다시 확인합니다.
- 녹화로 만들기 어려운 경우는 응답을 손으로 적어 둡니다. 연결이 일찍 끊긴 경우, 스트림 중간에 오류가 담겨 오는 경우, 모델이 답변을 거절한 경우입니다.
- PR에서는 재생만 합니다. 네트워크 요청이 하나라도 나가면 실패합니다. 녹화한 날짜와 모델을 함께 저장하고 60일이 지나면 CI가 경고합니다.
- `record_llm_contract.py --check`는 실제로 호출해 형식만 비교합니다. 답은 매번 조금씩 다르므로 허용하는 형식을 여러 개 저장하고, 세 번 연속 벗어날 때만 알립니다. 필요할 때 사람이 돌립니다.

**확인 방법**

- 마지막 조각의 비용을 빠뜨리거나 도구 호출 형식을 바꿔 실패하는지 확인합니다.
- 모르는 항목이나 자리표시자가 아닌 주소가 녹화 파일에 있으면 실패하는 테스트를 함께 커밋합니다.
- 새 녹화본은 사람이 읽어 본 뒤 PR에 올립니다.

**효과** 라이브러리를 올린 PR에서 바로 알 수 있습니다. 첫 사례는 약 3초, 그다음부터는 한 건에 1~3ms 걸립니다.

**되돌리기** 폴더를 지우면 됩니다.

**고칠 파일** `backend/tests/llm_contract/` (새 파일), `backend/scripts/record_llm_contract.py` (새 파일), `backend/tests/authz/lease_provider_wire.py`, `backend/tests/test_openai_prompt_cache.py`, `docs/e2e-coverage.md`

#### PR 26. 현재 모델에서 드러난 제품 문제 고치기

크기 큼 · PR 25 뒤

실제 호출로 확인한 제품 문제입니다. 사용자에게 보이는 동작이 바뀌므로 테스트 개선과 PR을 나눕니다.

- 출력 한도에 걸려 잘린 도구 호출은 실행하지 않습니다. 완성된 메시지의 `finish_reason`이 `length`면 빈 답변처럼 한 번 다시 요청하고, 그래도 잘리면 지금 있는 출력 한도 오류로 끝냅니다. `reliability.py`에 11줄을 넣어 스트리밍 두 방식과 일반 방식에서 모두 막히는 것을 확인했습니다. 하위 에이전트와 모델을 직접 부르는 두 곳에도 넣습니다.
- 도구를 꼭 쓰라는 지정이 무시될 때의 처리를 두 곳에 넣습니다. 출력 형식을 정한 에이전트 단계는 한 번 더 요청한 뒤 지금과 같은 `schema_invalid`로 끝냅니다. 팀 대기는 대기 도구만 주고 한 번 더 요청한 뒤, 새로 정한 오류로 끝냅니다. AI 편집과 워크플로 모델 단계는 이미 다시 시도하므로 고치지 않습니다.
- 온도 설정을 받지 않는 모델에는 값을 보내지 않고 화면에서도 숨깁니다. 규칙은 `model_provider_builders.py` 한곳에 두고 게이트웨이, OpenRouter, Anthropic 직접 연결이 함께 씁니다. Anthropic에 직접 연결하면 지금은 기본값 0.7 때문에 요청이 나가기 전에 오류가 납니다.
- 기억 설정을 처음 만들 때 요청 두 개가 겹치면 하나가 실패하는 문제를 고칩니다.

**확인 방법**

- 잘린 호출, 완전한 호출, 일반 답변을 두 모델 경로와 세 실행 방식에서 확인합니다. 하위 에이전트에서도 확인합니다.
- 텍스트로만 두 번 답하면 정한 오류로 끝나는지 확인합니다.
- 온도를 다시 보내게 하면 PR 25의 녹화 테스트가 실패하는지 봅니다.

**효과** 사용자가 요청하지 않은 불완전한 작업이 실행되는 일을 막습니다. 게이트웨이로만 확인했으므로 다른 공급자는 PR에서 따로 확인합니다.

**되돌리기** 항목마다 커밋을 나눕니다.

**고칠 파일** `backend/app/agent_runtime/runtime/reliability.py`, `backend/app/agent_runtime/deep_agent_factory.py`, `backend/app/agent_runtime/prepared_child_stack.py`, `backend/app/workflows/ai_edit.py`, `backend/app/workflows/node_steps.py`, `backend/tests/authz/test_lease_empty_completion.py`, `backend/app/team/live.py`, `backend/app/agent_runtime/structured_output.py`, `backend/app/agent_runtime/agent_invoke_runner.py`, `backend/app/agent_runtime/model_provider_builders.py`, `backend/app/agent_runtime/lease_model_factory.py`, `backend/app/services/model_test.py`, `backend/app/skills/intake/paid.py`, `backend/app/skills/intake/evaluation_gateway.py`, `backend/tests/test_model_factory.py`, `frontend/src/components/agent/model-sampling-settings.tsx`, `frontend/src/components/agent/model-sampling-settings.test.tsx`, `backend/app/services/agent_memory_settings.py`, `backend/app/services/memory_writes.py`

### 7단계. 끝난 도구 정리

같은 파일을 고치는 PR이 모두 끝난 뒤 마지막에 합니다.

#### PR 27. 끝난 증빙 도구와 실행 중인 스크립트의 연결 끊기

크기 중간 · PR 2, 3, 12, 14, 17, 18, 20, 23 뒤

CI가 쓰는 스크립트 9곳이 끝난 계획의 증빙 도구를 불러 씁니다. 먼저 연결만 끊습니다.

- CI가 쓰는 함수 두 개(약 35줄)와 오류 클래스를 작은 모듈로 옮기고 증빙용 분기를 지웁니다.
- CI가 쓰지 않는 PostgreSQL 실행 이름 다섯 개(`stream-resume`, `run-lifecycle stream-resume`, `queue-concurrency`, `agent-lifecycle`, `company-administration`)와 task7 결과 처리를 지웁니다. 대신 PR 12의 파일 지정을 씁니다. `migration-roundtrip`과 `self-test`는 남깁니다.
- 이 이름을 받는 스크립트와 이 이름으로 확인하는 테스트를 함께 고칩니다. API 접근 계획에서는 이 이름으로 돌리라는 안내와 `scripts/postgres_company_suite.py` 링크를 뺍니다.
- 워크플로, 훅, `package.json`에 적힌 스크립트에서 시작해 import를 따라가고, 끝난 도구가 하나라도 나오면 실패하는 테스트를 둡니다.
- 경로 제한, 파일 소유자, 심볼릭 링크, 비밀값 검사는 그대로 둡니다.

**확인 방법**

- PostgreSQL 한 묶음과 스모크를 돌려 결과 파일의 항목, 판정, 테스트 목록이 전과 같은지 비교합니다. 실행 번호와 시각은 원래 매번 다릅니다.

**효과** 판정과 동작은 그대로입니다. 다음 PR에서 안전하게 지울 수 있습니다.

**되돌리기** 동작이 같으므로 되돌리기 쉽습니다.

**고칠 파일** `scripts/repository_provenance.py` (새 파일), `scripts/combine_backend_coverage.py`, `scripts/run_coverage_gate.py`, `scripts/e2e_cleanup_checker.py`, `scripts/e2e_runner_contract.py`, `scripts/isolated-manifest.py`, `scripts/postgres_manifest_io.py`, `scripts/postgres_cleanup_checker.py`, `scripts/postgres_runner_runtime.py`, `scripts/postgres_test_runner.py`, `scripts/run-isolated-postgres-tests.sh`, `scripts/check-isolation-cleanup.py`, `scripts/cleanup_discovery_claims.py`, `backend/tests/test_coverage_governance.py`, `backend/tests/test_e2e_cleanup_checker.py`, `backend/tests/test_postgres_runner_lifecycle.py`, `backend/tests/test_postgres_failure_diagnostics.py`, `backend/tests/test_postgres_timeout_progress.py`, `backend/tests/test_postgres_company_administration_catalog.py`, `backend/tests/test_postgres_company_administration_receipt.py`, `backend/tests/test_postgres_stream_resume_contract.py`, `backend/tests/test_postgres_run_lifecycle_composite_contract.py`, `backend/tests/test_postgres_queue_concurrency_contract.py`, `backend/tests/authz/test_agent_lifecycle_fixture.py`, `backend/tests/authz/test_agent_lifecycle_history_receipt.py`, `backend/tests/test_live_script_imports.py` (새 파일), `docs/exec-plans/active/2026-12-13-moldy-api-access-plan.html`

#### PR 28. 끝난 증빙 도구 삭제

크기 큼 · PR 27 뒤

어디에서도 부르지 않는 스크립트와 그 테스트입니다.

- 최종 판정 도구(`final_attempt_*.py`), 작업 장부 도구(`operation_ledger_*.py`, `append-operation.py`), 프로젝트 관문 도구(`project_gate_*.py`, `run-project-gate.sh`), 계획 기록 도구(`plan_history_contract.py`), task10 검토 도구(`task10_*.py`), 쓰지 않는 PostgreSQL 묶음을 지웁니다. 각각의 테스트와 시험 자료도 함께 지웁니다.
- 남는 테스트가 함께 쓰던 도우미 두 개(`load_module`, `synthetic_docker_identity`)는 먼저 다른 파일로 옮깁니다.
- 이 도구를 언급하는 문서 파일 7개를 고칩니다. 기록은 git에 남습니다.
- 이름이 비슷한 제품 테스트는 지우지 않습니다. `backend/tests/authz/test_task10_*`, `backend/tests/authz/task10_*.py`와 `backend/tests/architecture/`의 실행 서비스 분리 테스트, 원본 계약 테스트가 해당합니다.

**확인 방법**

- 코드, 워크플로, 진행 중인 계획 문서에 지운 이름이 남아 있지 않은지 검색합니다.
- 수집되는 테스트 수가 지운 만큼만 줄었는지, 커버리지가 그대로인지, 문서 검사가 통과하는지 확인합니다.

**효과** 테스트 610개와 코드 약 24,000줄이 줄고, 네 묶음의 작업자 16개를 합쳐 매번 약 470초를 덜 씁니다. 한 묶음에서 줄어드는 대기 시간은 4~57초입니다.

**되돌리기** git에서 되살립니다.

**고칠 파일** `scripts/final_attempt_*.py`, `scripts/operation_ledger_*.py`, `scripts/project_gate_*.py`, `scripts/project-gates.json`, `scripts/run-project-gate.sh`, `scripts/project-restart-plan-contract.json`, `scripts/append-operation.py`, `scripts/plan_history_contract.py`, `scripts/check_plan_history.py`, `scripts/postgres_company_suite.py`, `scripts/postgres_task7_receipt.py`, `scripts/check_project_facts.py`, `backend/scripts/task10_*.py`, `backend/tests/project_gate_wave_support.py`, `backend/tests/test_cleanup_docker_identity.py`, `backend/tests/test_cleanup_docker_trust.py`, `backend/tests/test_docs_consistency.py`, `docs/design-docs/adr-032-verification-isolation.md`, `docs/design-docs/adr-023-org-authz.md`, `docs/exec-plans/active/2026-12-14-subagent-messaging.md`, `docs/exec-plans/active/2026-12-14-subagent-messaging.html`, `docs/exec-plans/active/org-authz-progress.md`, `docs/org-authz/org-authz-u05-study.md`, `docs/qa/instruction-ablation/REPORT.md`

## 하지 않을 것

- 바뀐 파일과 관련된 테스트만 돌려 PR을 통과시키지 않습니다. 병합 직전에 전체를 한 번 더 확인할 [머지 큐](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue)가 없어, 빠뜨린 실패가 main에 바로 들어갑니다.
- 단위 묶음 수를 늘리지 않습니다. 준비 시간이 묶음마다 되풀이되어 얻는 것이 적습니다.
- 화면을 픽셀 단위로 비교하는 테스트를 넣지 않습니다.
- 공개 저장소에 E2E 추적 파일이나 비밀값을 올리지 않습니다.
- 단위 테스트 전체를 PostgreSQL로 옮기지 않습니다. 잠금처럼 SQLite로 확인할 수 없는 것만 PostgreSQL에 둡니다.
- 초안 마이그레이션 테스트 9개 파일은 PR에 남깁니다. 옮겨도 묶음마다 13~46초만 줄고, 검토한 초안이 실제 마이그레이션에서 빠지지 않게 [일부러 남긴 것](org-authz-progress.md)입니다.

## 위험과 대비

- 빨라지면서 숨은 순서 의존이 드러날 수 있습니다. 분배 방식을 바꾸는 PR 14, 17, 19는 시험 브랜치의 GitHub 러너에서 여러 번 돌린 뒤 병합합니다.
- SQLite는 쓰기를 한 번에 하나만 받습니다. 첫 세션이 저장하기 전에 다른 세션으로 쓰는 제품 코드는 새 테스트 DB에서 5초를 기다립니다. 전체를 돌려 찾은 3개는 PR 5에서 고치고, 새로 생기면 경고에 테스트 이름이 나옵니다.
- PostgreSQL을 병렬로 돌리면 남은 짧은 제한이 더 빡빡해집니다. PR 7을 먼저 병합하고, 시간에 민감한 파일은 한 줄로 도는 묶음에 모으고, 한 묶음만 20번 돌려 본 뒤 넓힙니다.
- 로컬에서 줄어든 비율이 CI와 다를 수 있습니다. PR마다 묶음별 시간을 전후로 비교하고, 줄지 않으면 되돌립니다.
- 러너를 기다리는 시간이 늘 수 있습니다. PR 하나의 잡이 17개에서 24개쯤으로 늘고 병합마다 E2E가 돕니다. GitHub PR은 한 번에 두 개까지만 진행하고, 주간 보고서에서 기다린 시간을 함께 봅니다.
- 전체 E2E가 한꺼번에 실패할 수 있습니다. 시험용 로그인은 60분 동안만 유효한데 최근 야간 실행은 55분까지 걸렸습니다. PR 21에서 먼저 유효 시간을 늘립니다.

## 나중에 다시 볼 것

지금의 느림과 간헐 실패를 줄이는 데 도움이 적어 뺐습니다. 1차 목표를 이룬 뒤 다시 봅니다.

- 바뀐 줄의 커버리지 확인, 워크플로 보안 검사(zizmor), 중복 테스트 분석과 변이 테스트, 테스트 데이터 공장, Playwright 전용 브라우저 이미지.
- `frontend/tests`의 타입 오류 39개(파일 23개). 테스트 폴더가 타입 검사 대상이 아니라 쌓인 것으로, 테스트 결과에는 영향이 없습니다.
- 문서만 바꾼 PR에서 무거운 잡 건너뛰기. 12월 병합 78개 중 1개만 해당합니다.
- 시계 바꿔 넣기, 네트워크 소켓 차단, 끝나지 않은 비동기 작업 검사, 단위 테스트 순서 섞기. 공통 원인을 먼저 없애고 PR 9의 야간 기록을 본 뒤 필요한 것만 고릅니다.
- GitHub에서 필수 체크를 강제하는 일. `.github/rulesets/required-ci.json`이 준비돼 있고, 그 전까지는 PR 4의 병합 스크립트가 대신합니다.

## 참고한 사례

| 방식 | 참고한 곳 | PR |
|---|---|---|
| 실패를 기다리지 않고 보여 주기 | [Sentry](https://github.com/getsentry/sentry/blob/300ebe3a30/.github/workflows/scripts/report-backend-test-failures.js), [three.js](https://github.com/mrdoob/three.js/blob/db6de4683c/.github/workflows/report-e2e.yml) | PR 2 |
| 작업자마다 DB를 따로 두기 | [Mealie](https://github.com/mealie-recipes/mealie/pull/8473), [Onyx](https://github.com/onyx-dot-app/onyx/pull/18877). 틀 DB에 연결이 남아 복사가 막힌 [Mergify의 사례](https://mergify.com/blog/postgres-database-per-test-sqlalchemy)도 봅니다 | PR 5, 17 |
| 테스트가 도는 동안 메모리 정리 줄이기 | [Dify](https://github.com/langgenius/dify/pull/45388), [Airflow](https://github.com/apache/airflow/pull/78932) | PR 5 |
| 격리 목록에 만료일 두기 | [PostHog](https://github.com/PostHog/posthog/blob/de8fe06d82/tools/hogli-commands/hogli_commands/quarantine/core.py), [GitLab](https://handbook.gitlab.com/handbook/engineering/testing/quarantine-process/) | PR 8 |
| 새 테스트를 여러 번 돌려 보기 | [PostHog](https://github.com/PostHog/posthog/blob/99fccc7116/.github/scripts/verify-playwright-new-tests-and-snapshots.sh), [Luo 외의 연구(2014)](https://huang.isis.vanderbilt.edu/cs8395/paper/flakytest.pdf) | PR 8, 9 |
| push 전에 바뀐 파일에 맞는 검사만 돌리기 | [PostHog](https://github.com/PostHog/posthog/blob/a982e8b470/tools/hogli-commands/hogli_commands/ci_preflight.py) | PR 10, 11 |
| 저장소 전체를 훑는 검사를 모으고 고치는 명령 알려 주기 | [PostHog](https://github.com/PostHog/posthog/blob/1bcbdb9111/posthog/test/repo_invariants/README.md), [Kubernetes](https://github.com/kubernetes/kubernetes/blob/082d04543/hack/lib/verify-generated.sh) | PR 11, 13 |
| 커버리지 측정을 `sysmon`으로 바꾸기 | [PyPI](https://blog.trailofbits.com/2025/05/01/making-pypis-test-suite-81-faster/), [PostHog](https://github.com/PostHog/posthog/pull/104782) | PR 14 |
| 파일을 먼저 고르고 불러오기 | [Sentry](https://github.com/getsentry/sentry/pull/127943) | PR 14, 16 |
| 모델 응답 녹화본으로 CI 돌리기 | [n8n](https://github.com/n8n-io/n8n/blob/e01626969/packages/quality/testing/playwright/tests/e2e/instance-ai/README.md), [LiteLLM](https://github.com/BerriAI/litellm/blob/caf565a56/.github/workflows/e2e_record_replay.yml) | PR 25 |
