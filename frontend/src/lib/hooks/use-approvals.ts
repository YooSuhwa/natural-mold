'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { notifyApprovals } from '@/lib/approval-attention'
import { approvalsApi, emergencyStopsApi } from '@/lib/api/approvals'
import { approvalQueryKeys } from '@/lib/query-keys/approvals'
import type { InboxDecision, RunState, StopScope } from '@/lib/types/approval'

const PENDING_POLL_MS = 60_000

export function useApprovals(status: 'pending' | 'done') {
  return useQuery({
    queryKey: approvalQueryKeys.list(status),
    queryFn: () => approvalsApi.list(status),
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
  })
}

const RUN_APPROVAL_POLL_MS = 3_000

export function useWorkflowRunApproval(
  runId: string,
  status: string,
  node: string | null,
  enabled: boolean,
) {
  return useQuery({
    queryKey: approvalQueryKeys.workflowRun(runId, status, node),
    queryFn: async () =>
      (await approvalsApi.list('pending')).items.find((item) => item.workflow_run_id === runId) ??
      null,
    enabled,
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
    refetchInterval: (query) => (query.state.data ? false : RUN_APPROVAL_POLL_MS),
  })
}

const TASK_APPROVAL_POLL_MS = 3_000

export function useTaskApprovals(conversationId: string, enabled: boolean) {
  return useQuery({
    queryKey: approvalQueryKeys.tasks(conversationId),
    queryFn: () => approvalsApi.list('pending', conversationId),
    enabled,
    refetchInterval: enabled ? TASK_APPROVAL_POLL_MS : false,
  })
}

export function usePendingClocks(enabled: boolean) {
  const query = useQuery({
    queryKey: approvalQueryKeys.clocks,
    queryFn: async () =>
      (await approvalsApi.list('pending')).items
        .filter((x) => x.status === 'pending')
        .map(({ id, expires_at }) => ({ id, expires_at })),
    enabled,
    staleTime: 0,
    gcTime: 0,
    refetchInterval: PENDING_POLL_MS,
    refetchOnWindowFocus: 'always',
  })
  if (!enabled || query.isFetching) return undefined
  return query.isError ? [] : query.data
}

export function usePendingApprovalCount(enabled = true) {
  return useQuery({
    queryKey: approvalQueryKeys.pendingCount,
    queryFn: () => approvalsApi.pendingCount(),
    refetchInterval: PENDING_POLL_MS,
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
    enabled,
  })
}

export function useDecideApproval() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, decisions }: { id: string; decisions: InboxDecision[] }) => {
      const result = await approvalsApi.decide(id, decisions)
      const expected = decisions.every((d) => d.type === 'reject')
        ? 'rejected'
        : decisions.some((d) => d.type === 'edit')
          ? 'edited'
          : 'approved'
      if (result.id !== id || result.status !== expected)
        throw new Error('Unconfirmed approval decision')
      return result
    },
    onSuccess: (result) =>
      notifyApprovals('decision', result.source === 'chat' ? result.conversation_id : null),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: approvalQueryKeys.all })
    },
  })
}

export function useRoomApprovalDecision() {
  const client = useQueryClient()
  return async (
    roomId: string,
    assignmentId: string,
    approvalId: string,
    type: 'approve' | 'reject',
    signal: AbortSignal,
  ) => {
    try {
      const result = await approvalsApi.decide(approvalId, [{ type }], signal)
      signal.throwIfAborted()
      if (
        result.source !== 'room' ||
        result.id !== approvalId ||
        result.room_id !== roomId ||
        result.assignment_id !== assignmentId ||
        result.status !== (type === 'approve' ? 'approved' : 'rejected')
      )
        throw new Error('Mismatched room approval confirmation')
      notifyApprovals('decision')
    } finally {
      if (!signal.aborted) void client.invalidateQueries({ queryKey: approvalQueryKeys.all })
    }
  }
}

export function useRunStatus(state: RunState) {
  return useQuery({
    queryKey: approvalQueryKeys.runs(state),
    queryFn: () => approvalsApi.runs(state),
  })
}

export function useEmergencyStops(active: boolean) {
  return useQuery({
    queryKey: approvalQueryKeys.stops(active),
    queryFn: () => emergencyStopsApi.list(active),
  })
}

export function useToolStopState(tenantId: string, key: string, open: boolean) {
  return useQuery({
    queryKey: approvalQueryKeys.toolStop(tenantId, key),
    queryFn: () => emergencyStopsApi.toolState(tenantId, key),
    enabled: open && !!tenantId,
    staleTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
}

export function useEmergencyStop() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({
      scope,
      id,
      reason,
      version,
    }: {
      scope: StopScope
      id: string
      reason: string
      version?: string
    }) => emergencyStopsApi.stop(scope, id, reason, version),
    onSettled: () => qc.invalidateQueries({ queryKey: approvalQueryKeys.all }),
  })
}

export function useReleaseEmergencyStop() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ id, reason }: { id: string; reason: string }) =>
      emergencyStopsApi.release(id, reason),
    onSettled: () => qc.invalidateQueries({ queryKey: approvalQueryKeys.all }),
  })
}
