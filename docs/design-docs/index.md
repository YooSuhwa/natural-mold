# Architecture Decision Records (ADR) Index

> This index lists every tracked ADR file. Titles and statuses reproduce the
> source document's heading or explicit status declaration; where a document
> declares neither, that absence is recorded instead of inferred.

| ADR | Title | Status |
|-----|-------|--------|
| ADR-001 | [Deep Agent 엔진 교체](adr-001-deep-agent-engine.md) | 제안됨 |
| ADR-002 | [Checkpointer 기반 대화 관리](adr-002-checkpointer.md) | 승인됨 |
| ADR-003 | [스킬 + 메모리 전환 설계](adr-003-skills-memory.md) | 승인됨 |
| ADR-004 | [M4 정리 — Creation Agent + Trigger + Streaming](adr-004-m4-cleanup.md) | 승인됨 |
| ADR-005 | [Builder/Assistant 아키텍처](adr-005-builder-assistant.md) | 제안됨 |
| ADR-006 | [assistant-ui ExternalStoreRuntime 어댑터](adr-006-assistant-ui-runtime.md) | 승인됨, 2026-06-13 LangGraph v3 확장 승인 |
| ADR-007 | [Credentials `field_keys` 비암호화 캐시 컬럼](adr-007-credentials-field-keys-cache.md) | 승인됨 |
| ADR-008 | [Connection 엔티티 — Credential 바인딩 통합](adr-008-connection-entity.md) | 제안됨 |
| ADR-009 | [Credential / Tools / Skills 그린필드 리라이트](adr-009-greenfield-credentials.md) | Accepted |
| ADR-010 | [Sprint 1 / Story S2 — 디자인 토큰 oklch 픽스 + DialogShell 비주얼 스펙 (팀쿡)](ADR-010-ui-tokens-and-dialog-shell.md) | 명시적 상태 없음 |
| ADR-011 | [SSE Stream Resume (W3-out)](adr-011-sse-stream-resume.md) | M1-M6 구현 완료 (M6 PR 머지 대기) |
| ADR-012 | [HiTL — 자체 구현에서 LangChain `HumanInTheLoopMiddleware` 로 마이그레이션](adr-012-hitl-middleware-migration.md) | Phase 1~4 완료, Phase 5 진행 중 (Builder v3 wire 통일) |
| ADR-013 | [Service-side LLM Key from Credentials (Builder/Assistant Sub-agent)](adr-013-service-llm-key-from-credentials.md) | 승인됨 (2026-05-06) |
| ADR-014 | [Chat Model Factory — Provider Quirks 분리 (Strategy 패턴 도입)](adr-014-chat-model-factory-strategy.md) | 승인됨 (2026-05-08) |
| ADR-016 | [멀티유저 인증 도입 (HttpOnly Cookie + JWT + super_user)](adr-016-multiuser-auth.md) | Accepted |
| ADR-017 | [Marketplace Resources (Skill / MCP / Agent 공유 레이어, Phase 1: Skill)](adr-017-marketplace-resources.md) | Proposed |
| ADR-018 | [Relative `storage_path` for Skills & Marketplace Versions](adr-018-relative-storage-path.md) | Proposed |
| ADR-019 | [System LLM Settings (역할별 모델 선택 + base_url 주입)](adr-019-system-llm-settings.md) | 제안됨 (2026-05-26) |
| ADR-020 | [Chat Run AG-UI Adapter](adr-020-chat-run-ag-ui-adapter.md) | Accepted |
| ADR-021 | [Value-Based Trace Redaction (값 기반 트레이스 시크릿 마스킹)](adr-021-value-based-trace-redaction.md) | Proposed (제안됨, 2026-06-24) |
| ADR-022 | [Versioned Runtime Policy Lifecycle](adr-022-runtime-policy-lifecycle.md) | Accepted (2026-09-05) |
| ADR-023 | [Tenant, organization, authorization and sharing](adr-023-org-authz.md) | Accepted for implementation; production enforcement pending evidence (2026-10-10) |
| ADR-024 | [Common execution contract for new features](adr-024-common-execution-contract.md) | Accepted (2026-11-01) |
| ADR-025 | [Memory in three tiers, governed by the run path](adr-025-memory-tiers-and-run-paths.md) | Accepted (2026-11-07) |
| ADR-026 | [Workflow execution on step rows, in the job worker](adr-026-workflow-execution.md) | Accepted (2026-11-09) |
| ADR-029 | [룸과 Office에서 열람 권한이 바뀔 때의 표시 기준](adr-029-room-visibility-on-refresh.md) | 적용됨 |
| ADR-030 | [채팅 URL을 바꿀 때 사이드바 선택 유지](adr-030-chat-navigator-route.md) | 적용됨 |
| ADR-031 | [기능을 삭제할 때 의존성이 남았는지 확인하는 범위](adr-031-removed-feature-dependencies.md) | 적용됨 |
| ADR-032 | [검증 환경의 격리와 실행 증거](adr-032-verification-isolation.md) | 적용됨 |
| ADR-033 | [설치 환경별 배포와 장애 처리](adr-033-deployment-boundaries.md) | 적용됨 |
| ADR-034 | [스케줄러 리더 인수와 예약 작업 실행](adr-034-scheduler-leadership.md) | 적용됨 |
| ADR-035 | [사용량 집계와 예산 한도](adr-035-usage-and-billing.md) | 적용됨 |
| ADR-036 | [Office에서 캐릭터와 공간을 그리는 기준](adr-036-office-rendering.md) | 적용됨 |
| ADR-037 | [스킬 스튜디오의 편집과 평가](adr-037-skill-authoring-and-evaluation.md) | 적용됨 |
| ADR-038 | [모델 카탈로그의 출처와 선택 기준](adr-038-model-catalog.md) | 적용됨 |
| ADR-039 | [리서치 검색의 기간 검증과 공급자 호출](adr-039-research-search.md) | 적용됨 |
| ADR-040 | [몰디 캐릭터 단일 패키지](adr-040-moldy-character-package.md) | 승인됨 |
