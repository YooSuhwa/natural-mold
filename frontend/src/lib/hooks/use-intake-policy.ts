'use client'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { apiFetch, apiFetchResponse } from '@/lib/api/client'
import { useActiveOrganization } from '@/lib/hooks/use-organizations'
import { useSession } from '@/lib/auth/session'
import { skillQueryKeys } from '@/lib/query-keys/skills'
import { tenantPath } from '@/lib/api/tenant-admin'

export type Policy = {
  mode: string
  version: number
  sources: string[]
  repositories: string[]
  domains: string[]
  stopped: boolean
  execution_stopped: boolean
  evaluation_enabled: boolean
  review_all: boolean
  invalid?: boolean
  rescan_auto_hold: boolean
  always_block_rules: string[]
  scripts: string
  network: string
  caution: string
  do_not_install: string
  github_scope: string
}
export type ExceptionRule = {
  id: string
  rule: string
  reason: string
  expires_at: string
  org_id: string
  source: string
  content_hash: string
  profile_digest: string
  fingerprint: string
}
const policyKey = (tenant: string, scope: (string | boolean | undefined)[]) =>
  [...skillQueryKeys.intakePolicy(tenant), ...scope] as const
const operationsKey = (key: ReturnType<typeof policyKey>) => [...key, 'operations'] as const
export function useIntakePolicy(tenant: string, admin: boolean) {
  const cache = useQueryClient()
  const key = policyKey(tenant, [
    useSession().data?.id,
    useActiveOrganization().activeOrganization?.id,
    admin,
  ])
  const path = tenantPath(tenant, '/guardrails/skill-intake')
  const read = useQuery({
    queryKey: key,
    queryFn: async () => {
      const response = await apiFetchResponse(path)
      if (!response.ok) throw Error()
      const policy: Policy = await response.json()
      const exceptions =
        admin && !policy.invalid ? await apiFetch<ExceptionRule[]>(path + '/exceptions') : []
      return { policy, exceptions, etag: response.headers.get('ETag') }
    },
  })
  const update = useMutation({
    mutationFn: ({
      etag,
      data,
      remove,
    }: {
      etag: string
      data?: Policy | ExceptionRule
      remove?: string
    }) => {
      const exception = !!remove || !!(data && 'rule' in data)
      return apiFetch(
        path + (exception ? '/exceptions' : '') + (remove ? '/' + encodeURIComponent(remove) : ''),
        {
          method: remove ? 'DELETE' : exception ? 'POST' : 'PUT',
          headers: { 'If-Match': etag },
          body: data ? JSON.stringify({ ...data, invalid: undefined }) : undefined,
        },
      )
    },
    onSuccess: async () => {
      await cache.invalidateQueries({ queryKey: key.slice(0, 1) })
    },
  })
  const operations = useQuery({
    queryKey: operationsKey(key),
    enabled: admin && !!read.data && !read.data.policy.invalid,
    queryFn: () =>
      apiFetch<{
        total: number
        holds: number
        held: { id: string; state: string }[]
        failures: number
        failed: { id: string; source: string; created_at: string }[]
      }>(path + '/operations'),
  })
  const retry = useMutation({
    mutationFn: (id: string) =>
      apiFetch(path + '/operations/' + encodeURIComponent(id) + '/retry', {
        method: 'POST',
        headers: { 'Idempotency-Key': crypto.randomUUID() },
      }),
    onSettled: async () => {
      await cache.invalidateQueries({ queryKey: key.slice(0, 1) })
    },
  })
  return { read, update, operations, retry }
}
