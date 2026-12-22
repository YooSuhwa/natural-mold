# Execution Plans Index

This index mirrors the tracked execution-plan directories. The wording after
each link records its declared state; Completed also holds closed/superseded
plans, explicitly labeled below. Current product follow-ups live in [docs/TASKS.md](../TASKS.md).

The active organization authorization program follows the supplied
[HTML specification](active/org-authz-plan.html).

## Active

- [테스트·CI 개선 계획](active/2026-12-22-test-ci-plan.md) — PR 28개의 작업과 확인 방법, 목표, 병합 뒤 측정 기록.
- [에이전트 간 메시지 구현 계획](active/2026-12-14-subagent-messaging.html) · [Markdown 원본](active/2026-12-14-subagent-messaging.md) — 작업 중 질문과 회신, 출처 표시, 실행 권한과 단계별 검수.

- [몰디 API 접근 제어](active/2026-12-13-moldy-api-access-plan.html) — 파일 캐시, 회사 격리와 로그인 폐기의 단계별 구현 및 검증 기록.

- [몰디 계정 보안·로그인](active/2026-12-10-account-security-resend-login.md) — 이메일 인증·복구, 3D 로그인, 운영 TLS의 구현 기록과 출시 조건.
- [채팅 첨부와 아티팩트](active/moldy-attachments-artifacts-plan.html) — 원본 조회, 모델 입력, 문서 분석과 버전 저장 검증.
- [몰디 캐릭터 3D 공통 모듈](active/2026-12-19-moldy-character-package.html) — 캐릭터 단일 패키지의 커밋별 개발 명세와 검증 기준.
- [몰디 3D 오피스](active/moldy-office-3d.html) — 독립 프런트와 꾸미기 편집기의 8단계 개발·검수 기준.

- [Projects·Rooms 개발과 인수](active/projects-rooms.md) — 룸 권한, 실행, 입출력, 읽음과 협업을 단계별로 검증한다.
- [몰디 Agent Gateway 웹·Slack 입출력 보호](active/2026-12-02-moldy-web-slack-ingress-pii-plan.html) — 2026-12-02 검수. 이번 개발 범위는 계약·운영 설정과 일반 웹 채팅 한 턴이다.
- [대화 입출력 보호 1단계 개발 기록](active/conversation-gate-phase1.md) — 저장 경계, 정책 버전, 마이그레이션과 검증 결과.
- [일반 웹 채팅 한 턴의 개인정보 보호](active/conversation-gate-phase2.md) — 접수·실행·재접속의 적용 범위와 실환경 검증 결과.
- [조직·권한·공유 실행 기록](active/org-authz-progress.md) — approved 2026-10-10; P0–P7 and P8 implementation merged in PR #314 (2026-10-19); I-01–I-05 operations and U-05 pending deployment.
- [개인 테넌트·회사 키·공유 공백 실행 계획](active/personal-tenant-sharing-plan.md) — approved 2026-10-21 (Q1–Q8 recommendations accepted); implementation in progress.

- [순번 15 메모리 정책 상세 기획](active/memory-policy-plan.md) — v10 2026-11-07 (Anthropic memory post folded in); all decisions made (Q12 Nori, Q2 text-embedding-3-large provisional); PR-A next.
- [도구 승인 모드 상세 기획](active/approval-modes-plan.md) — v2 2026-11-09; decisions Q1–Q9 confirmed, stage 1 (M1–M4) done (feature/approval-modes); M5 AI review after item 22.
- [도구 거버넌스 상세 기획](active/tool-governance-plan.md) — v1 confirmed 2026-11-10; approval defaults, company per-tool limits, registration and visibility; decisions G1–G14 confirmed as recommended, implementation T1–T6 not started.
- [순번 23 워크플로 1차 핵심 노드 상세 기획](active/workflow-plan.md) — v2 2026-11-08; decisions Q1–Q9 confirmed, W0–W5 merged (#384–#398).
- [워크플로 반복(되돌아가기) 기획](active/workflow-loop-plan.md) — 2026-11-09; decisions L1–L7 confirmed, done (#401–#403).
- [워크플로 나머지 노드 기획](active/workflow-nodes-plan.md) — 2026-11-09; decisions N1–N9 confirmed, done (feature/workflow-complete).
- [워크플로 시작 경로(예약·웹훅)와 공유·결정자 기획](active/workflow-starts-sharing-plan.md) — 2026-11-09; decisions S1–S9 confirmed, done (feature/workflow-complete).
- [워크플로를 채팅 도구로 부르기 기획](active/workflow-tool-plan.md) — 2026-11-09; decisions T1–T8 confirmed, done (feature/workflow-complete).
- [순번 21 OpenAI Agents API 호환 상세 기획](active/agents-api-plan.md) — v2 2026-11-10; decisions Q1–Q17 confirmed (Q3, Q8 revised in review; personal keys Q13–Q17 added); A1 next.

## Completed

- [백로그 C — credentials list N+1 복호화 제거](completed/backlog-c-field-keys-cache.md) — implemented; current field_keys cache verified 2026-09-08.
- [백로그 E — Connection 엔티티 통합 리팩토링](completed/backlog-e-connection-refactor.md) — closed/superseded by ADR-009, not pending work.
- [HiTL Phase 2 — Wire Contract](completed/hitl-phase2-contract.md) — APPROVED — 후속 마일스톤(M1·M2) 진입 게이트.

## Deferred programs

The programs below are neither approved active plans nor current commitments.
Each requires separate scope approval, design, implementation, and test/E2E
gates before it can move into `Active`.

<!-- future-program: rubric; status=deferred -->
- Rubric
<!-- future-program: total-technical-debt-cleanup; status=deferred -->
- Total technical-debt cleanup
<!-- future-program: domain-relocation; status=deferred -->
- Domain relocation
<!-- future-program: attachment-video-expansion; status=deferred -->
- Attachment and video expansion
<!-- future-program: async-subagents; status=deferred -->
- Async subagents
<!-- future-program: store-composite-backend-adoption; status=deferred -->
- General StoreBackend adoption (CompositeBackend already powers scoped offloads)
<!-- future-program: observation-window-removal; status=deferred -->
- Observation-window removal
