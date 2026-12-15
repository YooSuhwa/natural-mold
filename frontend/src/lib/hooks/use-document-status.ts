'use client'

import type { ResourceContextReference } from '@/lib/chat/context/resource-context'
import { documentKeys } from '@/lib/api/document-keys'
import { useQuery } from '@tanstack/react-query'
import { apiFetch } from '@/lib/api/client'

export function useDocumentStatus(
  conversationId: string,
  runId: string | null | undefined,
  active: boolean,
  enabled: boolean,
) {
  const jobs = useQuery({
    queryKey: documentKeys.jobs(conversationId, runId, active),
    enabled: enabled && !!runId,
    queryFn: () =>
      apiFetch<{
        items: Array<{
          job_id?: string
          filename?: string
          missing_pages?: number[]
          retry_reference?: ResourceContextReference
          status:
            | 'ready'
            | 'failed'
            | 'unavailable'
            | 'partial'
            | 'canceled'
            | 'queued'
            | 'parsing'
            | 'ocr'
            | 'ocr_ready'
            | 'ocr_unavailable'
            | 'ocr_partial'
        }>
      }>(`/api/conversations/${conversationId}/runs/${runId}/documents`),
    refetchInterval: active ? 2000 : false,
    gcTime: 0,
  })
  const evidence = useDocumentEvidence(conversationId, runId, enabled && !active)
  return { jobs, evidence }
}

export function useDocumentEvidence(
  conversationId: string,
  runId: string | null | undefined,
  enabled: boolean,
) {
  return useQuery({
    queryKey: documentKeys.evidence(conversationId, runId),
    enabled: enabled && !!runId,
    queryFn: () =>
      apiFetch<{
        unverified_citation?: boolean
        items: Array<{
          citation_id: string
          omitted_reason?: string
          marker?: string
          version_number?: number
          ocr?: Array<{
            page: number
            figure: number
            row: number
            confidence: number
            x: number
            y: number
            w: number
            h: number
          }>
          cited?: boolean
          label?: string
          locator?: number
          url?: string
          partial?: boolean
        }>
      }>(
        `/api/conversations/${conversationId}/messages/${encodeURIComponent(runId ?? '')}/evidence`,
      ),
    gcTime: 0,
    retry: false,
  })
}
