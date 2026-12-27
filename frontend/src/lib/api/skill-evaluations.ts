import { apiFetch, apiFetchText } from './client'
import { parseCaseJson, stringifyCaseJson } from '@/lib/skill-case-json'
import type {
  EvaluationOptions,
  EvaluationRunRequest,
  SkillAgentAvailability,
  SkillCaseFeedback,
  SkillCaseFeedbackUpsert,
  SkillEvaluationKind,
  SkillEvaluationModelRole,
  SkillEvaluationReason,
  SkillEvaluationRun,
  SkillEvaluationRunCancelRequest,
  SkillEvaluationRunEstimate,
  SkillEvaluationSet,
  SkillEvaluationSetCreate,
  SkillEvaluationTrial,
  SkillEvaluationTrialDetail,
  SkillEvaluationVersionStats,
} from '@/lib/types/skill-evaluation'

const base = (skillId: string) => `/api/skills/${skillId}/evaluations`
const runPath = (skillId: string, setId: string, runId: string) =>
  `${base(skillId)}/${setId}/runs/${runId}`

function optionsBody(data: boolean | EvaluationOptions | EvaluationRunRequest) {
  return JSON.stringify(typeof data === 'boolean' ? { baseline_comparison: data } : data)
}

type Cases = Pick<SkillEvaluationSet, 'evals'>

async function fetchEvaluationSet(path: string, options: RequestInit): Promise<SkillEvaluationSet> {
  const text = await apiFetchText(path, options)
  const set: SkillEvaluationSet = JSON.parse(text)
  const { evals } = parseCaseJson(text) as Cases
  return { ...set, evals }
}

async function fetchEvaluationSets(
  path: string,
  options: RequestInit,
): Promise<SkillEvaluationSet[]> {
  const text = await apiFetchText(path, options)
  const sets: SkillEvaluationSet[] = JSON.parse(text)
  const cases = parseCaseJson(text) as Cases[]
  return sets.map((set, index) => ({ ...set, evals: cases[index].evals }))
}

function saveSet(
  skillId: string,
  setId: string | undefined,
  data: SkillEvaluationSetCreate,
  signal?: AbortSignal,
) {
  const path = base(skillId)
  return fetchEvaluationSet(setId ? path + '/' + setId : path, {
    method: setId ? 'PUT' : 'POST',
    headers: setId ? { 'If-Match': '"' + setId + '"' } : undefined,
    body: stringifyCaseJson(data),
    signal,
  })
}

export const skillEvaluationsApi = {
  listSets: (skillId: string, archived = false, signal?: AbortSignal) =>
    fetchEvaluationSets(base(skillId) + (archived ? '?archived=true' : ''), { signal }),

  createSet: (skillId: string, data: SkillEvaluationSetCreate) => saveSet(skillId, undefined, data),

  saveSet,

  hideSet: (skillId: string, setId: string, signal: AbortSignal) =>
    apiFetch<void>(base(skillId) + '/' + setId, {
      method: 'DELETE',
      headers: { 'If-Match': '"' + setId + '"' },
      signal,
    }),

  getSet: (skillId: string, evaluationSetId: string, signal?: AbortSignal) =>
    fetchEvaluationSet(`${base(skillId)}/${evaluationSetId}`, { signal }),

  agentAvailability: (
    skillId: string,
    grader: SkillEvaluationModelRole,
    runner: SkillEvaluationModelRole,
    signal: AbortSignal,
  ) => {
    const params = new URLSearchParams({ grader_model_id: grader })
    if (runner !== grader) params.set('runner_model_id', runner)
    return apiFetch<SkillAgentAvailability>(`${base(skillId)}/agent-availability?${params}`, {
      signal,
    })
  },

  estimateRun: (
    skillId: string,
    evaluationSetId: string,
    data: boolean | EvaluationOptions,
    signal?: AbortSignal,
  ) =>
    apiFetch<SkillEvaluationRunEstimate>(`${base(skillId)}/${evaluationSetId}/estimate`, {
      method: 'POST',
      body: optionsBody(data),
      signal,
    }),

  listRuns: (
    skillId: string,
    evaluationSetId: string,
    kind: SkillEvaluationKind = 'answer',
    signal?: AbortSignal,
  ) =>
    apiFetch<SkillEvaluationRun[]>(
      `${base(skillId)}/${evaluationSetId}/runs` + (kind === 'agent' ? '?kind=agent' : ''),
      { signal },
    ),

  createRun: (
    skillId: string,
    evaluationSetId: string,
    data: boolean | EvaluationRunRequest,
    signal?: AbortSignal,
  ) =>
    apiFetch<SkillEvaluationRun>(`${base(skillId)}/${evaluationSetId}/runs`, {
      method: 'POST',
      body: optionsBody(data),
      signal,
    }),

  cancelRun: (
    skillId: string,
    evaluationSetId: string,
    runId: string,
    data: SkillEvaluationRunCancelRequest,
  ) =>
    apiFetch<SkillEvaluationRun>(runPath(skillId, evaluationSetId, runId) + '/cancel', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  versionStats: (skillId: string, signal?: AbortSignal) =>
    apiFetch<SkillEvaluationVersionStats[]>(base(skillId) + '/version-stats', { signal }),

  reasons: (skillId: string, setId: string, runId: string, signal: AbortSignal) =>
    apiFetch<SkillEvaluationReason[]>(runPath(skillId, setId, runId) + '/reasons', {
      signal,
      cache: 'no-store',
    }),

  trials: (skillId: string, setId: string, runId: string, signal: AbortSignal) =>
    apiFetch<SkillEvaluationTrial[]>(runPath(skillId, setId, runId) + '/trials', { signal }),

  trial: (skillId: string, setId: string, runId: string, trialId: string, signal: AbortSignal) =>
    apiFetch<SkillEvaluationTrialDetail>(runPath(skillId, setId, runId) + '/trials/' + trialId, {
      signal,
      cache: 'no-store',
    }),

  listCaseFeedback: (
    skillId: string,
    evaluationSetId: string,
    runId: string,
    signal?: AbortSignal,
  ) =>
    apiFetch<SkillCaseFeedback[]>(runPath(skillId, evaluationSetId, runId) + '/case-feedback', {
      signal,
    }),

  upsertCaseFeedback: (
    skillId: string,
    evaluationSetId: string,
    runId: string,
    data: SkillCaseFeedbackUpsert,
  ) =>
    apiFetch<SkillCaseFeedback>(runPath(skillId, evaluationSetId, runId) + '/case-feedback', {
      method: 'PUT',
      body: JSON.stringify(data),
    }),

  deleteCaseFeedback: (
    skillId: string,
    evaluationSetId: string,
    runId: string,
    caseIndex: number,
  ) =>
    apiFetch<void>(runPath(skillId, evaluationSetId, runId) + '/case-feedback/' + caseIndex, {
      method: 'DELETE',
    }),
}
