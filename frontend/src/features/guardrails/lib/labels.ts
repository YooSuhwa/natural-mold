'use client'

import { useTranslations } from 'next-intl'

import { ApiError } from '@/lib/api/errors'
import { useOrgErrorMessage } from '@/features/organizations/lib/error-message'
import type {
  GuardrailAction,
  GuardrailStage,
  ToolRiskAction,
  ToolRiskLevel,
} from '@/lib/types/guardrails'

export const GUARDRAIL_ACTIONS: readonly GuardrailAction[] = [
  'block',
  'approval',
  'redact',
  'hash',
  'pseudonymize',
  'mask',
  'warn',
]
export const GUARDRAIL_STAGES: readonly GuardrailStage[] = [
  'input',
  'llm_send',
  'tool_args',
  'tool_result',
  'output',
]

export const TOOL_RISK_LEVELS: readonly ToolRiskLevel[] = [
  'read_only',
  'write_internal',
  'external_mutation',
  'code_execution',
  'unknown',
]
export const TOOL_RISK_ACTIONS: readonly ToolRiskAction[] = [
  'allow',
  'approval_relaxable',
  'approval',
  'block',
]
export const DEFAULT_TOOL_RISK: Readonly<Record<ToolRiskLevel, ToolRiskAction>> = {
  read_only: 'allow',
  write_internal: 'approval',
  external_mutation: 'approval',
  code_execution: 'approval',
  unknown: 'approval',
}

export const INPUT_ACTIONS: readonly GuardrailAction[] = ['block', 'warn']

const APPROVAL_PACKS: ReadonlySet<string> = new Set(['common', 'kr'])

export function actionsFor(rule: {
  stages: readonly GuardrailStage[]
  packs: readonly string[]
}): readonly GuardrailAction[] {
  if (rule.stages.includes('input')) return INPUT_ACTIONS
  const approval =
    rule.stages.length === 1 &&
    rule.stages[0] === 'tool_args' &&
    rule.packs.every((pack) => APPROVAL_PACKS.has(pack))
  return approval ? GUARDRAIL_ACTIONS : GUARDRAIL_ACTIONS.filter((a) => a !== 'approval')
}

export function useRuleLabel(): (ruleId: string) => string {
  const t = useTranslations('guardrails.rule')
  return (ruleId) => (t.has(ruleId) ? t(ruleId) : ruleId)
}

export function useGuardrailErrorMessage(): (error: unknown) => string {
  const t = useTranslations('guardrails.errors')
  const fallback = useOrgErrorMessage()
  return (error) =>
    error instanceof ApiError && t.has(error.code) ? t(error.code) : fallback(error)
}
