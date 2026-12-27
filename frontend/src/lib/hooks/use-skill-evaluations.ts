'use client'

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useSyncExternalStore,
} from 'react'
import {
  matchQuery,
  type QueryClient,
  useMutation,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query'

import { skillEvaluationsApi } from '@/lib/api/skill-evaluations'
import { useSession } from '@/lib/auth/session'
import { skillQueryKeys } from '@/lib/query-keys/skills'
import type { Skill } from '@/lib/types/skill'
import type {
  EvaluationOptions,
  EvaluationRunRequest,
  SkillCaseFeedbackUpsert,
  SkillEvaluationKind,
  SkillEvaluationModelRole,
  SkillEvaluationRun,
  SkillEvaluationRunCancelRequest,
  SkillEvaluationSet,
  SkillEvaluationSetCreate,
  SkillLatestEvaluationSummary,
} from '@/lib/types/skill-evaluation'
import { requireQueryId } from './query-id'
import { useActiveOrganization } from './use-organizations'

type Id = string | null | undefined

const transient = { retry: false, gcTime: 0 } as const
const pollInterval = 2000

export function isActiveEvaluation(
  run: Pick<SkillLatestEvaluationSummary, 'status'> | null | undefined,
) {
  return run?.status === 'queued' || run?.status === 'running' || run?.status === 'grading'
}

export function skillEvaluationRunsRefetchInterval(
  runs: readonly SkillEvaluationRun[] | undefined,
) {
  return runs?.some(isActiveEvaluation) ? pollInterval : false
}

export const EvaluationEditContext = createContext(false)

export function useSkillEvaluationScope() {
  const user = useSession()
  const org = useActiveOrganization()
  const tenant = org.activeOrganization?.tenant_id
  const organization = org.activeOrganization?.id
  const account = user.data?.id
  const canEdit = useContext(EvaluationEditContext)
  return {
    key: [tenant, organization, account, canEdit] as const,
    ready: !!tenant && !!organization && !!account && !user.isError && !org.isError,
    isLoading: user.isLoading || org.isLoading,
    retry: () => Promise.all([user.refetch(), org.refetch()]),
  }
}

type EvaluationScope = ReturnType<typeof useSkillEvaluationScope>['key']

const rootKey = (skillId: Id) => ['skills', skillId, 'evaluations'] as const
const runKey = (
  scope: EvaluationScope,
  skillId: Id,
  setId: Id,
  kind: SkillEvaluationKind,
  runId: Id,
) => [...rootKey(skillId), ...scope, setId, 'runs', kind, runId] as const

export const skillEvaluationKeys = {
  sets: rootKey,
  scoped: (scope: EvaluationScope, skillId: Id) => [...rootKey(skillId), ...scope] as const,
  lists: (skillId: Id) => [...rootKey(skillId), 'list'] as const,
  list: (scope: EvaluationScope, skillId: Id, archived: boolean) =>
    [...rootKey(skillId), 'list', ...scope, archived] as const,
  set: (scope: EvaluationScope, skillId: Id, setId: Id) =>
    [...rootKey(skillId), ...scope, setId] as const,
  runs: (scope: EvaluationScope, skillId: Id, setId: Id, kind: SkillEvaluationKind) =>
    [...rootKey(skillId), ...scope, setId, 'runs', kind] as const,
  versionStats: (skillId: Id, scope?: EvaluationScope) =>
    [...rootKey(skillId), 'version-stats', ...(scope ?? [])] as const,
  availability: (
    scope: EvaluationScope,
    skillId: Id,
    hash: Id,
    grader: SkillEvaluationModelRole,
    runner: SkillEvaluationModelRole,
  ) => [...rootKey(skillId), ...scope, 'agent-availability', hash, grader, runner] as const,
  reasons: (scope: EvaluationScope, run: SkillEvaluationRun) =>
    [...runKey(scope, run.skill_id, run.evaluation_set_id, 'answer', run.id), 'reasons'] as const,
  trials: (scope: EvaluationScope, run: SkillEvaluationRun) =>
    [
      ...runKey(scope, run.skill_id, run.evaluation_set_id, 'agent', run.id),
      'trials',
      isActiveEvaluation(run) ? 'live' : 'final',
    ] as const,
  trial: (scope: EvaluationScope, run: SkillEvaluationRun, trialId: string) =>
    [
      ...runKey(scope, run.skill_id, run.evaluation_set_id, 'agent', run.id),
      'trial',
      trialId,
    ] as const,
  caseFeedback: (
    scope: EvaluationScope,
    skillId: Id,
    setId: Id,
    kind: SkillEvaluationKind,
    runId: Id,
  ) => [...runKey(scope, skillId, setId, kind, runId), 'case-feedback'] as const,
}

function useAnswerSummary(client: QueryClient, skillId: Id) {
  const subscribe = useCallback(
    (notify: () => void) => {
      const filter = { queryKey: skillQueryKeys.detail(skillId), exact: true }
      return client.getQueryCache().subscribe(({ type, query }) => {
        if ((type === 'updated' || type === 'removed') && matchQuery(filter, query)) notify()
      })
    },
    [client, skillId],
  )
  return useSyncExternalStore(
    subscribe,
    () => client.getQueryData<Skill>(skillQueryKeys.detail(skillId))?.latest_evaluation_summary,
    () => undefined,
  )
}

function refreshAnswerSummary(client: QueryClient, run: SkillEvaluationRun) {
  if (run.kind === 'agent') return
  const queryKey = skillQueryKeys.detail(run.skill_id)
  const status = run.status
  if (status === 'cancelled' || status === 'failed') {
    client.setQueryData<Skill>(queryKey, (skill) => {
      const summary = skill?.latest_evaluation_summary
      if (
        !skill ||
        skill.id !== run.skill_id ||
        !summary ||
        !isActiveEvaluation(summary) ||
        summary.latest_run_id !== run.id ||
        summary.evaluation_set_id !== run.evaluation_set_id ||
        run.skill_content_hash !== skill.content_hash
      )
        return undefined
      return {
        ...skill,
        health: skill.health?.state === 'evaluation_running' ? null : skill.health,
        latest_evaluation_summary: {
          ...summary,
          status,
          completed_at: run.completed_at ?? null,
          pass_rate: typeof run.summary?.pass_rate === 'number' ? run.summary.pass_rate : null,
        },
      }
    })
  }
  void client.invalidateQueries({ queryKey, exact: true })
  void client.invalidateQueries({ queryKey: skillQueryKeys.list() })
}

export function useSkillEvaluationSets(skillId: Id, archived = false) {
  const scope = useSkillEvaluationScope()
  const client = useQueryClient()
  const summary = useAnswerSummary(client, skillId)
  const refreshed = useRef<SkillEvaluationRun | undefined>(undefined)
  const sets = useQuery({
    ...transient,
    queryKey: skillEvaluationKeys.list(scope.key, skillId, archived),
    queryFn: ({ signal }) =>
      skillEvaluationsApi.listSets(requireQueryId(skillId, 'skillId'), archived, signal),
    enabled: scope.ready && !!skillId,
    refetchInterval: ({ state }) =>
      state.data?.some(
        (set) => isActiveEvaluation(set.latest_run) || isActiveEvaluation(set.latest_agent_run),
      )
        ? pollInterval
        : false,
  })
  useEffect(() => {
    if (!skillId || archived || !sets.data || sets.isError) return
    if (!summary?.latest_run_id || !isActiveEvaluation(summary)) return
    const latest = sets.data.find((item) => item.id === summary.evaluation_set_id)?.latest_run
    if (
      !latest ||
      latest.kind === 'agent' ||
      latest.skill_id !== skillId ||
      latest.evaluation_set_id !== summary.evaluation_set_id ||
      latest.id !== summary.latest_run_id ||
      latest.status === summary.status ||
      latest.status === 'queued' ||
      (latest.status === 'running' && summary.status === 'grading') ||
      refreshed.current === latest
    )
      return
    refreshed.current = latest
    refreshAnswerSummary(client, latest)
  }, [client, skillId, archived, sets.data, sets.isError, summary])
  return sets
}

export function useSkillEvaluationSet(skillId: Id, setId: Id) {
  const scope = useSkillEvaluationScope()
  return useQuery({
    ...transient,
    queryKey: skillEvaluationKeys.set(scope.key, skillId, setId),
    queryFn: ({ signal }) =>
      skillEvaluationsApi.getSet(
        requireQueryId(skillId, 'skillId'),
        requireQueryId(setId, 'evaluationSetId'),
        signal,
      ),
    enabled: scope.ready && !!skillId && !!setId,
  })
}

export function useSkillEvaluationRuns(
  skillId: Id,
  setId: Id,
  kind: SkillEvaluationKind = 'answer',
) {
  const scope = useSkillEvaluationScope()
  return useQuery({
    ...transient,
    queryKey: skillEvaluationKeys.runs(scope.key, skillId, setId, kind),
    queryFn: ({ signal }) =>
      skillEvaluationsApi.listRuns(
        requireQueryId(skillId, 'skillId'),
        requireQueryId(setId, 'evaluationSetId'),
        kind,
        signal,
      ),
    enabled: scope.ready && !!skillId && !!setId,
    refetchInterval: ({ state }) => skillEvaluationRunsRefetchInterval(state.data),
  })
}

export function useSkillAgentAvailability(
  skillId: Id,
  hash: Id,
  grader: SkillEvaluationModelRole,
  runner: SkillEvaluationModelRole,
) {
  const scope = useSkillEvaluationScope()
  return useQuery({
    ...transient,
    queryKey: skillEvaluationKeys.availability(scope.key, skillId, hash, grader, runner),
    queryFn: ({ signal }) =>
      skillEvaluationsApi.agentAvailability(
        requireQueryId(skillId, 'skillId'),
        grader,
        runner,
        signal,
      ),
    enabled: scope.ready && !!skillId,
  })
}

export function useSkillEvaluationTrials(run: SkillEvaluationRun) {
  const scope = useSkillEvaluationScope()
  const live = isActiveEvaluation(run)
  return useQuery({
    ...transient,
    queryKey: skillEvaluationKeys.trials(scope.key, run),
    queryFn: ({ signal }) =>
      skillEvaluationsApi.trials(run.skill_id, run.evaluation_set_id, run.id, signal),
    enabled:
      scope.ready &&
      run.kind === 'agent' &&
      run.status !== 'queued' &&
      (live || !!run.started_at || !!run.completed_trials),
    refetchInterval: live ? pollInterval : false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: live,
  })
}

export function useSkillEvaluationTrialDetail(run: SkillEvaluationRun, trialId: string) {
  const scope = useSkillEvaluationScope()
  return useQuery({
    ...transient,
    queryKey: skillEvaluationKeys.trial(scope.key, run, trialId),
    queryFn: async ({ signal }) => {
      const trial = await skillEvaluationsApi.trial(
        run.skill_id,
        run.evaluation_set_id,
        run.id,
        trialId,
        signal,
      )
      if (trial.run_id !== run.id || trial.id !== trialId) throw new Error('trial_changed')
      return trial
    },
    enabled: scope.ready && run.kind === 'agent',
  })
}

export function useSkillEvaluationReasons(run: SkillEvaluationRun) {
  const scope = useSkillEvaluationScope()
  return useQuery({
    ...transient,
    queryKey: skillEvaluationKeys.reasons(scope.key, run),
    queryFn: ({ signal }) =>
      skillEvaluationsApi.reasons(run.skill_id, run.evaluation_set_id, run.id, signal),
    enabled: scope.ready && run.kind !== 'agent',
  })
}

export function useCreateSkillEvaluationSet(skillId: string) {
  const qc = useQueryClient()
  return useMutation({
    ...transient,
    mutationFn: (data: SkillEvaluationSetCreate) => skillEvaluationsApi.createSet(skillId, data),
    onSuccess: () => qc.invalidateQueries({ queryKey: skillEvaluationKeys.lists(skillId) }),
  })
}

function useEvaluationRequest(active = true) {
  const pending = useRef<AbortController | null>(null)
  useEffect(() => {
    if (active) return () => pending.current?.abort()
  }, [active])
  return () => {
    pending.current?.abort()
    pending.current = new AbortController()
    return pending.current.signal
  }
}

export function useEstimateSkillEvaluationRun(skillId: string, setId: string, selected = true) {
  const request = useEvaluationRequest(selected)
  return useMutation({
    ...transient,
    mutationFn: (data: boolean | EvaluationOptions) =>
      skillEvaluationsApi.estimateRun(skillId, setId, data, request()),
  })
}

function refreshRun(qc: QueryClient, scope: EvaluationScope, run: SkillEvaluationRun) {
  const skillId = run.skill_id
  const queryKey = skillEvaluationKeys.runs(
    scope,
    skillId,
    run.evaluation_set_id,
    run.kind ?? 'answer',
  )
  qc.setQueriesData<SkillEvaluationRun[]>(
    { queryKey, exact: true },
    (old) => old && [run, ...old.filter((row) => row.id !== run.id)],
  )
  void qc.invalidateQueries({ queryKey, exact: true })
  void qc.invalidateQueries({ queryKey: skillEvaluationKeys.lists(skillId) })
  if (run.kind !== 'agent') {
    refreshAnswerSummary(qc, run)
    void qc.invalidateQueries({ queryKey: skillEvaluationKeys.versionStats(skillId) })
  }
}

export function useCreateSkillEvaluationRun(skillId: string, setId: string) {
  const qc = useQueryClient()
  const scope = useSkillEvaluationScope()
  const request = useEvaluationRequest()
  return useMutation({
    ...transient,
    mutationFn: (data: boolean | EvaluationRunRequest) =>
      skillEvaluationsApi.createRun(skillId, setId, data, request()),
    onSuccess: (run) => refreshRun(qc, scope.key, run),
  })
}

export function useCancelSkillEvaluationRun(skillId: string, setId: string) {
  const qc = useQueryClient()
  const scope = useSkillEvaluationScope()
  return useMutation({
    ...transient,
    mutationFn: ({
      runId,
      data,
    }: {
      readonly runId: string
      readonly data: SkillEvaluationRunCancelRequest
    }) => skillEvaluationsApi.cancelRun(skillId, setId, runId, data),
    onSuccess: (run) => refreshRun(qc, scope.key, run),
  })
}

export function useInvalidateSkillMetricsOnRunCompletion(
  skillId: Id,
  runs: readonly SkillEvaluationRun[] | undefined,
  sets?: readonly Pick<SkillEvaluationSet, 'skill_id' | 'id' | 'latest_run'>[],
): void {
  const qc = useQueryClient()
  const previous = useRef<readonly SkillEvaluationRun[]>([])
  useEffect(() => {
    const listed = sets?.map((item) =>
      item.skill_id === skillId && item.latest_run?.evaluation_set_id === item.id
        ? item.latest_run
        : null,
    )
    const current = new Map<string, SkillEvaluationRun>()
    for (const run of [...(runs ?? []), ...(listed ?? [])]) {
      if (!run || run.kind === 'agent' || run.skill_id !== skillId) continue
      const seen = current.get(run.id)
      if (!seen || isActiveEvaluation(seen)) current.set(run.id, run)
    }
    const answers = [...current.values()]
    const ended = answers.find(
      (run) =>
        !isActiveEvaluation(run) &&
        previous.current.some(
          (active) =>
            active.skill_id === skillId &&
            active.id === run.id &&
            active.evaluation_set_id === run.evaluation_set_id,
        ),
    )
    previous.current = answers.filter(isActiveEvaluation)
    if (!ended || !skillId) return
    refreshAnswerSummary(qc, ended)
    void qc.invalidateQueries({ queryKey: skillEvaluationKeys.lists(skillId) })
    void qc.invalidateQueries({ queryKey: skillEvaluationKeys.versionStats(skillId) })
    void qc.invalidateQueries({ queryKey: skillQueryKeys.feedback(skillId) })
    void qc.invalidateQueries({ queryKey: skillQueryKeys.usageRoot(skillId) })
  }, [qc, skillId, runs, sets])
}

export function useSkillEvaluationVersionStats(skillId: Id) {
  const scope = useSkillEvaluationScope()
  return useQuery({
    ...transient,
    queryKey: skillEvaluationKeys.versionStats(skillId, scope.key),
    queryFn: ({ signal }) =>
      skillEvaluationsApi.versionStats(requireQueryId(skillId, 'skillId'), signal),
    enabled: scope.ready && !!skillId,
    staleTime: 30_000,
  })
}

export function useSkillEvaluationCaseFeedback(
  skillId: Id,
  setId: Id,
  runId: Id,
  kind: SkillEvaluationKind = 'answer',
) {
  const scope = useSkillEvaluationScope()
  return useQuery({
    ...transient,
    queryKey: skillEvaluationKeys.caseFeedback(scope.key, skillId, setId, kind, runId),
    queryFn: ({ signal }) =>
      skillEvaluationsApi.listCaseFeedback(
        requireQueryId(skillId, 'skillId'),
        requireQueryId(setId, 'evaluationSetId'),
        requireQueryId(runId, 'runId'),
        signal,
      ),
    enabled: scope.ready && !!skillId && !!setId && !!runId,
  })
}

function useRefreshCaseFeedback(
  skillId: string,
  setId: string,
  runId: string,
  kind: SkillEvaluationKind,
) {
  const qc = useQueryClient()
  const scope = useSkillEvaluationScope()
  return () =>
    qc.invalidateQueries({
      queryKey: skillEvaluationKeys.caseFeedback(scope.key, skillId, setId, kind, runId),
    })
}

export function useUpsertSkillCaseFeedback(
  skillId: string,
  setId: string,
  runId: string,
  kind: SkillEvaluationKind = 'answer',
) {
  const refresh = useRefreshCaseFeedback(skillId, setId, runId, kind)
  return useMutation({
    ...transient,
    mutationFn: (data: SkillCaseFeedbackUpsert) =>
      skillEvaluationsApi.upsertCaseFeedback(skillId, setId, runId, data),
    onSuccess: refresh,
  })
}

export function useDeleteSkillCaseFeedback(
  skillId: string,
  setId: string,
  runId: string,
  kind: SkillEvaluationKind = 'answer',
) {
  const refresh = useRefreshCaseFeedback(skillId, setId, runId, kind)
  return useMutation({
    ...transient,
    mutationFn: (caseIndex: number) =>
      skillEvaluationsApi.deleteCaseFeedback(skillId, setId, runId, caseIndex),
    onSuccess: refresh,
  })
}
