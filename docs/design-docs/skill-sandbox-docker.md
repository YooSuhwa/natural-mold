# 스킬 격리 실행 — OpenSandbox docker 런타임 (1단계)

> 선행: [skill-sandbox-opensandbox-poc.md](skill-sandbox-opensandbox-poc.md)(1차 PoC), [skill-execution-sandbox-isolation-plan.md](skill-execution-sandbox-isolation-plan.md)(기획서).
> 코드: `backend/app/agent_runtime/skill_sandbox.py`, 연결 지점 `skill_executor.py`, 테스트 `backend/tests/test_skill_sandbox.py`.

## 1. 무엇을 하나

`SKILL_SANDBOX_ENABLED=true`의 기본 동작은 `execute_in_skill` 호출마다 OpenSandbox 환경을 만들고 명령이 끝나면 지우는 것이다. 개인용 로컬 Docker 등 대화별 재사용 조건은 7절에 있다. Compose는 격리 실행이 기본이다. 직접 실행은 기본적으로 호스트를 쓰며, 격리가 필수인 방에서는 이때 스킬을 거부한다.

| 단계 | 동작 |
|---|---|
| 준비 | 스킬 폴더 사본(`/workspace/skill`)과 대화의 현재 출력 파일(`/workspace/outputs`)을 올린다. 심볼릭 링크는 올리지 않고, 스킬 폴더는 `SKILL_MAX_PACKAGE_BYTES`를 넘으면 거부한다. |
| 실행 | 허용 목록 검사(python/node/curl)는 그대로 통과해야 한다. 명령은 uid 1000으로, 작업 폴더 `/workspace/skill`에서 실행한다. 인자는 모두 따옴표 처리한다. |
| 자격 증명 | 명령별 env(`RunCommandOpts.envs`)로만 넣는다. 생성 시 env에는 넣지 않는다(생성 시 env는 샌드박스의 모든 명령이 읽는다). |
| 결과 | 명령이 새로 쓰거나 고친 출력 폴더 최상위 파일만 `output_dir`로 가져온다(파일당 50 MB, 합계 200 MB). 이름에 `/`·`..`가 있으면 버린다. 결과 문자열의 `/workspace/outputs/` 경로는 실제 출력 경로로 바꾼 뒤 기존 URL 치환을 탄다. |
| 정리 | 성공·실패·시간 초과·취소 모두 샌드박스를 지운다. 백엔드가 죽어도 샌드박스 수명(명령 시간 제한 + 120초)이 지나면 서버가 지운다. |
| 서버 장애 | 호스트로 대신 실행하지 않고 `Error: skill sandbox is unavailable.`을 돌려준다. |
| 감사 | 호출마다 `skill_security.sandbox_run` 이벤트 1건(기획서 v2 15.3절·27장). 결과는 success 또는 failure이고 사유 코드는 `timeout`·`nonzero_exit`·`cancelled`·`sandbox_unavailable`. 메타데이터에 샌드박스 ID, 종료 코드, 소요 시간, 실행 파일 이름, 허용 도메인이 들어가고 명령 인자와 자격 증명 값은 넣지 않는다. 차단된 외부 접속 건수는 egress 사이드카에서 가져오지 않아 기록하지 않는다. |
| 추적 | Langfuse가 켜져 있으면 실행의 trace에 `sandbox` span(같은 메타데이터, 출력에 종료 코드와 시간 초과 여부)을 남긴다. |
| 공유 작업 폴더 스킬 | 대화 밖 작업 폴더를 쓰는 스킬(`openwiki`)은 샌드박스에서 실행하지 않고 오류를 돌려준다(감사 사유 `sandbox_unsupported`). 임시 조치이며, 작업 폴더를 샌드박스로 옮기는 일은 따로 정한다. |

redaction·HiTL·사용량 기록·artifact 인덱싱은 바뀌지 않는다. 가져온 파일이 `output_dir`에 쓰이므로 artifact recorder는 호스트 실행 때와 같은 파일을 본다.

**실행 경로.** 샌드박스는 기본 실행 경로에만 해당한다. prepared lease 경로는 `execute_in_skill`을 디스패치할 수 없는 도구로 거부하며(`lease_bound_tool.py`, 시험 `tests/authz/test_lease_tool_denials.py`), 이 동작을 유지한다. lease 경로에서 스킬을 실행하려면 샌드박스 백엔드를 lease 계약에 넣는 별도 작업이 필요하다.

## 2. 네트워크

| 스킬 | 정책 |
|---|---|
| `requires_network` 없음 | 전부 차단 (`defaultAction=deny`, 규칙 없음) |
| `requires_network: true` | 기본 차단. `execution_profile.network_domains`에 선언한 도메인과 배포 허용 목록(`SKILL_SANDBOX_ALLOWED_DOMAINS`, 콤마 구분)만 연다. `*.` 와일드카드 가능. 선언한 도메인이 내부 주소로 풀려도 막히도록 내부 대역 차단 규칙을 허용 규칙보다 먼저 둔다: `10/8`, `172.16/12`(docker 브리지), `192.168/16`, `100.64/10`, `127/8`, `169.254/16`(메타데이터), `0/8`, `::1`, `fc00::/7`, `fe80::/10` |

`requires_network`인데 도메인이 하나도 없으면 네트워크가 없다. 스킬 검증기는 이 경우 `NETWORK_DOMAINS_MISSING` 경고, 형식이 틀린 도메인은 `NETWORK_DOMAINS_INVALID` 오류를 낸다. 회사별 허용 목록은 아직 없고 배포 단위 설정만 있다.

서버 설정은 반드시 `egress.mode = "dns+nft"`. `dns` 모드는 IP 직접 접속을 막지 못한다(1차 PoC §3.1).

## 3. 회사 구분 없이 되는 이유와 남은 위험

샌드박스는 호출마다 새로 만들고 지우므로, 다음 실행에 남는 데이터가 없다. 남는 위험은 **같은 시각에 떠 있는 샌드박스끼리**다.

| 위험 | 막는 방법 |
|---|---|
| 다른 샌드박스의 execd(인증 없음)에 접속 | 내부 대역 차단 + `dns+nft`. 아래 실측 참고 |
| 다른 사용자 파일 읽기 | 그 호출의 스킬 폴더와 출력 파일만 올린다. 호스트 볼륨을 마운트하지 않는다 |
| 자원 독점 | 서버 `pids_limit=128`, 샌드박스 CPU 1·메모리 512Mi(`SKILL_SANDBOX_CPU`/`_MEMORY`) |

docker 런타임은 execd 인증(`secure_access`)과 gVisor를 쓰지 않는다. 여러 회사가 쓰는 운영 환경은 Kubernetes + gVisor + `secure_access`로 옮긴다(2단계). 몰디 코드는 연결 주소(`SKILL_SANDBOX_DOMAIN`)만 바꾸면 된다.

## 4. 실측 (2026-11-05, macOS Docker Desktop arm64, opensandbox-server 1.1.1, SDK 1.2.0, execd v1.1.0)

실제 `execute_in_skill` 도구로 확인했다(테스트가 아니라 실제 서버 대상). 세 경로에서 같은 결과였다: ① 호스트에서 띄운 서버 + `python:3.12-slim`, ② Compose `opensandbox` 서버 + `moldy-skill-sandbox`(호스트에서 서버 경유 호출), ③ ②를 Compose `backend` 컨테이너 안에서 호출. ②·③에서는 `docx-document`(node)도 성공했다.

| 항목 | 결과 |
|---|---|
| `patent-hwpx-generator` | 성공, `.hwpx` 생성(CRC 정상), 결과 경로가 `/api/conversations/<id>/files/...`로 바뀜. 호출당 약 6초(생성 포함) |
| 실행 uid | 1000 |
| `/proc/1/environ` 읽기 | PermissionError |
| 주입한 자격 증명 | 스크립트에 보이고, 결과에서는 `<redacted:...>` |
| 이전 출력 파일 읽기 / 새 파일 가져오기 | 됨 / 됨 |
| `requires_network` 없음 | pypi·1.1.1.1·docker 게이트웨이·`host.docker.internal`·10.x 모두 실패 |
| `requires_network: true` (도메인 제한 전, #339) | pypi 200, 1.1.1.1 열림, docker 게이트웨이·`host.docker.internal`·10.x 실패 |
| `requires_network: true`, `network_domains: [pypi.org]` (도메인 제한 후) | pypi 200, 선언 안 한 example.com 실패, 1.1.1.1 실패, docker 게이트웨이 실패 |
| `requires_network: true`, 도메인 없음 | pypi·example.com·1.1.1.1·docker 게이트웨이 모두 실패 |
| 동시에 떠 있는 다른 샌드박스 execd(172.17.0.2:44772) | 접속 시간 초과. 대조로 일반 컨테이너에서 같은 주소에 접속하면 연결 거부(샌드박스 쪽 입력도 막힘) |
| 시간 제한 3초 | `Error: script execution timed out (3s).` |
| 실행 뒤 남은 컨테이너 | 0 |

## 5. 설정과 실행

### Docker Compose (기본)

`docker compose up -d --build`가 전부 띄운다([docker-quickstart.md](../docker-quickstart.md)).

| 구성 | 내용 |
|---|---|
| `skill-sandbox-image` | `docker/skill-sandbox/Dockerfile` → `moldy-skill-sandbox:local`. 백엔드 이미지와 같은 런타임(Python 3.12, Node 26.15.0, skill-node 패키지)에 curl·git |
| `sandbox-egress-image` | `docker/opensandbox/egress.Dockerfile`에서 OpenSandbox egress v1.1.7을 기반으로 빌드. 같은 Compose 프로젝트의 완료된 서비스에서 이미지 ID를 읽는다. |
| `opensandbox` | `docker/opensandbox/` (서버 1.1.1, `sandbox.toml`, `start.py`). Docker 소켓을 마운트한다. 호스트 포트 없음 |
| API 키 | `init-secrets`가 `SKILL_SANDBOX_API_KEY`를 만들고, 백엔드와 서버가 같은 값을 읽는다 |
| 백엔드 | `SKILL_SANDBOX_ENABLED=true`(기본), `SKILL_SANDBOX_DOMAIN=opensandbox:8090`, 서버 경유(`USE_SERVER_PROXY`) |

기본 스킬 이미지는 다중 플랫폼 다이제스트로 고정한 `opensandbox/execd:v1.1.0`에서 execd, bootstrap.sh, bwrap, 세션 게이트, 런처를 빌드할 때 복사한다. 서버는 같은 Compose 프로젝트가 성공적으로 빌드한 스킬 이미지의 런타임 표시와 서버 설정을 비교한다. 둘이 일치하고 Docker가 실제로 생성한 컨테이너의 이미지 ID도 같을 때만 런타임 복사를 생략한다. 다른 이미지에는 기존 방식으로 전송한다. 네트워크 격리, 새 파일시스템 생성, 부팅과 준비 상태 검사는 그대로 수행한다.

개인용 로컬 Docker에서는 §7에 따라 비어 있는 환경 하나를 미리 준비할 수 있다. 다른 대화가 사용한 컨테이너는 배정하지 않는다. 이미지 ID가 바뀌므로 이전 작업공간은 새 환경으로 교체된다. 조직 승인 기록이 필요한 구성은 이미지 다이제스트가 바뀌면 §7에 따라 다시 평가한다.

OpenSandbox 1.1.1의 배포 코드는 서버 이미지 빌드 중 `docker/opensandbox/preinstall.py`에서 수정한다. 원본 모듈의 SHA-256이 달라지면 빌드를 중단한다. 서버나 execd를 올릴 때는 설치 위치와 파일 목록, 버전 표시, 다이제스트를 함께 검토한다. 새 이미지를 빌드한 뒤 `sh docker/opensandbox/test-preinstall.sh <스킬-이미지> <서버-이미지>`로 원본 파일과 권한 및 다른 이미지의 복사 경로를 검사한다.

새 환경을 만들 때 egress의 정리 스크립트가 기존 프록시에 종료 신호를 보낸 뒤 같은 사용자와 명령으로 남은 프로세스를 확인한다. `pgrep`이 일치하는 프로세스가 없다고 확인한 경우에만 1초 대기를 생략한다. 프로세스가 남았거나 조회에 실패하면 기존 대기 시간을 지킨다. 최종 강제 종료, 네트워크 규칙 정리, 인증된 준비 상태 확인은 그대로 수행한다. 이 변경은 재사용 여부와 관계없이 Compose에서 새 환경을 만들 때 적용된다. 단독 OpenSandbox 설치와 사용자 지정 egress 이미지는 기존 설정을 사용한다.

빌드한 이미지의 정리 절차는 `sh docker/opensandbox/test-egress.sh <이미지-ID>`로 검증한다. 테스트용 컨테이너는 네트워크와 호스트 마운트 없이 실행하고 종료하면 삭제한다.

샌드박스의 네트워크 정책은 Docker 기본 `bridge`에서만 동작한다(사용자 정의 네트워크는 서버가 거부). Compose는 서비스를 기본 `bridge`에 붙이지 못하므로 `start.py`가 기동할 때 서버 컨테이너를 `bridge`에 연결한다. 백엔드와 DB는 `bridge`에 없다.

서버는 컨테이너 안에 있으므로, 샌드박스 포트를 게시하는 주소(`publish_host`)와 서버가 그 포트에 닿는 주소(`host_ip`)를 `start.py`가 정한다.

| 환경 | `publish_host` | `host_ip` | 확인 |
|---|---|---|---|
| Docker Desktop | `127.0.0.1` | `host.docker.internal` | 실측 |
| Linux Docker | bridge 게이트웨이(보통 `172.17.0.1`) | 같음 | **미확인** |

`0.0.0.0`은 쓰지 않는다. execd는 인증이 없어서 외부에 게시하면 누구나 root로 명령을 실행할 수 있다. 바꿔야 하면 `OPENSANDBOX_PUBLISH_HOST`, `OPENSANDBOX_HOST_IP`.

### 백엔드를 호스트에서 띄울 때 (uv)

```bash
# 서버 (별도 venv, 1차 PoC §6과 같음)
uv venv .osb && uv pip install --python .osb/bin/python "opensandbox-server==1.1.1"
.osb/bin/opensandbox-server init-config ./sandbox.toml --example docker
# sandbox.toml: port=18080, api_key, publish_host="127.0.0.1", [egress] mode="dns+nft",
#   [docker] pids_limit=128, macOS면 [proxy] resolve_internal=false
docker pull opensandbox/execd:v1.1.0 opensandbox/egress:v1.1.7 python:3.12-slim
.osb/bin/opensandbox-server --config ./sandbox.toml
```

backend `.env`:

```
SKILL_SANDBOX_ENABLED=true
SKILL_SANDBOX_DOMAIN=127.0.0.1:18080
SKILL_SANDBOX_API_KEY=<sandbox.toml의 api_key>
# 백엔드를 컨테이너로 띄우면 서버가 호스트에 게시한 포트에 닿지 않으니 서버 경유로 바꾼다
SKILL_SANDBOX_USE_SERVER_PROXY=false
SKILL_SANDBOX_IMAGE=moldy-skill-sandbox:local   # docker compose build skill-sandbox-image
```

Compose 서버를 그대로 쓰려면 위 서버 대신 `opensandbox`에 호스트 포트를 열고 `SKILL_SANDBOX_USE_SERVER_PROXY=true`로 둔다.

## 6. 아직 안 한 것

- **이미지:** `moldy-skill-sandbox`에는 스킬별 pip 패키지와 오피스 툴체인(LibreOffice·pandoc)이 없다. 허용 목록 검사가 백엔드에서 node 실행 파일을 찾으므로, 백엔드에 node가 없으면 node 스킬은 샌드박스에서도 거부된다(Compose 백엔드 이미지에는 있다).
- **Linux 호스트:** Compose 구성은 Docker Desktop(macOS)에서만 실측했다.
- **삭제 전파:** 명령이 지운 출력 파일은 호스트에서 지워지지 않는다.
- **동시 실행 한도:** 샌드박스 수를 제한하지 않는다(기획서 v2 11·13번과 함께).
- **회사별 네트워크 허용 목록:** 배포 단위 설정만 있다.
- **공유 작업 폴더:** `openwiki`는 샌드박스에서 실행하지 않는다(위 1절).
- 2단계(Kubernetes + gVisor + `secure_access`), Credential Vault.

## 7. 대화별 작업환경 재사용

일반 채팅에서(목표가 없어도), 승인된 두 단계가 큰 중간 파일을 주고받을 때 사용할 수 있다. 각 스킬은 중간 파일을 `MOLDY_GOAL_WORK_DIR`에 쓰고 최종 산출물을 `OUTPUTS_DIR`에 쓴다. 호출별 환경에서도 동작해야 하는 스킬은 `MOLDY_GOAL_WORK_DIR`이 없을 때 `OUTPUTS_DIR`를 사용한다.

환경 한 개는 테넌트·조직·사용자·대화·에이전트·실행 정책 버전과 해시·검증된 스킬 패키지 집합·공급자 환경을 공유한다. 목표는 범위에 들어가지 않는다(D2, `i62_conversation_sandboxes`): 목표를 고치거나 멈춰도 같은 대화의 환경이 이어진다. 그 전에 목표 버전별로 만든 환경은 목표 버전을 기록한 채 남고, 복구할 때만 그 목표 버전이 아직 활성인지 확인한다.

같은 대화·에이전트·스킬에 새 세대(실행 정책, 스킬 패키지, 공급자 이미지, 범위 지문)의 환경이 생기면 쉬고 있던 이전 환경은 바로 `retiring`(`resolution_reason = superseded`)이 되고, 정리 작업이 읽는 사람이 없을 때 삭제한다. 작업 중인 환경은 작업을 마치게 둔다. 사람의 판단을 기다리는 환경(`unresolved`)과 삭제를 기다리는 환경(`retiring`, `deleting`)은 대화의 자리를 차지하지 않는다. 다시 사용 가능한 상태로 돌아가지 않으므로 다음 호출은 새 환경을 만든다. 이전 세대 환경을 철회할 때 다른 트랜잭션이 잡고 있는 행은 건너뛰고(`SKIP LOCKED`) 다음 호출에서 철회한다.

범위가 대화 단위라서, 사용자가 앞 메시지를 고치거나 다시 생성해 갈라진 분기에서도 같은 환경의 중간 파일이 이어진다(같은 사용자의 같은 대화이므로 권한 경계는 그대로다). 분기마다 새 환경이 필요하면 별도 과제로 다룬다.

호출마다 `goal_sandbox_timing` 로그에 구간별 시간(`open_ms` 시작·재연결, `skill_delivery_ms` 스킬 전달, `execution_ms` 실행, `publish_ms` 결과 발행, `total_ms`)을 남긴다. 재사용이 호출별 환경보다 빠른지는 이 로그로 실환경에서 확인한다. 워커는 명령 직전과 파일 발행 전에 권한을 다시 확인한다. 자격증명이나 네트워크가 필요한 스킬은 기존 호출별 환경에서 실행한다. 하위 에이전트·트리거·Agent API에는 목표 전용 작업공간을 전달하지 않는다. 사전 준비 실행 경로는 기존 스킬 실행 정책을 따른다.

스킬 코드는 패키지 해시별 읽기 전용 경로에 설치한다. 비공개 중간 파일은 샌드박스 안에서만 이어진다. 실행이 끝나면 몰디가 공개 산출물의 해시와 원래 실행 ID를 기록하고 파일과 산출물 버전을 회수한다. 같은 이름으로 다른 내용이 이미 있으면 발행을 중단한다. 실행이 도중에 끊겼을 때 워커는 해당 명령을 재실행하지 않고, 저장된 완료 기록으로 복구 가능한 파일만 발행한다. 미확정 상태는 `goal_sandboxes.resolution_reason`에 남는다.

유휴 시간 기본값은 600초, 마지막 사용 이후 보존 시간은 1,800초다. 실행 중이거나 사용자가 해당 대화의 파일을 읽고 있으면 유휴 정지를 미룬다. 정리 작업은 회수 기록을 확인한 뒤 샌드박스 삭제 결과를 다시 조회한다. 배포나 조직 설정을 끄면 새 요청은 호출별 환경을 사용하고, 사용 중이던 환경의 결과는 기존 권한으로 회수한다. 기한이 지난 환경은 공급자에서도 만료된다.

### 개인용 로컬 Docker 기본값

표준 Compose로 설치한 개인 환경에서는 비용 보고서와 조직 승인 없이 같은 대화의 작업환경을 재사용한다. 스킬 실행 자체의 승인 절차는 그대로 적용된다. 조직 설정의 **대화 작업공간 재사용**을 끄면 호출마다 새 컨테이너를 만든다. 기본값으로 초기화하면 개인용 조건을 다시 검사한다. 전체 중지는 `GOAL_SANDBOX_ENABLED=false docker compose up -d backend run-worker`로 적용한다. 스킬 샌드박스는 계속 켜 둔다.

**관리자 화면과 배포 설정**

개인용 Docker의 플랫폼 관리자는 **설정 → 시스템 구성 → 샌드박스 관리**에서 설치 전체에 적용할 값을 저장한다. 최초 업그레이드 시 진행 중인 작업을 마치고 `docker compose up -d --build opensandbox backend run-worker frontend`로 갱신한다. 그 뒤 화면에서 값을 바꿀 때는 재시작할 필요가 없다. 일반 사용자와 조직 관리자는 이 화면에서 설치 설정을 변경할 수 없다.

| 항목 | 표준 기본값 | 동작 |
| --- | --- | --- |
| 샌드박스 실행 | 켜짐 | 화면에서 끄면 새 격리 실행을 차단한다. 진행 중인 명령은 중단하지 않고 호스트로 우회하지 않는다. |
| 대화 작업공간 재사용 | 켜짐 | 끄면 새 호출을 각각 격리한다. 조직별 해제와 스킬별 안전 조건은 그대로 적용한다. |
| 웜 풀 사용 | 켜짐 | 끄면 빈 환경을 제거하고 예비 환경을 준비하지 않는다. |
| 최대 샌드박스 수 | 8 | 프로젝트당 0~128개. 0은 제한 해제다. |
| 워커당 예비 환경 수 | 1 | 1~8개. 새 요청을 위한 한 자리를 먼저 남긴다. |
| 웜 풀 유휴 시간 | 600초 | 5~86400초 동안 작업공간을 사용하지 않으면 빈 환경을 정리한다. |
| 작업공간 유휴 시간 | 600초 | 15초 이상, 보존 시간 이하. 사용하지 않은 환경을 일시정지한다. |
| 작업공간 보존 시간 | 1800초 | 60~3480초. 서버의 최대 수명 3600초에서 정리 여유 120초를 남긴다. |

설치 설정은 새 실행과 다음 유지보수 주기에 반영한다. 조직의 더 짧은 시간은 유지한다. 시간을 줄이면 이전 작업공간에도 적용되므로 기한이 지난 중간 파일은 정리될 수 있다. 보존 시간 연장 시 공급자의 수명은 다음 연결 때 갱신한다. **빈 예비 환경 모두 정리**는 워커가 소유한 빈 슬롯만 해제한다. 배정된 작업공간과 파일에는 손대지 않는다. 비정상 종료된 워커가 남긴 슬롯은 공급자 만료 시각까지 사용량에 포함될 수 있다.

정리 후에는 워커를 재시작하거나 설정을 다시 저장해도 빈 환경을 만들지 않는다. 승인된 작업이 다음에 작업공간을 열면 워커가 해당 정리 요청의 고유 번호를 데이터 볼륨의 `.sandbox-pool-resumed`에 기록하고 보충을 재개한다. 정리 전에 열린 작업이 완료되는 것만으로는 보충을 재개하지 않는다. 이 파일에는 대화나 사용자 정보가 들어가지 않는다.

`GET /api/system/sandboxes`와 `PUT /api/system/sandboxes`는 플랫폼 관리자 전용이다. 변경 요청은 CSRF와 설정 버전을 확인한다. 다른 관리자가 먼저 저장하면 409로 거절하므로 편집을 취소하고 최신 값을 다시 확인한다. 화면에 최근 변경 20건을 표시하고 관리자 감사 기록에 작업자와 저장값을 남긴다. 저장·초기화·정리 시 API는 쓰기 잠금을 유지한 채 임시 파일을 준비하고 감사 기록의 DB 커밋이 성공한 뒤에만 설정 파일을 교체한다. 커밋이 거절되면 기존 버전으로 다시 시도할 수 있다. 커밋 직후 파일 교체 전에 프로세스가 종료되면 감사 기록만 남을 수 있으므로 실제 적용 여부는 설정 화면을 새로 열어 버전과 변경 내역으로 확인한다. **기본값 불러오기** 후 저장하면 설치 기본값을 다시 따른다. 배포 설정에서 명시적으로 끈 기능은 화면에서 강제로 켤 수 없다.

API만 `sandbox_control` 볼륨에 설정을 쓰며 워커와 OpenSandbox는 읽기 전용으로 연결한다. Docker 소켓은 OpenSandbox에서만 사용한다. 관리자 화면이 열려 있으면 약 3초마다 컨테이너의 CPU와 메모리를 수집하고 화면은 5초마다 조회한다. CPU는 코어 한 개 기준이며 첫 표본과 일시정지 상태는 측정값이 없을 수 있다. 최근 15초 내 표본이 없으면 사용량을 알 수 없다고 표시한다. 마지막 사용 시각은 대화 작업공간에 기록된 시각이다. 화면에는 대화 식별자, 파일 경로, 공급자 ID를 노출하지 않는다.

**빈 환경 사전 준비(웜 풀)**

개인용 Docker에서 작업공간 재사용이 허용된 기본 조직이 있으면 채팅 실행 워커는 기본으로 빈 환경 한 개를 준비한다. 표준 Compose는 채팅 워커 한 개를 실행한다. 워커를 늘리면 각 프로세스가 설정한 수만큼 슬롯을 관리하며 전체 상한을 공유한다. 서버 시작과 스킬 실행은 풀 준비를 기다리지 않는다. 회사 설치와 직접 실행에는 풀이 켜지지 않는다.

1. 워커는 UUID를 발급하고 고정 이미지 ID와 함께 공급자 메타데이터에 기록한다. 이미지 해시는 메타데이터 길이 제한을 지키도록 두 부분으로 저장한다. 이때 외부 통신을 차단하고 사용자 파일, 스킬, 자격증명을 넣지 않는다. 대화에 속하는 DB 행은 만들지 않는다.
2. 승인된 요청의 권한과 오프라인 조건을 확인한 뒤 기존 쓰기 잠금을 확보한다. 새 작업공간을 만드는 경우에만 같은 워커에서 대기 슬롯을 한 번 꺼낸다. 대화의 범위, 작업공간 UUID, 공급자 ID를 한 트랜잭션에서 확정한다. 다른 요청은 별도 환경을 만들고, 이미 배정받은 대화는 기존 환경을 사용한다. 사용하거나 트랜잭션을 롤백한 슬롯은 다시 배정하지 않는다.
3. 배정 즉시 여유가 있으면 빈 슬롯을 보충한다. 워커는 배정받은 공급자 ID와 UUID, 이미지 ID, 통신 차단 정책을 대조하고 사용 기한을 갱신한다. 파일 전달 전에 연결 또는 검증이 실패하면 권한을 다시 확인한 후 해당 환경을 폐기 대상으로 표시하고 새 격리 환경을 한 번 만든다. 명령은 자동 재실행하지 않는다. `goal_sandbox_timing`에서 `warm_hit=1`은 대기 환경 사용, `warm_hit=0`은 새 환경 생성, `warm_fallback=1`은 배정 후 연결 실패에 따른 새 환경 생성을 뜻한다.
4. 워커는 약 5초마다 준비 조건을 확인한다. 빈 환경의 공급자 만료 시간은 180초로 설정하고 약 120초 뒤에도 필요하면 연장한다. 연장 중인 환경은 배정하지 않는다. 워커가 비정상 종료되면 갱신이 끊겨 만료된다. 정상 종료와 정책 해제 시에는 대기 환경을 삭제한다. 배정된 환경에는 기존 대화별 유휴·보존 설정이 적용된다.
5. 워커 시작 또는 마지막 작업공간 사용 후 600초 동안 활동이 없으면 다음 점검에서 빈 환경만 삭제하고 준비 작업을 멈춘다. 다음 승인 요청이 기존 환경에 연결하거나 새 환경을 확보하면 다시 보충한다. 새 대화는 이때 첫 생성 시간을 부담할 수 있다. `GOAL_SANDBOX_WARM_POOL_IDLE_SECONDS`는 최소 5초이며 대화별 유휴·보존 시간과 독립적이다.

**개인용 Docker의 환경 수 제한**

- 기본 상한은 Compose 프로젝트당 8개다. 개발용 최소 설치, 로컬 저장소, 완료된 스킬 이미지 빌드, 별도 운영 증빙 경로가 없는 구성을 기준으로 한다. 그 외에는 기본 제한이 없다. `SKILL_SANDBOX_MAX_COUNT`로 지정하며 0은 제한 해제, 1은 예비 환경 없이 한 개만 허용한다.
- OpenSandbox 서버가 Docker 생성 직전에 프로젝트의 Moldy 스킬 환경과 생성 중인 예약의 합집합을 센다. 워커를 늘려도 한도가 늘지 않는다. 호출별 격리, 대화에 배정한 환경, 일시정지 상태와 빈 환경도 각각 한 개다. 외부 통신 제어용 보조 컨테이너는 별도 개수로 더하지 않는다. 이전 버전에서 만든 프로젝트 표식 없는 Moldy 환경은 삭제될 때까지 보수적으로 포함한다.
- 예비 환경을 만들 때는 한 자리를 남긴다. 자리가 부족하면 30초 뒤에 보충을 다시 시도한다. 전체 상한에 도달하면 새 생성에만 HTTP 429(`MOLDY_CAPACITY`)를 반환한다. 사용자가 자리가 생긴 뒤 재시도할 수 있다. 기존 대화 재연결은 허용하며 공간을 확보하려고 보존 파일을 지우거나 호스트에서 실행하지 않는다.
- 배정 시 연장한 만료 시각은 `opensandbox_data` 볼륨에 저장한다. 이전 버전에서 갱신한 기록은 새 볼륨 경로로 소급 복원되지 않는다. 업데이트 전 기존 작업을 마치고 보존할 파일을 확인한다. 컨테이너를 재생성해도 이 볼륨은 유지해야 한다.
- 예를 들어 `SKILL_SANDBOX_MAX_COUNT=4 GOAL_SANDBOX_WARM_POOL_IDLE_SECONDS=300 docker compose up -d --build opensandbox backend run-worker`로 적용한다. 두 설정을 제거하고 같은 서비스를 다시 기동하면 기본값으로 돌아간다. 한도를 낮춰도 이미 배정한 환경은 보존한다.

웜 풀만 끄려면 `GOAL_SANDBOX_WARM_POOL_ENABLED=false docker compose up -d run-worker`로 적용한다. 같은 대화의 작업공간 재사용과 호출별 격리는 유지된다. 설정을 제거하고 워커를 다시 기동하면 개인용 조건을 다시 확인한다.

**개인용 작업공간 사용 조건**

- `APP_ENV=dev`, `INSTALL_PROFILE=minimal`, 로컬 저장소, 기본 OpenSandbox 서버·프록시와 생성된 키, 기본 스킬 이미지가 필요하다. OpenSandbox가 같은 Compose 프로젝트의 빌드 컨테이너에서 실제 이미지 ID를 읽어 전용 볼륨에 기록한다. API와 실행 워커는 이 볼륨을 읽기 전용으로 마운트하고 시작할 때 SHA-256 ID를 고정한다. 포트는 Docker의 동적 할당 범위와 겹치지 않도록 20000~29999에서 고른다.
- 활성 개인 테넌트의 유일한 구성원이 만든 기본 조직, 또는 초기 단일 사용자 설치만 해당한다. 초기 설치는 단일 테넌트·기본 조직 가입·legacy 권한 모드·RLS 비활성 상태에서 초기 기본 회사와 기본 조직의 ID·이름·슬러그가 그대로이고 별도 회사 설정이 없으며 사용자와 회사 구성원이 동일한 한 명일 때다. 조직이나 구성원이 늘면 개인용 예외를 해제한다. 회사로 명시된 테넌트는 한 명이어도 대상에서 제외한다.
- 일반 대화의 루트 에이전트가 `execute_in_skill`로 실행하는 패키지가 대상이다. 직접 올린 Python·Node.js 스킬도 같은 기준을 적용한다. 실행할 파일 전체의 해시가 설치 기록과 일치하고 현재 사용 권한과 활성 연결이 있어야 한다. 패키지나 대화가 다르면 작업환경도 다르다. 코드를 변경하면 새 작업환경에서 시작한다.
- 스킬과 연결 설정, 실제 `SKILL.md`와 `agents/moldy.yaml`, 전달할 환경변수를 검사한다. 네트워크나 자격증명이 필요하거나 선언을 확인할 수 없으면 재사용하지 않는다. 읽기 전용 코드, 일반 사용자 실행, 외부 통신 차단과 실행 승인을 유지한다. 호스트 전용 스킬과 위임 실행은 이 경로를 사용하지 않는다.
- 호출할 때마다 대화의 공개 출력 파일을 다시 복사한다. `$OUTPUTS_DIR/.moldy-work/`에서는 인자로 지정한 일반 파일만 복사한다. 변경하지 않은 입력은 다시 게시하지 않는다. 출력 이름이 겹치면 새 결과에 실행 ID 일부를 붙여 원본을 보존한다. 스킬은 `$MOLDY_GOAL_WORK_DIR`에 중간 파일을 보관할 수 있다.
- 개인용 Docker의 execd v1.1.0은 명령이 끝난 후에도 응답 스트림을 약 1초 유지한다. 작업환경 준비, 입력 파일 소유권 설정, 결과 스냅샷 생성은 OpenSandbox 백그라운드 명령으로 시작하고 같은 명령 ID의 종료 상태를 확인한다. 종료 코드가 0이고 로그의 바이트 수가 서버의 커서와 일치해야 다음 단계로 넘어간다. 명령 제한은 30초, 응답 확인을 포함한 전체 제한은 35초다. 응답을 확인할 수 없을 때 명령을 재전송하지 않는다. 사용자 명령은 백그라운드 모드에서 두 출력이 섞이므로 포그라운드 실행을 유지한다.
- 개인용 재사용 경로에서는 사용자 명령과 같은 UID·GID 1000으로 실행한 Python 런처가 표준 출력과 오류를 각각 마지막 바이트까지 읽는다. 각 조각에 채널을 표시한 후 Base64로 전송하며, 두 파이프가 닫히고 자식 프로세스가 종료되면 전송 순서를 포함한 SHA-256과 종료 코드를 보낸다. 워커는 이 값들과 OpenSandbox의 종료 이벤트, 명령 ID, 실제 종료 상태를 대조하고 나서 응답 스트림의 남은 대기를 끝낸다. 해시는 전송 누락과 순서 변경을 검사하는 용도다. 출력 불일치나 시간 초과는 성공으로 처리하지 않으며 명령을 자동 재실행하지 않는다. 호출별 격리와 운영 승인 경로의 실행 방식은 유지한다.
- 스크립트가 오류 코드로 종료되면 해당 작업환경을 폐기 대상으로 표시한다. 자동으로 재실행하지 않으며 다음 요청은 새 환경에서 시작한다. 시간 초과나 워커 중단으로 결과가 불확실하면 복구 절차를 거친다. 기본 유휴 정지는 10분, 보존 기한은 마지막 사용 후 30분이다.
- 개인용 조건이 맞지 않거나 운영 승인 파일을 지정한 경우 아래 운영 조건을 따른다. 개인용 결과는 운영 원가 산정이나 조직 허가에 쓰지 않는다.

### 실측과 사용 조건

2026년 11월 27일, 로컬 Docker의 OpenSandbox 서버 1.1.1과 SDK 1.2.0에서 서로 다른 두 스킬로 4 MiB 문서를 처리했다. 두 실행 순서 모두 복원한 문서의 SHA-256이 같았다.

| 동일한 두 단계 | 호출별 환경 | 목표별 재사용 |
|---|---:|---:|
| 기존 방식부터 측정한 완료 시간 | 15.593초 | 22.928초 |
| 재사용부터 측정한 완료 시간 | 14.332초 | 23.040초 |
| 업로드 바이트 | 12,583,994 | 4,195,386 |
| 다운로드 바이트 | 4,194,368 | 64 |

이 환경에서는 재사용 쪽이 두 번 모두 느렸다. 자원별 청구·원가 자료도 없어 채택 기준을 충족하지 못했다. 운영 환경에서는 승인 자료가 없으면 호출마다 새 환경을 만든다. Docker의 일시정지는 컨테이너와 메모리를 유지한다. 실제 요금은 공급자 청구 내역 또는 기록된 사내 원가로 확인한다.

2026년 11월 30일에는 로컬 고정 이미지(`moldy-skill-sandbox@sha256:3143…0cf0`, CPU 1, 메모리 512Mi)에서 1 MiB 입력으로 다시 쟀다. 문서 변환은 중앙값이 20.1%, XLSX 쓰기·읽기는 22.2% 줄었다. 두 측정 모두 단계 사이 간격이 1초였고, 재사용 샌드박스는 두 번째 단계 직후 지웠다. 비용 자료는 없다. 그래서 이 결과는 운영 승인 근거가 아니다.

2026년 12월 16일에는 4 MiB 입력과 시험용 편집·검증 패키지 두 개로 원격 호출 시간을 추적했다. 각 원격 명령에 약 1초가 걸렸다. 프로세스 검사와 작업 디렉터리 준비를 묶고, 읽기 전용으로 전송한 패키지는 임시 경로에서 해시별 경로로 옮긴 뒤 준비 완료를 기록한다. 결과를 복사하기 직전의 프로세스 검사도 복사와 같은 명령에서 수행한다. 두 단계의 준비 명령은 11개에서 2개로 줄었다.

개선 후 원본 비교 도구로 실행 순서를 바꿔 두 번씩 측정했다. 서버 프록시를 켜고 이미지 `sha256:7c6cf922…dd2263`, CPU 1, 메모리 512Mi, 단계 간 대기 5초를 사용했다. 일시정지·재개와 삭제까지 포함한 완료 시간의 중앙값은 호출별 20.220초, 재사용 17.420초였다. 네 비교 중 4회에서 재사용이 빨랐고 중간 파일과 결과의 SHA-256이 일치했다. 이 로컬 시험에는 운영용 패키지 승인과 보존 원가가 없으므로 운영 허가 자료로 사용할 수 없다.

실제 파일 권한과 패키지 교체는 로컬 전용 OpenSandbox와 서버 프록시 설정에서 `RUN_GOAL_SANDBOX_TEST=1 python -m pytest -q tests/external/test_goal_sandbox_provider.py`로 확인한다. 이 시험은 별도 샌드박스를 만들고 삭제한다.

### 운영 출시 검증 절차

운영 환경에서 재사용하려면 다음 조건을 모두 만족해야 한다(`goal_sandbox_policy.resolve_goal_sandbox_scope`, `goal_sandbox_profile.measured_skill_hashes`).

- `SKILL_SANDBOX_ENABLED`가 켜져 있고 승인 파일을 설치하면 `GOAL_SANDBOX_ENABLED`를 생략해도 검사한다. 명시적인 `false`가 우선한다. 활성 조직에서 관리자가 기능 화면의 `chat.workspace`를 허가해야 한다. 기존 조직의 `goal_sandbox_enabled=true`도 인정한다. 조직 설정을 끄거나 초기화하면 허가가 사라진다.
- 스킬에 자격증명 바인딩이 없고 네트워크를 요구하지 않는다.
- `GOAL_SANDBOX_EVIDENCE_PATH`가 데이터 디렉터리 밖의 절대 경로를 가리킨다. 두 순서의 평가 보고서를 담은 JSON 배열 전체가 64 KiB 이하여야 한다. 단일 보고서는 승인하지 않는다.
- 보고서의 `profile`(`domain`, `image`, `cpu`, `memory`, `network_domains`, `use_server_proxy`)이 실행 중인 프로세스 설정과 글자 그대로 같다.
- 호출하는 스킬 패키지 해시가 보고서의 패키지 해시 중 하나다.
- 두 측정은 실행 ID와 샌드박스 6개가 서로 다르고 입력·패키지·단계 간 대기·통화가 같다. 네 비교군의 중간 파일과 결과 해시가 모두 같아야 한다. 각 순서에서 재사용 쪽 시간과 비용이 모두 기존 이하이며 둘 중 하나는 더 작다.

하나라도 어긋나면 오류 없이 호출별 환경으로 실행한다. 검사 기능을 켠 경우 설치 단위 조건(이미지 다이제스트, 보고서 유무·형식, profile, 시간·비용 비교)이 어긋난 이유는 회사·조직 기능 화면의 작업환경 재사용 행에 표시된다(`FeatureSettingsView.workspace`, `goal_sandbox_profile.workspace_readiness`). 보고서가 승인한 패키지 수도 같이 보인다. 운영 승인은 다음 순서로 만든다.

마켓플레이스 패키지를 설치하거나 덮어쓸 때는 복사한 파일에서 실행용 해시를 계산한다. 배포 버전의 해시는 그대로 둔다. 예전 설치본에서 두 해시의 계산 방식이 달라 승인된 패키지와 일치하지 않으면 호출별 격리를 유지한다. 로컬 변경을 보존한 뒤 검토한 버전을 다시 설치하거나 업데이트하고, 설치된 파일의 해시를 새 측정 보고서와 대조한다. DB의 해시를 수동으로 맞추지 않는다.

조직 설정에서 `operator_stop`은 설치 스위치 또는 필수 격리가 꺼진 경우에 표시한다. 검사 기능이 켜져 있어도 측정 자료가 부족한 경우에는 `workspace_not_ready`와 함께 `workspace.readiness`에 구체적인 이유를 돌려준다. 저장된 허가와 실제 사용 가능 여부는 따로 확인한다.

1. **운영과 같은 설정.** 측정하는 프로세스에 운영 런 워커와 같은 `SKILL_SANDBOX_DOMAIN`, `SKILL_SANDBOX_CPU`, `SKILL_SANDBOX_MEMORY`, `SKILL_SANDBOX_USE_SERVER_PROXY`를 쓰고, `SKILL_SANDBOX_IMAGE`에는 불변 다이제스트(`이름@sha256:…`)를 쓴다. Compose는 기본적으로 로컬 태그를 빌드한다. 고정 이미지가 준비되면 Compose를 실행하는 셸이나 루트 환경 파일에서 `SKILL_SANDBOX_IMAGE`를 지정한다. API와 런 워커에 함께 반영된다.
2. **대표 워크로드.** 실제로 재사용할 두 단계 스킬(자격증명·네트워크 없음)의 검토된 패키지를 고른다. 한 설치에서 승인할 수 있는 워크로드는 한 개이며 두 단계에 패키지 한 개 또는 두 개를 쓴다.
3. **측정.** 백엔드에서 `python -m scripts.benchmark_goal_sandbox measure --provider opensandbox --skill-dir <패키지> --entrypoint <진입점> [--second-skill-dir <패키지> --second-entrypoint <진입점>] --size-mib <대표 입력 크기> --idle-seconds <운영의 단계 간 대기> --out m1.json`을 실행한다. 같은 조건에 `--retained-first`를 더해 `m2.json`을 만든다. 기본 백엔드 이미지에 도구가 포함되어 있다. Compose에서는 검토한 패키지와 결과 디렉터리를 마운트한 일회성 컨테이너에서 `uv run --no-sync python -m scripts.benchmark_goal_sandbox`를 실행하면 서버 주소와 프록시 설정을 유지할 수 있다.
4. **비용.** 각 보고서의 `sandbox_ids` 3개마다 금액 하나를 낸다. 공급자 청구 내역의 리소스 행이나 사내 배부 원가(코어·메모리·저장소·전송 단가와 근거 문서)를 쓰고, 근거 문서 번호를 `evidence_ref`에 적는다. 측정 도구는 재사용 샌드박스를 두 번째 단계 직후 지운다. 운영에서는 같은 샌드박스가 마지막 사용 뒤 `GOAL_SANDBOX_IDLE_SECONDS`까지 실행 상태로, `GOAL_SANDBOX_RETENTION_SECONDS`까지 일시정지(메모리 유지) 상태로 남는다. 따라서 재사용 쪽 금액에는 그 유지 시간의 원가를 반드시 더한다. 실제 유지 시간만큼 실행한 청구 행을 쓰거나, 같은 단가로 계산하고 계산식을 근거 문서에 남긴다. 호출별 샌드박스의 생성·정리 비용도 포함한다. 비용 파일은 측정별로 `run_id`, `currency`, `evidence_ref`, `totals_by_sandbox`(ID별 총액), `maintenance_cost`(재사용 총액에 이미 포함한 유지비), `idle_limit_seconds`, `retention_limit_seconds`를 기록한다. 유지비는 이중으로 더하지 않는다. 근거 문서와 단가의 진위는 운영자가 확인한다.
5. **판정.** `python -m scripts.benchmark_goal_sandbox assess --measurement m1.json --billing b1.json --out r1.json`을 두 측정 모두에 실행한다. 두 결과 모두 `passes_time_and_cost: true`여야 승인한다. 둘 중 하나만 통과하면 순서에 따라 결과가 달라지는 것이므로 승인하지 않는다.
6. **배치.** 운영과 같은 설정에서 `python -m scripts.benchmark_goal_sandbox bundle --reports r1.json r2.json --out approved.json`을 실행한다. Compose에서는 `docker/opensandbox/evidence/approved.json`에 두면 API와 런 워커가 `/etc/moldy/workspace/approved.json`으로 읽기 전용 마운트한다. 다른 디렉터리를 쓰려면 `GOAL_SANDBOX_EVIDENCE_DIR`로 지정한다. 직접 실행에서는 `GOAL_SANDBOX_EVIDENCE_PATH`를 파일의 절대 경로로 지정한다. API와 런 워커를 재시작하고 같은 대화의 두 단계가 `goal_sandbox_timing` 로그와 `goal_sandboxes` 행에서 같은 환경을 쓰는지 확인한다. 미승인 패키지는 호출별로 실행돼야 한다.
7. **다시 측정할 때.** 이미지 다이제스트, CPU·메모리, 도메인, 패키지 해시, 서버 프록시 사용 여부, 유휴·보존 상한 중 하나라도 바뀌면 다시 측정한다. 기존 단일 보고서와 유지비·실행 순서가 없는 보고서는 사용할 수 없다. 새 자료가 준비될 때까지 호출별 환경으로 실행한다.

비상 정지는 `GOAL_SANDBOX_ENABLED=false`로 하고 API와 런 워커를 다시 시작한다. Compose에서는 `GOAL_SANDBOX_ENABLED=false docker compose up -d backend run-worker`를 쓴다. 새 호출은 호출별 환경을 쓰고, 이미 만든 환경은 정리 작업이 기한에 맞춰 지운다(정리 작업은 이 스위치와 관계없이 돈다). 조직이 기능을 끄면 그 조직의 새 호출만 호출별 환경으로 돌아간다.

측정 코드와 비용 형식은 [비교 도구](../../backend/scripts/benchmark_goal_sandbox.py)에 있다. 권한과 경합은 [사용권 시험](../../backend/tests/test_goal_sandbox_postgres.py), 실행과 복구는 [실행 시험](../../backend/tests/test_goal_sandbox_runner.py)과 [정리 시험](../../backend/tests/test_goal_sandbox_maintenance.py)에서 확인한다.

### 격리된 외부 서비스 시험

백엔드 디렉터리에서 `bash ../scripts/with-test-sandbox.sh .venv/bin/python -m pytest -q tests/external/test_goal_sandbox_provider.py`를 실행하면 전용 Compose 프로젝트와 임시 키를 사용해 파일 권한, 패키지 교체, 결과 복구와 삭제를 검사합니다. OpenSandbox가 Docker 소켓을 사용하므로 신뢰할 수 있는 코드와 전용 실행 환경에서 실행합니다. CI도 같은 방식으로 외부 서비스 검사를 실행하고 건너뛴 시험이 있으면 실패합니다.
