# ADR-017 — Marketplace Resources (Skill / MCP / Agent 공유 레이어, Phase 1: Skill)

## 1. Status & Date

- **Status**: Proposed
- **Date**: 2026-05-18
- **Owner**: 피차이 (Sundar Pichai, TTH Architect)
- **Source documents**:
  - `docs/marketplace-resources-prd.md` v0.2
  - `docs/marketplace-resources-spec.md` v0.1
- **Branch**: `worktree-marketplace-resources`
- **Relates / Depends on**:
  - ADR-007 (`credentials.field_keys` 캐시) — N+1 회피 패턴 재사용
  - ADR-009 (Credential 그린필드) — Cipher V2 + `is_system` + CHECK constraint 패턴 재사용
  - ADR-013 (Service-side LLM Key) — 사용자 credential 우선순위 정책 재사용
  - ADR-016 (멀티유저 인증) — `get_current_user` / `require_super_user` / `verify_csrf` 의존성, system credential 격리 정책
- **Supersedes**: 없음

---

## 2. Context

### 2.1 왜 마켓플레이스가 필요한가 (PRD §1~2 요약)

natural-mold는 ADR-016으로 멀티유저 인증이 적용되어 Agent / MCP server / Skill / Credential / Tool이 모두 사용자 소유 리소스로 분리되어 있다. 다음 단계는 **사용자 간 공유 layer**와 **운영자가 제공하는 built-in 카탈로그**다.

특히 `NomaDamas/k-skill` 저장소는 한국형 업무/생활 자동화 skill 모음으로 natural-mold에 built-in 카탈로그로 적합하지만, hard fork 없이 특정 upstream commit snapshot을 catalog version으로 가져와야 한다.

### 2.2 현재 코드 상태에서 식별된 빈 구멍 (PRD §2)

PRD v0.2는 v0.1의 잘못된 가정("새 subprocess runner를 도입해야 한다")을 폐기하고, 코드 심층 분석으로 다음을 확인했다.

| # | 빈 구멍 | 코드 위치 |
|---|--------|-----------|
| G1 | Skill을 다른 사용자와 공유 불가 — `Skill.user_id` NOT NULL + service의 `user_id` 강제 필터 | `models/skill.py`, `skills/service.py` |
| G2 | 공통 marketplace 모델 없음 (item/version/installation/acl/publication) | `models/` |
| G3 | Skill에 marketplace 추적 컬럼 부재 (`source_*`, `origin_*`, `is_dirty`) | `models/skill.py` |
| G4 | `AgentSkillLink`에 override 슬롯 없음 (`config` 컬럼 부재) | `models/skill.py` |
| G5 | Broad skill mount — agent에 skill 하나라도 있으면 `skills=["/skills/"]` 전체 노출 | `agent_runtime/executor.py:544-571` |
| G6 | `execute_in_skill` env에 credential 미주입 (PATH/PYTHONPATH/HOME/SKILL_OUTPUT_DIR/OUTPUTS_DIR만) | `agent_runtime/executor.py:113-195` |
| G7 | `packager.py`에 secret scan 부재 (symlink/zip-slip/null-byte/50MB만 검사) | `skills/packager.py` |
| G8 | k-skill용 credential definition 부재 (기존 13개에 한국형 8개 누락) | `credentials/definitions/` |
| G9 | log/SSE/tool result에 mapped env 값 redact 미적용 | `streaming.py`, `executor.py` |

이미 갖춰진 인프라(재사용 대상): deepagents + `execute_in_skill` subprocess runner, FilesystemBackend, Cipher V2, field_keys 캐시, 13개 credential definition, `require_super_user`/`verify_csrf`, ENV→system credential bootstrap.

### 2.3 Phase 1 범위 (PRD §14, Spec §0)

Phase 1은 **Skill marketplace 한정**이다. MCP/Agent 마켓플레이스는 동일 모델로 Phase 2/3에서 확장한다 (테이블/스키마는 Phase 1에서 미리 준비, install/publish flow는 미구현).

```
m40~m43 데이터 모델
  → Slice A: Read Catalog (목록/상세 API, 접근 매트릭스)
  → Slice B: Install (사용자 소유 skill copy + binding)
  → Slice C: Publish + Secret Scan (immutable version + ACL)
  → Slice D: Credential Definitions + Binding API
  → Slice E: Runtime selected-skill mount + credential env injection + redaction (**보안 critical**)
  → Slice F: k-skill importer (super_user CLI 전용)
  → Slice G: Marketplace UI (Frontend)
```

---

## 3. Decision

### 3.1 7가지 핵심 결정 (PRD Decision Summary + Spec §0.1)

| # | 항목 | 선택 | 근거 |
|---|------|------|------|
| D-01 | **마켓플레이스 리소스 범위** | Agent / MCP / Skill (Tool 비목표) | Tool은 `tools/registry.py`의 메모리 `ToolDefinition`으로 운영자가 코드로 정의하는 자산 — 사용자가 만들거나 공유하지 않는다 |
| D-02 | **Phase 분리** | Phase 1 = Skill, Phase 2 = MCP, Phase 3 = Agent | Skill 루프가 가장 닫혀 있고 즉시 가치가 크다. 데이터 모델은 처음부터 3종 모두 수용 |
| D-03 | **Skill runtime baseline** | 기존 deepagents + `execute_in_skill` subprocess runner 위에 (a) selected-skill mount, (b) credential env injection, (c) redaction 세 빈 구멍만 메움 | 새 runner 도입 없음. v0.1 가정 폐기 |
| D-04 | **Alembic 분할** | 슬라이스별 m40~m43 (단일 큰 마이그레이션 reject) | rollback/review 단위가 작아짐. m40 catalog tables, m41 skills 컬럼, m42 agent_skills.config, m43 skill_credential_bindings |
| D-05 | **Agent-Skill credential override** | Option A — `agent_skills.config` JSON 필드 | 현재 link model과 정합. 큰 정규화 마이그레이션 회피. `scope='agent_skill'` row는 향후 정규화 시점에 예약 |
| D-06 | **Runtime mount 격리** | Option A — per-thread `copytree`로 `data/runtime/<thread_id>/skills/<slug>/`에 선택된 skill만 복사 | symlink는 쓰기 위험. broad `/skills/` 노출은 같은 사용자의 미선택 skill 누출 위험. thread_id는 LangGraph checkpoint 키와 동일하여 SSE resume(ADR-011)과 호환 |
| D-07 | **k-skill 도입 방식** | GitHub `NomaDamas/k-skill` clone → super_user CLI(`uv run python -m app.scripts.sync_k_skill`)로 특정 commit snapshot을 system marketplace item으로 등록. git submodule 거부 | upstream 코드 수정 안 함. CLI 전용 — web UI 노출 안 함 |
| D-08 | **Public publish 정책** | published vs listed 분리. `is_listed=False`로 시작, super_user만 토글 | 누구나 publish 가능하되 카탈로그 노출은 운영자 게이트. `is_listed=False` public 항목은 unlisted와 동일한 효과(직접 ID/slug로 접근 가능) |
| D-09 | **비인가 접근 응답** | 모든 detail/install 비인가는 404 통일 (`marketplace_install_forbidden` 등) | enumeration oracle 방지 — private/restricted 존재 여부를 노출하지 않는다 |
| D-10 | **Credential 처리** | 중앙 `credentials` 테이블 + Cipher V2 + field_keys 캐시 + `is_system` 분리 그대로 재사용. k-skill용 8개 definition 신규 추가 | ADR-007/009 인프라 재사용. binding/requirement 모델만 신규 (`skill_credential_bindings`) |
| D-11 | **Visibility 모델** | `private / restricted / public / unlisted / system` | 원본 결정 유지 |
| D-12 | **Installed resource ownership** | marketplace access는 직접 access를 부여하지 않음. 설치는 항상 `current_user` 소유 row 생성 | 기존 ownership check 유지. system item을 agent에 직접 연결하지 않음 |
| D-13 | **Version immutability** | `marketplace_versions.payload/storage_path/content_hash`는 publish 후 수정 불가. 메타 typo는 item-level metadata만 | update 비교/audit 단순화 |
| D-14 | **Required credential 누락 install** | `install_missing_credentials='needs_setup'` 허용. Runtime에서 fail-fast (`marketplace_credential_required` 409) | 사용자가 catalog 먼저 가져온 뒤 credential을 나중에 연결 가능 |

> 비고: D-01~D-14가 전체 결정 표다. PRD/Spec의 "7가지 핵심" 요약은 **D-01~D-07이며**, D-08~D-14는 이 결정들의 즉시 따라오는 정책 세부다.

### 3.2 데이터 모델 요약 (Spec §3)

신규 6개 도메인 엔티티(5개 마켓플레이스 테이블 + 1개 credential binding 테이블) + skills/agent_skills 컬럼 확장.

| 엔티티 | 테이블 | 마이그레이션 | 역할 |
|--------|--------|--------------|------|
| MarketplaceItem | `marketplace_items` | m40 | 공유 가능한 logical 항목 (resource_type + owner + visibility + is_listed + latest_version) |
| MarketplaceItemACL | `marketplace_item_acl` | m40 | restricted visibility의 user 단위 ACL (view/install/manage) |
| MarketplaceVersion | `marketplace_versions` | m40 | immutable snapshot (payload + content_hash + credential_requirements + execution_profile) |
| MarketplaceInstallation | `marketplace_installations` | m40 | 설치 기록 (user → item → version → installed_skill_id) |
| MarketplacePublicationLink | `marketplace_publication_links` | m40 | 내 리소스 ↔ 내가 publish한 item 역참조 (resource_type 별 UNIQUE) |
| Skill (확장) | `skills` ALTER | m41 | 12개 컬럼 추가: is_system, source_kind, source_marketplace_item_id, source_marketplace_version_id, source_commit, credential_requirements, execution_profile, origin_kind, origin_user_id, origin_marketplace_item_id, origin_marketplace_version_id, is_dirty |
| AgentSkillLink (확장) | `agent_skills` ALTER | m42 | `config JSON` 컬럼 추가 (agent-skill credential override) |
| SkillCredentialBinding | `skill_credential_bindings` | m43 | (skill_id, user_id, requirement_key, credential_id) — Phase 1은 `scope='skill'`만 |

Circular FK 처리 (m40 내): `marketplace_items.latest_version_id` → `marketplace_versions.id`는 items/versions 둘 다 생성 후 `ALTER TABLE ... ADD CONSTRAINT`로 추가.

상세 컬럼/CHECK constraint/INDEX는 Spec §3.2~§3.10 참조.

### 3.3 모듈 경계 요약 (Spec §11)

신규 폴더: `backend/app/marketplace/`

```
marketplace/
├── __init__.py
├── access.py                # can_view_item / can_install_item / can_manage_item (Slice A)
├── schemas.py               # Pydantic 모델 (Spec §10.8)
├── service.py               # catalog list/detail (Slice A)
├── install_service.py       # install/update flow (Slice B)
├── publish_service.py       # publish flow (Slice C)
├── origin_service.py        # origin/publication summary 파생 + mark_installation_dirty
├── secret_scan.py           # SECRET_FILE_PATTERNS + SECRET_CONTENT_PATTERNS (Slice C/F)
├── redaction.py             # redact_credential_values / redact_keys (Slice E)
├── credential_requirements.py  # mapping / validation / env injection plan (Slice D/E)
└── k_skill_importer.py      # upstream sync 호출부 (Slice F)

backend/app/scripts/sync_k_skill.py    # super_user CLI 진입점
backend/app/routers/marketplace.py     # 신규 라우터
backend/app/models/marketplace.py      # 단일 파일에 5개 테이블 ORM
```

### 3.4 보안 결정 (Spec §13, PRD §12)

- **Secret scan**: `secret_scan.py`는 publish + import + `routers/skills.py:upload` 세 곳에서 호출 (회귀 가드). `packager.py` 자체는 변경 없이 호출자가 wrap.
- **Credential safety**: API 응답에 decrypted value 절대 미노출. Runtime env injection은 mapped env var(예: `KSKILL_SRT_ID`)에만. 다른 env에 미주입.
- **Redaction**: `redact_credential_values`로 mapped env value를 `<redacted:ENV_NAME>`으로 교체. `redact_keys`로 `password|api_key|secret|token|access_key|refresh_token` 패턴 키 값을 `<redacted>`로 교체. 호출 지점: `_create_skill_execute_tool` 반환, `streaming.py` tool_call_result 페이로드, exception detail, raw log statement 전부.
- **System credential 격리**: `/api/system-credentials`는 super_user 전용 유지. marketplace에 노출 안 함. Hosted proxy는 system dependency로 표시.
- **Enumeration oracle**: 비인가 detail/install 모두 404 (CLAUDE.md 원칙).

### 3.5 Runtime 변경 요약 (Spec §8, §9)

`executor.py`의 변경 두 곳:

1. **`build_agent` 진입 시점**: per-thread runtime root 준비
   ```text
   data/runtime/<thread_id>/skills/<slug>/  ← copytree(skill.storage_path, ..., symlinks=False)
   skills_sources = [f"/runtime/{thread_id}/skills/"]
   ```
2. **`_create_skill_execute_tool` 시그니처**: `(output_dir, thread_id, skill_descriptors)`로 확장. 함수 내부에서:
   - slug → descriptor 매핑 검증 (없으면 `"Error: skill not attached to this agent"`)
   - descriptor.storage_path가 runtime_root 하위인지 `is_relative_to` 검증
   - descriptor.credential_bindings를 순회하며 `env[env_name] = decrypted[field]` 주입
   - subprocess 실행 결과/exception은 `redact_credential_values`로 마스킹

`build_skills_for_agent`(`skills/runtime.py`)는 `SkillRuntimeDescriptor` 리스트를 반환하도록 확장 (id, slug, original_storage_path, storage_path, credential_bindings: dict[str, ResolvedCredential]).

`ResolvedCredential`은 in-memory only 데이터 클래스 — JSON 직렬화/로그 출력 금지.

### 3.6 Cleanup 정책

- Conversation 종료 시 `data/runtime/<thread_id>/` best-effort 제거.
- 서버 시작 시 lifespan에서 1시간 이상 오래된 runtime root GC.
- 강제 종료/crash 잔여는 retention job이 정리.

---

## 4. Rejected Alternatives (Spec §0.2)

| 거절안 | 거절 이유 |
|--------|-----------|
| 기존 `skills`에 `is_builtin`, `visibility`만 추가 | version/update/install 이력이 흐려지고 user-owned와 catalog가 섞인다 |
| Marketplace item을 직접 runtime에서 실행 (설치 없이) | upstream/owner 변경이 사용자 실행에 즉시 영향. credential binding이 복잡해진다 |
| k-skill을 git submodule로 직접 참조 | runtime이 upstream layout에 강결합. immutable snapshot 부재 |
| 새 skill runner 도입 (subprocess 외) | 이미 `execute_in_skill` subprocess runner가 동작 중. 그 위에 보안 빈 구멍만 메우는 것으로 충분 |
| symlink 기반 mount | 쓰기가 원본으로 흐를 위험. 같은 사용자의 다른 skill을 LLM이 `read_file`로 읽을 수 있음 |
| 단일 큰 m40 마이그레이션 | rollback/review 부담. 슬라이스별 마이그레이션이 안전 |
| Tool 마켓플레이스 포함 | Tool은 운영자가 코드로 정의하는 자산 (`tools/registry.py`). 사용자가 만들거나 공유하지 않음. 별도 PRD가 필요해지면 다시 검토 |
| localStorage + Bearer 토큰 / Redis 기반 refresh | ADR-016이 이미 HttpOnly Cookie + DB whitelist로 결정. 마켓플레이스는 그 위에 얹힘 |

---

## 5. Consequences

### 5.1 Positive

- **단일 catalog 모델**로 Skill/MCP/Agent 3종을 동일 패턴으로 확장 가능. Phase 2/3에서 스키마 재설계 불필요.
- **Immutable version + content_hash**로 설치 audit와 update 비교가 단순. dirty 추적도 명확.
- **per-thread mount**로 같은 사용자의 미선택 skill까지 격리. Phase 1의 가장 큰 보안 개선.
- **Credential env injection**으로 SKILL.md 본문에 secret을 적을 동기가 사라짐. secret_scan과 함께 publish 시 secret leak을 양방향에서 차단.
- **`is_listed` 게이트**로 누구나 publish하되 카탈로그 노출만 운영자가 통제. moderation 부담을 일정 수준으로 유지.
- **k-skill CLI 전용**으로 super_user 이외 sync trigger 불가. upstream layout 변경의 폭발 반경을 운영자에게 한정.
- **ADR-016과 충돌 없음**: `get_current_user` / `require_super_user` / `verify_csrf` / system credential 격리 정책을 그대로 재사용.

### 5.2 Negative / Trade-offs

- **per-thread copytree 비용**: 큰 package skill (~50MB 제한)을 가진 대화당 디스크 I/O와 retention job 부담. → mitigation: 1시간 이상 stale GC + conversation 종료 시 즉시 cleanup.
- **`agent_skills.config` JSON**: 정규화된 `skill_credential_bindings`와 중복되는 override 슬롯. Phase 2에서 `scope='agent_skill'`로 정규화 가능하도록 예약 컬럼 유지. 지금은 JSON이 더 빠른 path.
- **Circular FK (items↔versions)**: m40 안에서 ALTER로 처리. rollback 시 역순으로 drop 필요.
- **`is_listed=False` public 항목 처리**: unlisted와 동일한 효과(직접 link로 install 가능)라 사용자에게 두 상태가 헷갈릴 수 있음. → mitigation: publication badge에 `Published · Public · Unlisted (pending listing)` 같은 구분 텍스트.
- **k-skill upstream layout 변경 리스크**: validate-skills.sh exclusion을 mirror해야 하며, frontmatter schema가 바뀌면 sync 실패. → mitigation: 단일 skill validation 실패가 전체 sync를 중단하지 않음. 결과 보고서에 실패 목록 포함.
- **Secret scan false positive**: 정당한 PEM-like 콘텐츠를 가진 skill을 publish 차단. → mitigation: 사용자에게 명확한 finding path/pattern 응답 + 운영 가이드 제공.
- **`is_dirty` 추적의 부재 비용**: skill content 수정 endpoint 4곳(`PUT /content`, `PATCH /skill`, files `PUT|POST|DELETE`)에서 `mark_installation_dirty` 호출이 누락되면 update 충돌 감지가 실패. → mitigation: `origin_service.mark_installation_dirty`를 단일 진입점으로 만들고 endpoint 4곳 모두에서 best-effort 호출.

### 5.3 다른 ADR에의 영향

| ADR | 관계 | 영향 |
|-----|------|------|
| ADR-001 (Deep Agent 엔진) | depends-on | `create_deep_agent`의 `skills=[...]`/`backend=FilesystemBackend(virtual_mode=True)` 인터페이스 유지. mount root만 per-thread로 변경 — 엔진 자체는 변경 없음 |
| ADR-003 (Skills + Memory) | extends | 기존 `build_skills_for_agent`는 `to_runtime_dict()` 리스트만 반환했음. 이 ADR은 `SkillRuntimeDescriptor`로 확장 (credential_bindings + per-thread storage_path 포함). prompt.py는 변경 불필요 |
| ADR-007 (`field_keys` 캐시) | reuses | 신규 8개 credential definition도 동일하게 `field_keys` 자동 채움. 변경 없음 |
| ADR-009 (Credential 그린필드) | reuses | Cipher V2 + `is_system` + CHECK constraint 패턴을 marketplace 도메인에도 적용 (`marketplace_items.is_system`, `marketplace_publication_links` 등) |
| ADR-011 (SSE Stream Resume) | compatible | `thread_id`가 LangGraph checkpoint 키와 동일하므로 resume 시 같은 runtime root 재사용 |
| ADR-012 (HiTL Middleware) | neutral | marketplace는 HiTL 흐름과 직교. install/publish는 동기 REST |
| ADR-013 (Service-side LLM Key) | reuses | 사용자 credential 우선순위 정책(사용자 키 → system 키)을 그대로 따른다. marketplace skill credential도 사용자 owned credential만 binding 가능 |
| ADR-016 (멀티유저 인증) | depends-on | `get_current_user` / `require_super_user` / `verify_csrf` / system credential 격리 / `is_super_user` 단일 플래그를 그대로 재사용. 모든 marketplace mutation은 CSRF 보호 |

### 5.4 후속 ADR 예고

- **Phase 2 MCP marketplace**: `marketplace_items.resource_type='mcp'`, `marketplace_versions.payload_kind='mcp_template'` 실제 install flow. 본 ADR에서 스키마는 준비됨.
- **Phase 3 Agent marketplace**: `payload_kind='agent_spec'` install flow + skill/MCP 참조 resolution.
- **Phase 4 Curation/Moderation**: 별점/리뷰/랭킹/검색 알고리즘. 현 ADR 범위 밖.
- **Workspace 확장 (ADR-016 §7 후속)**: `user_id` → `TenantContext`로 시그니처 변경 시 marketplace ownership 컬럼도 동일하게 마이그레이션. 현 ADR은 user 단위 ownership 가정.

---

## 6. References

- **소스 문서**: `docs/marketplace-resources-prd.md` v0.2, `docs/marketplace-resources-spec.md` v0.1
- **관련 ADR**:
  - [ADR-007 — Credentials field_keys 캐시 컬럼](adr-007-credentials-field-keys-cache.md)
  - [ADR-009 — Credential / Tools / Skills 그린필드 리라이트](adr-009-greenfield-credentials.md)
  - [ADR-013 — Service-side LLM Key from Credentials](adr-013-service-llm-key-from-credentials.md)
  - [ADR-016 — 멀티유저 인증](adr-016-multiuser-auth.md)
- **외부 참고** (UI/구조만 차용, 코드/UI 복사 금지):
  - Cal.com App Store — install 여부 표시, app package 구조
  - Dify Marketplace — resource type별 탐색 + 설치 source 구분
  - Open VSX Registry — versioned extension registry, web UI + publish CLI 분리
  - `NomaDamas/k-skill` GitHub — Phase 1 built-in catalog 소스
- **모듈 계약 보조 문서**: `docs/design-docs/marketplace-module-contracts.md` (M1-S2 산출물)

## 7. 조직 범위와 설치본을 도입한 뒤의 결정

### 공개 범위와 승인 권한

조직이 공개한 항목은 같은 회사에서만 설치할 수 있다. 회사 공개를 신청했지만 승인 대기 중이거나 거절된 항목은 게시 조직 안에서만 보인다. 승인 절차를 거치기 전에 공개한 항목은 회사 안에서 기존 공개 범위를 유지한다. 여러 회사에 배포할 수 있는 항목은 플랫폼 항목뿐이다. `system` 공개 범위는 운영자가 시드할 때 정한다. 일반 소유자가 기존 게시물을 시스템 항목으로 바꿀 수 없고, 플랫폼 MCP 서버 자체를 게시 원본으로 사용할 수도 없다.

회사 공개를 승인할 권한과 본문을 열람할 권한도 따로 판정한다. 승인 목록에는 결정에 필요한 요청 메타데이터만 보인다. 게시와 공개 상태 변경은 해당 감사 행과 같은 트랜잭션에서 커밋해 변경의 근거가 누락된 상태로 공개되는 일을 막는다. [카탈로그 범위](../../backend/app/authz/catalog_scope.py) · [게시 원본 판정](../../backend/app/authz/marketplace_access.py) · [공개 승인 목록](../../frontend/src/features/company-settings/components/company-publication-requests.tsx) · [마켓플레이스 라우터](../../backend/app/routers/marketplace.py)

### 제한 공유와 설치 권한

제한 공개에는 수신자 ACL이 필요하다. ACL 수신자는 게시된 항목과 버전 메타데이터를 볼 수 있고, 실물을 복사하려면 설치 또는 관리 권한이 있어야 한다. 소유자는 비공개 초안도 직접 설치해 시험할 수 있다. 설치·갱신은 권한을 확인한 뒤 버전 데이터에 접근하며 기존 설치본을 변경할 때는 그 사본의 소유권을 다시 확인한다. 접근할 수 없는 항목과 없는 항목에는 같은 응답을 준다.

ACL을 조직 권한으로 옮길 때는 현재 조직 구성원인지 확인한다. 기존 비공개 항목의 관리 ACL을 그대로 투영하면 관리자에게 열람·설치까지 허용되므로 소유자 전용 범위를 보존한다. 공유 수를 볼 수 있어도 수신자 ID를 볼 수 있는 사람은 해당 조직의 소유자와 시스템 항목을 담당하는 운영자로 한정한다. 표시 이름은 관리 권한으로 조회한 ACL에서만 가져온다. 공통 공유 창도 마켓 전용 API가 지원하는 조회·회수만 제공하고 수신자 추가는 게시 과정에서 처리한다. [권한 판정](../../backend/app/marketplace/access.py) · [ACL 변환 검증](../../backend/tests/authz/test_d05_grant_mapping.py) · [수신자 표시](../../frontend/src/components/sharing/marketplace-share-backend.ts) · [설치 권한 검사](../../backend/app/marketplace/install_service.py)

### 게시 원본과 설치 사본의 수명

설치 기록은 설치 당시의 게시 버전을 참조한다. 그 버전을 직접 삭제하려면 참조하는 설치 기록을 먼저 정리해야 한다. 외래 키가 설치 이력에서 버전만 사라지는 일을 막는다. [설치 버전 외래 키](../../backend/alembic/versions/m40_marketplace_tables.py)

원본을 관리하는 동작은 현재 조직의 소유자에게 실제 게시 연결이 남아 있을 때 제공한다. 원본을 지워도 카탈로그 버전은 남으므로 소유자도 다시 설치할 수 있다. 같은 소유자가 같은 슬러그로 다시 게시하면 기존 카탈로그 항목을 사용한다. 게시 회사를 삭제할 때는 다른 회사의 설치 기록에서 원본 참조를 해제하고 `source_removed`로 표시한다. 설치자의 사본과 그 사본에 기록한 자격증명 요구 사항은 계속 사용할 수 있다.

수정한 설치본의 갱신은 새 사본 만들기를 기본으로 제시한다. 설치자가 명시적으로 덮어쓰기를 고르면 기존 리소스 ID를 보존해 연결된 에이전트가 계속 작동한다. 블루프린트를 소프트 삭제할 때는 설치 상태도 함께 바꿔 목록에 활성 설치로 남지 않게 한다. MCP 설치본을 갱신할 때는 선택한 버전의 전체 도구 목록을 반영해 사라진 도구와 연결을 제거한다. 실시간 서버 탐색에서는 한 번의 응답 누락이 일시적일 수 있어 기존 연결을 보존한다. [원본 연결 조회](../../backend/app/marketplace/service.py) · [설치 모델](../../backend/app/models/marketplace.py) · [갱신 구현](../../backend/app/marketplace/install_service.py) · [도구 목록 검증](../../backend/tests/test_marketplace_mcp_server.py)

### 설치 시 자격증명 연결

설치 화면은 버전의 요구 사항을 조회한 뒤 첫 단계를 정한다. 조회에 실패하면 오류를 표시한다. 필수 연결이 비어 있어도 사본은 먼저 설치할 수 있고, 활성 설치의 목록 상태는 현재 누락된 연결을 반영해 `needs_setup`으로 계산한 뒤 필터링한다. 이 계산으로 사용자가 명시적으로 비활성화하거나 제거한 설치의 상태를 바꾸지 않는다. 운영자가 공급하는 호스팅 프록시는 시스템 의존성이므로 개인 자격증명 연결 화면에서 제외한다. [설치 마법사](../../frontend/src/components/marketplace/install-wizard.tsx) · [설치 상태 계산](../../backend/app/marketplace/origin_service.py) · [프록시 요구 사항](../../backend/app/marketplace/k_skill_requirements.py)

### 배포 바이트의 검증과 시드 동기화

스킬을 개선할 때는 원본을 드래프트에 복사해 편집하고 시험에 쓴 `inputs/`는 내보낼 패키지에서 제외한다. 게시 시에는 임시 스냅샷으로 실제 배포 바이트를 확정한 뒤 검사하고 최종 위치로 옮긴다. 설치도 임시 위치에서 준비하고 실패하면 이번 작업의 파일을 정리한다. 디스크 작업과 DB 쓰기 사이에 사용할 수 없는 사본을 남기지 않기 위해서다.

시스템 시드 스킬은 바이트 단위 해시가 버전이므로 저장소의 자동 포맷 대상에서 제외하고 필요한 린트 규칙만 해당 경로에서 예외로 둔다. 체크아웃마다 다른 설치 파일과 업로드도 제품 소스 타입 검사에서 제외한다. 상위 저장소에서 스킬을 가져올 때는 문서·관리 디렉터리를 제외하고, 패키지를 저장하거나 DB에 기록하기 전에 검사한다. 일부 스킬만 가져온 실행에서는 사라진 항목을 판정하지 않는다. 지시문만 담은 스킬은 바로 사용할 수 있으며 외부 로그인·자격증명 요구 사항은 운영자가 검토한 목록으로 정한다. 자동 검색 결과는 다음 검토에 쓰는 단서다. [게시 구현](../../backend/app/marketplace/publish_service.py) · [드래프트 검증](../../backend/tests/test_skill_builder_finalize.py) · [시드 검사 설정](../../backend/pyproject.toml) · [상위 저장소 동기화](../../backend/app/marketplace/k_skill_importer.py)

### 패키지에 포함할 수 있는 자격증명 정보

MCP 설정과 블루프린트 의존성에는 자격증명 참조를 배포할 수 있다. 문자열 일부에 참조가 있으면 설치 시 연결이 필요하고, 값 전체가 참조인지도 별도로 확인해 함께 적힌 비밀값이 배포되지 않게 한다. 일반 설정을 일괄 거절하지 않도록 값의 구조, 알려진 토큰 형식과 무작위성을 함께 본다.

파일명 검사는 내용 검사와 별도로 모든 대상에 적용한다. 큰 파일의 메모리 사용량과 바이너리 오탐을 줄이기 위해 내용 검사는 크기와 형식으로 제한한다. 파일명 자체가 의심스러우면 정상 파일도 거절될 수 있다. 이 경우 게시자가 이름을 확인하고 바꿀 수 있도록 어떤 파일이 걸렸는지 알려 준다. [설정 검사 검증](../../backend/tests/test_marketplace_publish_secret_policy.py) · [패키지 검사](../../backend/app/marketplace/secret_scan.py) · [파일명 검증](../../backend/tests/test_secret_scan.py)

### 블루프린트의 설치자별 의존성

블루프린트는 다른 계정에 설치되므로 게시자의 스킬·하위 에이전트 행 ID로만 표현한 승인 설정은 내보내지 않는다. 에이전트를 만들 때는 설치자에게 보이는 모델과 표준 하위 에이전트에서 의존성을 찾는다. 게시자가 선호 모델로 지정해도 숨겨진 모델은 선택하지 않는다. 설치자가 직접 선택한 모델이 보이지 않을 때와 존재하지 않을 때의 오류도 같다.

전체 의존성 그래프를 확인한 뒤 행을 만든다. 계획 중에는 새 ID로 반복되는 의존성을 연결해 거절 후 같은 세션을 커밋해도 부분 설치가 남지 않도록 한다. 조직의 등록 심사를 받는 도구·서버는 연결을 보존하고 승인 뒤 실행에서 사용한다. 스킬은 설치자에게 등록 권한이 있고 본인 소유 설치본이 남아 있을 때 연결한다. 블루프린트 전체 정의는 상세에서만 읽어 목록 한 페이지에 모든 에이전트 정의를 보내지 않는다. [에이전트 명세 내보내기](../../backend/app/marketplace/agent_spec.py) · [블루프린트 생성](../../backend/app/services/agent_blueprint_service.py) · [의존성 그래프](../../backend/app/services/agent_blueprint_graph.py) · [부분 설치 검증](../../backend/tests/authz/test_private_blueprint_mcp_preflight_controls.py)

### 스킬 저장 형식과 실행 형식

시스템 스킬도 스키마의 필수 소유자 열에는 시드 운영자 계정을 기록한다. 스킬에 출처와 설치 메타데이터가 늘어나도 파일시스템 백엔드가 받는 `to_runtime_dict`의 필드는 ID, 이름, 슬러그, 종류, 저장 경로, 설명 여섯 개로 유지한다. 저장소 확장이 기존 실행 호출부의 입력 형식을 바꾸지 않게 하기 위해서다. [스킬 저장 모델](../../backend/app/models/skill.py) · [실행 형식 검증](../../backend/tests/test_marketplace_phase1_gates.py)
