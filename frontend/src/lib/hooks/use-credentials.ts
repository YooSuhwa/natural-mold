'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { credentialsApi, systemCredentialsApi } from '@/lib/api/credentials'
import { mapApiErrorToUiState } from '@/lib/api/error-ui'
import { ApiError } from '@/lib/api/errors'
import { connectionKeys } from '@/lib/query-keys/connections'
import { credentialQueryKeys } from '@/lib/query-keys/credentials'
import { toolQueryKeys } from '@/lib/query-keys/tools'
import type { CredentialCreateRequest, CredentialUpdateRequest } from '@/lib/types/credential'
import { requiredQueryValue } from './required-query-value'
import { isStaleVersionError } from './use-organizations'

const FINAL_UPDATE_STATUSES: ReadonlySet<number> = new Set([403, 404, 422])

export function canRetryCredentialUpdate(error: unknown): boolean {
  const { retryable, error: apiError } = mapApiErrorToUiState(error)
  return retryable && !(apiError && FINAL_UPDATE_STATUSES.has(apiError.status))
}

export function missingCredentialSecrets(error: unknown): string[] {
  if (!(error instanceof ApiError) || error.code !== 'CREDENTIAL_SECRETS_REQUIRED') return []
  const fields = error.details?.fields
  return Array.isArray(fields) ? fields.map(String) : []
}

export function useCredentialTypes(company = false) {
  return useQuery({
    queryKey: credentialQueryKeys.types,
    queryFn: credentialsApi.listTypes,
    select: (types) => (company ? types : types.filter((type) => type.key !== 'tavily')),
    staleTime: 5 * 60_000,
  })
}

export function useCredentialType(key: string | null | undefined) {
  return useQuery({
    queryKey: credentialQueryKeys.typeDetail(key),
    queryFn: () => credentialsApi.getType(requiredQueryValue(key, 'credential type key')),
    enabled: !!key,
    staleTime: 5 * 60_000,
  })
}

export function useCredentials(enabled = true) {
  return useQuery({
    queryKey: credentialQueryKeys.all,
    queryFn: credentialsApi.list,
    enabled,
    staleTime: 30_000,
  })
}

export function useCompanySharedCredentials(enabled = true) {
  return useQuery({
    queryKey: credentialQueryKeys.companyShared,
    queryFn: credentialsApi.listCompanyShared,
    staleTime: 30_000,
    enabled,
  })
}

export function useCredential(id: string | null | undefined) {
  return useQuery({
    queryKey: credentialQueryKeys.detail(id),
    queryFn: () => credentialsApi.get(requiredQueryValue(id, 'credential id')),
    enabled: !!id,
  })
}

export function useCreateCredential() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (data: CredentialCreateRequest) => credentialsApi.create(data),
    onSuccess: () => qc.invalidateQueries({ queryKey: credentialQueryKeys.all }),
  })
}

type CredentialEdit = {
  id: string
  version: string
  data: CredentialUpdateRequest
}

export function useUpdateCredential() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ id, data, version }: CredentialEdit) => credentialsApi.update(id, data, version),
    onError: (error) => {
      if (isStaleVersionError(error))
        return qc.invalidateQueries({ queryKey: credentialQueryKeys.all })
    },
    onSuccess: (_data, { id }) => {
      qc.invalidateQueries({ queryKey: credentialQueryKeys.all })
      qc.invalidateQueries({ queryKey: connectionKeys.all })
      qc.invalidateQueries({ queryKey: credentialQueryKeys.detail(id) })
      qc.invalidateQueries({ queryKey: credentialQueryKeys.auditLogs(id) })
    },
  })
}

export function useDeleteCredential() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => credentialsApi.delete(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: credentialQueryKeys.all })
      qc.invalidateQueries({ queryKey: connectionKeys.all })
      qc.invalidateQueries({ queryKey: toolQueryKeys.all })
    },
  })
}

export function useCredentialAuditLogs(id: string | null | undefined, limit = 50) {
  return useQuery({
    queryKey: credentialQueryKeys.auditLogs(id, limit),
    queryFn: () => credentialsApi.listAuditLogs(requiredQueryValue(id, 'credential id'), limit),
    enabled: !!id,
  })
}

export function useSystemCredentials() {
  return useQuery({
    queryKey: credentialQueryKeys.systemAll,
    queryFn: systemCredentialsApi.list,
    staleTime: 30_000,
  })
}

export function useCreateSystemCredential() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (data: CredentialCreateRequest) => systemCredentialsApi.create(data),
    onSuccess: () => qc.invalidateQueries({ queryKey: credentialQueryKeys.systemAll }),
  })
}

export function useUpdateSystemCredential() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ id, data, version }: CredentialEdit) =>
      systemCredentialsApi.update(id, data, version),
    onError: (error) => {
      if (isStaleVersionError(error))
        return qc.invalidateQueries({ queryKey: credentialQueryKeys.systemAll })
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: credentialQueryKeys.systemAll }),
  })
}

export function useDeleteSystemCredential() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => systemCredentialsApi.delete(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: credentialQueryKeys.systemAll }),
  })
}
