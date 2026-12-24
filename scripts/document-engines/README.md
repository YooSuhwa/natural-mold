# 문서 편집기 패키지

이 저장소의 빌드 스크립트는 GenOffice v0.14.625의 원문 편집기, Word와 발표 자료 열람기, Excel 차트 렌더러를 몰디의 메시지 처리 코드와 함께 각각 묶습니다. 사내 시험용 패키지이며 공식 npm 배포본이 아닙니다. 소스 파일과 설치 파일, 브라우저 실행 코드의 SHA-256을 각각 확인합니다. 런타임에서 원격 코드를 내려받지 않습니다.

빌드 호스트에서 GenOffice의 고정 커밋 `347d901290cd7bd946ab7aadb4aeac8df9d862b1`을 체크아웃한 후 해당 저장소의 잠금 파일로 React, CodeMirror, esbuild 의존성을 설치합니다. 원본 저장소를 바꾸지 않고 별도 디렉터리에서 실행합니다.

```sh
ROOT=$PWD
OUT=$(mktemp -d)
(cd "$OUT" && node "$ROOT/scripts/document-engines/pack-text.mjs" "$GENOFFICE_CHECKOUT")
node scripts/document-engines/install-text.mjs "$OUT/moldy-document-text-0.14.625-1.tgz"
```

웹 빌드 호스트에는 검수한 tgz 파일과 설치 명령만 필요합니다. Next 빌드 전에 설치해야 합니다. 설치 결과는 `frontend/public/document-engines/`에 라이선스, 고지문과 함께 생성합니다. 핀은 `frontend/src/lib/api/text-engine.json`에 있습니다. 새 버전은 빌드 이름, 파일 해시, 서버의 허용 버전을 함께 바꾸고 브라우저 회귀 검사를 다시 실행합니다. 개발 서버는 시작할 때 설치된 원문 편집기의 해시를 대조합니다. Next.js는 시작 또는 빌드할 때 Word·발표 자료·차트의 스크립트를 각각 대조합니다. 설치 후 서버와 워커를 다시 시작하세요. 패키지 검사에 실패하면 작업본을 만들지 않고 기존 미리보기를 유지합니다.

문서 원문은 검증한 코드와 분리해 전용 포트의 연결 시점에 전달합니다. 격리 프레임은 동일 출처 권한과 네트워크 권한이 없습니다. 혼합 개행, 잘못된 UTF-8, NUL, 4 MiB를 넘는 텍스트는 직접 편집을 열지 않습니다.

## Docker Compose에 문서 편집 추가하기

문서 기능을 자동으로 선택하려면 아래의 `deploy.py auto`로 실행합니다. Python 3.11 이상, Docker Compose와 호스트 CPU에 맞는 **신뢰한 빌드의 문서 묶음**이 필요합니다. 현재 이 저장소는 소스와 빌드 절차를 제공합니다. 공식 npm 패키지나 공개 이미지 저장소를 전제하지 않습니다. 일반 앱 이미지, 읽기 워커와 OCR 모델을 처음 빌드할 때는 네트워크가 필요할 수 있습니다.

### 빌드 담당자가 준비할 파일

아래 절차로 같은 소스에서 웹 패키지 4개와 서버 이미지 3개를 만듭니다. 인쇄와 차트를 포함한 전체 후보 검사를 마친 뒤 해당 후보 디렉터리에 원문·Word·발표 자료·차트용 `moldy-document-*.tgz` 4개를 복사합니다. 다음 명령은 검증한 이미지 ID 세 개를 Docker에서 읽어 묶습니다. 출력 경로는 새 디렉터리로 선택합니다.

```bash
python3 scripts/document-engines/deploy.py pack "$CANDIDATES" "$KIT"
```

`bundle.json`, `web.tar`, `images.tar`와 함께 어떤 소스 버전과 CPU에서 빌드했는지 기록합니다. 마지막에 출력된 64자리 SHA-256은 신뢰할 수 있는 별도 경로로 확인합니다. 전송 전 엔진과 글꼴의 사용·재배포 조건을 확인합니다. 앱의 사용자 파일·DB·인증 정보는 포함하지 않습니다.

### 새 설치와 기존 설치 업데이트

같은 소스 버전에서 실행합니다. 기존 설치는 프로젝트 이름과 환경 파일을 유지하고 데이터베이스 및 파일을 백업합니다. `KIT`는 위 묶음의 경로, `KIT_SHA256`은 별도로 확인한 값입니다.

```bash
python3 scripts/document-engines/deploy.py install "$KIT" --sha256 "$KIT_SHA256"
python3 scripts/document-engines/deploy.py auto up -d --build
python3 scripts/document-engines/deploy.py auto ps
```

설치 명령은 이미지와 패키지의 해시, 브라우저 코드 버전, 읽기 워커를 대조한 뒤 로컬 이미지를 불러옵니다. 실행 중인 앱은 다음 `up`에서 바뀝니다. `docker/document-engines/`에는 선택 정보와 해시별 웹 패키지를 보관합니다. 같은 묶음을 다시 설치해도 이전 선택을 덮어쓰지 않습니다. 새 버전을 설치한 뒤에도 복구용 Docker 이미지를 유지합니다.

### 기본값과 중지 방법

`auto`는 실행할 때마다 선택한 묶음의 후보 해시, 읽기 워커, 웹 패키지 4개와 로컬 이미지 ID 3개를 확인합니다. 통과하면 기본 구성에 `docker-compose.documents.yml`과 `docker-compose.editor.yml`을 추가합니다. 묶음이 없거나 검증에 실패하면 이유를 출력하고 기본 구성으로 실행합니다. 자동 실행은 검수되지 않은 파일을 탐색하거나 설치하지 않습니다. 해시가 일치하는 묶음을 재설치하면 손상된 디렉터리를 `damaged-*`로 보관하고 복구합니다.

| 항목 | 설정하지 않았을 때 | 끄는 방법 |
|---|---|---|
| 첨부 읽기·범위·버전 | 기본 설치에서도 사용 | `DOCUMENT_READ_V2=false`, `DOCUMENT_RANGE_TOOLS=false`, `ARTIFACT_REVISIONS=false` |
| OCR | 읽기 워커와 모델이 준비되면 사용 | `DOCUMENT_OCR_ENABLED=false` |
| 원문·항목 편집 | 검증한 묶음에서 사용. 버전 기능 필요 | `DOCUMENT_EDITOR_ENABLED=false` |
| 차트 생성 | 검증한 묶음에서 사용 | `DOCUMENT_SLIDE_CHARTS_ENABLED=false`, `DOCUMENT_SHEET_CHARTS_ENABLED=false` |
| 한글 ↔ Word와 한글 PDF | 검증한 묶음에서 사용 | `DOCUMENT_WORD_IMPORT_ENABLED=false`, `DOCUMENT_HANGUL_IMPORT_ENABLED=false`, `DOCUMENT_HANGUL_PDF_ENABLED=false` |
| 웹 뷰어 | 승인된 각 스크립트가 있으면 사용 | 빌드 환경에서 `NEXT_PUBLIC_MOLDY_WORD=false`, `NEXT_PUBLIC_MOLDY_SLIDES=false`, `NEXT_PUBLIC_MOLDY_CHART=false` |

서버 설정은 `backend/.env`에 둡니다. 명시적인 false와 빈 `DOCUMENT_PARSE_FORMATS=`는 그대로 적용합니다. 이전 예시에서 복사한 값을 자동으로 전환하려면 해당 줄을 제거하세요. `auto`와 `compose` 실행 시 셸에 지정한 문서 스위치가 우선하며 API와 두 워커에 같이 전달됩니다. 웹 설정은 셸에서 지정하고 다시 빌드합니다. `DOCUMENT_EDITOR_BUILD=off python3 scripts/document-engines/deploy.py auto up -d --build`로 기본 구성만 선택할 수 있습니다. 기존 문서 서비스는 별도 중지해야 할 수 있습니다. DB와 버전 파일은 보존하세요.

검증 실패 시 실행을 중단하려면 `deploy.py compose` 또는 셸에서 `DOCUMENT_EDITOR_BUILD=on`을 사용합니다. `docker compose up`만 실행하면 기본 구성만 적용됩니다. 추가 구성 파일은 `auto -f 경로 up -d --build`로 지정합니다. 로그인 후 `GET /api/documents/capabilities`에서 `formats`, `read_v2`, `range_tools`, `revisions`, `ocr`, `editors`, `charts`, `generation`, `conversions`를 확인하세요. 서비스가 응답하지 않거나 이미지 ID가 다르면 해당 엔진의 작업을 목록에서 제외합니다. HWP 원본은 HWPX로 변환해 편집합니다.

새 웹 빌드는 npm 설치 스크립트와 네트워크를 끄고 패키지 4개를 설치합니다. rhwp와 PDF.js 파일은 기존 빌드에서 함께 준비합니다.

Office·한글·PDF 출력 서비스는 각자 고정 이미지와 Unix 소켓을 사용합니다. 외부 포트, 사용자 저장소 또는 Docker 제어 소켓을 이 서비스에 연결하지 않습니다. 요청마다 새 작업 프로세스를 시작하며, 서비스 교체로 이미지 ID가 달라지면 원문을 보내기 전에 중단합니다. 출력 서비스는 작업 중 최대 3,600 MiB, Office와 한글 서비스는 각각 최대 1 GiB를 사용하도록 제한합니다. 문서 생성·편집은 서버 기능과 권한이 허용한 개인 대화에 한정됩니다.

읽기 워커가 OCR 모델을 내려받지 못하면 [읽기 워커 준비](../../backend/document-worker/README.md)의 패키지 설치 후 아래 절차로 모델을 먼저 확인합니다. 조직 인증서가 호스트에 등록된 Node.js 22.15 이상 환경의 예입니다.

```bash
(cd backend/document-worker && KORDOC_MODEL_CACHE="$PWD/ocr-models" node --use-system-ca node_modules/kordoc/dist/cli.js check-ocr-models && sed 's@/models/@ocr-models/@' ocr.sha256 | shasum -a 256 -c -)
```

### 독립 브라우저 검사

저장소에서 잠금 파일대로 의존성을 설치하고 Chromium과 읽기 워커 모델을 준비합니다. 검사 구성은 포트 목록을 교체하는 `!override`와 서비스 준비 상태를 기다리는 `--wait`를 사용합니다. Docker Compose v5.3.1에서 확인했습니다. 별도 포트에서 실행하므로 다른 워크트리의 기본 검사 포트를 비울 필요가 없습니다.

```bash
bun install --frozen-lockfile
(cd frontend && bunx playwright install chromium)
bash scripts/document-engines/verify-compose.sh "$KIT" "$KIT_SHA256"
```

커밋한 소스에서 임시 디렉터리와 별도 Compose 프로젝트를 만듭니다. PostgreSQL과 읽기 워커, 세 엔진의 상태 검사를 통과해야 마이그레이션을 시작합니다. 임시 DB에서 테스트 계정 로그인, API와 두 워커를 거치는 Chromium 시나리오 14개를 실행합니다. 생략·재시도·누락이 없어야 통과합니다. 호스트의 프런트엔드 테스트와 커밋한 소스는 일치해야 합니다. 로컬 호스트에서만 테스트 계정을 사용합니다. 응답은 스크립트 모델이 제공하고 이 검사 전용 구성에서는 스킬 샌드박스와 외부 MCP 연결을 끕니다. 실제 사용자의 설치에 `test-compose.yml`을 적용하지 마세요. 테스트가 끝나면 해당 프로젝트와 임시 볼륨을 삭제합니다. 기본 설치의 데이터와 다른 프로젝트는 유지합니다.

#### 업데이트 전후 별도 확인

브라우저 검사 14건은 새 설치를 확인합니다. 아래 복구 검사는 테스트 전용 인스턴스에서 별도로 진행합니다. 실제 사용자가 있는 서버에서 워커를 중단하지 마세요.

1. 개인 대화에서 Markdown 문서를 만들고 v1의 사본과 승인 전 수정안을 보관합니다. Office 서비스를 중단한 상태에서 해당 엔진에 의존하는 생성은 실패하고 이전 문서와 일반 대화는 계속 열려야 합니다.
2. 대화 워커가 정상 종료되면 API도 요청을 처리할 수 있습니다. 대기열을 확인할 때는 전용 인스턴스에서 워커가 갑자기 중단되는 상황을 재현하고, 요청을 보내 PostgreSQL의 `jobs`에서 해당 `conversation.run` 작업이 `queued`인지 먼저 확인합니다. 대기 중에 테스트 API를 멈추고 작업이 그대로 남아 있는지 확인합니다. 답변 화면만으로 대기열 복구를 판단할 수 없습니다.
3. 같은 DB와 파일을 유지한 채 호환되는 다음 후보로 교체하고 서비스를 시작합니다. 같은 작업 ID가 `succeeded`로 바뀌고 실행 시도 횟수 `attempts`가 1인지 확인합니다. 브라우저에서 답변과 원본을 확인한 후 기존 수정안을 승인합니다.
4. 아래 절차로 복구하고 동일 요청 ID로 승인을 재전송합니다. 문서가 v2로 유지되고 수정 대상이 아닌 내용과 작업의 실행 횟수가 그대로여야 합니다. 기준 버전이나 필요한 엔진이 달라진 수정안은 재검토합니다.

### 장애 처리와 복구

엔진에 연결하지 못하면 해당 생성·변환을 재시도할 수 있습니다. 원본과 확정된 버전은 유지합니다. 일반 채팅과 읽기 워커를 계속 사용하면서 `deploy.py compose logs --tail 50 document-office`로 상태를 확인합니다. 중단한 서비스는 `deploy.py compose start document-office`로 다시 시작합니다. 한글은 `document-hangul`, PDF 출력은 `document-print`입니다.

이전 묶음이 현재 앱과 호환될 때 다음 두 명령으로 돌아갑니다. 소스의 고정 해시가 변경된 경우에는 이전 묶음과 맞는 앱 소스, DB 마이그레이션 호환성을 먼저 확인합니다. 변경된 문서에 대해 검토 중이던 제안은 다시 검토합니다.

```bash
python3 scripts/document-engines/deploy.py rollback
python3 scripts/document-engines/deploy.py compose up -d --build
```

이전 선택이 없거나 이전 패키지·이미지가 누락되면 전환을 거부합니다. 이 명령은 DB를 과거 시점으로 되돌리거나 볼륨을 삭제하지 않습니다.

## Office 생성 실험 환경

이 서버 이미지는 웹 원문 편집기와 별도입니다. 승인받은 GenOffice 0.14.625 Linux amd64 deb를 `server/go.deb`로 두고 빌드합니다. 저장소에 엔진이나 결과물을 올리지 않습니다. 기본 이미지에는 glibc, Node 26, Python 3, dpkg-deb가 필요합니다. amd64가 아닌 호스트는 검증된 amd64 호환 계층과 런타임이 필요합니다.

```bash
docker build --network=none --build-arg BASE="$APPROVED_NODE_PYTHON_IMAGE" -t moldy-office:trial scripts/document-engines/server
export DOCUMENT_ENGINE_IMAGE="$(docker image inspect moldy-office:trial --format '{{.Id}}')"
export ARTIFACT_REVISIONS=true DOCUMENT_EDITOR_ENABLED=true
(cd backend && TEST_DOCUMENT_ENGINE_IMAGE="$DOCUMENT_ENGINE_IMAGE" uv run --frozen pytest tests/test_office_generation.py)
```

개발용 호스트에서만 로컬 Docker CLI와 고정 이미지 ID를 허용합니다. 서버 컨테이너에 Docker 소켓을 연결하지 마세요. 운영 설정은 이 경로를 차단합니다. 네트워크와 마운트 없는 비특권 컨테이너가 표준 입력 한 건을 처리하고 종료합니다. 요청 승인과 결과 등록은 API에서 수행합니다. 실행 중 취소한 컨테이너와 임시 파일은 제거합니다.

`POST /api/documents/generate-office`에 개인 대화의 `target_conversation_id`, 재전송에 사용할 `request_id`와 제목, 문서 사양을 보냅니다. 사양은 `backend/tests/test_office_generation.py`의 예시를 참고합니다. Word는 일반 문단과 단순 표 최대 8개, 발표 자료는 장별 제목과 짧은 문장, Excel은 단일 시트의 문자열·정수·빈 칸·명시적 곱셈 및 SUM만 허용합니다. Word 표는 열 1~6개, 머리글 외에 1~49행까지 지원합니다. 셀은 최대 120자의 문자열로 보내고 빈칸은 빈 문자열로 둡니다. 생성 후 모든 셀의 위치와 값을 대조합니다. Excel의 선택적 막대 차트는 아래 절차로 검증합니다. 그림을 새로 만드는 기능은 제공하지 않습니다. 원본과 차트 캐시가 다르거나 검사할 수 없는 수식이 있으면 게시를 중단합니다. 앱과 디스플레이가 필요한 PDF·PNG 출력은 기본 이미지에서 사용할 수 없습니다. 배포 시 샌드박스를 해제하지 않습니다.

Word에서 마지막 문단 뒤에 표 한 개를 넣는 기존 `document.table` 요청은 유지합니다. 위치를 지정하려면 `document.tables` 배열에 각 표의 `after_paragraph`와 `headers`, `rows`를 보냅니다. 제목은 제외하고 첫 문단을 1로 셉니다. 문단마다 표를 한 개씩, 앞에서부터 순서대로 지정합니다. 두 필드를 함께 사용하거나 위치가 범위를 벗어나면 422를 반환합니다. 생성 결과를 등록하기 전에 문단과 표의 순서, 각 셀의 값과 빈칸을 다시 검사합니다.

```json
{
  "kind": "docx",
  "paragraphs": ["서울 출고", "대전 출고", "검토 완료"],
  "tables": [
    {"after_paragraph": 1, "headers": ["코드", "담당"], "rows": [["00123", ""]]},
    {"after_paragraph": 2, "headers": ["지역", "수량"], "rows": [["대전", "85"]]}
  ]
}
```

새 발표 자료는 고정된 글상자 양식을 사용합니다. 실제 발표 순서와 페이지 크기, 글상자별 문구와 좌표를 대조합니다. GenOffice 0.14.625에서 만든 같은 양식의 위치나 크기만 달라지면 해당 장의 글상자 좌표를 원래 명세로 돌리고 다시 검사합니다. 내용과 구조가 다르면 저장을 중단합니다. 외부 첨부나 사용자가 편집한 발표 자료는 자동 재배치 대상에서 제외합니다.

## 한글 양식

검수한 hwpx-studio 3.8.0 체크아웃과 웹 의존성의 rhwp 0.7.15를 사용합니다. 빌드할 때만 의존성을 설치합니다. 실행은 Office와 같은 격리 조건을 적용한 별도 이미지로 제한합니다. 아래는 Linux ARM64 예시입니다. amd64에서는 PYTHON_PLATFORM을 생략합니다.

```bash
export HWPX_STUDIO_DIR=/path/to/hwpx-studio
export BASE="$APPROVED_NODE_PYTHON_IMAGE" IMAGE_TAG=moldy-hangul:trial
PYTHON_PLATFORM=aarch64-unknown-linux-gnu bash scripts/document-engines/hangul/build.sh
export DOCUMENT_HANGUL_IMAGE="$(docker image inspect "$IMAGE_TAG" --format '{{.Id}}')"
(cd backend && TEST_HANGUL_IMAGE="$DOCUMENT_HANGUL_IMAGE" uv run --frozen pytest tests/test_hangul_generation.py)
```

개인 대화의 `POST /api/documents/generate-hwpx`는 제목, 문단과 선택적인 표 한 개를 받습니다. 자동 병합을 끄고 빈 칸까지 입력과 대조합니다. 기존 양식은 첫 구역에서 한 텍스트 노드로 구성된 단순 표 칸을 최대 20개까지 한 번에 바꿉니다. `GET /api/artifacts/{id}/edit-fields?version_id=…`의 위치와 원래 값으로 `POST /api/artifacts/{id}/field-proposals`에 검토를 요청합니다. 오래된 미리보기는 제외하고 나머지 구성 요소와 표 구조를 비교합니다. 복합 표와 서명 양식은 별도 검수가 필요합니다. rhwp 재열기는 한컴오피스의 호환성 인증을 대신할 수 없습니다.

## 개발 환경에서 후보 검사와 복구

먼저 위의 웹 패키지를 설치하고 두 로컬 이미지를 빌드합니다. 저장소 루트에서 다음을 실행합니다. 각 이미지의 값은 로컬 Docker가 반환한 전체 이미지 ID여야 합니다. 후보 디렉터리는 개인이 관리하는 빈 디렉터리로 시작하고 한 번에 하나의 검사만 실행합니다.

```bash
CANDIDATES=$(mktemp -d)
python3 scripts/document-engines/candidate.py "$CANDIDATES"
E2E_DOCUMENT_ENGINE_IMAGE="$DOCUMENT_ENGINE_IMAGE" \
E2E_DOCUMENT_HANGUL_IMAGE="$DOCUMENT_HANGUL_IMAGE" \
bash scripts/run-isolated-e2e-tests.sh scripted --project scripted-full \
  --manifest ".omo/evidence/project-restart-consolidated-roadmap/document-$(date +%s).json" \
  -- e2e/document-artifact-viewers.spec.ts
```

첫 명령은 웹 편집기와 rhwp WASM의 해시를 확인하고 백엔드 테스트가 통과해야 `candidate.json`을 갱신합니다. 두 번째 명령은 새 DB와 실제 Chromium에서 편집·생성·변환을 검사합니다. 두 이미지가 지정되면 웹 패키지나 엔진이 없을 때 실패합니다. 브라우저 결과와 종료 시 자원 정리 결과를 모두 확인합니다.

제목에 `@document-engines`가 붙은 테스트는 두 이미지를 지정한 이 명령에서만 실행합니다. Office와 한글 파일 만들기, Word와 한글 사이의 변환, 슬라이드 그림 바꾸기, 한글 표의 칸 편집, 시트 하나를 CSV로 저장하기, 올린 한글 문서의 쪽 보기 권한, PDF 강조 표시와 Markdown 변환이 여기에 듭니다. GitHub에서 도는 전체 E2E에는 엔진 이미지가 없어서 이 요청들을 거절하는지(503, 422)와 미설치 시 읽기 전용 동작만 확인합니다. 엔진이나 편집 화면을 고쳤으면 이 명령을 직접 실행하세요.

다음 후보를 같은 디렉터리에서 검사하면 직전 조합이 `previous.json`으로 남습니다. 문제가 생기면 일치하는 웹 빌드와 두 이미지를 준비하고 `python3 scripts/document-engines/candidate.py "$CANDIDATES" --rollback`으로 재검사합니다. 복구한 `candidate.json`의 office와 hangul 값을 각각 위 두 E2E 변수로 지정하고 브라우저 검사를 반복합니다. 이 파일은 로컬 검사 기록입니다. 실행 중인 서비스 설정을 바꾸거나 레지스트리에 게시하지 않습니다. 운영 적용에는 별도 배포 환경의 권한·격리 검증과 형식별 승인이 필요합니다.

엔진 필수 브라우저 검사는 Office·한글 첨부를 위해 [문서 읽기 워커](../../backend/document-worker/README.md)도 사용합니다. 실행 전 해당 디렉터리에서 Node 22와 Python 3.12로 `uv venv --python 3.12`, `npm ci --ignore-scripts --no-audit`를 실행합니다. 그 뒤 저장소 루트의 고정 Node 버전으로 돌아와 검사합니다. 이 설정은 개발용 격리 검사에만 적용됩니다.

두 이미지가 준비된 개발 환경에서 새로 시작한 API는 **검증 후 문서 만들기** 스킬을 등록합니다. 개인 대화에서 사용할 에이전트에 설치해 연결하면 실행 승인 후 입력 내용과 생성 결과를 대조한 뒤 파일을 등록합니다. 이전 설치본과 특허 양식 스킬은 유지합니다. PDF를 글로 변환하는 작업에는 `extract`를 구현한 최신 한글·PDF 워커가 필요합니다. 이전 이미지에서는 자동 대체 없이 변환을 중단합니다.

## 슬라이드 그림과 발표 순서

발표 파일에서 그림을 교체할 때는 슬라이드 순서와 개체 번호, 현재 그림의 해시를 확인합니다. 픽셀 크기가 같은 PNG 한 개만 선택할 수 있습니다. 용량은 512 KiB 이내, 해상도는 400만 화소 이내여야 합니다. 여러 슬라이드가 한 그림을 참조하면 해당 슬라이드에만 새 파일을 연결합니다. 같은 슬라이드에서 같은 참조가 반복되거나 개체 번호가 모호하면 교체할 수 없습니다.

## 채팅에서 형식 변환

원본을 먼저 저장한 뒤 작업 문서로 연결합니다. Markdown 원문은 Word로, PDF의 텍스트는 Markdown으로, Excel의 시트 하나를 CSV로 변환할 수 있습니다. 한글은 HWP와 HWPX 사이에서 변환합니다. 변환 결과는 사용자가 검토하고 확정하면 별도 문서로 등록됩니다. 선택 범위 또는 과거 버전에는 적용하지 않습니다.

작업 문서를 변환해도 채팅의 대상은 유지됩니다. 채팅에서 ‘변환본 열기’를 누르면 선택 영역 없이 새 작업 문서를 연결합니다. ‘변환 전 문서 열기’와 다운로드는 대상을 바꾸지 않습니다. 작업 문서로 연결할 수 없는 CSV 등은 미리보기만 엽니다. 같은 변환 요청을 다시 보내면 생성 당시 버전으로 미리봅니다.

HWP와 HWPX 사이를 변환할 때는 같은 rhwp로 다시 그린 쪽마다 본문과 그림을 대조합니다. 각 그림의 데이터와 표시 속성이 같아야 합니다. 다른 인코딩으로 저장한 그림도 달라졌다고 판정할 수 있습니다. 전자서명의 유효성은 검사하지 않습니다. 워커를 다시 빌드하기 전에 저장소 루트에서 `node --test scripts/document-engines/hangul/image-evidence.test.mjs`를 실행하세요.

Excel 시트가 여러 개라면 파일 메뉴에서 내보낼 시트를 고릅니다. 채팅은 사용자가 고른 시트 이름을 확인하고 `propose_document_conversion`의 `sheet_name`으로 전달합니다. `POST /api/documents/convert`도 같은 값을 받습니다. 기존 단일 시트 요청은 필드를 생략할 수 있습니다. 명시적으로 시트를 지정하면 결과 이름에 시트 이름이 포함됩니다. CSV에는 값만 남으므로 서식, 수식, 차트와 그림은 보존되지 않습니다.

4 MiB까지, 워크시트 100개까지 읽고 선택한 시트에서 A~Z열, 999행, 셀 1만 개까지 검사합니다. 문자열 코드의 앞자리 0은 CSV 원문에서 유지합니다. 스프레드시트 앱에서 CSV를 열 때는 코드 열을 텍스트로 지정해야 할 수 있습니다. 숨긴 시트나 행·열, 빈 시트, 지원하지 않는 수식, 수식으로 해석될 수 있는 셀, 여러 시트와 차트가 함께 있는 파일은 변환하지 않습니다.

PDF·Excel·한글의 채팅 변환에는 `DOCUMENT_READ_V2=true`가 필요합니다. Excel과 한글에는 문서 워커와 `DOCUMENT_PARSE_FORMATS=xlsx,hwp,hwpx`도 필요합니다. 기존 설정에 다른 형식이 있으면 유지하세요. 격리 브라우저 시험에서만 두 엔진을 지정했을 때 첨부 시험용 DOCX와 PPTX를 함께 설정합니다.

파일 메뉴에서 변환을 시작한 뒤 **변환 중단**을 누르면 `POST /api/documents/convert/cancel`에 대상 대화와 요청 ID를 보냅니다. 저장 전이라면 해당 ID로는 결과를 등록할 수 없습니다. 이미 저장한 파일은 지우지 않습니다. 변환 도중 중단해도 실행 중인 워커는 종료 시한까지 남을 수 있습니다. 메뉴와 채팅의 변환 대기 및 처리 제한은 합계 80초입니다. 결과를 받지 못한 요청은 처음과 같은 ID로 재시도하고, 중단을 확인한 뒤 새로 시작할 때는 새 ID를 씁니다.

## 단순 한글 양식을 Word로 변환

HWPX 가져오기를 포함해 다시 빌드한 Office 이미지와 한글 이미지를 지정한 뒤 개발 환경에서 `DOCUMENT_WORD_IMPORT_ENABLED=true`를 설정합니다. 이전 이미지는 이 옵션을 끈 채로 실행합니다. 활성화하면 HWP와 HWPX 메뉴에 DOCX가 추가됩니다. HWP는 내부에서 HWPX로 변환한 뒤 검사합니다. 채팅에서는 최신 원본을 연결한 다음 Word 변환을 요청하고 변경안을 승인합니다.

한 구역의 본문, 단순 표와 독립된 그림 문단을 지원합니다. 표와 그림은 각각 최대 8개입니다. 문단과 표의 순서, 각 행의 셀 수와 값, 빈칸, 내장 그림을 가리키는 연결과 실제 파일, 표시 크기를 대조합니다. 아래 가운데의 기본 숫자 쪽 번호(장식 없음 또는 양쪽 붙임표)는 Word 바닥글의 `PAGE` 필드로 옮깁니다. 병합 셀, 그 밖의 쪽 번호, 수동 쪽 나눔, 지원 범위 밖의 제어 요소가 있는 양식은 변환하지 않습니다. 글꼴과 줄바꿈은 달라질 수 있습니다. 원본의 서명이나 인쇄 결과를 그대로 보존해야 할 때는 원본을 사용합니다.

### Word 보고서를 한글 문서로 변환하기

한글 이미지 빌드에 npm과 shasum이 필요합니다. 오프라인 빌드는 `RHWP_IMPORT_TGZ`로 @rhwp/core 0.9.2의 원본 tgz를 지정합니다. 빌드에서 SHA-256을 확인합니다. 이 버전은 DOCX의 본문을 새 문서에 넣는 작업에만 사용합니다. 기존 HWP와 HWPX 열람 및 결과 재검사에는 0.7.15를 유지합니다.

두 이미지의 ID를 지정하고 `DOCUMENT_HANGUL_IMPORT_ENABLED=true`를 설정합니다. 이전 한글 이미지로 복구할 때는 이 설정도 끕니다. 채팅에서는 문서 읽기와 DOCX 파서가 켜져 있어야 합니다. 메뉴와 채팅 모두 개인용 새 HWPX 파일을 생성합니다. 채팅에서 확정하기 전에 실제 결과 페이지를 열어 볼 수 있습니다.

GenOffice의 원본 검사를 통과한 단순 문단, 단순 표(표마다 최대 50행, 6열)와 별도 문단의 내장 PNG 또는 JPEG 그림 각각 최대 8개를 지원합니다. 텍스트는 이스케이프하고 그림은 로컬 데이터로만 전달합니다. 96 dpi 기준 550×720 안에서 그림을 비율에 맞춰 축소합니다. 변환한 한글 파일에는 독립 그림의 높이를 줄 높이에 반영합니다. 결과를 다시 열어 본문과 표의 셀별 값, 그림 바이트와 비율, 인쇄 영역을 확인하고 같은 쪽의 글자나 다른 그림과 겹치면 등록을 막습니다. 줄 높이 정보가 없는 구형 이미지에서는 그림이 있는 보고서를 거절합니다. 복구할 때도 새 검사에 통과하는 이미지를 사용합니다. 머리말, 쪽 번호, 병합 셀, 외부 링크나 누락된 그림은 변환을 중단합니다. 글꼴과 쪽 나눔은 바뀔 수 있습니다.

같은 옵션에서 Markdown도 HWPX로 변환할 수 있습니다. 임시 Word 파일을 검사한 뒤 본문과 표, 그림을 가져옵니다. 중간 문서는 대화에 등록하지 않습니다. 채팅의 기존 Markdown → Word는 `propose_word_conversion`을 유지하고, Markdown → 한글은 `propose_document_conversion`을 사용합니다.

후보 기록에서 `hangul_import`가 true일 때만 Word와 Markdown의 한글 변환을 켭니다. 이 키가 없는 이전 후보를 복구하면 `DOCUMENT_HANGUL_IMPORT_ENABLED=false`를 설정하고 브라우저 검사에도 `E2E_DOCUMENT_HANGUL_IMPORT=disabled`를 지정합니다. 이때 DOCX에 HWPX 변환 메뉴가 없는지 검사합니다. 후보 교체 중에는 한글 편집 제안도 최초 이미지와 다르면 확정을 거부합니다. 원래 이미지에서 확정한 요청은 복구 후 재전송해도 같은 결과를 반환합니다.

다음 이미지는 기존 이미지와 다른 태그로 빌드합니다. 현재 조합과 복구할 조합의 이미지가 로컬에 있는지 후보 등록 전후에 확인합니다. 이미지가 사라지면 현재 기록을 유지합니다. 같은 소스로 다시 빌드해도 ID가 달라질 수 있습니다. 이 경우 기존 파일의 ID를 덮어쓰지 말고 별도 디렉터리에서 새로 검수합니다.

### 한글 문서를 검색 가능한 PDF로 저장하기

한글 이미지 빌드에 curl, ar, xz가 필요합니다. 오프라인에서는 `NANUM_DEB`에 Debian의 `fonts-nanum_20200506-1_all.deb` 경로를 지정합니다. 빌드에서 SHA-256을 확인하고 나눔명조, 나눔고딕 보통·굵게, 저작권 고지를 함께 설치합니다. 스튜디오 보고서의 Pretendard는 격리된 PDF 출력 환경에서 나눔고딕으로 대체합니다.

```sh
python3 scripts/document-engines/candidate.py "$CANDIDATES" --with-hangul-pdf
E2E_DOCUMENT_HANGUL_PDF=enabled bash scripts/run-isolated-e2e-tests.sh scripted --project scripted-full -- e2e/document-artifact-viewers.spec.ts
```

위의 두 이미지 ID를 지정한 뒤 실행합니다. 후보 기록에 `hangul_pdf: true`가 있고 해당 조합의 브라우저 검사까지 통과했을 때만 개발 서버에 `DOCUMENT_HANGUL_PDF_ENABLED=true`를 설정합니다. 이전 조합으로 돌아가면 이 설정을 끄고 E2E 옵션도 해제합니다.

입력은 4 MiB 이하 단일 구역의 HWP 또는 HWPX입니다. HWP는 임시 HWPX로 바꿉니다. rhwp의 페이지 그림과 글자 위치를 사용해 쪽별 이미지와 검색용 텍스트를 겹칩니다. 글꼴과 줄바꿈이 원본과 다를 수 있습니다. 12쪽 초과, 빈 쪽, 지원하지 않는 개체, 본문이나 그림 누락, PDF 재열기 후 텍스트·쪽 크기·화면 불일치는 오류로 처리합니다. 결과는 별도 파일이며 원본은 유지합니다.

### Word와 발표 자료 본문을 격리해 열기

개발 환경에서 GenOffice v0.14.625의 Word와 발표 자료 본문을 각각 별도 패키지로 빌드합니다. 원문 편집기와 같은 소스와 의존성 설치 경로를 사용합니다. 빌드에는 npm의 buffer, base64-js, ieee754가 필요합니다. @nodable/entities 3.1.0의 npm 배포본에 빠진 [MIT 라이선스](https://github.com/nodable/val-parsers/blob/ac48e7ea591da372be023a481875c747535812b3/LICENSE)도 패키지에 포함합니다.

```sh
(cd "$OUT" && node "$ROOT/scripts/document-engines/pack-word.mjs" "$GENOFFICE_CHECKOUT")
node scripts/document-engines/install-word.mjs "$OUT/moldy-document-word-0.14.625-1.tgz"
(cd "$OUT" && node "$ROOT/scripts/document-engines/pack-slides.mjs" "$GENOFFICE_CHECKOUT")
node scripts/document-engines/install-slides.mjs "$OUT/moldy-document-slides-0.14.625-3.tgz"
python3 scripts/document-engines/candidate.py "$CANDIDATES" --with-word --with-slides --with-hangul-pdf
E2E_DOCUMENT_WORD=enabled E2E_DOCUMENT_SLIDES=enabled E2E_DOCUMENT_HANGUL_PDF=enabled bash scripts/run-isolated-e2e-tests.sh scripted --project scripted-full -- e2e/document-artifact-viewers.spec.ts
```

설치 단계는 승인한 패키지와 실행 파일의 SHA-256을 각각 확인하고 npm을 오프라인으로 실행합니다. 후보에서 확인한 항목만 웹 빌드에서 켭니다. `web.word`는 `NEXT_PUBLIC_MOLDY_WORD=true`, `web.slides`는 `NEXT_PUBLIC_MOLDY_SLIDES=true`에 해당합니다. 복구한 기록에 해당 키가 없으면 이 옵션을 해제하고 웹을 다시 빌드해 기존 열람기를 사용합니다. 한글 PDF를 함께 검증하지 않을 때는 두 PDF 옵션을 생략합니다.

Word는 4 MiB 이하, 압축 해제 후 총 24 MiB 이하인 DOCX를 대상으로 합니다. 읽기 전용 본문에 문단 2천 개, 표 60개, 그림 16개까지 허용합니다. 원문과 본문의 공백을 제외한 글자, 표 개수, 그림 개수가 다르거나 그림을 디코딩할 수 없으면 중단합니다. 원래 쪽 구분과 머리글은 재현하지 않습니다. 본문에 포함된 링크는 열 수 없습니다. 파일 편집과 저장은 기존 변경 검토 절차를 사용합니다.

발표 자료 격리 프레임은 4 MiB, 30장, 압축 해제 후 총 24 MiB까지 처리하며 PNG와 JPEG를 지원합니다. 문서가 범위를 벗어나거나 검증이 실패하면 다운로드 경로를 안내합니다. 화면의 페이지 이동과 확대는 몰디의 공통 도구를 사용합니다. 글꼴과 줄바꿈은 실제 PowerPoint와 다를 수 있습니다. 편집은 기존의 항목별 변경과 승인으로 진행합니다.

### Excel 막대 차트와 인쇄 범위

GenOffice의 `BarChart`와 좌표 계산 코드를 본문 전용으로 빌드합니다. 소스 커밋과 차트 모듈 해시를 확인하고 시트 메뉴, 편집기, 로케일 의존성은 제외합니다. 항목 열과 수치 열의 참조 범위, 바로 위의 열 이름, 실제 셀과 캐시의 값이 모두 일치하는지 확인합니다. 통합 문서 내부의 고정 경로는 상대 주소와 /xl/로 시작하는 주소를 모두 확인합니다. 한 계열이 같은 행의 두 정수 셀을 나눈 비율이면 다시 계산해 캐시와 대조한 뒤 %로 표시합니다. 같은 연도의 날짜는 제목에 연도를 쓰고 가로축에는 월·일만 표시합니다. 제목과 설명이 있는 분석표에서는 병합 범위와 셀 서식도 반영합니다.

```sh
(cd "$OUT" && node "$ROOT/scripts/document-engines/pack-chart.mjs" "$GENOFFICE_CHECKOUT")
node scripts/document-engines/install-chart.mjs "$OUT/moldy-document-chart-0.14.625-3.tgz"
python3 scripts/document-engines/candidate.py "$CANDIDATES" --with-sheet-charts --with-word --with-slides --with-hangul-pdf
```

새 Office 이미지의 ID를 사용해 `candidate.py`에 `--with-sheet-charts`를 추가합니다. 브라우저 시험은 `E2E_DOCUMENT_SHEET_CHARTS=enabled`로 실행합니다. 후보의 `sheet_charts`가 true이고 브라우저 검사를 통과한 개발 환경에서만 `DOCUMENT_SHEET_CHARTS_ENABLED=true`를 사용합니다. 차트가 포함된 새 후보의 `web.chart` 확인 후 웹 빌드에서 `NEXT_PUBLIC_MOLDY_CHART=true`를 켭니다. 복구할 때는 서버의 `sheet_charts`와 웹의 `web.chart`를 각각 확인합니다. 이전 후보에 웹 항목이 없으면 표만 표시합니다.

`generate-office`의 Excel 사양이나 검증 후 문서 만들기 스킬의 초안에 다음과 같이 지정합니다.

```json
{
  "title": "출고 현황",
  "document": {
    "kind": "xlsx",
    "sheet": "출고",
    "rows": [
      ["지역", "건수", "단가", "금액"],
      ["서울", 120, 1000, {"formula": "B2*C2"}],
      ["대전", 85, 1000, {"formula": "B3*C3"}],
      ["부산", 36, 1000, {"formula": "B4*C4"}],
      ["합계", {"formula": "SUM(B2:B4)"}, null, {"formula": "SUM(D2:D4)"}]
    ],
    "chart": {"title": "출고 현황", "series": 2, "end_row": 4}
  }
}
```

첫 행은 열 이름, A열은 서로 다른 항목 이름입니다. B열 또는 B·C 두 열의 정수를 세로 막대로 표시합니다. `end_row`는 차트에 포함할 마지막 행 번호입니다. 항목은 2~12개, 전체 너비는 최대 6열입니다. 마지막에 합계 행을 하나 더 둘 수 있습니다. 이 사양만 A4 가로 한 쪽에 맞춥니다.

편집 시 원본의 계산값과 차트가 먼저 일치해야 합니다. 원본 차트가 그대로 남아 있고 셀·수식 검사를 통과하면 참조 범위에서 숫자 캐시만 다시 계산합니다. 변경한 파일을 다시 열어 검증합니다. 미리보기에서 단일 시트의 묶은 세로 막대 차트 1개를 격리해 읽습니다. 셀과 차트의 연결, 행과 열, 지역 이름, 계열, 숫자, 표시된 막대와 값이 맞는지 검사합니다. 범위가 다르거나 지원하지 않는 형식이면 차트를 숨기고 표와 안내를 표시합니다. 원래 배치와 색상, 인쇄 영역은 내려받은 파일로 확인합니다. 변환 앱과 글꼴을 함께 검증하기 전까지 Excel의 PDF 출력은 제공하지 않습니다.

### 발표 자료의 단일 계열 세로 막대 차트

묶음을 사용하지 않는 개별 실험 환경에서는 기본값이 꺼짐입니다. GenOffice 발표 자료 뷰어를 설치하고 후보 검사에 `--with-slides --with-slide-charts`를 포함합니다. 격리 브라우저 시험에서는 두 엔진 이미지와 `E2E_DOCUMENT_SLIDES=enabled`를 함께 지정합니다. 두 번째 장의 막대 세 개를 확인한 뒤 해당 조합에서만 `NEXT_PUBLIC_MOLDY_SLIDES=true`로 웹을 빌드하고 서버와 워커에 `DOCUMENT_SLIDE_CHARTS_ENABLED=true`를 설정합니다. 이전 조합으로 복구하기 전에 서버와 워커의 이 옵션을 끕니다. 후보 설정에서 `slide_charts`가 true이고 웹에 `slides`가 있을 때만 켤 수 있습니다. 키가 없는 예전 후보나 false인 후보를 복구할 때는 꺼 둡니다. 후보 검사 스크립트는 서버 설정을 바꾸지 않습니다.

```json
{
  "title": "출고 실적",
  "document": {
    "kind": "pptx",
    "slides": [{
      "title": "지역별 출고",
      "lines": ["합계 241건"],
      "chart": {"name": "수량", "categories": ["서울", "대전", "부산"], "values": [120, 85, 36]}
    }]
  }
}
```

장별로 제목과 본문 한 줄 아래에 차트 한 개를 배치합니다. 분류는 서로 다른 2~6개, 값은 0~999999 사이의 정수이고 적어도 하나는 양수여야 합니다. 이름과 각 분류는 한글·영문·숫자·하이픈·밑줄로 최대 10자입니다. 차트의 참조 범위, 연결, 표시 값과 내장 시트가 입력과 일치할 때만 고정 양식의 좌표를 복구합니다. 복구 후에도 검사가 실패하면 등록을 중단합니다.

### 별도 PDF 출력 환경

개발 환경에서 단순 DOCX·PPTX·단일 시트 XLSX·Markdown·정적 HTML을 변환할 때만 사용합니다. 배포 전에는 패키지와 글꼴의 재배포 조건을 따로 확인합니다. 기존 생성용 CLI와 웹 표시 패키지는 이 가상 머신을 포함하지 않습니다.

```bash
GENOFFICE_DEB=/absolute/path/genoffice.deb IMAGE_TAG=moldy-print:local-01 bash scripts/document-engines/print/build.sh
export DOCUMENT_PRINT_IMAGE=$(docker image inspect moldy-print:local-01 --format '{{.Id}}')
```

공식 amd64 0.14.625 설치본의 SHA-256과 Debian 기반 이미지 다이제스트를 고정했습니다. Debian 패키지는 빌드 시점에 따라 달라질 수 있어 빌드마다 새 태그를 쓰고 검사한 최종 이미지 ID를 보존합니다. 이미지 생성에는 패키지 다운로드가 필요합니다. 서비스 실행 시에는 외부 통신, 이미지 내려받기, 호스트 공유 폴더나 장치 접근이 필요 없습니다. ARM64 호스트에서는 빌드 시 amd64 바이너리를 실행할 수 있어야 합니다.

한 번에 작업 하나씩, CPU 3개와 메모리 3600 MiB 한도에서 QEMU로 새 게스트를 실행합니다. 파일 하나와 승인된 그림만 읽기 전용 디스크에 넣습니다. Xvfb와 Electron은 UID 1001에서 실행합니다. 렌더러에 적용된 추가 권한 금지, Seccomp, PID 격리와 네트워크 장치 부재를 검사합니다. 별도 검사 이미지도 이 소스의 hangul/build.sh로 빌드해야 합니다. 기존 이미지에는 audit과 render가 없을 수 있습니다.

원본은 최대 4 MiB입니다. 서명, 숨은 데이터, 외부 그림이나 지원하지 않는 구조 때문에 손실 가능성이 있으면 변환을 거절합니다. Word의 큰 독립 그림은 출력용 복사본에서 비율을 유지해 줄입니다. PDFium과 pypdf로 최대 12쪽의 글, 그림 위치, 흰 쪽, 누락과 추가 페이지를 검사합니다. 세로 막대는 양수 정수로 한정하며 PDF의 숫자와 도형도 대조합니다. 검증한 표본 이외의 임의 레이아웃이나 글리프별 시각적 일치는 보증하지 않습니다. 검증한 출력기가 없는 환경에서는 꺼져 있습니다.

```bash
cd backend
MOLDY_DISABLE_ENV_FILE=true PYTHON_DOTENV_DISABLED=1 \
  TEST_DOCUMENT_PRINT_IMAGE="$DOCUMENT_PRINT_IMAGE" TEST_DOCUMENT_ENGINE_IMAGE="$DOCUMENT_ENGINE_IMAGE" \
  TEST_HANGUL_IMAGE="$DOCUMENT_HANGUL_IMAGE" .venv/bin/python -m pytest -q tests/test_printed_documents.py
```

### PDF를 포함하는 로컬 후보 검사

위 세 이미지를 고정하고 문서 읽기 워커를 준비합니다. 출력용 옵션을 선택하면 읽기 코드와 의존성 잠금 파일, OCR 해시 목록도 함께 확인합니다. 새 옵션 없이 만든 직전 후보는 저장했던 설정 그대로 복구할 수 있습니다. 이 명령은 로컬 후보 명세를 작성합니다. 실행 중인 서비스를 변경하거나 레지스트리에 올리지는 않습니다.

```bash
python3 scripts/document-engines/candidate.py "$CANDIDATES" \
  --with-word --with-slides --with-slide-charts --with-sheet-charts \
  --with-hangul-pdf --with-office-pdf
E2E_DOCUMENT_ENGINE_IMAGE="$DOCUMENT_ENGINE_IMAGE" \
E2E_DOCUMENT_HANGUL_IMAGE="$DOCUMENT_HANGUL_IMAGE" \
E2E_DOCUMENT_PRINT_IMAGE="$DOCUMENT_PRINT_IMAGE" \
E2E_DOCUMENT_WORD=enabled E2E_DOCUMENT_SLIDES=enabled \
E2E_DOCUMENT_HANGUL_PDF=enabled E2E_DOCUMENT_SHEET_CHARTS=enabled \
bash scripts/run-isolated-e2e-tests.sh scripted --project scripted-full \
  --manifest ".omo/evidence/project-restart-consolidated-roadmap/print-$(date +%s).json" \
  -- e2e/document-artifact-viewers.spec.ts
```

복구할 때는 대상 버전과 일치하는 웹 자산, 문서 읽기 코드와 이미지를 준비합니다. 후보 검사 중에는 이전 이미지에도 접근할 수 있어야 합니다. 복구 명령에는 기능 옵션을 추가하지 않습니다. 출력 이미지가 없는 버전으로 돌아간 경우 새 프로세스의 `DOCUMENT_PRINT_IMAGE`도 비웁니다. 요청 대기·변환·검사·게시 시점에 기준이 달라진 작업은 승인 전에 다시 검토합니다.

복구 뒤 전체 옵션을 켠 후보에서 형식별 검수 자료가 필요하면 다음을 실행합니다. 위의 브라우저 검사와 같은 파일을 새 DB로 다시 실행합니다. 단독으로 실행해 다른 테스트와 앱 포트가 겹치지 않게 합니다. 저장소 루트에서 잠금 파일로 의존성을 설치한 뒤 PDF.js 워커와 글꼴을 준비합니다. Playwright의 Chromium에서 표와 차트가 실제로 그려지고 여러 쪽의 본문이 선택되는지 검사합니다.

```bash
bun install --frozen-lockfile
(cd frontend && bun run prepare:assets)
python3 scripts/document-engines/review.py "$CANDIDATES"
```

실행 전후에 같은 후보, 브라우저 패키지, 읽기 코드와 세 이미지가 확인되고 실제 앱 시나리오와 자원 정리가 모두 통과하면 `reviews/<후보 SHA-256>/<실행별 ID>.json`이 생깁니다. 이전 검수 자료는 덮어쓰지 않습니다. 파일에는 후보 명세, PDF.js 버전과 모듈·정적 자산·의존성 잠금 파일의 해시, 증거 묶음의 SHA-256, 실행 기록 위치와 8개 형식별 검사 목록이 들어 있습니다. `pending`은 담당자가 검수하기 전 상태입니다. 이 기록만으로 사내 배포나 운영 승인이 처리되지는 않습니다.

### 레지스트리에서 내려받은 후보 파일 대조

배포 대상 호스트에서 원래 검수한 후보와 내려받은 묶음이 같은지 확인합니다. 기준 파일은 검수 시 보관한 `candidate.json`을 사용합니다. 내려받은 파일로 기준을 교체하면 변경을 감지할 수 없습니다.

- 웹 묶음은 루트에 `candidate.json`과 후보의 `moldy-document-<build>.tgz` 파일만 담은 비압축 tar입니다. 파일명을 바꾸거나 중복된 항목이 있으면 검사가 실패합니다.
- 각 엔진은 원래 OCI 인덱스 또는 매니페스트의 다이제스트를 유지해야 합니다. 로컬 시험에서 일반 Docker tar를 다시 올리자 Office 이미지의 인덱스가 사라져 식별자가 바뀌었습니다. 한 플랫폼만 추출하거나 이미지를 재포장한 경우 배포를 중단하고 원본 인덱스와 하위 객체가 모두 전송됐는지 확인합니다.
- 아래 명령은 인덱스 또는 매니페스트의 SHA-256을 이미지 ID로 기록한 후보에 사용합니다. Docker가 설정 파일의 해시를 ID로 반환하는 환경에서는 이 검사를 통과한 것으로 간주할 수 없습니다. 네 개 참조는 검수 대상 저장소의 `저장소/이름@sha256:…` 형식으로 준비합니다.

```bash
set -eu
TRANSFER="$(mktemp -d)"
crane pull --format=oci "$OFFICE_REF" "$TRANSFER/office"
crane pull --format=oci "$HANGUL_REF" "$TRANSFER/hangul"
crane pull --format=oci "$PRINT_REF" "$TRANSFER/print"
crane export "$WEB_REF" "$TRANSFER/web.tar"
backend/.venv/bin/python scripts/document-engines/check_transfer.py "$CANDIDATES/candidate.json" "$TRANSFER"
```

출력기 없는 후보는 `PRINT_REF`를 사용하는 줄을 생략합니다. 도구는 각 엔진에서 참조하는 인덱스, 매니페스트, 설정, 레이어의 크기와 해시를 확인하고 웹 tar를 풀지 않고 검사합니다. 한 항목이라도 다르면 종료 코드가 0이 아닙니다. 확인한 디렉터리를 다른 작업과 공유하지 않습니다. 이 명령은 이미지를 설치하거나 승인하지 않습니다. 설치한 뒤 위의 후보 검사와 실제 앱 검수를 다시 실행합니다.

### 담당자가 검수한 결과 보관

담당자가 승인 또는 반려한 기록을 받은 뒤 해당 실행의 JSON에 연결합니다. 원본 기록은 권한을 관리하는 사내 검수 시스템에 둡니다. 이 도구는 검수자 신원이나 서명을 인증하지 않으며, 보관한 값으로 배포를 허용하지 않습니다.

```bash
shasum -a 256 "$CANDIDATES/reviews/$CANDIDATE_SHA256/$RUN.json"
python3 scripts/document-engines/record_review.py "$CANDIDATES" "$RUN" "$DECISION_JSON"
```

`RUN`에는 검수 파일 이름에서 확장자를 뺀 32자리 식별자를 사용합니다. 결정 파일은 다음 여섯 필드를 갖는 JSON 객체입니다.

| 필드 | 값 |
| --- | --- |
| `receipt_sha256` | 검수에 사용한 실행 JSON 원본의 SHA-256 |
| `format` | 해당 실행에서 검증한 확장자 하나. 소문자로 입력 |
| `reviewer` | 담당자 식별자 |
| `reference` | 외부 검수 문서 번호. 접근 토큰이나 문서 내용은 제외 |
| `verdict` | 담당자 결정에 따라 `approved` 또는 `rejected` |
| `reviewed_at` | 시간대가 포함된 검수 시각. ISO 8601 형식 |

결과는 같은 위치의 `<RUN>.decisions/<format>.json`에 따로 저장합니다. 후보나 근거가 바뀌면 보관을 중단합니다. 같은 결정은 다시 보관해도 한 건입니다. 결정이 바뀌면 다시 실행해 새 검수 기록에 연결합니다.

### 발표 자료를 PDF로 변환할 때 사진 확인

GenOffice 0.14.625에서 사진을 다 읽기 전에 인쇄하면 사진이 빠질 수 있습니다. `print/build.sh`는 격리된 게스트를 만들 때 `slide_export.py`로 사진이 모두 준비된 뒤 인쇄하도록 설정합니다. 완성된 PDF에서 본문과 사진 수, 차트 값과 막대 높이를 다시 검사합니다.

가로 막대 바깥의 값은 각 항목에 지정한 글자색, 차트의 기본 글자색, 엔진의 기본 회색 순으로 표시합니다. 막대 안의 흰색은 유지합니다. 웹에서는 `pack-viewer.mjs`가 임시 빌드 폴더에만 이 규칙을 적용합니다. PDF에서는 앱이 실제 실행하는 `app.asar`의 `out/main/index.js`를 빌드 단계에서 수정하고 파일과 블록별 SHA-256을 갱신합니다. 각 파일의 위치와 길이는 그대로 둡니다. 슬라이드 모듈의 별도 `main/index.js`만 바꾸면 PDF에는 반영되지 않습니다.

원본 해시나 대상 구문이 예상과 다르면 빌드를 중단합니다. 버전을 올릴 때는 원본에 같은 문제가 남았는지 확인하고 웹 패키지와 인쇄 이미지를 함께 다시 만드세요. 새 이미지로 `test_print_keeps_both_photos_and_native_chart`를 실행하고 어두운 배경의 가로 막대 차트에서 웹과 PDF의 숫자 색을 모두 비교하세요.
