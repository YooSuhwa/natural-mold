import { http, HttpResponse } from 'msw'
import { DEFAULT_TOOL_RISK } from '@/features/guardrails/lib/labels'
import type { Policy } from '@/lib/hooks/use-intake-policy'
import type { User } from '@/lib/types/user'
import type { ToolApprovalView } from '@/lib/types/tool-approval'
import type { AgentGuardrails } from '@/lib/types/guardrails'
import type { MemoryVectorStatus } from '@/lib/types/memory'
import type { FeatureSettingsView } from '@/lib/types/feature-settings'
import type { IndependentJobList } from '@/lib/types/independent-chat-job'
import type { SkillRequirements } from '@/lib/types/skill'

export function backgroundReads(base: string) {
  const api = base + '/api/'
  return [
    http.get(api + 'agents/:id/owner-only-models', () =>
      HttpResponse.json({ model_ids: [], fallback_ids: [] }),
    ),
    http.get(api + 'skills/:id/tool-requirements', () =>
      HttpResponse.json({
        revision_id: null,
        etag: '"1"',
        requirements: [],
        unresolved: {},
        affected_links: 0,
        declared: [],
        turned_off: [],
      } satisfies SkillRequirements),
    ),
    ...[
      'credential-types',
      'mcp-servers/all-tools',
      'agents/:id/workflow-tools',
      'workflows/using-agent/:id',
      'workflows',
      'agent-api/deployment-candidates',
      'agent-api/deployments',
      'agent-api/keys',
      'health/models',
      'conversations/:id/steers',
      'conversations/:id/files',
      'conversations/:id/tool-grants',
    ].map((path) => http.get(api + path, () => HttpResponse.json([]))),
    http.get(api + 'tenants/:tenant/guardrails/skill-intake', () =>
      HttpResponse.json({
        mode: 'enforce', version: 1,
        sources: ['text', 'upload', 'builder', 'marketplace', 'existing', 'attachment', 'github'],
        repositories: [], domains: [], stopped: false, execution_stopped: false,
        evaluation_enabled: true, review_all: false, rescan_auto_hold: true,
        always_block_rules: [], scripts: 'allow', network: 'allow', caution: 'confirm',
        do_not_install: 'review', github_scope: 'any_public',
      } satisfies Policy, { headers: { ETag: '"1"' } }),
    ),
    http.get(api + 'tenants/:tenant/guardrails/skill-intake/exceptions', () =>
      HttpResponse.json([]),
    ),
    http.get(api + 'tenants/:tenant/guardrails/skill-intake/operations', () =>
      HttpResponse.json({ total: 0, holds: 0, held: [], failures: 0, failed: [] }),
    ),
    http.get(api + 'skill-intakes/capabilities', () =>
      HttpResponse.json({
        mode: 'off',
        sources: ['text', 'upload', 'builder', 'marketplace', 'existing'],
        stopped: false,
        evaluation_enabled: false,
      }),
    ),
    http.get(api + 'auth/me', () =>
      HttpResponse.json({
        id: 'user-1',
        name: 'Test User',
        email: 'user@example.com',
        is_super_user: false,
        created_at: '2026-01-01T00:00:00Z',
      } satisfies User),
    ),
    http.get(api + 'agents/:id/tool-approval', () =>
      HttpResponse.json({
        revision: 0,
        source: 'legacy_compat',
        settings: null,
        company_actions: {},
        company_always_ask: [],
        tools: [],
      } satisfies ToolApprovalView),
    ),
    http.get(api + 'agents/:id/guardrails', () =>
      HttpResponse.json({
        mode: 'inherit',
        template_ref: null,
        rule_overrides: {},
        policy_mode: 'off',
        policy_default_template: null,
        locked_rules: [],
        tool_risk: DEFAULT_TOOL_RISK,
        effective: null,
        templates: [],
      } satisfies AgentGuardrails),
    ),
    http.get(api + 'agents/:id/readiness', ({ params }) =>
      HttpResponse.json({ agent_id: params.id, overall: 'ready', items: [] }),
    ),
    http.get(api + 'documents/capabilities', () =>
      HttpResponse.json({ formats: {}, max_bytes: 20971520, ocr: false }),
    ),
    http.get(api + 'documents/attachments', () =>
      HttpResponse.json({ items: [], next_cursor: null }),
    ),
    http.get(api + 'conversations/:id/runs/:runId/documents', () =>
      HttpResponse.json({ items: [] }),
    ),
    http.get(api + 'conversations/:id/messages/:messageId/evidence', () =>
      HttpResponse.json({ items: [] }),
    ),
    http.get(api + 'artifacts', () =>
      HttpResponse.json({ items: [], next_cursor: null, has_more: false }),
    ),
    http.get(api + 'me/memory-vector', () =>
      HttpResponse.json({
        model: null,
        candidates: [],
        total: 0,
        embedded: 0,
        other_vectors: 0,
        job_state: null,
        job_progress: null,
        floor_measured: false,
        quality_floor: null,
        recall_mode: 'off',
        can_manage: false,
      } satisfies MemoryVectorStatus),
    ),
    http.get(api + 'me/installation', () =>
      HttpResponse.json({
        deployment_mode: 'single_tenant',
        org_multi_enabled: false,
        platform_tenant_management_enabled: false,
      }),
    ),
    http.get(api + 'notifications/unread-count', () => HttpResponse.json({ total: 0, by_org: {} })),
    http.get(api + 'orgs/:id/features', () =>
      HttpResponse.json({
        features: [],
        history: [],
        updated_at: '2026-01-01T00:00:00Z',
      } satisfies FeatureSettingsView),
    ),
    ...['mcp_server', 'marketplace_item'].map((type) =>
      http.get(api + 'resources/' + type + '/permissions', ({ request }) =>
        HttpResponse.json({
          items: new URL(request.url).searchParams
            .getAll('ids')
            .map((id) => ({ id, my_permissions: [] })),
        }),
      ),
    ),
    http.get(api + 'conversations/:id/ag-ui/history-page', ({ params }) =>
      HttpResponse.json({
        history: {
          threadId: params.id,
          protocolVersion: '1.0',
          projectionVersion: '1',
          messages: [],
          messageLinks: [],
          subagents: [],
          interrupts: [],
        },
        before: null,
        olderCursor: null,
        olderTipMessageId: null,
      }),
    ),
    http.get(api + 'conversations/:id/run-inputs', () =>
      HttpResponse.json({ queue_paused: false, items: [] }),
    ),
    http.get(api + 'conversations/:id/goal', () =>
      HttpResponse.json({ goal: null, enabled: true }),
    ),
    http.get(api + 'conversations/:id/pinned-summary', () => HttpResponse.json({ summary: null })),
    http.get(api + 'conversations/:id/child-tasks', () =>
      HttpResponse.json({
        items: [],
        next_offset: null,
        enabled: true,
        allow_legacy_details: false,
      }),
    ),
    http.get(api + 'conversations/:id/independent-jobs', () =>
      HttpResponse.json({
        enabled: true,
        jobs: [],
        targets: [],
        parent_job: null,
      } satisfies IndependentJobList),
    ),
  ]
}
