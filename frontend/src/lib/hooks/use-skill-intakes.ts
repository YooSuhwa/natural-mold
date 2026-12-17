'use client'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiFetch, apiUpload } from '@/lib/api/client'
import { useActiveOrganization } from '@/lib/hooks/use-organizations'
import { useSession } from '@/lib/auth/session'

const intakeKeys = {
  capabilities: (scope: readonly (string | undefined)[]) =>
    ['skill-intakes', ...scope, 'capabilities'] as const,
  mine: (scope: readonly (string | undefined)[]) => ['skill-intakes', ...scope, 'mine'] as const,
  installed: (scope: readonly (string | undefined)[], id: string) =>
    ['skill-intakes', ...scope, 'installed', id] as const,
  root: (name: string) => [name] as const,
}
const root = '/api/skill-intakes'
export type Intake = {
  id: string
  state: string
  progress: number | null
  decision?: string
  decision_reasons?: string[]
  allowed_actions: string[]
  exceptions?: string[]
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
}
export function useIntakeOptions() {
  const session = useSession()
  const org = useActiveOrganization()
  const scope = [session.data?.id, org.activeOrganization?.id]
  const query = useQuery({
    queryKey: intakeKeys.capabilities(scope),
    queryFn: () => apiFetch<Options>(root + '/capabilities'),
    retry: false,
    staleTime: 10000,
  })
  return { ...query, scope, enforced: query.data?.mode === 'enforce' }
}
export function sendIntake(
  path: string,
  body: unknown,
  key = crypto.randomUUID(),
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
    }: {
      path: string
      body?: unknown
      cancel?: boolean
    }) =>
      cancel ? apiFetch<void>(root + path, { method: 'DELETE' }) : sendIntake(path, body ?? {}),
    onSettled: async () => {
      await Promise.all(
        ['skills', 'skill-intakes', 'approvals', 'agents', 'marketplace'].map((name) =>
          cache.invalidateQueries({ queryKey: intakeKeys.root(name) }),
        ),
      )
    },
  })
}
export function useIntakes() {
  const options = useIntakeOptions()
  const query = useQuery({
    queryKey: intakeKeys.mine(options.scope),
    queryFn: () => apiFetch<Intake[]>(root + '?limit=100'),
    enabled: options.enforced,
    refetchInterval: (query) =>
      query.state.data?.some((row) => row.state === 'inspecting')
        ? 2000
        : query.state.data?.some((row) => row.state === 'awaiting_review')
          ? 10000
          : false,
  })
  return { ...query, options }
}
export function useInspection(skillId: string) {
  const options = useIntakeOptions()
  return useQuery({
    queryKey: intakeKeys.installed(options.scope, skillId),
    enabled: options.enforced,
    retry: false,
    queryFn: () =>
      apiFetch<{
        hold_state: string
        grace_until?: string
        unresolved_usage?: number
        history?: { revision_id: string; number: number; state: string }[]
        keyword_preview?: { input: string; expected_skill: string | null; selected: boolean }[]
        intake_id: string | null
        quality?: { grade: string; score: number } | null
      }>(`/api/skills/${skillId}/inspection`),
    refetchInterval: (query) =>
      query.state.data?.hold_state === 'pending' && query.state.data.intake_id ? 3000 : false,
  })
}
