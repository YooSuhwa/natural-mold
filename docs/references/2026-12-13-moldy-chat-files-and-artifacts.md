# 몰디의 채팅 첨부와 아티팩트 재사용 설계 비교

2026-12-13 · 몰디 `3150631dc` · 요청한 저장소 11개와 추가 저장소 6개 · LangSmith Managed Agents 설치본 및 제공사 공식 자료

## 결론

**사용자가 새로 첨부한 문서와 이전에 만든 문서를 같은 방식으로 읽게 만드는 것이 첫 번째 과제다.** 몰디는 원본 보관, 대화 연결, 작업 디렉터리, 버전 사본, 브라우저 뷰어를 이미 갖고 있다. 현재 연결이 끊기는 곳은 저장된 특정 버전에서 질문에 답할 내용과 출처를 꺼내는 단계다.

예를 들어 어제 만든 매출 보고서의 4번 슬라이드를 오늘 다른 대화에서 `@`로 골라 수정하려면 세 가지가 필요하다.

1. **어느 문서인지** 사용자가 고른 버전의 원본을 찾아야 한다. 대화 폴더의 동명 파일이 덮어써졌을 수도 있다.
2. **어디를 읽었는지** 4번 슬라이드의 텍스트와 차트를 읽고 둘 중 어느 부분을 확인했는지 구분해야 한다.
3. **무엇이 바뀌었는지** 해당 버전을 기준으로 수정하고 새 버전을 연결한다. 그사이 다른 편집이 있었다면 충돌을 알려야 한다.

가장 참고할 구현은 Google ADK의 요청 시 불러오기, DeerFlow의 목차와 범위 읽기, AgentScope의 PDF 페이지 선택, LibreChat의 전달 방식 선택, Nod와 Paperclip의 버전 관리다. LangChain Managed Agents는 대화 안팎으로 파일을 옮기는 과정과 미디어 저장 비용을 분리해 볼 때 유용하다.

### 조사 범위와 근거 수준

- GitHub 링크는 조사 시점 기본 브랜치의 전체 커밋 해시를 포함한다. 이름이 같은 두 OpenBot은 별개 프로젝트다. 공개 저장소마다 라이선스와 공개한 서버 범위가 다르다.
- **소스 확인**은 해당 함수나 공개 계약의 존재를 확인했다는 뜻이다. 모든 서비스의 배포 기본값이나 실제 사용자 여정을 검증한 결과는 아니다.
- **로컬 실행**은 설치한 Python 패키지, 몰디 기본 생성 스크립트, 합성 파일과 임시 저장소를 사용했다. 실제 고객 파일, 외부 모델 호출, 실서비스 계정 및 배포는 사용하지 않았다.
- **공식 자료**는 제공사가 공개한 API와 예제 범위다. ChatGPT, Claude, Gemini, Grok 소비자 앱의 비공개 구현은 추정하지 않았다.

## 1. 몰디에서 같은 문서가 다르게 보이는 이유

| 진입점 | 모델에 들어가는 정보 | 다음 질문에서의 동작 |
|---|---|---|
| 📎 새 첨부 | [업로드 API](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/routers/uploads.py#L129)가 MIME과 크기를 확인해 원본을 저장한다. [표준 채팅 미들웨어](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/agent_runtime/attachment_inputs.py#L230)가 텍스트·JSON·PDF는 파일당 앞 5만 자, 이미지 입력 가능 모델은 최근 이미지 최대 8개를 요청에 넣는다. PDF는 pypdf 텍스트 추출이다. | 체크포인트에 남은 참조를 각 모델 요청에서 확장한다. 원래 메시지가 이력에 있으면 같은 내용이 다시 들어갈 수 있다. 실행 내부 변환 캐시는 입력 토큰을 없애지는 않는다. |
| @ 기존 첨부·생성물 | [입력창](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/frontend/src/lib/chat/context/resource-context-candidates.ts#L39)에서 첨부 ID나 생성물 ID·버전을 지정한다. [서버](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/services/chat_resource_context_sources.py#L97)가 접근 범위와 버전을 확인한다. [추출 단계](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/services/chat_resource_context.py#L163)에서 텍스트·JSON·XML 계열 이외의 자료는 이름·형식·크기·해시와 `content_available=false`를 전달한다. | [8건, 건당 32KiB, 합계 128KiB](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/schemas/chat_resource_context.py#L11) 제한이다. [별도 사용자 메시지](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/services/chat_resource_context_payload.py#L86)로 발췌문을 앞에 붙인다. 대기열에서는 승인된 시점의 발췌문을 보존하고 실행 전 접근을 재확인한다. |
| 작업 파일 읽기 | [파일 백엔드](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/agent_runtime/runtime_filesystem_secure_backend.py#L82)가 확장자별로 UTF-8 또는 Base64를 반환한다. [대화별 권한](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/agent_runtime/filesystem_permissions.py#L181)을 적용한다. | 작업본과 라이브러리의 특정 버전은 다를 수 있다. PPTX 바이너리 반환만으로 슬라이드 해석까지 보장하지 못한다. |
| 아티팩트 생성·표시 | [도구 실행 후 변경 감지](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/services/artifacts/recorder.py#L93)로 작업본을 별도 저장하고 [브라우저 뷰어](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/frontend/src/components/chat/artifacts/preview-registry.tsx)에서 표시한다. | [기존 파일 조회](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/services/artifacts/recorder.py#L179)에 실행 ID와 논리 경로가 들어간다. 다음 실행에서 같은 이름을 다시 쓰면 문서 이력이 갈라질 수 있다. |

같은 대화의 PDF 후속 질문이 성공해도 기존 파일 참조가 성공했다고 판단하면 안 된다. 원래 첨부가 이력에서 다시 확장됐을 수 있다. 검증할 때는 원래 대화 이력이 없는 새 대화에서 해당 버전만 선택하는 경우를 분리한다.

## 2. 요청한 11개 저장소 비교

| 프로젝트 | 사용자 첨부에서 모델까지 | 생성물과 후속 작업 | 몰디에 적용할 점 |
|---|---|---|---|
| alookai/alook | [브라우저에서 파일 준비](https://github.com/alookai/alook/blob/136d9ece76a740135cfefcb36fc6a482005737ef/src/web/src/hooks/use-file-attachments.ts#L44) 후 [에이전트 CLI](https://github.com/alookai/alook/blob/136d9ece76a740135cfefcb36fc6a482005737ef/src/daemon/src/cli/cli-message-commands.ts#L138)가 읽을 수 있는 첨부 ID를 받아 로컬로 내려받는다. 이 경로에서 모든 PDF 본문을 자동 주입하는 동작은 확인하지 못했다. | [에이전트 작업 지침](https://github.com/alookai/alook/blob/136d9ece76a740135cfefcb36fc6a482005737ef/src/daemon/src/drivers/workspace-guides.ts#L145)이 단일 첨부와 구조화된 문서·시트·페이지의 로컬 작성, 미리보기, 검증, 업로드를 구분한다. | 문서 편집 원본과 배포용 파일을 함께 관리한다. 지침과 실제 실행 보장은 구분한다. |
| n8n-io/nod | [workspaceAttachments](https://github.com/n8n-io/nod/blob/e4e871457210910bbc1ef744b09c4a2ec7c05f13/src/runtime/prompt.ts#L547)에 이름·MIME·작업 파일·버전·이미지 생략 여부를 담는다. [이미지 입력](https://github.com/n8n-io/nod/blob/e4e871457210910bbc1ef744b09c4a2ec7c05f13/src/runtime/index.ts#L1524)과 [작업 환경의 문서 도구](https://github.com/n8n-io/nod/blob/e4e871457210910bbc1ef744b09c4a2ec7c05f13/src/providers/docker/index.ts#L198)를 병용한다. | [그룹 ID](https://github.com/n8n-io/nod/blob/e4e871457210910bbc1ef744b09c4a2ec7c05f13/src/server/artifacts.ts#L397)가 없으면 소유자·스레드·원본 경로에서 그룹을 찾는다. 최신 바이트가 같으면 기존 항목을 돌려주고, 달라지면 그룹 내 번호를 올린다. | 턴이 바뀌어도 논리 문서 ID를 유지한다. 명시적인 편집 대상과 재시도 중복 방지를 함께 둔다. |
| CopilotKit/OpenBot | [공유 계약](https://github.com/CopilotKit/OpenBot/blob/4897b79cf412c44569daf4e22c94a212dec056c2/shared/attachments.ts#L186)에 12만 자 상한, PDF·DOCX·XLSX·PPTX 인식과 추출 구분이 있고 [read_attachment](https://github.com/CopilotKit/OpenBot/blob/4897b79cf412c44569daf4e22c94a212dec056c2/shared/read-attachment.ts#L1)로 처음 보여준 범위 이후를 읽도록 정의한다. | [변경 도구](https://github.com/CopilotKit/OpenBot/blob/4897b79cf412c44569daf4e22c94a212dec056c2/shared/artifacts/tools.ts#L14)에 `if_version`을 요구한다. [버전별 내용 저장 계약](https://github.com/CopilotKit/OpenBot/blob/4897b79cf412c44569daf4e22c94a212dec056c2/api/openapi/artifacts.yaml#L8)이 있다. | 첫 발췌와 이어 읽기를 연결한다. [서버는 이미지로 배포](https://github.com/CopilotKit/OpenBot/blob/4897b79cf412c44569daf4e22c94a212dec056c2/README.md#L100)되어 실제 추출 엔진과 DB 처리까지 소스로 확인한 사례에는 포함하지 않았다. |
| nightly-labs/openbot | [입력 변환](https://github.com/nightly-labs/openbot/blob/07da32110932b8f657e092442d16fb47866b93fb/src/backend/agent/delivery-content.ts#L720)에서 이미지를 `localImage`, 일반 파일을 이름·경로가 있는 `mention`으로 만든다. 파일 처리 능력은 실행 환경에 달려 있다. | [응답 첨부 도구](https://github.com/nightly-labs/openbot/blob/07da32110932b8f657e092442d16fb47866b93fb/src/backend/agent/openbot-tool-router.ts#L2613)가 [작업·공유·허용 폴더](https://github.com/nightly-labs/openbot/blob/07da32110932b8f657e092442d16fb47866b93fb/src/backend/agent/attachment-gateway.ts#L329)에서 파일을 확인해 전달한다. | 파일 생성 성공과 사용자에게 전달할 파일 선정을 별도 단계로 관리한다. |
| LibreChat-AI/LibreChat | [설정에 따라 OCR·RAG 서비스·문서 파서](https://github.com/LibreChat-AI/LibreChat/blob/bb784041205eae78eeb96060e8bd9ef45b3cb63a/api/server/services/Files/process.js#L893)를 선택한다. [모델 전달 경로](https://github.com/LibreChat-AI/LibreChat/blob/bb784041205eae78eeb96060e8bd9ef45b3cb63a/packages/api/src/agents/attachments.ts#L65)와 [현재·이력 첨부의 합산 예산](https://github.com/LibreChat-AI/LibreChat/blob/bb784041205eae78eeb96060e8bd9ef45b3cb63a/packages/api/src/agents/attachments.ts#L869)을 구분한다. | 코드 도구 파일은 일반 프롬프트 재전송과 구분한다. 메시지 안의 텍스트 아티팩트는 [리비전 충돌 시 409](https://github.com/LibreChat-AI/LibreChat/blob/bb784041205eae78eeb96060e8bd9ef45b3cb63a/packages/api/src/artifacts/edit.ts#L102)를 반환한다. | 모델 직접 전달, 추출 텍스트, 도구 전용을 구분하고 중복 전송을 줄인다. |
| elie222/rakazo | [이름·형식·크기·경로 안내](https://github.com/elie222/rakazo/blob/f6e2d09a7fb730e881cd0cae8a667d3fd0cba925/packages/adapters/src/storage/thread-artifacts.prompt.ts#L7) 후 컴퓨터가 필요한 시점에 [이전 턴의 파일도 복사](https://github.com/elie222/rakazo/blob/f6e2d09a7fb730e881cd0cae8a667d3fd0cba925/packages/adapters/src/storage/thread-artifacts.ts#L349)한다. 이미 보이는 이미지는 바로 분석하도록 안내한다. | [원본과 버전](https://github.com/elie222/rakazo/blob/f6e2d09a7fb730e881cd0cae8a667d3fd0cba925/packages/adapters/src/storage/thread-artifacts.ts#L93)을 보관한다. [메시지와 실행 결과 기록](https://github.com/elie222/rakazo/blob/f6e2d09a7fb730e881cd0cae8a667d3fd0cba925/packages/adapters/src/runs/tools/run-tools-files.ts#L533)을 트랜잭션으로 묶어 재시도 중복을 줄인다. | 샌드박스를 매번 기동하지 않고 실제 도구 호출 시 필요한 파일만 준비한다. |
| milind-soni/OpenMausBot | [대화별 읽기 전용 파일](https://github.com/milind-soni/OpenMausBot/blob/50b0d41e6010215a1e3115932e68f7405f531c8a/server/box-attachments.ts#L12)로 연결한다. 파일을 못 여는 실행기에는 [서버가 발췌를 추가](https://github.com/milind-soni/OpenMausBot/blob/50b0d41e6010215a1e3115932e68f7405f531c8a/server/index.ts#L8272)한다. [턴당 64KiB 한도와 누락 사유](https://github.com/milind-soni/OpenMausBot/blob/50b0d41e6010215a1e3115932e68f7405f531c8a/server/attachment-contents.ts#L8)를 적용하고 ZIP 목록·작은 텍스트도 처리한다. | [봇이 만든 파일을 복사](https://github.com/milind-soni/OpenMausBot/blob/50b0d41e6010215a1e3115932e68f7405f531c8a/server/bot-attachment.ts#L208)해 메시지에 연결한다. | 도구 유무에 따라 읽기 방식을 바꾸고 예산 초과·형식 미지원 사유를 노출한다. |
| agentscope-ai/agentscope | [PDF 읽기 도구](https://github.com/agentscope-ai/agentscope/blob/64e1ac65338a71e6f115461d03938d3eca522dbf/src/agentscope/tool/_builtin/_read.py#L392)가 모델이 PDF를 받으면 선택 페이지를 PDF로 재구성하고, 아니면 페이지 번호를 붙인 본문으로 변환한다. [10쪽 초과 시 범위 필요, 호출당 최대 20쪽](https://github.com/agentscope-ai/agentscope/blob/64e1ac65338a71e6f115461d03938d3eca522dbf/src/agentscope/tool/_builtin/_read.py#L43)이다. | [쓰기 도구](https://github.com/agentscope-ai/agentscope/blob/64e1ac65338a71e6f115461d03938d3eca522dbf/src/agentscope/tool/_builtin/_write.py#L238)가 있다. 채팅 제품의 문서 보관함·버전 UI까지 확인한 것은 아니다. | 긴 PDF에서 사용자가 지정한 페이지를 정확히 읽고 제공사별 입력 지원을 활용한다. |
| paperclipai/paperclip | [채널 첨부를 회사·이슈·댓글·자산에 연결](https://github.com/paperclipai/paperclip/blob/257f5613412d00e4d0dff665b2e0437c8e94ccf6/server/src/services/chat-channels/inbound-attachments.ts#L142)하고 [러너가 허용된 파일을 받는 경로](https://github.com/paperclipai/paperclip/blob/257f5613412d00e4d0dff665b2e0437c8e94ccf6/packages/paperclip-runner/runner/crates/runner-core/src/attachment_download.rs#L19)가 있다. 공통 문서 본문 추출은 이 경로에서 확인하지 못했다. | [문서 수정에 baseRevisionId](https://github.com/paperclipai/paperclip/blob/257f5613412d00e4d0dff665b2e0437c8e94ccf6/server/src/services/documents.ts#L433)가 필요하다. [과거 버전 복원](https://github.com/paperclipai/paperclip/blob/257f5613412d00e4d0dff665b2e0437c8e94ccf6/server/src/services/documents.ts#L741)과 [회사별 결과물 조회](https://github.com/paperclipai/paperclip/blob/257f5613412d00e4d0dff665b2e0437c8e94ccf6/server/src/services/company-artifacts.ts#L364)가 있다. | 여러 에이전트가 동일 보고서를 수정할 때 최신 버전 덮어쓰기를 방지한다. |
| openclaw/openclaw | [실시간·보관 문서가 추출 경로를 공유](https://github.com/openclaw/openclaw/blob/57982470515cff9fd5ec8fddbaa346e9b9519963/src/media-understanding/file-context.ts#L272)한다. [PDF 도구](https://github.com/openclaw/openclaw/blob/57982470515cff9fd5ec8fddbaa346e9b9519963/src/agents/tools/pdf-tool.ts#L445)는 Anthropic·Google의 PDF 직접 입력과 텍스트·이미지 추출 경로를 구분한다. 해당 코드의 직접 입력 경로에서는 페이지 필터를 거절한다. | [세션 결과물 목록·조회·다운로드](https://github.com/openclaw/openclaw/blob/57982470515cff9fd5ec8fddbaa346e9b9519963/src/gateway/server-methods/artifacts.ts#L412)가 분리된다. | 모델이 PDF 전체를 받을 수 있어도 페이지 선택은 별도 처리해야 한다. 추출 생략 정보도 전달한다. |
| Yanyutin753/LambChat | [document_parse](https://github.com/Yanyutin753/LambChat/blob/6fa62a6a117c5d45a7490e61d15a3bdc538ff0eb/src/infra/tool/document_parse_tool.py#L236)가 PDF·DOCX·PPTX 등을 Markdown으로 바꾼다. [제공사별 파서와 로컬 변환](https://github.com/Yanyutin753/LambChat/blob/6fa62a6a117c5d45a7490e61d15a3bdc538ff0eb/src/infra/tool/document_parse_providers.py#L43)을 구분하며 [추출 이미지 링크·잘림 여부](https://github.com/Yanyutin753/LambChat/blob/6fa62a6a117c5d45a7490e61d15a3bdc538ff0eb/src/infra/tool/document_parse_tool.py#L374)도 처리한다. XLSX는 이 도구의 지원 목록에 없다. | [스테이징·결과 이벤트 처리](https://github.com/Yanyutin753/LambChat/blob/6fa62a6a117c5d45a7490e61d15a3bdc538ff0eb/src/infra/agent/middleware/artifact_delivery.py#L62)와 [없어진 이미지의 이력 정리](https://github.com/Yanyutin753/LambChat/blob/6fa62a6a117c5d45a7490e61d15a3bdc538ff0eb/src/infra/agent/middleware/dead_attachment.py#L1)를 분리한다. | 텍스트·이미지·추출 상태를 함께 반환하고 삭제된 참조가 후속 요청을 깨뜨리지 않게 한다. |

## 3. LangChain Managed Deep Agents 패키지 조사

현재 문서의 제품명은 LangSmith Managed Agents다. [PyPI 배포본 0.11.1](https://pypi.org/project/managed-deepagents/0.11.1/)의 저장소 메타데이터에 적힌 GitHub 주소는 인증 없이 복제할 수 없었다. Python 3.12 임시 환경에 설치해 CLI와 모듈을 직접 확인했다. CLI는 `mda 0.11.1 (95c4935 2026-12-11)`, 의존성은 `deepagents 0.7.49`였다. 몰디의 [고정 버전 0.7.32](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/uv.lock#L506)와 다르다.

### 3.1 Slack에서 파일이 들어오고 나가는 과정

```text
Slack 메시지와 스레드 이력
    → 중복 파일 ID 정리, 기존 작업 경로 확인
    → 새 파일만 내려받아 backend.aupload_files() 호출
    → /workspace/attachments/<Slack 파일 ID>__<정리한 파일명>
    → HumanMessage로 경로와 실패 사유 전달
    → 에이전트가 작업 파일 읽기·가공
    → upload_files(paths)로 완성본 선택
    → backend.adownload_files()로 바이트를 꺼내 Slack에 첨부
```

| 설치본 위치 | 확인한 처리 |
|---|---|
| `managed_deepagents/runtime.py:1692,2553` | Slack 채널을 선언하면 파일 전송 미들웨어를 앞에 등록한다. 파일을 먼저 저장하고 경로를 남겨 중간에 승인을 기다리는 경우에 대비한다. |
| `_channels/slack/middleware.py:25–46,82–95` | 모델에 파일 경로와 오류를 확인하라고 안내한다. 전달 상태와 파일 본문은 데이터로 취급한다. 최종 결과는 모델이 별도 도구로 첨부한다. |
| `_channels/slack/files.py:160–249` | 현재 이벤트와 스레드 이력에서 파일 ID를 모은다. 요청당 100개씩 최대 5페이지다. 이력 조회 실패·한도 도달을 알리고 봇이 직접 보낸 파일과 전달된 파일을 구분한다. |
| `_channels/slack/files.py:251–300,357–372` | 파일 ID와 이름으로 경로를 만든다. 같은 경로가 이미 있으면 재사용한다. 이번에 처리한 파일의 경로나 실패 안내를 반환한다. |
| `_channels/slack/files.py:32–39,92–132` | 파일당 200MiB, 발신 한 번에 1~10개, 전송 병렬도 4다. 작업 공간의 파일을 읽어 Slack에 보낸다. |

[공식 Slack 채널 안내](https://docs.langchain.com/langsmith/python/managed-agents-channels-slack.md)와 [패키지 설명](https://pypi.org/project/managed-deepagents/0.11.1/)을 대조했다. 이 동작은 관리형 샌드박스가 필요한 **Slack 채널 계약**이다. 웹 채팅 전체가 같은 파일 업로드 계약을 쓴다고 확대 해석할 수 없다.

### 3.2 일반 실행, 미디어 저장, 사용자 전달은 각각 다르다

- **실행 파일**은 런타임의 백엔드로 읽고 쓴다. `runtime.py:3048–3058`은 바이너리 업로드·다운로드를 하위 백엔드로 전달한다. 샌드박스를 사용하지 않는 실행은 상태 기반 파일 경로를 쓸 수 있다. [샌드박스 문서](https://docs.langchain.com/langsmith/python/managed-agents-sandboxes.md)
- **브라우저 생성물**은 `browser.py:858–895`에서 캡처 디렉터리의 파일을 `/workspace` 아래에 옮기고 도구 결과로 성공한 경로나 오류를 돌려준다. 작업 공간에 저장한 것만으로 사용자가 결과물을 받은 상태가 되지는 않는다.
- **미디어 분리 저장**은 `runtime.py:1433–1498`, `_experimental.py`, `_sandbox_blobs.py:1–24,98–132`에서 확인했다. `MDA_EXPERIMENTAL_FEATURES=media_offload`와 샌드박스 구성이 있어야 한다. 인라인 이미지 등을 체크포인트 밖의 `/blobs/<sha256>`에 저장하고 모델 요청 직전에 복원한다. 아직 사용 중인 샌드박스가 없으면 분리 저장만을 위해 새로 기동하지 않는다. 과거 참조를 읽을 때는 연결된 샌드박스를 다시 열 수 있다.
- **클라이언트 조회**는 `_sandbox_blob_route.py:74–110`의 `GET /threads/{thread_id}/blobs/{digest}` 경로가 담당한다. 이 경로는 대화의 미디어 참조를 표시하는 용도다. 몰디와 같은 논리 문서별 버전 보관함은 조사한 Python 런타임에서 확인하지 못했다.
- **일반 Deep Agents**의 [컨텍스트 관리 설명](https://www.langchain.com/blog/context-management-for-deepagents)은 큰 도구 결과를 파일로 옮기고 오래된 도구 인자를 정리한 후 필요하면 이력을 요약하는 방식이다. 체크포인트 용량과 모델에 다시 넣는 토큰 수는 따로 측정해야 한다. 이 패키지만 설치해서 Office 문서의 페이지·슬라이드·셀을 읽는 기능이 생기지는 않는다.

### 3.3 설치본에서 실제로 실행한 점검

| 점검 | 관측 결과 |
|---|---|
| `_stage_attachments`에 가상 Slack 첨부와 로컬 FilesystemBackend 연결 | 첫 호출에 `/workspace/attachments/F123__report.txt`가 기록됐다. 상태에는 본문이 빠졌고 저장한 바이트는 원본과 일치했다. |
| 같은 첨부를 2회 처리 | 모의 다운로드 함수가 한 번 호출됐다. 두 번째에는 기존 파일을 재사용했다. |
| 크기 메타데이터를 한도보다 1바이트 크게 설정 | 해당 파일에 200MiB 초과 상태를 반환했다. 실제 대용량 파일 전송 시험은 하지 않았다. |
| `_mount_media_offload`의 기능 설정 변경 | 샌드박스 역할을 하는 객체를 제공한 상태에서 기본값은 꺼짐, 설정 후 켜짐을 확인했다. |
| `SandboxBlobBackend`에 테스트 바이트 저장 후 조회 | 로컬 대역의 `blobs/<sha256>`에서 원본과 일치했다. 실행에서 사용 중인 백엔드가 없을 때는 쓰기가 거절됐다. |

실제 Slack 전송, 원격 샌드박스 재기동, LangSmith Studio의 비공개 웹 서버는 시험하지 않았다. 관찰한 경로는 [PyPI 배포 파일](https://pypi.org/project/managed-deepagents/0.11.1/#files)의 macOS arm64 wheel 기준이다.

## 4. 추가 공개 구현과 공식 기술 자료

### 문서 본문을 언제 모델에 전달하는가

| 출처 | 입력·검색·출력 설계 | 몰디에 주는 의미 |
|---|---|---|
| Google ADK | [ArtifactService](https://github.com/google/adk-python/blob/1ae8dd33ed91f2d3d3cd4cafbea8f98f16ff357e/src/google/adk/artifacts/base_artifact_service.py#L89)가 세션 또는 사용자 범위에 파일을 저장하고 버전별로 조회한다. [load_artifacts](https://github.com/google/adk-python/blob/1ae8dd33ed91f2d3d3cd4cafbea8f98f16ff357e/src/google/adk/tools/load_artifacts_tool.py#L550)는 목록을 먼저 제공하고 요청받은 파일만 모델 요청에 추가한다. 불러온 본문을 세션에 다시 기록하지 않는다. [형식별 변환](https://github.com/google/adk-python/blob/1ae8dd33ed91f2d3d3cd4cafbea8f98f16ff357e/src/google/adk/tools/load_artifacts_tool.py#L302)도 있다. [ADK 설명](https://google.github.io/adk-docs/artifacts/) | 기존 아티팩트 재사용에 가장 가까운 참고 구현이다. 몰디에서 이미 제공하는 버전 고정은 유지한다. ADK 도구의 일반 로드는 이름 기반이다. |
| ByteDance DeerFlow | [업로드와 변환본을 연결](https://github.com/bytedance/deer-flow/blob/0a985246fed8c4e21f1d1b8fddf6124183b42b89/backend/app/gateway/upload_ingestion.py#L175)하고 [PDF·Word·Excel·PPT를 Markdown으로 변환](https://github.com/bytedance/deer-flow/blob/0a985246fed8c4e21f1d1b8fddf6124183b42b89/backend/packages/harness/deerflow/utils/file_conversion.py#L3)한다. [이번 턴에는 경로·목차·줄 번호](https://github.com/bytedance/deer-flow/blob/0a985246fed8c4e21f1d1b8fddf6124183b42b89/backend/packages/harness/deerflow/agents/middlewares/uploads_middleware.py#L81)를 제공하고 [과거 파일은 도구로 조회](https://github.com/bytedance/deer-flow/blob/0a985246fed8c4e21f1d1b8fddf6124183b42b89/backend/packages/harness/deerflow/tools/builtins/list_uploaded_files_tool.py#L1)한다. [present_files 도구](https://github.com/bytedance/deer-flow/blob/0a985246fed8c4e21f1d1b8fddf6124183b42b89/backend/packages/harness/deerflow/tools/builtins/present_file_tool.py#L90)는 outputs 경로의 결과물을 선택한다. | 문서 원본, 검색용 변환본, 사용자에게 보일 파일을 분리한다. |
| OpenAI | [File inputs](https://developers.openai.com/api/docs/guides/file-inputs)는 지원 모델에 PDF의 텍스트와 페이지 이미지를 전달한다. DOCX·PPTX는 텍스트 중심이고 스프레드시트는 시트별 앞 1,000행까지 파싱해 요약과 헤더를 추가한다. [File Search](https://developers.openai.com/api/docs/guides/tools-file-search)는 벡터 저장소의 의미·키워드 검색이다. [Code Interpreter](https://developers.openai.com/api/docs/guides/tools-code-interpreter)는 생성물에 `container_file_citation`을 붙인다. | PDF 차트와 시트 계산의 처리 경로를 나눈다. 임시 컨테이너의 생성물은 만료 전에 몰디 저장소에 복사해야 한다. |
| Anthropic | [Files API](https://platform.claude.com/docs/en/build-with-claude/files)에서 업로드 후 ID를 `document`, `image`, `container_upload`에 사용한다. 스킬·코드 실행으로 생성한 결과물을 다운로드할 수 있다. [엔지니어링 글](https://www.anthropic.com/engineering/code-execution-with-mcp)은 대규모 표를 실행 환경에서 필터링해 필요한 행만 모델에 보내는 방법을 설명한다. | 원본을 모델에 직접 넣는 경우와 계산 환경에 건네는 경우를 구분한다. |
| Google Gemini | [문서 처리 공식 가이드](https://ai.google.dev/gemini-api/docs/document-processing)는 지원 모델에서 PDF·Office 자료의 텍스트, 차트, 표와 구조를 함께 다루는 경로를 설명한다. | 모델 자체의 지원 범위와 ADK 도구가 실제로 만드는 입력의 범위를 각각 검증한다. |
| Meta Llama | [비전 모델 설명](https://ai.meta.com/blog/llama-3-2-connect-2024-vision-edge-mobile-devices/)과 [공식 저장소의 Together AI 연동 예제](https://github.com/meta-llama/llama-cookbook/blob/2f22a9eb030f92d0e99227e57e9a1123af1f9532/3p-integrations/togetherai/multimodal_RAG_with_nvidia_investor_slide_deck.ipynb)를 확인했다. 예제는 ColQwen2로 페이지 이미지를 색인하고 검색한 한 페이지를 Llama Vision에 전달한다. | 차트가 핵심인 보고서는 관련 페이지를 찾아서 이미지로 읽는 방식도 가능하다. Meta의 상용 채팅 저장 구조를 설명하는 근거는 아니다. |
| xAI Grok | [첨부 파일 검색](https://docs.grok.com/developers/model-capabilities/files/chat-with-files.md)은 URL·업로드 ID 첨부 시 문서 검색을 자동 활성화한다. Python SDK에는 [ID 참조](https://github.com/xai-org/xai-sdk-python/blob/884ba42c74408c37eddcc8092e0299dbd8dd38ac/examples/sync/files_chat.py#L13)와 [직접 바이트 전달](https://github.com/xai-org/xai-sdk-python/blob/884ba42c74408c37eddcc8092e0299dbd8dd38ac/examples/sync/inline_files_chat.py#L13) 예제가 있다. [컬렉션 색인](https://github.com/xai-org/xai-sdk-python/blob/884ba42c74408c37eddcc8092e0299dbd8dd38ac/examples/sync/collections_tool.py#L16)과 [검색 도구](https://docs.grok.com/developers/tools/collections-search.md)를 별도로 제공한다. | 일회성 첨부와 여러 대화에서 계속 찾는 지식 자료를 구분한다. |
| Open WebUI · Dify | [Open WebUI](https://docs.openwebui.com/features/workspace/knowledge/)는 관련 구간 검색과 전문 전달을 선택할 수 있다. [Dify Document Extractor](https://docs.dify.ai/en/use-dify/nodes/doc-extractor)는 워크플로에서 파일을 텍스트로 변환하며 Excel·CSV를 Markdown 표로 만든다. | 어떤 자료를 얼마나 읽었는지 사용자와 에이전트 제작자가 이해할 수 있게 한다. |

### 파일 변환 라이브러리

- [Microsoft MarkItDown](https://github.com/microsoft/markitdown/blob/06dd724d5ea980f03a25de87a02f5d25c68addd3/packages/markitdown/src/markitdown/_markitdown.py#L259)은 DOCX·XLSX·PPTX·PDF 등을 형식별 변환기로 처리한다. 짧은 문서를 읽을 수 있는 Markdown으로 바꾸는 첫 후보로 적합하다. 시각 정보와 원본 서식의 보존은 별도로 검토한다.
- [Docling](https://github.com/docling-project/docling/blob/8020a63ab69d73335a8f2d50ff5a58f24eca3fb4/docling/document_converter.py#L517)은 Office 파일별 백엔드와 [PDF의 OCR·레이아웃·표 인식 단계](https://github.com/docling-project/docling/blob/8020a63ab69d73335a8f2d50ff5a58f24eca3fb4/docling/pipeline/standard_pdf_pipeline.py#L655)를 제공한다. 스캔·복합 표가 포함된 자료에 대해 성능과 처리 비용을 평가할 후보다. 이번에 Docling 모델을 실행하거나 품질을 비교하지는 않았다.

## 5. 몰디가 직접 만든 문서를 다시 읽은 결과

[DOCX](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/seed/system_skill_packages/docx-document/SKILL.md), [PPTX](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/seed/system_skill_packages/pptx-presentation/SKILL.md), [XLSX](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/seed/system_skill_packages/xlsx-spreadsheet/SKILL.md), [HWPX](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/seed/system_skill_packages/patent-hwpx-generator/SKILL.md) 패키지의 예제 JSON과 생성 스크립트를 사용했다. 각 파일의 ZIP 무결성과 원본 XML에 확인 문구가 있는지 먼저 검사했다. 그다음 모델 입력용 변환 결과에 그 문구가 남는지 확인했다.

| 샘플과 확인 문구 | 몰디의 현행 @ 참조 | Google ADK 2.16.1 기본값 | ADK 시트 파싱 활성화 | MarkItDown 0.1.10 |
|---|---|---|---|---|
| DOCX · 문서 생성 검증 보고서 | 파일 정보 | 확인 | 확인 | 확인 |
| XLSX · JS runner | 파일 정보 | 파일 정보 | 확인 | 확인 |
| PPTX · PPTX built-in skill | 파일 정보 | 파일 정보 | 파일 정보 | 확인 |
| HWPX · 에이전트 문서 생성 결과 검증 방법 | 파일 정보 | 파일 정보 | 파일 정보 | 지원 형식 없음 |

- ADK는 `as_safe_part_for_llm`을 호출하고 `enable_spreadsheet_parsing`을 바꿔 비교했다. Markdown 변환은 `MarkItDown(enable_plugins=False).convert_local`을 사용했다. 몰디 열은 앞서 확인한 동일 커밋의 참조 처리 결과다.
- **행 잘림 검증**에서 헤더와 120개 데이터 행이 있는 별도 XLSX를 만들었다. ADK에서 시트 파싱을 켜면 100행은 있고 101·120행은 없었다. 출력에는 총 120행이라는 표시가 있었다. MarkItDown에서는 세 행이 모두 검색됐다. 이를 근거로 긴 표의 계산이 정확하다고 판단할 수는 없다. 전체 집계는 실제 시트 데이터로 실행해야 한다.
- **HWPX 추가 검증**에는 몰디 [미리보기](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/frontend/src/components/chat/artifacts/providers/hwp-preview.tsx#L29)에 쓰는 [@rhwp/core 0.7.15](https://www.npmjs.com/package/@rhwp/core/v/0.7.15)를 사용했다. Node에서 WASM을 초기화하고 `searchAllText(검색어, false, true)`로 표 셀을 포함해 검색했다. 제목은 두 위치에서 확인했고 ‘본 발명은’ 검색 결과의 셀 좌표를 `getTextInCell`에 전달해 실제 첫 문장을 읽었다. 파일에 없는 대조 문구는 0건이었다. 글자 너비는 모의 함수로 대체했다. 화면 레이아웃, HWP 바이너리, 임의의 외부 문서, 모든 중첩 표의 추출 품질은 검증하지 않았다.
- 이 실험은 각 포맷의 특정 문구가 남는지를 확인한 것이다. 전체 표 구조, 수식, 차트, 주석, 원본과의 시각적 일치, LLM 답변 정확도를 평가한 벤치마크는 아니다. ADK GitHub 기본 브랜치와 실행한 릴리스 버전도 구분한다.

## 6. 몰디 적용 제안

### 1단계. 새 첨부와 기존 문서의 읽기 경로 통합

```text
📎 첨부 ID ──────────┐
@ 이전 첨부 ID ──────┼─ 권한 확인 → 정확한 원본과 버전 확정 → 문서 읽기
@ 아티팩트 ID + 버전 ─┘                                 │
                 ┌────────────────────────────────────┴──────────┐
             짧은 본문·이미지                         긴 문서·시트·슬라이드
             모델 요청에 포함                         목차·위치 제공 후 선택 조회
```

- [신규 첨부 준비](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/services/chat/attachment_inputs.py#L105)와 [기존 버전 조회](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/services/chat_resource_context_sources.py#L97)의 권한 검증은 각각 유지한다. 두 경로가 접근을 허용한 다음부터 같은 읽기 서비스를 사용한다. 원본 경로를 모델에 노출할 필요는 없다.
- 기존 `@` 참조의 버전 고정과 대기열 재인가를 보존한다. 캐시는 테넌트·원본 버전 또는 해시·파서 버전·추출 옵션 단위로 분리한다. 캐시 조회 전에도 현재 접근 권한을 확인한다. 삭제·권한 회수 시 파생 텍스트와 이미지에도 같은 정책을 적용한다.
- 모델 요청에 이미 같은 파일과 버전이 들어 있다면 중복 삽입을 피한다. 파일별 상한과 전체 요청의 토큰 예산을 함께 본다. 이번 턴에 선택한 자료, 질문이 지정한 위치, 과거 첨부 순으로 배정한다.
- 파일 상태는 업로드 성공, 내용 추출 성공, 일부만 읽음, 본문 없음, 지원하지 않는 형식, 읽기 실패를 구분한다. 현재 [실행 기록의 form](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/services/chat/attachment_inputs.py#L132)은 처리 예정 형식이다. PDF에 실제 텍스트가 있었는지까지 증명하지 않는다. 모델이 받은 범위와 누락 사유를 별도로 기록한다.

### 2단계. 원본과 함께 위치가 있는 변환본 제공

| 사용자 질문 | 기본 처리 | 추가 처리 |
|---|---|---|
| PDF 85~91쪽의 전망을 요약해줘 | 페이지 구분을 유지한 본문을 조회 | 선택 페이지의 차트·스캔은 렌더링 또는 OCR 후 전달한다. 모델이 PDF를 지원하면 선택 페이지만 다시 묶어 보낼 수 있다. |
| PPT 4번 슬라이드의 수치를 검토해줘 | 슬라이드별 텍스트와 발표자 노트를 구분 | 필요한 슬라이드만 이미지로 렌더링한다. 그림을 보지 못했다면 수치를 확인했다고 답하지 않는다. |
| 엑셀 전체 매출을 구해줘 | 시트명·열 이름·행 수·수식 여부를 우선 확인 | 실제 전체 범위에서 계산하고 결과·행 수·제외 기준을 제시한다. 발췌만으로 전체 합계를 계산하지 않는다. |
| HWPX 표 안의 청구항을 찾아줘 | 본문과 셀 텍스트에 섹션·문단·표·셀 좌표를 붙인다. | 중첩 표와 머리말 누락을 별도 검사한다. HWP는 별도 샘플로 검증한다. |

도구 예시는 `list_files`, `inspect_document`, `read_document`, `read_sheet`, `render_page`다. 표준화한 문서 ID와 버전을 받으며 범위 및 출처를 반환한다. 전 대화 벡터 색인은 후순위로 둔다. 위치가 알려진 페이지·셀은 직접 읽고, 많은 문서에서 근거를 찾아야 할 때 검색 색인을 붙인다.

### 3단계. 다음 대화에서도 같은 문서를 안전하게 편집

- [실행 ID와 경로를 이용하는 변경 감지](https://github.com/YooSuhwa/natural-mold/blob/3150631dc9256a712d6022b0b5485382516ca714/backend/app/services/artifacts/recorder.py#L179)는 유지하되, 편집 요청에는 별도 논리 문서 ID와 기준 버전을 명시한다. 다른 대화에서 원본을 편집할 권한이 없으면 새 사본 생성만 허용한다. 파일명이 같다는 이유로 합치지 않는다.
- 생성 스킬이 쓴 구조화된 입력, 템플릿 버전, 스킬 버전, 사용자용 결과물, 검색용 파생본을 연결한다. 중간 JSON과 추출용 이미지는 사용자에게 배포할 파일에서 제외한다.
- 기준 버전이 바뀌었으면 최신판에 대한 재검토 또는 사본 생성을 제안한다. 같은 실행의 재시도는 새 카드나 중복 버전을 만들지 않는다. 원본 재생성이 가능한 문서와 외부에서 받은 바이너리의 부분 수정 가능 여부를 구분한다.

### 수용 기준

1. 본문에 고유 문구가 있는 동일 PDF를 새 첨부와 과거 자료 참조로 읽었을 때 양쪽에서 동일한 문구와 페이지를 확인한다. 과거 대화 이력이 없는 경우도 따로 시험한다.
2. PDF 본문 5만 자 이후와 85쪽에만 있는 문구를 찾는다. 빈 스캔은 처리 실패나 OCR 필요 상태로 구분한다.
3. DOCX·PPTX·XLSX·HWPX의 고유 문구를 다른 대화에서 선택 버전으로 읽는다. 문서의 최신판에만 있는 문구가 섞이면 실패다.
4. XLSX 120번째 데이터 행의 값과 전체 합계가 원본과 일치한다. 앞부분만 읽었을 때는 전체 계산 완료로 표시하지 않는다.
5. 같은 문서의 두 편집 요청에서 첫 저장 후 나중 요청은 충돌을 감지한다. 다른 문서의 동명 파일과 재시도도 별도로 검사한다.
6. 파일을 삭제하거나 접근 권한을 회수한 뒤 대기열 실행·이력 재생·도구 호출에서 원본과 파생본이 다시 노출되지 않는다.
7. 모델 입력에 같은 버전의 전문이 중복되지 않는지 확인한다. 추출 시간, 첫 응답 시간, 모델 입력 토큰, 읽은 범위, 누락 사유를 함께 측정한다.

**권장 착수점**은 기존 PDF·이미지의 `@` 재참조를 먼저 일치시킨 다음 DOCX·PPTX·XLSX 변환과 HWPX 셀 읽기를 붙이는 것이다. 기존 뷰어와 버전 저장소를 계속 활용하면서, 모델이 받는 근거를 검증할 수 있다.
