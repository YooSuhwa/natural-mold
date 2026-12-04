'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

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

/**
 * The pending request a waiting workflow run stops on. The run page opens before the run
 * reaches its approval, so each waiting point is its own key and the list is polled until
 * the request shows up (then polling stops).
 */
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
    refetchInterval: (query) => (query.state.data ? false : RUN_APPROVAL_POLL_MS),
  })
}

const TASK_APPROVAL_POLL_MS = 3_000

/**
 * The pending requests of the background tasks a conversation started. Asked only while one
 * of them waits for approval: the request shows up a moment after the task's status flips,
 * and goes away when it is decided somewhere else, so the list is polled meanwhile.
 */
export function useTaskApprovals(conversationId: string, enabled: boolean) {
  return useQuery({
    queryKey: approvalQueryKeys.tasks(conversationId),
    queryFn: () => approvalsApi.list('pending', conversationId),
    enabled,
    refetchInterval: enabled ? TASK_APPROVAL_POLL_MS : false,
  })
}

export function usePendingApprovalCount(enabled = true) {
  return useQuery({
    queryKey: approvalQueryKeys.pendingCount,
    queryFn: () => approvalsApi.pendingCount(),
    refetchInterval: PENDING_POLL_MS,
    enabled,
  })
}

export function useDecideApproval() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ id, decisions }: { id: string; decisions: InboxDecision[] }) =>
      approvalsApi.decide(id, decisions),
    onSettled: () => qc.invalidateQueries({ queryKey: approvalQueryKeys.all }),
  })
}

/** A protected Room receipt is checked locally and never placed in the mutation cache. */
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

export function useEmergencyStop() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ scope, id, reason }: { scope: StopScope; id: string; reason: string }) =>
      emergencyStopsApi.stop(scope, id, reason),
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
