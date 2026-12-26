import type { EvaluationOptions } from '@/lib/types/skill-evaluation'
import { apiFetch } from './client'
import type {
  SkillCaseFeedback,
  SkillCaseFeedbackUpsert,
  SkillEvaluationReason,
  SkillEvaluationRun,
  SkillEvaluationRunCancelRequest,
  SkillEvaluationRunEstimate,
  SkillEvaluationSet,
  SkillEvaluationSetCreate,
  SkillEvaluationVersionStats,
} from '@/lib/types/skill-evaluation'

export const skillEvaluationsApi = {
  listSets: (skillId: string, archived = false) =>
    apiFetch<SkillEvaluationSet[]>(
      `/api/skills/${skillId}/evaluations` + (archived ? '?archived=true' : ''),
    ),

  createSet: (skillId: string, data: SkillEvaluationSetCreate) =>
    apiFetch<SkillEvaluationSet>(`/api/skills/${skillId}/evaluations`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  getSet: (skillId: string, evaluationSetId: string) =>
    apiFetch<SkillEvaluationSet>(`/api/skills/${skillId}/evaluations/${evaluationSetId}`),

  estimateRun: (
    skillId: string,
    evaluationSetId: string,
    baselineComparison: boolean | EvaluationOptions,
  ) =>
    apiFetch<SkillEvaluationRunEstimate>(
      `/api/skills/${skillId}/evaluations/${evaluationSetId}/estimate`,
      {
        method: 'POST',
        body: JSON.stringify(
          typeof baselineComparison === 'boolean'
            ? { baseline_comparison: baselineComparison }
            : baselineComparison,
        ),
      },
    ),

  listRuns: (skillId: string, evaluationSetId: string) =>
    apiFetch<SkillEvaluationRun[]>(`/api/skills/${skillId}/evaluations/${evaluationSetId}/runs`),

  createRun: (
    skillId: string,
    evaluationSetId: string,
    baselineComparison: boolean | EvaluationOptions,
  ) =>
    apiFetch<SkillEvaluationRun>(`/api/skills/${skillId}/evaluations/${evaluationSetId}/runs`, {
      method: 'POST',
      body: JSON.stringify(
        typeof baselineComparison === 'boolean'
          ? { baseline_comparison: baselineComparison }
          : baselineComparison,
      ),
    }),

  cancelRun: (
    skillId: string,
    evaluationSetId: string,
    runId: string,
    data: SkillEvaluationRunCancelRequest,
  ) =>
    apiFetch<SkillEvaluationRun>(
      `/api/skills/${skillId}/evaluations/${evaluationSetId}/runs/${runId}/cancel`,
      {
        method: 'POST',
        body: JSON.stringify(data),
      },
    ),

  versionStats: (skillId: string) =>
    apiFetch<SkillEvaluationVersionStats[]>(`/api/skills/${skillId}/evaluations/version-stats`),

  reasons: (skillId: string, setId: string, runId: string, signal: AbortSignal) =>
    apiFetch<SkillEvaluationReason[]>(
      `/api/skills/${skillId}/evaluations/${setId}/runs/${runId}/reasons`,
      { signal, cache: 'no-store' },
    ),

  listCaseFeedback: (skillId: string, evaluationSetId: string, runId: string) =>
    apiFetch<SkillCaseFeedback[]>(
      `/api/skills/${skillId}/evaluations/${evaluationSetId}/runs/${runId}/case-feedback`,
    ),

  upsertCaseFeedback: (
    skillId: string,
    evaluationSetId: string,
    runId: string,
    data: SkillCaseFeedbackUpsert,
  ) =>
    apiFetch<SkillCaseFeedback>(
      `/api/skills/${skillId}/evaluations/${evaluationSetId}/runs/${runId}/case-feedback`,
      {
        method: 'PUT',
        body: JSON.stringify(data),
      },
    ),

  deleteCaseFeedback: (
    skillId: string,
    evaluationSetId: string,
    runId: string,
    caseIndex: number,
  ) =>
    apiFetch<void>(
      `/api/skills/${skillId}/evaluations/${evaluationSetId}/runs/${runId}` +
        `/case-feedback/${caseIndex}`,
      { method: 'DELETE' },
    ),
}
