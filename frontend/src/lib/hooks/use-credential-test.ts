'use client'

import { useMutation, useQueryClient } from '@tanstack/react-query'
import { credentialsApi } from '@/lib/api/credentials'
import { credentialQueryKeys } from '@/lib/query-keys/credentials'
import type { PreviewTestRequest } from '@/lib/types/credential'

export function useTestCredential() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => credentialsApi.test(id),
    onSuccess: (_data, id) => {
      qc.invalidateQueries({ queryKey: credentialQueryKeys.all })
      qc.invalidateQueries({ queryKey: credentialQueryKeys.detail(id) })
      qc.invalidateQueries({ queryKey: credentialQueryKeys.auditLogs(id) })
    },
  })
}

export function usePreviewTestCredential() {
  return useMutation({
    mutationFn: (data: PreviewTestRequest) => credentialsApi.previewTest(data),
  })
}

export type StartOAuth2Input = string | { readonly id: string; readonly scope?: string | null }

export function useStartOAuth2() {
  return useMutation({
    mutationFn: (input: StartOAuth2Input) =>
      typeof input === 'string' || !input.scope
        ? credentialsApi.startOAuth2(typeof input === 'string' ? input : input.id)
        : credentialsApi.startOAuth2(input.id, { scope: input.scope }),
  })
}
