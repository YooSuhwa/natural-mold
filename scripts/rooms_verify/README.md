# Rooms 3-0 구독 기준선

## Office 실사용 검증

아래 스크립트는 실제 요청과 결과를 남길 수 있으므로 로컬의 격리된 테스트 룸에서만 실행한다. 공통 인자는 순서대로 `http://127.0.0.1:<port>`, 테스트 계정과 룸 정보가 담긴 JSON 파일, 결과 디렉터리다.

- `office_independent_opinions.mjs`는 수동 배정 룸에서 사용 가능한 두 몰디에게 의견을 요청한다.
- `office_live_followup.mjs`는 화면 크기별로 업무를 요청하고 같은 업무에 수정 지시를 보낸다.
- `office_live_result_transition.mjs`는 기본 실행에서 화면 크기별로 업무를 요청한다. `--refresh`와 `--journal`은 기존 룸 이름을 다시 저장해 갱신을 일으킨다. `--journal`은 이전 업무가 두 건 이상 필요하다. `--history`는 첫 페이지보다 오래된 완료 업무를 찾을 고유한 `history_query`를 사용한다.

## 몰디 캐릭터 기준 캡처

`moldy_character_baseline.mjs`는 Office 개발 서버에서 캐릭터 기준 이미지 62장을 SwiftShader로 그린다. 편집기 미리보기 컴포넌트를 움직임 줄이기 설정으로 렌더한 59장(칸별 선택지 36, 몸 색 9, 표정 11, 조합 3)과 편집기와 같은 조명·바닥·카메라에 계절 모자 2장과 팀장 띠 1장을 그린 3장이다. 사례 목록은 스크립트에 고정되어 있어 소품이 늘어도 62장을 유지한다. 렌더러 문자열이 SwiftShader가 아니거나 네 체형이 같은 그림이면 실패한다. 결과 폴더에는 PNG와 `manifest.json`(base, head, dirty, 렌더러, 전체·편집기·장면 장수, 소요 시간, 운영체제, Chromium 판, 이미지 크기 256, 기기 픽셀 비율 1, 기존 performance)이 생긴다.

```sh
bun run --cwd office dev --host 127.0.0.1 --port 4371 --strictPort --force
node scripts/rooms_verify/moldy_character_baseline.mjs http://127.0.0.1:4371 /tmp/baseline-a
node scripts/rooms_verify/moldy_character_baseline.mjs http://127.0.0.1:4371 /tmp/baseline-b --compare /tmp/baseline-a
```

`--compare`는 같은 이름의 PNG를 RGBA로 읽어 차이 화소 수와 최대 채널 차이를 출력하고 차이가 있거나 장수가 다르면 종료 코드 1을 반환한다. 저장소에 커밋한 기준 이미지는 `packages/moldy-character/fixtures/baseline/`에 있다. 운영체제나 Chromium 판이 다르면 SwiftShader 결과도 달라질 수 있으므로 비교 대상은 같은 컴퓨터에서 기준 커밋을 체크아웃한 워크트리로 캡처한 결과로 한다. 기준 워크트리는 `git worktree add --detach ../wt/moldy-character-base <기준 커밋>`으로 만들고 `bun install --frozen-lockfile` 뒤 포트 4372로 띄운다. 같은 폴더에서 테스트나 빌드를 실행했다면 개발 서버를 `--force`로 다시 시작한다. `manifest.json`의 `performance`에는 `/office/studio?measure`를 GPU 사용 Chrome, 창 1280×720에서 5회 측정한 기본 외형과 소품 장착 구성의 fps, 프레임 간격, CPU·GPU 렌더 시간과 회차 간 변동 폭, 허용 폭을 기록했다.

비교할 때 기준 쪽 `manifest.json`의 운영체제, Chromium 판, 렌더러가 지금 실행과 다르면 다른 환경의 결과로 보고 실패한다. 출력 폴더와 `--compare` 폴더가 같으면 실행하지 않는다. 실행할 때마다 출력 폴더의 PNG를 지우고 다시 쓰며 기존 `manifest.json`의 `performance`는 그대로 둔다. `manifest.json`의 `base`는 캡처한 코드의 `origin/main` 분기점이고 `head`와 `dirty`는 캡처 시점의 HEAD와 추적 파일 변경 여부다. 기준 이미지를 그 이미지를 만든 코드와 같은 커밋에 넣으면 `head`는 그 커밋의 부모나 수정 전 해시가 되고 rebase하면 이력에서 사라질 수 있으므로 비교 기준은 `base`로 확인한다. 기본은 이 스크립트가 있는 저장소의 값이고 다른 워크트리가 띄운 개발 서버를 캡처할 때는 `--source <그 워크트리>`를 준다. git 정보를 읽지 못하면 종료 코드 2로 끝난다.

`moldy_character_measure.mjs`는 같은 측정을 다시 하고 판정한다. `run`은 측정 화면을 한 번 열어 결과 JSON을 쓴다. 측정 완료 문구가 아니거나 기본 외형과 소품 장착 구성 중 하나라도 없거나 페이지 오류, 이동 실패, 120초 시간 초과가 있으면 결과에 `complete: false`와 오류를 적고 종료 코드 1로 끝난다. 기본은 GPU 사용 Chrome(headless, Metal)이고 `sw`를 주면 SwiftShader로 연다. `summarize`는 여러 회차의 결과로 `performance`(구성별 fps, 프레임 간격, CPU·GPU 렌더 시간, 회차 간 변동 폭, 허용 폭 = 5%와 변동 폭 중 큰 값)를 만들어 manifest에 쓴다. `judge`는 기준 커밋과 대상 커밋을 같은 기기, 같은 브라우저, 같은 창 크기에서 번갈아 3회씩 잰 결과로 구성마다 fps 중앙값이 기준의 95% 이상인지, CPU·GPU 렌더 시간 95백분위의 중앙값이 기준 쪽의 (1 + 허용 폭)배 이하인지 판정한다. GPU 값이 없거나 유효 프레임이 90% 미만인 회차가 있으면 통과하지 않는다. `summarize`는 정확히 5회, `judge`는 양쪽 정확히 3회의 완료된 GPU 측정만 받는다. 모든 회차의 브라우저 판과 GPU 이름이 같고 측정 캔버스가 1256×468, 직원이 6명이어야 하며, `judge`는 측정 시각 순으로 기준과 대상이 번갈아 나오는지와 모든 회차가 manifest의 `performance.device`와 같은 기기인지도 확인한다. 허용 폭은 같은 기기에서 잰 0b 측정에서만 유효하다. 어긋나면 판정하지 않고 종료 코드 1로 끝난다.

```sh
node scripts/rooms_verify/moldy_character_measure.mjs run http://127.0.0.1:4372 /tmp/base-1.json
node scripts/rooms_verify/moldy_character_measure.mjs run http://127.0.0.1:4371 /tmp/candidate-1.json
node scripts/rooms_verify/moldy_character_measure.mjs judge <기준 이미지 폴더>/manifest.json \
  --base /tmp/base-1.json /tmp/base-2.json /tmp/base-3.json \
  --candidate /tmp/candidate-1.json /tmp/candidate-2.json /tmp/candidate-3.json
```

## 로그인 입력 지연

`login_input_latency.mjs`는 로그인 화면(`/login`)의 입력 지연을 잰다. `run`은 GPU 사용 Chrome(headless, Metal, 1280×800)으로 화면을 열고 몰디 첫 프레임 2초 뒤부터 마우스를 2초 동안 화면을 가로질러 움직이며 50ms 이상 긴 작업 수를 센다. 긴 작업은 부모 문서에서만 관측한다(같은 출처 iframe의 긴 작업도 부모 문서에 잡힌다). 이어 아이디 칸에 20자를 입력하며 키마다 `event.timeStamp`부터 다음 `requestAnimationFrame` 콜백에서 보낸 `MessageChannel` 메시지가 도착할 때까지의 시간을 캡처 단계 keydown 처리기에서 잰다. 키 입력 20개를 모두 재지 못하거나 페이지 오류가 있으면 `complete: false`와 종료 코드 1로 끝난다. `summarize`는 같은 브라우저, 같은 GPU, 같은 로그인 렌더러로 잰 정확히 3회의 완료 기록에서 긴 작업 수와 키 입력 95백분위의 중앙값과 회차 간 변동 폭(최댓값/최솟값 − 1)을 낸다. `judge`는 첫 인자로 커밋 2c 변동 폭을 받고, 같은 브라우저·GPU에서 기준과 대상을 번갈아 잰 각 3회로 대상 긴 작업 수 중앙값이 기준 최댓값 이하인지, 대상 키 입력 95백분위 중앙값이 기준 중앙값의 (1 + 허용 폭)배 이하인지(허용 폭은 5%와 변동 폭 중 큰 값) 판정한다. 몰디 첫 프레임은 iframe 방식과 페이지 안 캔버스 모두 `data-renderer="webgl2"`가 붙는 시점으로 본다.

```bash
node scripts/rooms_verify/login_input_latency.mjs run <출처> /tmp/login-1.json
node scripts/rooms_verify/login_input_latency.mjs summarize /tmp/login-1.json /tmp/login-2.json /tmp/login-3.json
node scripts/rooms_verify/login_input_latency.mjs judge 0.126 --base /tmp/base-1.json /tmp/base-2.json /tmp/base-3.json \
  --candidate /tmp/cand-1.json /tmp/cand-2.json /tmp/cand-3.json
```

## 일반 대화 구독 계측

Rooms 도입 전의 일반 1:1 웹 대화를 계측한다. 한 소유자의 여러 탭에 해당하는 인증 HTTP 클라이언트가 같은 실행의 AG-UI 읽기 스트림을 구독한다. Rooms 화면이나 여러 사용자의 권한 검증은 이후 단계에서 다룬다.

Python 3.12, 잠긴 backend 의존성, PostgreSQL 16 실행 파일과 `pg_stat_statements`가 필요하다. 저장소 루트에서 새 결과 디렉터리를 지정한다. `VERIFY_PG_BIN`으로 PostgreSQL의 `bin` 경로를 지정할 수 있다.

```sh
mkdir -p "$PWD/output/e2e-captures"
run_dir=$(mktemp -d "$PWD/output/e2e-captures/rooms-baseline-XXXXXXXX")
python_bin="$PWD/backend/.venv/bin/python"
"$python_bin" scripts/rooms_verify/stack.py up --run-dir "$run_dir/stack" \
  --revision 9a70206e5ae23989c13c7a35b96be690ff9b6245
trap '"$python_bin" scripts/rooms_verify/stack.py down --run-dir "$run_dir/stack"' EXIT
"$python_bin" scripts/rooms_verify/baseline.py "$run_dir/stack/private.json" --out "$run_dir/trials"
"$python_bin" scripts/rooms_verify/report.py "$run_dir/trials" "$run_dir/report"
```

스택은 지정한 리비전에서 앱과 마이그레이션을 추출하고 임시 데이터베이스·API를 루프백에서 실행한다. 앱은 RLS를 강제한 일반 DB 역할과 기본 연결 풀 10+20을 사용한다. 부하 조건별로 회사 설정 API를 통해 웹 보호를 끄거나 공통 검출기의 가림 정책을 적용한다.

각 정책에서 독자 수 0·10·50·100, 120ms 간격 접속과 일제 접속을 각각 세 번 측정한다. 검증 서버는 4개까지 첫 읽기를 시작하고, 대기를 포함해 최대 100개를 받는다. 대기 4초를 넘기면 503과 `Retry-After: 1`을 보낸다. 접수 제한은 이 시험 서버에만 적용한다. 보호 장치를 소스에 포함하지 않은 #420 서버의 무제한 일제 접속은 이 결과로 판단할 수 없다.

구독이 열린 뒤 유휴 10초와 초당 1회씩 합성 메시지를 쓰는 10초를 구분한다. 각 메시지는 실제 출력 검사와 저널 저장 서비스를 통과한다. PostgreSQL의 해당 트랜잭션 커밋 시각부터 클라이언트가 디코딩한 AG-UI 메시지를 메모리에 반영할 때까지를 잰다. SQL·CPU 측정에는 늦은 수신의 추가 대기가 포함되지 않는다. 단독 웹 채팅은 정책·회차당 20턴을 실제 채팅 API와 스크립트 모델로 끝까지 실행하고, 대화 생성·접수·응답·종료·제목 저장을 확인한다.

공유할 결과는 `report/`와 `trials/`에 남는다. 실행 디렉터리의 `private.json`과 `backend-env.json`에는 임시 인증 정보가 있으므로 게시 대상에서 제외한다. 종료 명령은 해당 임시 API·DB를 닫고 임시 비밀과 DB 데이터를 지운다.

## S10·S11의 초기 시험 예산

[버전 1 설정](stream-budget.v1.json)은 3-0에서 실제 사용한 조건과 이후 Rooms에서 검증할 값을 따로 둔다. S10·S11은 API 두 복제본에서 실행한다. 복제본마다 Rooms DB 구간은 최대 여섯 개이고 각 구간은 연결을 하나만 쓴다는 가정이다. 최초 접수 네 건과 공유 읽기·전송 직전 확인 등이 이 여섯 개를 함께 사용한다. 평상시 풀 열 개 중 네 개를 일반 채팅·쓰기 몫으로 잡는다. overflow 20개는 이 계산에서 제외한다. 실제 여유는 혼합 부하에서 일반 채팅·쓰기 p95와 풀 대기로 판정한다.

유휴 권한 확인과 누락된 깨우기의 저널 재확인은 룸·복제본별로 1초마다 묶어 수행한다. 본문을 보내기 직전에는 현재 권한을 별도로 확인한다. 독자 한 명의 전송 대기열은 64건, 인코딩 후 256KiB, 가장 오래된 항목 3초를 초기 상한으로 둔다. 100명 기준 대기열 본문 예산은 전체 25MiB이며 런타임 객체·소켓 버퍼는 별도로 관찰한다. 어느 상한이든 넘으면 해당 구독만 닫고 마지막 적용 커서에서 복구한다. 이 값은 S10의 혼합 부하와 S11의 느린 독자·철회·복구 시험을 통과한 뒤 조정한다.

## Rooms 3-1 관리·접근 권한 검수

PostgreSQL 16, Docker의 `openfga/openfga:v1.23.0` 이미지, Node.js 26.15.0, 잠금 파일과 일치하는 Python 및 Bun 의존성, Playwright Chromium을 준비한다. 검수할 커밋과 아직 없는 결과 디렉터리를 지정한다.

```sh
backend/.venv/bin/python scripts/rooms_verify/management_gate.py \
  --revision HEAD \
  --output output/e2e-captures/20261203-rooms-3-1/run-01
```

각 권한 모드마다 새 DB와 OpenFGA 저장소를 만든다. 두 조직에 가입한 서로 다른 일반 사용자가 로그인해 룸 목록, 직접 접근, 초대, 철회 및 보관을 확인한다. enforce에서는 실제 브라우저 두 세션에서 조직을 전환하고 데스크톱과 모바일 탐색을 검수한다. 합성 룸 이름은 검색 시험을 위해 격리 DB에 넣는다. 생성, 초대, 역할 변경과 삭제 작업은 제품 API를 통과한다. 조직 설정을 끈 뒤에도 현재 권한이 있는 기존 룸을 읽을 수 있는지 확인한다. 새 쓰기는 거절돼야 하며, 조직 설정을 다시 켜면 복구돼야 한다. 전역 긴급 중지는 같은 DB에 연결한 별도 API 프로세스에서 켜고 기존 기록의 접근 차단을 확인한다.

`management.json`에는 제품 커밋, 모드별 HTTP·DB 검사 결과와 목록의 SQL·OpenFGA 호출 수가 기록된다. `browser/`에는 화면 검사 결과와 PNG 캡처가 남는다. `--mode legacy|shadow|enforce`로 한 모드만 실행하면 결과에 단일 모드 실행이라고 표시한다.

공유 요청을 저장한 뒤 OpenFGA 반영이 늦어지는 상황은 별도 스택에서 재현한다. 지정한 룸·멤버의 튜플 쓰기만 일시 차단하고 정상 요청의 201, 지연 요청의 202, 반영 전 조회 거절과 백그라운드 재시도 후의 첫 조회를 대조한다. `--browser`는 두 사용자의 실제 브라우저로 공유 대기 표시가 반영 완료로 바뀌는 흐름도 검수한다.

```sh
backend/.venv/bin/python scripts/rooms_verify/room_pending_grant.py --browser \
  --revision HEAD \
  --output output/e2e-captures/20261203-rooms-3-1/run-01/pending-grant.json
```

## Rooms 3-2 내부 실행

Node 26.15.0, 저장소의 잠긴 backend·frontend 의존성, Playwright Chromium, PostgreSQL 16,
로컬 Docker의 `openfga/openfga:v1.23.0` 이미지를 준비한다. 다음 명령은 지정한 제품
커밋에서 시나리오별로 새 DB와 OpenFGA 저장소, API와 워커 프로세스를 실행한다.

```sh
backend/.venv/bin/python scripts/rooms_verify/work_gate.py \
  --revision HEAD \
  --output output/e2e-captures/20261203-rooms-3-2/run-01
```

합성 사용자와 에이전트를 구성하고 허용된 고정 문구를 기승인 메시지로 저장한 뒤
제품 배정 서비스부터 실행한다. 기본 모델 응답은 기존 E2E scripted provider가 생성한다.
준비된 실행의 하위 작업 검수에는 로컬 OpenAI 호환 HTTP 서버가 고정 응답을 돌려준다.
큐, 워커, LangGraph 체크포인트, 도구, 승인 API와 권한 검사는 실제 제품 구현을 사용한다.
검증용 워커는 실제 프로세스를 종료할 시점과 모델·도구 호출 횟수를 관찰한다.

`--scenario`로 한 시나리오를 선택할 수 있다.

| 값 | 관찰 대상 |
| --- | --- |
| `targets` | 두 담당자에게 보내는 중단된 전달의 복구, 재배정, 원 요청자의 동의 |
| `approval` | 두 작업의 승인 대기와 슬롯 반환, 승인·만료·철회 뒤 재개, 요청자의 질문 선택과 원래 체크포인트 복원 |
| `runtime` | 워커가 없을 때의 API 실행, 워커 종료 후 같은 런 인수, 사용량 귀속, 모델·도구 권한 변경, 개인 기억 격리와 하위 작업 중복 호출 방지 |
| `limits` | 작업 수, 동시 실행, 시간과 비용에 대한 요청·룸 한도 |
| `omission` | 별도 워커에서 룸 실행 문맥을 누락한 경우의 거절과 정상 워커의 대조 실행 |
| `visibility` | 조직·멤버십·기간별 공개 글, 배정, 상세 내역, 파일의 수신 범위 |
| `browser` | 두 사용자의 승인함과 알림 벨, 요청자의 화면 결정과 실제 워커 재개 |

`work.json`에서 제품 커밋, 검증 스크립트 해시, 시나리오별 판정과 워커 종료를
확인한다. 각 시나리오의 세부 기록과 브라우저 캡처도 지정한 결과 디렉터리에 남는다.
`--scenario preflight`는 환경, 로그인, 체크포인트 테이블과 워커 접수 가능 상태를
먼저 확인한다.

## Rooms 3-3 타임라인

검수 한 회차는 PostgreSQL 16과 전용 OpenFGA 저장소 하나, API 복제본 두 개, 작업자
한 개를 사용한다. 두 API와 작업자는 같은 비소유 DB 계정으로 접속한다. 제품 코드는
`--revision`에 지정한 커밋에서 가져온다. 결과 폴더는 회차별로 새로 지정한다.

```sh
backend/.venv/bin/python scripts/rooms_verify/timeline_gate.py \
  --revision HEAD --scenario faults --policy off \
  --output output/e2e-captures/20261203-rooms-3-3/faults-01
```

| 시나리오 | 확인하는 동작 |
| --- | --- |
| `preflight` | 두 API가 같은 회원을 허용하고 외부인을 거절하며 작업자가 정상 등록된다. |
| `cohort` | 일반 계정 100명이 공통 룸, 열 명씩 참여하는 열 개 룸과 각자 소유한 대화를 연다. |
| `browser` | 별도 로그인한 두 브라우저에서 작성자 표시, 직접 멘션, 병렬 배정과 편집·삭제·숨김을 검증한다. |
| `faults` | 응답·알림 유실, 프레임 중간 단절, 복제본 교체, 느린 독자와 회원 권한 철회 후의 읽기를 검증한다. |
| `history` | 두 API 복제본에서 룸 스레드를 기준 답글 앞뒤로 읽고, 고정 상한·다른 수신자 및 스레드의 토큰 거절·권한 철회·조회에 의한 업무 생성 0건을 확인한다. |
| `performance-control` | 같은 계정·복제본·보호 모드로 기존 1:1 대화의 유휴 조회와 일반 대화의 응답 시간을 측정한다. |
| `performance-smoke` | 일반 계정 열 명으로 커밋·재접속·지표 수집과 SDK 수신을 짧게 점검한다. |
| `performance-hot` | 일반 계정 100명이 한 룸을 열고 유휴·초당 한 건 게시·동시 재접속을 수행할 때 기존 1:1 채팅의 지연도 함께 측정한다. |
| `performance` | 일반 대화와 룸에 같은 조건을 적용해 독자 수, 유휴 조회, 커밋부터 적용까지의 지연과 동시 재접속을 측정한다. |
| `policy` | 실제 Schift 검사기와 워커를 사용해 텍스트 최초 저장·수신자별 공개·정책 강화·장애·재시도를 검증한다. |

12월 4일 결정에 따라 3-3의 추가 전체 부하 시험은 중지했다. 릴리스 전에는 동일 계정 다중 탭 조건의 지연을 집중 검증한다. 아래는 기존 전체 회차의 비교 방법이다.

`performance`는 동일한 제품 커밋에서 `--policy off`와 `--policy enforce`로 세 회씩 실행한다. 같은 호스트의 부하 시험은 한 번에 하나만 실행하고 매 회차 별도 출력 디렉터리를 지정한다. 각 룸 배치에서 게시하는 동안 다른 룸·다른 회사 읽기와 쓰기, 일반 채팅 60턴을 초당 한 건씩 시작해 같은 빈도·수의 단독 채팅과 완료 p95(빠른 순서로 57번째)를 비교한다. 20% 증가가 목표이며 20% 초과·25% 이하는 허용 범위로 따로 표시한다. 25%를 초과하거나 채팅이 실패하면 해당 회차는 실패다. 보호 모드·인원수·룸 배치별로 세 회차의 결과와 가장 나쁜 회차를 함께 기록한다.

`performance.json`의 유휴·게시 구간에는 복제본별 API CPU, 실제 풀 큐 대기의 횟수·누적 시간, 표본에서 관측한 송신 큐 바이트 최고치가 들어간다. PostgreSQL CPU는 격리된 postmaster와 그 하위 프로세스에서 측정한다. 연결 수의 최고치는 앱 DB 역할로 열린 연결을 약 1초 간격으로 표본 추출한 값이다.

`policy`는 Docker에 `moldy-pii-detector:local` 이미지가 필요하다.
`ROOMS_S14_MODEL_DIR`에는 `schift-io/schift-ko-pii-v7`의 고정 리비전
`9d9bc145`에서 받은 여섯 파일을 둔다. 검수기는
`docker/pii-detector/model_files.py`의 SHA-256과 각 파일이 일치할 때만
모델을 읽기 전용으로 마운트한다. 루프백에 연결한 실제 검사기와 PostgreSQL에는
합성 입력을 보내고 에이전트 응답에는 고정된 시험 모델을 사용한다.

```sh
docker compose build pii-model-fetch
ROOMS_S14_MODEL_DIR=/path/to/schift-ko-pii-v7 \
  backend/.venv/bin/python scripts/rooms_verify/timeline_gate.py \
  --revision HEAD --scenario policy --policy enforce \
  --output output/e2e-captures/20261203-rooms-3-3/policy-01
```

`timeline.json`에는 제품 커밋, 검수 코드 해시, 측정 환경과 판정이 기록된다.
개발 중 현재 검수 코드로 기존 제품을 대조하려면 `--working-probes`를 명시한다.
이 회차의 판정은 `working_probe_passed`로 기록된다.
`--scenario faults --fault-check approval --fault-check native_question`처럼 지정하면
선택한 항목만 진단한다. 이 회차의 판정은 `selected_fault_checks_passed`이고,
S11 전체 검수는 `--fault-check`를 생략해 실행한다.

## Rooms 3-5 실제 모델 평가

`routing_evaluation.py`는 제품 라우터와 같은 프롬프트·후보 검증·시간 제한으로 합성 사례 9개를 평가한다. 요청 분류, 기존 작업, 모호한 요청, 인사, 후보 설명에 섞인 지시, 16명 후보를 포함한다. 물리적 워커 실행과 권한 철회는 `single_candidate`와 `untargeted` 시나리오에서 각각 확인한다. 격리 평가용 자격증명과 회사의 유효한 `text_primary` 모델명을 확인한 뒤 실행한다.

```sh
PYTHONPATH=backend backend/.venv/bin/python scripts/rooms_verify/routing_evaluation.py \
  --output output/e2e-captures/rooms-routing-eval.json
```

평가기는 `E2E_LLM_BASE_URL`, `E2E_LLM_API_KEY`, `E2E_LLM_MODEL`을 사용한다. 결과에는 기대 후보, 실제 판정, 오선택 건수, 되묻기 건수와 지연 p95가 남는다. 시간 초과를 포함해 합성 사례 중 하나라도 예상과 다르면 종료 코드 1을 반환한다.

평가의 모든 사례가 일치하면 결과에 `evaluated_profile`이 생긴다. 자동 배정을 허용할 회사 ID와 이 값을 API의 `ROOMS_EVALUATED_ROUTING_PROFILES` JSON 설정에 연결한다. 이 값은 키를 포함하지 않으며 공급자·접속 주소·모델명·프롬프트·판정 스키마·입력 및 시간 상한에 귀속된다. 모델 재지정이나 프롬프트 변경 뒤에는 다시 평가한다. 실행 시 룸 응답 방식이 ‘1인 룸에서 자동 배정’이고 사람이 요청자 한 명이며 PII 보호가 꺼져 있어야 한다. ‘추천’, 후보 동률, 기존 작업 또는 무응답 판정은 자동 배정을 시작하지 않는다.
