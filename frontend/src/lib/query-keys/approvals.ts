import type { RunState } from '@/lib/types/approval'

export const approvalQueryKeys = {
  all: ['approvals'] as const,
  list: (status: 'pending' | 'done') => ['approvals', 'list', status] as const,
  clocks: ['approvals', 'clocks'] as const,
  pendingCount: ['approvals', 'pending-count'] as const,
  tasks: (parentConversationId: string) => ['approvals', 'tasks', parentConversationId] as const,
  workflowRun: (runId: string, status: string, node: string | null) =>
    ['approvals', 'workflow-run', runId, status, node] as const,
  runs: (state: RunState) => ['approvals', 'runs', state] as const,
  toolStop: (tenantId: string, key: string) => ['tool-stop', tenantId, key] as const,
  stops: (active: boolean) => ['approvals', 'stops', active] as const,
}
