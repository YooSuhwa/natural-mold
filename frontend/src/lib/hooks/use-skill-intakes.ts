'use client'
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiFetch, apiUpload } from '@/lib/api/client'
import { useActiveOrganization } from '@/lib/hooks/use-organizations'
import { useSession } from '@/lib/auth/session'

const intakeKeys = {
  capabilities: (scope: readonly (string | undefined)[]) =>
    ['skill-intakes', ...scope, 'capabilities'] as const,
  mine: (scope: readonly (string | undefined)[]) => ['skill-intakes', ...scope, 'mine'] as const,
  request: (scope: readonly (string | undefined)[], id?: string) =>
    ['skill-intakes', ...scope, 'request', id] as const,
  installed: (scope: readonly (string | undefined)[], id: string) =>
    ['skill-intakes', ...scope, 'installed', id] as const,
  root: (name: string) => [name] as const,
}
const root = '/api/skill-intakes'
export type OwnerCheck = {
  skill_id: string
  changes: {
    revision_id: string
    number: number
    changed_by: string | null
    operation: string
    files: string[]
    created_at: string
  }[]
  never_asks: boolean
}
export type Intake = {
  id: string
  state: string
  progress: number | null
  decision?: string
  decision_reasons?: string[]
  allowed_actions: string[]
  exceptions?: string[]
  owner_check?: OwnerCheck
  created_at?: string
  source: {
    version?: string
    count?: number
    size?: number
    origin?: string
    repo?: string
    path?: string
    required_connections?: string[]
    kind: string
    install_mode?: 'new_copy' | 'overwrite_existing' | 'reuse_or_update'
    market_version?: string
    installed_id?: string
    name?: string
    commit?: string
  }
  candidates: string[]
  content_hash?: string
  profile_digest?: string
  fingerprint?: string
  policy_version?: number
  report_digest?: string
  decision_digest?: string
  expires_at: string
  inspection?: {
    score: number | null
    complete: boolean
    missing_checks: string[]
    recommendation?: string
    environment?: string[]
    allowed_tools?: string[]
    scripts: number
    domains: string[]
    total_findings: number
    findings: { file: string; rule_id: string; severity: string }[]
  }
  result?: { skill_id?: string }
}
type Options = {
  mode: 'off' | 'observe' | 'enforce'
  stopped: boolean
  sources: string[]
  evaluation_enabled: boolean
  inspector_configured: boolean
}
export function useIntakeOptions() {
  const session = useSession()
  const org = useActiveOrganization()
  const scope = [session.data?.id, org.activeOrganization?.id, org.activeOrganization?.tenant_id]
  const query = useQuery({
    queryKey: intakeKeys.capabilities(scope),
    queryFn: ({ signal }) => apiFetch<Options>(root + '/capabilities', { signal }),
    retry: false,
    staleTime: 10000,
  })
  return { ...query, scope, enforced: query.data?.mode === 'enforce' }
}
export function sendIntake(
  path: string,
  body: unknown,
  key: string = crypto.randomUUID(),
): Promise<Intake> {
  if (body instanceof File) {
    const file = new FormData()
    file.append('file', body)
    if (path === '/attachment') {
      return apiUpload<{ upload_id: string }>(
        root + '/attachment-files',
        file,
        undefined,
        key,
      ).then(({ upload_id }) => sendIntake('/attachment', { upload_id, purpose: 'install' }, key))
    }
    return apiUpload<Intake>(root, file, undefined, key)
  }
  return apiFetch<Intake>(path.startsWith('/api/') ? path : root + path, {
    method: 'POST',
    headers: { 'Idempotency-Key': key },
    body: JSON.stringify(body),
  })
}
export function useIntakeAction() {
  const cache = useQueryClient()
  return useMutation({
    mutationFn: async ({
      path,
      body,
      cancel,
      key,
    }: {
      path: string
      body?: unknown
      cancel?: boolean
      key?: string
    }) =>
      cancel
        ? apiFetch<void>(root + path, { method: 'DELETE' })
        : sendIntake(path, body ?? {}, key),
    onSettled: async () => {
      await Promise.all(
        ['skills', 'skill-intakes', 'approvals', 'agents', 'marketplace'].map((name) =>
          cache.invalidateQueries({ queryKey: intakeKeys.root(name) }),
        ),
      )
    },
  })
}
function pollDelay(rows: Intake[], count: number) {
  if (rows.some((row) => row.state === 'inspecting'))
    return Math.min(10000, 2000 * Math.max(1, count))
  return rows.some((row) => row.state === 'awaiting_review') ? 10000 : false
}

export function useIntakes(requestId?: string) {
  const options = useIntakeOptions()
  const pinned = useQuery({
    queryKey: intakeKeys.request(options.scope, requestId),
    enabled: options.enforced && !!requestId,
    retry: false,
    queryFn: () => apiFetch<Intake>(root + '/' + encodeURIComponent(requestId ?? '')),
    refetchInterval: ({ state }) =>
      !state.error && state.data ? pollDelay([state.data], state.dataUpdateCount) : false,
    refetchIntervalInBackground: false,
  })
  const query = useInfiniteQuery({
    queryKey: intakeKeys.mine(options.scope),
    initialPageParam: '',
    queryFn: ({ pageParam }) =>
      apiFetch<Intake[]>(
        root + '?limit=100' + (pageParam ? '&cursor=' + encodeURIComponent(pageParam) : ''),
      ),
    getNextPageParam: (page) => (page.length === 100 ? page.at(-1)?.id : undefined),
    enabled: options.enforced,
    refetchInterval: ({ state }) =>
      state.data ? pollDelay(state.data.pages.flat(), state.dataUpdateCount) : false,
    refetchIntervalInBackground: false,
  })
  const rows = query.data?.pages.flat()
  const data =
    !pinned.isError && pinned.data
      ? [pinned.data, ...(rows ?? []).filter((row) => row.id !== requestId)]
      : rows
  return { ...query, data, options, pinned }
}
export function useInspection(skillId: string, enabled = true) {
  const options = useIntakeOptions()
  return useQuery({
    queryKey: intakeKeys.installed(options.scope, skillId),
    enabled: enabled && options.enforced,
    retry: false,
    gcTime: 0,
    queryFn: ({ signal }) =>
      apiFetch<{
        hold_state: string
        grace_until?: string
        unresolved_usage?: number
        history?: { revision_id: string; number: number; state: string }[]
        keyword_preview?: { input: string; expected_skill: string | null; selected: boolean }[]
        intake_id: string | null
        owner_check?: OwnerCheck | null
        quality?: { grade: string; score: number } | null
      }>(`/api/skills/${skillId}/inspection`, { signal }),
    refetchInterval: (query) =>
      query.state.data?.hold_state === 'pending' && query.state.data.intake_id ? 3000 : false,
  })
}
