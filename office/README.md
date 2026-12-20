# 몰디 오피스

제품 홈은 `/office/`에서 연다. 열람 가능한 활성 룸이 하나면 바로 들어가고, 둘 이상이면 목록에서 고른다. `/office/rooms`에서는 방이 하나여도 목록이 열린다.

시연 화면 `/office/studio`에는 여섯 직원과 접수대 전서구가 있다. 기존 룸의 직원을 연결하면 그 직원이 저장한 외형으로 여가를 시연할 수 있다. 저장소 루트에서 Node 26.15.0와 Bun 1.4.5를 사용한다.

```sh
bun install --frozen-lockfile
bun run --cwd office dev
bun run --cwd office test
bun run --cwd office build
```

## 장면 검수

| 경로 | 확인할 내용 |
| --- | --- |
| `/office/studio` | 메시 직원의 기본 조감, 이름 또는 캐릭터 선택, 드래그 회전, 확대와 이전 시점 복귀 |
| `/office/studio?render=portrait` | 원본 SDF 캐릭터를 카메라 방향에 맞춰 평면에 표시한 같은 장면 |
| `/office/studio?render=compare` | 같은 사무실의 여섯 책상에 메시와 판 방식을 번갈아 배치한 장면 |
| `/office/studio?pose=reception` | ‘접수대’를 누르면 전서구와 방문 직원이 함께 보이는 구도 |
| `/office/studio?pose=meeting` | ‘회의석’을 누르면 발표자와 질문석이 함께 보이는 구도 |
| `/office/?measure` | 같은 화면 크기로 메시 장면, 칸마다 가장 무거운 소품을 입힌 메시 장면, 판 방식 장면을 차례로 열어 GPU, 렌더링 해상도, 프레임 수, 평균 fps, p95 프레임 간격, 프레임당 CPU·GPU 렌더 시간의 중앙값과 p95, 도형·텍스처 수를 표시 |

측정은 각 장면을 약 1초간 예열한 후 4.5초간 진행한다. fps와 프레임 간격은 화면 주사율에 묶이므로 렌더링 비용은 CPU·GPU 렌더 시간으로 비교한다. GPU 시간은 `EXT_disjoint_timer_query_webgl2`가 있는 기기에서만 나오며 유효한 프레임이 90% 미만이면 비워 둔다. 측정 중 페이지를 가리거나 창 크기를 바꾸면 다시 측정해야 한다. 기기 모델과 측정 결과를 함께 기록한다. 휴대전화에서는 데스크톱에서 빌드한 뒤 같은 네트워크에서 아래 미리보기 서버의 `/office/?measure`를 연다.

```sh
bun run --cwd office preview --host <Mac의-LAN-IP> --port 4373 --strictPort
```

## 같은 출처에서 룸 열기

기본 Compose는 `http://localhost:3000`에서 게이트웨이를 제공한다. 기존 8080 주소도 사용하려면 다음과 같이 실행한다.

```sh
docker compose -f docker-compose.yml -f docker-compose.office.yml up -d --build
```

추가 주소는 `http://localhost:8080`이다. 게이트웨이는 기존 몰디 화면을 `/`, 오피스 정적 파일을 `/office/`, 백엔드를 `/api/`에서 제공한다. `/auth/callback/`, `/.well-known/`, `/v1/`도 백엔드로 전달한다. 공개 주소가 다르면 빌드 전에 `MOLDY_OFFICE_ORIGIN`으로 지정한다. 로컬 포트는 `MOLDY_OFFICE_PORT`로 바꾼다.

게이트웨이에서 `/office/availability.txt`를 확인할 수 있고 기능과 룸 접근이 허용될 때만 ‘3D로 보기’가 나타난다. Next.js만 실행하면 링크가 숨겨진다. `PROJECTS_ROOMS_OFFICE_ENABLED=false`는 설치 전체에서 오피스 접근을 중지한다. 오버레이 사용 시 백엔드는 전용 내부 네트워크에서 게이트웨이 IP 하나의 전달 헤더를 신뢰한다. 기본 서브넷이 다른 Docker 네트워크와 겹치면 `MOLDY_OFFICE_PROXY_SUBNET`과 그 안의 서로 다른 `MOLDY_OFFICE_PROXY_IP`, `MOLDY_OFFICE_PROXY_API_IP`를 지정한다.

새 룸의 업무는 `conversation.room.run@v6` 워커가 처리한다. 새 API와 워커를 함께 올리고 구버전 워커가 준비 상태에서 빠졌는지 확인한 뒤 새 업무를 받는다. 업그레이드 전에 대기 중이던 v5 업무는 기존 규약으로 재개된다. v5로 되돌리기 전에는 v6으로 시작한 업무와 질문·결재 대기를 정리한다.

Vite 개발 서버에서도 같은 경로를 쓴다. 기본 업스트림은 몰디 웹 `http://localhost:3000`과 API `http://localhost:8001`이다. 워크트리별로 `MOLDY_WEB_ORIGIN`과 `MOLDY_API_ORIGIN`을 지정할 수 있다. 한 출처에서 로그인까지 검수할 때는 몰디 웹의 빌드 환경 `NEXT_PUBLIC_API_BASE_URL`을 브라우저가 여는 Vite 주소로 지정하고, 백엔드 `CORS_ALLOWED_ORIGINS`의 첫 번째 값에도 같은 주소를 둔다.

## 원본

메시 몸체와 얼굴 UV는 프로젝트 소유자의 `3d-moldy/src/moldy.js`, 손과 젤리 재질은 `3d-moldy/src/jelly-hand.js`에서 옮겼다. 판 방식은 `mates-peruser/docs/preview/moldy.js`의 WebGL 렌더러를 사용한다. 가구는 `3d-moldy/src/office.js`와 [오피스 기획서](../docs/exec-plans/active/moldy-office-3d.html)를 기준으로 재배치했다. 전서구는 접수대 기준 그림을 보고 이 작업에서 모델링했다.

## 이동 검수

시연 룸 하단의 ‘이동 검수’에서 직원 여섯 명을 회의석이나 결재 줄로 보낸다. ‘이동 경로와 자리 표시’를 켜면 몸통 반경과 장애물, 접근점, 직원별 현재 자리와 목적지가 보인다. ‘첫 자리 비우기’로 다음 직원이 전진하는지 확인한다. 두 체형의 실제 가구 배치와 줄 전체를 반복 검수하려면 Vite 개발 서버를 실행한 뒤 저장소 루트에서 아래 명령을 사용한다.

```sh
node scripts/rooms_verify/office_movement.mjs http://localhost:4371/office/studio output/e2e-captures/office-movement
```

실제 룸 명단에서 요청자에게는 비공개 답변 창, 관리자에게는 공개 스레드가 열리는지 확인하는 검수는 두 API 복제본, 워커, 임시 PostgreSQL, Next.js와 오피스 게이트웨이를 함께 실행한다.

```sh
backend/.venv/bin/python scripts/rooms_verify/timeline_gate.py --revision HEAD --scenario office_roster --output output/e2e-captures/office-roster
```

‘취수와 업무 복귀 검수’에서는 직원별로 업무 상태를 설정한다. ‘업무 없음 확인’ 뒤 ‘물 마시기’를 누르고, 다른 직원을 대기시킨 뒤 첫 직원에게 시험 업무를 배정한다. 정수기 정면·측면에서 컵과 버튼 접점을 볼 수 있다. 아래 첫 검사는 두 체형의 실제 손 메시와 노즐을 측정한다. 둘째 검사는 배포용 화면에서 버튼으로 세 시점에 각각 업무를 배정한다.

```sh
node scripts/rooms_verify/office_water.mjs http://localhost:4371/office/studio output/e2e-captures/office-water
HEADED=1 node scripts/rooms_verify/office_water_browser.mjs http://127.0.0.1:4373/office/studio output/e2e-captures/office-water
```

## 시연 룸에서 몰디 꾸미기

게이트웨이에서 로그인한 뒤 시연 룸의 **룸 선택**에서 기존 룸을 고르고 **시연 직원 연결**을 누른다. 직원 이름이나 캐릭터를 선택하면 에이전트 편집 권한이 있는 사용자에게 **몰디 꾸미기**가 나타난다. 저장한 외형은 그 에이전트가 있는 모든 룸에서 공유한다. **기본 외형으로**를 누른 뒤 **저장**하면 해당 직원의 ID 기본 외형으로 돌아간다.

다음 검수는 별도 데이터베이스의 직원 두 명을 실제로 꾸민 뒤 다시 로그인한 브라우저에서 외형을 확인한다. 두 탭의 저장 충돌, 네트워크 중단 뒤 재조회, 에이전트·룸 권한 철회도 검사한다.

```sh
backend/.venv/bin/python scripts/rooms_verify/timeline_gate.py --revision HEAD --scenario office_appearance --output output/e2e-captures/office-appearance
```

## 시연 룸에서 여가 16종 검수

**여가와 설비**를 펼쳐 직원을 고르고 **업무 없음 확인**을 누른다. 탁구처럼 두 명이 하는 여가는 상대 직원도 업무 없음을 확인한 뒤 시작한다. 활동 중 직원 이름을 누르면 직원과 설비를 가까이서 볼 수 있다. **시험 업무 배정**은 해당 직원을 책상으로 돌려보내고, **업무 상태 다시 동기화**는 모든 휴식을 중단한 뒤 연결한 룸을 다시 읽는다.

검수에는 동일한 테스트 룸을 읽을 수 있는 세션과 꾸미기 편집기에 저장된 두 외형이 필요하다. 테스트 룸에서 두 직원만 꾸민다. 첫 직원은 작은 체형(미니)과 책, 둘째 직원은 통통한 체형과 연필을 선택해 저장한다. 두 직원의 몸 색도 다르게 고른다. 위의 Compose 게이트웨이에서 한 버전의 오피스를 띄운 뒤 저장소 루트에서 다음 환경을 준비한다.

```sh
export OFFICE_APP_URL=http://localhost:8080
office_fixture=$(mktemp -d)
office_results=output/e2e-captures/office-leisure
bun run --cwd frontend playwright codegen --save-storage="$office_fixture/manager.state.json" "$OFFICE_APP_URL/login"
```

브라우저에서 테스트 계정으로 로그인하고 해당 룸의 조직을 선택한 후 창을 닫으면 세션이 저장된다. 같은 디렉터리에 `ready.json`을 작성한다. 다음 예시의 값을 실제 URL과 UUID로 바꾼다. `agent_ids`는 미니·책, 통통·연필 순서다. 세션 파일은 임시 디렉터리에 두고 검수 결과만 공유한다.

```json
{
  "app_url": "http://localhost:8080",
  "room_id": "<룸 UUID>",
  "agent_ids": ["<미니 직원 UUID>", "<통통 직원 UUID>"]
}
```

아래 세 여정은 16종 각각의 자연 종료, 업무 중단, 재조회 중단을 검사한다. 손 장식 복원과 자리 반환, 짝 활동의 양쪽 정리, 실제 외형 버전 보존도 확인한다. 결과 JSON에 같은 게이트웨이에서 읽은 배포 번들 해시와 브라우저의 API 호출 검사 결과가 남는다.

```sh
node scripts/rooms_verify/office_leisure_browser.mjs "$office_fixture/ready.json" "$office_results/ui" complete all desktop
node scripts/rooms_verify/office_leisure_browser.mjs "$office_fixture/ready.json" "$office_results/ui" busy all touch
node scripts/rooms_verify/office_leisure_browser.mjs "$office_fixture/ready.json" "$office_results/ui" resync all desktop
```

물리 검수는 같은 리비전의 Vite 개발 서버에서 실제 메시를 읽는다. 첫 인수에 이 서버의 `/office/studio` 주소를 넣는다. 직원 외형은 `ready.json`의 게이트웨이에서 읽는다. 성능 검수는 배포 게이트웨이에 접속해 데스크톱과 390×844 터치 에뮬레이션을 각각 5분간 실행한다. 설치된 Chrome의 경로가 기본값과 다르면 `CHROME_BIN`을 지정한다.

```sh
# 별도 터미널에서 실행
bun run --cwd office dev --host 127.0.0.1 --port 4371 --strictPort

# 저장소 루트에서 실행
node scripts/rooms_verify/office_leisure_contacts.mjs http://127.0.0.1:4371/office/studio "$office_fixture" "$office_results/contacts"
node scripts/rooms_verify/office_leisure_perf.mjs "$office_fixture" "$OFFICE_APP_URL" "$office_results/performance" desktop
node scripts/rooms_verify/office_leisure_perf.mjs "$office_fixture" "$OFFICE_APP_URL" "$office_results/performance" touch
```

성능 측정 중에는 브라우저를 그대로 둔다. 검수 프로그램이 새 탭을 열어 백그라운드 정지·복귀를 검사하고, 오피스를 닫았다 다시 열어 렌더러와 메모리를 확인한다. 이전 버전과 비교할 때는 동일한 룸을 제공하는 그 버전의 게이트웨이로 마지막 두 명령을 실행하고 끝에 `baseline`을 붙인다.
